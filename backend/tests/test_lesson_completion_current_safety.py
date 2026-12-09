"""LP-1A isolated source/receipt checks; no application startup or real Mongo.

Actual coverage, authority, permission and editor-command modules execute against
an explicit memory DB. Operations endpoints and auth predicates are extracted
unchanged from source AST to avoid operations/auth -> core.db import side effects.
Only decorators are removed from extracted endpoints. Authentication is a supplied
synthetic actor; sessions provide rollback, not Mongo isolation/conflict proof.
This deliberately does not claim the excluded concurrent-stop-insertion closure.
Run only this file with --noconftest -p no:cacheprovider and plugin autoload off.
"""
import ast
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set
from uuid import uuid4

import httpx
import pytest
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel
from pymongo.errors import CollectionInvalid, DuplicateKeyError, NetworkTimeout

from core import barn_scope, billing_responsibility, editor_commands, finance_editor_commands
from core import lesson_coverage_safety as coverage
from core.permissions import CAPABILITIES, require_capability, user_role
from core.tenancy import barn_filter


BACKEND = Path(__file__).resolve().parents[1]
MISSING = object()


def extract(relative, names, namespace):
    """Compile exact selected source nodes; never execute module-level imports."""
    path = BACKEND / relative
    tree = ast.parse(path.read_text(), filename=str(path))
    selected = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name in names:
                assert node.name not in selected, node.name
                selected[node.name] = deepcopy(node)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in names:
                    assert target.id not in selected, target.id
                    selected[target.id] = deepcopy(node)
    assert set(selected) == set(names), set(names) - set(selected)
    nodes = sorted(selected.values(), key=lambda node: node.lineno)
    for node in nodes:
        if hasattr(node, 'decorator_list'):
            node.decorator_list = []
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), namespace)


def value_at(row, key):
    value = row
    for part in key.split('.'):
        if not isinstance(value, dict) or part not in value:
            return MISSING
        value = value[part]
    return value


def matches(row, query):
    for key, expected in query.items():
        if key == '$or':
            if not any(matches(row, branch) for branch in expected):
                return False
            continue
        assert not key.startswith('$'), key
        actual = value_at(row, key)
        if isinstance(expected, dict) and any(k.startswith('$') for k in expected):
            for operator, operand in expected.items():
                if operator == '$in':
                    okay = actual in operand
                elif operator == '$exists':
                    okay = (actual is not MISSING) == operand
                elif operator == '$gt':
                    okay = actual is not MISSING and actual > operand
                elif operator == '$elemMatch':
                    okay = isinstance(actual, list) and any(matches(item, operand) for item in actual)
                else:
                    raise AssertionError('Unsupported fake query operator: ' + operator)
                if not okay:
                    return False
        elif actual is MISSING:
            if expected is not None:
                return False
        elif actual != expected:
            return False
    return True


def projected(row, projection):
    row = deepcopy(row)
    if projection and any(v for k, v in projection.items() if k != '_id'):
        return {k: v for k, v in row.items() if projection.get(k) or (k == '_id' and projection.get('_id', 1))}
    if projection:
        for key, include in projection.items():
            if not include:
                row.pop(key, None)
    return row


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, key, direction=1):
        specifications = key if isinstance(key, list) else [(key, direction)]
        for field, order in reversed(specifications):
            self.rows.sort(key=lambda row: row.get(field, ''), reverse=order < 0)
        return self

    async def to_list(self, length=None):
        return deepcopy(self.rows if length is None else self.rows[:length])


class Collection:
    def __init__(self, db, name):
        self.db, self.name = db, name

    @property
    def rows(self):
        return self.db.data.setdefault(self.name, [])

    def find(self, query, projection=None, *, session=None):
        self.db.reads.append((self.name, deepcopy(query), session))
        if self.name == 'safety_stops' and self.db.fail_safety_read:
            raise NetworkTimeout('Synthetic safety read unavailable')
        return Cursor([projected(row, projection) for row in self.rows if matches(row, query)])

    async def find_one(self, query, projection=None, *, session=None, sort=None):
        cursor = self.find(query, projection, session=session)
        if sort:
            cursor.sort(sort)
        rows = await cursor.to_list(1)
        return rows[0] if rows else None

    async def insert_one(self, row, *, session=None):
        row.setdefault('_id', self.name + ':' + str(uuid4()))
        if any(existing['_id'] == row['_id'] for existing in self.rows):
            raise DuplicateKeyError('Synthetic duplicate identity')
        self.rows.append(deepcopy(row))
        self.db.writes.append((self.name, 'insert', session))
        return SimpleNamespace(inserted_id=row['_id'])

    async def update_one(self, query, change, *, session=None, upsert=False):
        if self.name == editor_commands.COLLECTION and change.get('$set', {}).get('state') == 'completed' and self.db.fail_receipt_ack:
            self.db.fail_receipt_ack = False
            raise NetworkTimeout('Synthetic receipt acknowledgement loss')
        found = next((row for row in self.rows if matches(row, query)), None)
        created = found is None and upsert
        if found is None and not upsert:
            return SimpleNamespace(matched_count=0)
        if created:
            found = deepcopy(query)
            found.setdefault('_id', self.name + ':' + str(uuid4()))
            self.rows.append(found)
        for op, values in change.items():
            assert op in {'$set', '$setOnInsert', '$inc', '$push'}, op
            if op == '$setOnInsert' and not created:
                continue
            for key, value in values.items():
                assert '.' not in key, 'Unsupported fake update path'
                if op in {'$set', '$setOnInsert'}:
                    found[key] = deepcopy(value)
                elif op == '$inc':
                    found[key] = found.get(key, 0) + value
                else:
                    found.setdefault(key, []).append(deepcopy(value))
        self.db.writes.append((self.name, 'update', session))
        return SimpleNamespace(matched_count=0 if created else 1)


class Session:
    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def with_transaction(self, callback, **kwargs):
        if self.db.before_transaction:
            hook, self.db.before_transaction = self.db.before_transaction, None
            hook()
        before = deepcopy(self.db.data)
        try:
            result = await callback(self)
        except Exception:
            self.db.data = before
            raise
        if self.db.unknown_commit:
            self.db.unknown_commit = False
            raise NetworkTimeout('Synthetic commit succeeded but acknowledgement unavailable')
        return result


class DB:
    def __init__(self):
        self.data, self.reads, self.writes = {}, [], []
        self.fail_safety_read = self.fail_receipt_ack = self.unknown_commit = False
        self.before_transaction = None
        self.client = self

    def __getitem__(self, name):
        return Collection(self, name)

    def __getattr__(self, name):
        return self[name]

    async def create_collection(self, name, **kwargs):
        if name in self.data:
            raise CollectionInvalid(name)
        self.data[name] = []

    async def start_session(self):
        return Session(self)

    def seed(self, collection, **row):
        row.setdefault('_id', collection + ':' + row['id'])
        self.data.setdefault(collection, []).append(deepcopy(row))


@pytest.fixture
def h(monkeypatch):
    # Auth predicates execute actual source; module startup/client construction do not.
    import core
    # Standalone execution must not import these modules. In the repository's
    # full suite, conftest may already have loaded them; preserve that state.
    loaded_infrastructure = {name: sys.modules.get(name) for name in ('core.db', 'server')}
    auth = ModuleType('core.auth')
    auth.__dict__.update(Optional=Optional)
    extract('core/auth.py', {'pending_account_blocked', 'PENDING_ROLE_STATUSES', '_REVIEWED_ROLES', '_PENDING_ALLOWED_PATH_PARTS'}, auth.__dict__)
    config = ModuleType('core.config')
    config.__dict__.update(Optional=Optional, Mapping=Mapping, os=SimpleNamespace(environ={}))
    extract('core/config.py', {'_env', 'enforce_email_verification', 'user_verification_ok'}, config.__dict__)
    grants = ModuleType('core.barn_grants')
    grants.__dict__.update(Dict=Dict, Any=Any, List=List, barn_scope=barn_scope, COLLECTION='barn_privilege_grants', LESSON_COVER='lesson_cover')
    extract('core/barn_grants.py', {'_barn', 'cover_grantor_ids'}, grants.__dict__)
    # #1780: the delegator's reach, from source, with the switch read from an empty environment (off): the trainer
    # here holds training:write by role, so it reads nothing. Importing core.lesson_reach would load core.db.
    reach_switch = ModuleType('core.delegation')
    reach_switch.__dict__.update(Optional=Optional, Mapping=Mapping, os=SimpleNamespace(environ={}))
    extract('core/delegation.py', {'ENV_VAR', 'REACH_FEATURE', 'reach_enforced'}, reach_switch.__dict__)
    lesson_reach = ModuleType('lesson_reach')
    lesson_reach.__dict__.update(Any=Any, Dict=Dict, Iterable=Iterable, Optional=Optional, Set=Set,
                                 CAPABILITIES=CAPABILITIES, user_role=user_role, HTTPException=HTTPException,
                                 delegation=SimpleNamespace(reach_enforced=reach_switch.reach_enforced))
    extract('core/lesson_reach.py', {'CAPABILITY', 'HORSE_FIELDS', 'horse_ids', 'asked', 'require', 'require_again'},
            lesson_reach.__dict__)
    for name, module in [('auth', auth), ('config', config), ('barn_grants', grants)]:
        monkeypatch.setitem(sys.modules, 'core.' + name, module)
        monkeypatch.setattr(core, name, module, raising=False)
    # In-memory dependency result only; never modify a readiness environment flag.
    monkeypatch.setattr(coverage, 'protocol_ready', lambda: True)
    db = DB()
    user = {'id': 'trainer', 'role': 'trainer', 'barn_id': 'barn', 'session_version': 1}
    db.seed('users', **user, role_status='active', email_verified=True, account_status='active')
    db.seed('barns', id='barn', status='active')
    for ident in ('rider', 'other-rider'):
        db.seed('riders', id=ident, barn_id='barn', status='active')
    for ident in ('horse', 'other-horse'):
        db.seed('horses', id=ident, barn_id='barn', name='Synthetic horse')
    for ident in ('L1', 'L2'):
        db.seed('lessons', id=ident, barn_id='barn', trainer_id='trainer', rider_id='rider', horse_id='horse',
                completed=False, cancelled=False, status='scheduled', start_time='2026-10-20T09:00:00+00:00', duration_min=45)

    async def actor():
        return deepcopy(user)

    async def audit_record(**kwargs):
        return None

    ns = {'__name__': 'lp1_operations_fragments', 'Any': Any, 'Dict': Dict, 'List': List, 'Optional': Optional,
          'datetime': datetime, 'timezone': timezone, 'BaseModel': BaseModel, 'Depends': Depends,
          'HTTPException': HTTPException, 'Request': Request, 'get_current_user': actor,
          'db': db, 'barn_filter': barn_filter, 'barn_grants': grants,
          'new_id': lambda: str(uuid4()), 'clean': lambda row: {k: v for k, v in row.items() if k != '_id'},
          'audit': SimpleNamespace(record=audit_record), 'proven_update': finance_editor_commands.proven_update,
          'lesson_reach': lesson_reach}
    extract('routes/operations.py', {'LessonCompleteIn', 'LessonReopenIn', '_now_utc', '_iso', '_is_trainer',
                                   '_trainer_ids_for', '_session_scope', '_changed_since_review', 'complete_lesson',
                                   'reopen_lesson'}, ns)
    router = APIRouter()
    for action, endpoint in [('complete', ns['complete_lesson']), ('reopen', ns['reopen_lesson'])]:
        router.add_api_route('/lessons/{lesson_id}/' + action, endpoint, methods=['POST'],
                             dependencies=[Depends(require_capability('training:write', actor))])
        finance_editor_commands._register_action(router, db, actor, 'lesson_completion', action, router.routes[-1])
    finance_editor_commands._register_source(router, db, actor, 'lesson_completion')
    app = FastAPI()
    app.include_router(router)
    state = SimpleNamespace(db=db, user=user, ns=ns, app=app)
    yield state
    assert {name: sys.modules.get(name) for name in loaded_infrastructure} == loaded_infrastructure


def run(coro):
    return asyncio.run(coro)


def lesson(h, ident='L2'):
    return next(row for row in h.db.lessons.rows if row['id'] == ident)


def stop(h, subject='horse', state='active', barn='barn'):
    # Synthetic committed source state, not invocation of the excluded stop writer.
    h.db.seed('safety_stops', id='stop-' + str(uuid4()), subject_type=subject, subject_id=subject,
              barn_id=barn, status=state, lesson_id='L1', reason='PRIVATE SAFETY SENTINEL')
    lesson(h, 'L1').update(cancelled=True, status='cancelled')


def package(h):
    h.db.seed('trainer_package_purchases', id='purchase', barn_id='barn', rider_id='rider', trainer_user_id='trainer',
              status='active', settlement_status='settled', activated_at='2026-10-01', lesson_credits_total=4,
              lesson_credits_remaining=4, lesson_credit_events=[], refunded_credits=0, financial_effect=None, amount_cents=10000)


def no_effects(h):
    assert not lesson(h)['completed']
    assert not h.db.lesson_training_events.rows
    if h.db.trainer_package_purchases.rows:
        assert h.db.trainer_package_purchases.rows[0]['lesson_credits_remaining'] == 4
        assert h.db.trainer_package_purchases.rows[0]['lesson_credit_events'] == []


async def direct(h, action='complete', ident='L2'):
    schema = h.ns['LessonCompleteIn' if action == 'complete' else 'LessonReopenIn']
    return await h.ns[action + '_lesson'](ident, schema(), SimpleNamespace(state=SimpleNamespace()), deepcopy(h.user))


async def command_body(client, request_id='request-complete', action='complete'):
    result = await client.get('/editor-sources/lesson_completion', params={'subject_id': 'L2', 'record_id': 'L2'})
    assert result.status_code == 200, result.text
    return {'request_id': request_id, 'base_version': result.json()['source_version'],
            'context': {'subject_id': 'L2', 'record_id': 'L2', 'source_version': 'everyday-editor:v1'},
            'data': {'target_id': 'L2', 'payload': {}}}


def client_for(h):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=h.app), base_url='http://synthetic.invalid')


@pytest.mark.parametrize('subject', ['horse', 'rider'])
@pytest.mark.parametrize('state', ['active', 'hard_stop'])
def test_committed_shared_subject_stop_blocks_status_and_domain_before_effects(h, subject, state):
    async def check():
        lesson(h, 'L1')['rider_id' if subject == 'horse' else 'horse_id'] = 'other-rider' if subject == 'horse' else 'other-horse'
        package(h)
        stop(h, subject, state)
        condition = await coverage.status(h.db, h.user, lesson(h))
        assert condition['code'] == 'lesson_safety_stop'
        assert 'PRIVATE' not in str(condition)
        with pytest.raises(HTTPException) as caught:
            await direct(h)
        assert caught.value.status_code == 409
        assert caught.value.detail['code'] == 'lesson_safety_stop'
        no_effects(h)
        assert any(name == 'safety_stops' and session is not None for name, query, session in h.db.reads)
        with pytest.raises(HTTPException, match='Cancelled'):
            await direct(h, ident='L1')
    run(check())


@pytest.mark.parametrize('subject', ['horse', 'rider'])
@pytest.mark.parametrize('field,value', [('safety_stop_active', True), ('suitability_status', 'blocked'),
                                        ('suitability_status', 'not_suitable'), ('suitability_status', 'safety_stop'),
                                        ('suitability_status', 7)])
def test_current_flags_and_malformed_suitability_hold_without_registry_row(h, subject, field, value):
    async def check():
        row = next(row for row in h.db['horses' if subject == 'horse' else 'riders'].rows if row['id'] == subject)
        row[field] = value
        assert await coverage.status(h.db, h.user, lesson(h))
        with pytest.raises(HTTPException):
            await direct(h)
        no_effects(h)
    run(check())


@pytest.mark.parametrize('mode', ['lifted', 'other-barn', 'unrelated', 'no-horse'])
def test_nonblocking_stop_and_optional_horse_controls(h, mode):
    async def check():
        if mode == 'lifted':
            stop(h, state='lifted')
        elif mode == 'other-barn':
            stop(h, barn='other')
        elif mode == 'unrelated':
            stop(h)
            h.db.safety_stops.rows[0]['subject_id'] = 'other-horse'
        else:
            lesson(h).pop('horse_id')
        before = len(h.db.writes)
        assert await coverage.status(h.db, h.user, lesson(h)) is None
        assert len(h.db.writes) == before
        assert (await direct(h))['completed'] is True
        assert len(h.db.lesson_training_events.rows) == 1
    run(check())


@pytest.mark.parametrize('subject', ['horse', 'rider'])
@pytest.mark.parametrize('value', ['true', 'false', '', 1, 0, 1.0, [True], [],
                                 {'reason': 'PRIVATE FLAG SENTINEL'}])
def test_malformed_safety_flag_holds_status_and_completion_without_effects(h, subject, value):
    async def check():
        package(h)
        row = next(row for row in h.db['horses' if subject == 'horse' else 'riders'].rows if row['id'] == subject)
        row['safety_stop_active'] = value
        before = len(h.db.writes)
        condition = await coverage.status(h.db, h.user, lesson(h))
        assert condition['code'] == 'lesson_safety_status_unavailable'
        assert condition['effect'] == 'not_recorded'
        assert len(h.db.writes) == before
        with pytest.raises(HTTPException) as caught:
            await direct(h)
        assert caught.value.status_code == 409
        assert caught.value.detail == condition
        assert 'PRIVATE FLAG SENTINEL' not in str(caught.value.detail)
        no_effects(h)
    run(check())


@pytest.mark.parametrize('subject', ['horse', 'rider'])
@pytest.mark.parametrize('value', [MISSING, None, False], ids=['absent', 'null', 'false'])
def test_optional_safety_flag_defaults_preserve_completion(h, subject, value):
    async def check():
        package(h)
        row = next(row for row in h.db['horses' if subject == 'horse' else 'riders'].rows if row['id'] == subject)
        if value is not MISSING:
            row['safety_stop_active'] = value
        assert await coverage.status(h.db, h.user, lesson(h)) is None
        assert (await direct(h))['completed'] is True
        assert h.db.trainer_package_purchases.rows[0]['lesson_credits_remaining'] == 3
        assert len(h.db.trainer_package_purchases.rows[0]['lesson_credit_events']) == 1
        assert len(h.db.lesson_training_events.rows) == 1
    run(check())


@pytest.mark.parametrize('subject', ['horse', 'rider'])
def test_malformed_safety_flag_registered_preflight_has_no_claim(h, subject):
    async def check():
        package(h)
        row = next(row for row in h.db['horses' if subject == 'horse' else 'riders'].rows if row['id'] == subject)
        row['safety_stop_active'] = 1
        async with client_for(h) as client:
            body = await command_body(client)
            response = await client.post('/editor-commands/lesson_completion/complete', json=body)
            assert response.status_code == 409, response.text
            assert response.json()['detail']['code'] == 'editor_command_rejected'
            assert h.db[editor_commands.COLLECTION].rows == []
        no_effects(h)
    run(check())


@pytest.mark.parametrize('subject', ['horse', 'rider'])
def test_malformed_safety_flag_execution_receipt_correction_and_existing_undo(h, subject):
    async def check():
        package(h)
        collection = 'horses' if subject == 'horse' else 'riders'
        async with client_for(h) as client:
            body = await command_body(client)
            def corrupt_flag():
                next(row for row in h.db[collection].rows if row['id'] == subject)['safety_stop_active'] = 'PRIVATE FLAG SENTINEL'
            h.db.before_transaction = corrupt_flag
            response = await client.post('/editor-commands/lesson_completion/complete', json=body)
            assert response.status_code == 200 and response.json()['state'] == 'rejected', response.text
            assert 'PRIVATE FLAG SENTINEL' not in response.text
            receipt = h.db[editor_commands.COLLECTION].rows[0]
            assert receipt['no_effect_proof'] == {'actor_id': 'trainer', 'barn_id': 'barn', 'request_id': body['request_id'],
                                                 'lesson_id': 'L2', 'action': 'complete', 'effect': 'not_recorded'}
            no_effects(h)
            # Explicit source correction does not resurrect the rejected request.
            next(row for row in h.db[collection].rows if row['id'] == subject)['safety_stop_active'] = False
            assert (await client.post('/editor-commands/lesson_completion/complete', json=body)).json() == response.json()
            no_effects(h)
            corrected = await command_body(client, 'corrected-complete')
            completed = await client.post('/editor-commands/lesson_completion/complete', json=corrected)
            assert completed.status_code == 200 and completed.json()['state'] == 'completed', completed.text
            saved = deepcopy(h.db.trainer_package_purchases.rows[0])
            assert saved['lesson_credits_remaining'] == 3 and len(saved['lesson_credit_events']) == 1
            assert (await client.post('/editor-commands/lesson_completion/complete', json=corrected)).json() == completed.json()
            assert h.db.trainer_package_purchases.rows[0] == saved
            # Existing empty-payload Undo contract only; supplied-reason Undo remains separate.
            undo = await command_body(client, 'corrected-undo', 'reopen')
            reopened = await client.post('/editor-commands/lesson_completion/reopen', json=undo)
            assert reopened.status_code == 200 and reopened.json()['state'] == 'completed', reopened.text
            assert (await client.post('/editor-commands/lesson_completion/reopen', json=undo)).json() == reopened.json()
            restored = h.db.trainer_package_purchases.rows[0]
            assert restored['lesson_credits_remaining'] == 4 and len(restored['lesson_credit_events']) == 1
            assert restored['lesson_credit_events'][0]['id'] == saved['lesson_credit_events'][0]['id']
            assert restored['lesson_credit_events'][0]['restored'] is True
            assert [row['event_type'] for row in h.db.lesson_training_events.rows] == ['lesson.completed', 'lesson.reopened']
    run(check())


@pytest.mark.parametrize('change', ['role', 'session', 'facility', 'cover', 'missing-rider', 'duplicate-rider'])
def test_current_authority_and_canonical_subject_controls_remain(h, change):
    async def check():
        if change == 'role':
            h.db.users.rows[0]['role'] = 'rider'
        elif change == 'session':
            h.db.users.rows[0]['session_version'] = 2
        elif change == 'facility':
            h.db.barns.rows[0]['status'] = 'disabled'
        elif change == 'cover':
            lesson(h)['trainer_id'] = 'other-trainer'
        elif change == 'missing-rider':
            h.db.data['riders'] = [row for row in h.db.riders.rows if row['id'] != 'rider']
        else:
            h.db.seed('riders', id='rider', _id='duplicate', barn_id='barn', status='active')
        with pytest.raises(HTTPException):
            await direct(h)
        no_effects(h)
    run(check())


def test_safety_read_failure_has_safe_status_and_unconfirmed_domain_result(h):
    async def check():
        h.db.fail_safety_read = True
        assert (await coverage.status(h.db, h.user, lesson(h)))['code'] == 'lesson_safety_status_unavailable'
        with pytest.raises(HTTPException) as caught:
            await direct(h)
        assert caught.value.status_code == 503 and caught.value.detail['effect'] == 'unconfirmed'
        no_effects(h)
    run(check())


def test_active_stop_missing_display_identity_still_blocks(h):
    async def check():
        stop(h)
        h.db.safety_stops.rows[0].pop('id')
        assert (await coverage.status(h.db, h.user, lesson(h)))['code'] == 'lesson_safety_stop'
        with pytest.raises(HTTPException):
            await direct(h)
        no_effects(h)
    run(check())


def test_registered_preflight_stop_has_no_claim(h):
    async def check():
        stop(h)
        async with client_for(h) as client:
            body = await command_body(client)
            response = await client.post('/editor-commands/lesson_completion/complete', json=body)
            assert response.status_code == 409, response.text
            assert response.json()['detail']['code'] == 'editor_command_rejected'
            assert h.db[editor_commands.COLLECTION].rows == []
        no_effects(h)
    run(check())


def test_stop_after_preflight_is_exact_aborted_receipt_and_replay(h):
    async def check():
        package(h)
        async with client_for(h) as client:
            body = await command_body(client)
            h.db.before_transaction = lambda: stop(h, 'rider')
            response = await client.post('/editor-commands/lesson_completion/complete', json=body)
            assert response.status_code == 200, response.text
            assert response.json()['state'] == 'rejected'
            receipt = h.db[editor_commands.COLLECTION].rows[0]
            assert receipt['no_effect_proof'] == {'actor_id': 'trainer', 'barn_id': 'barn', 'request_id': body['request_id'],
                                                 'lesson_id': 'L2', 'action': 'complete', 'effect': 'not_recorded'}
            no_effects(h)
            replay = await client.post('/editor-commands/lesson_completion/complete', json=body)
            assert replay.json() == response.json()
            changed = deepcopy(body)
            changed['data']['payload'] = {'notes': 'different'}
            assert (await client.post('/editor-commands/lesson_completion/complete', json=changed)).status_code == 409
            assert len(h.db[editor_commands.COLLECTION].rows) == 1
            no_effects(h)
    run(check())


def test_failed_execution_read_does_not_create_false_rejected_receipt(h):
    async def check():
        async with client_for(h) as client:
            body = await command_body(client)
            h.db.before_transaction = lambda: setattr(h.db, 'fail_safety_read', True)
            response = await client.post('/editor-commands/lesson_completion/complete', json=body)
            assert response.status_code == 503, response.text
            receipt = h.db[editor_commands.COLLECTION].rows[0]
            assert receipt['state'] == 'pending' and 'no_effect_proof' not in receipt
            no_effects(h)
    run(check())


def test_package_cycle_replay_and_undo_after_new_stop_preserve_exact_history(h):
    async def check():
        package(h)
        async with client_for(h) as client:
            body = await command_body(client)
            first = await client.post('/editor-commands/lesson_completion/complete', json=body)
            assert first.status_code == 200 and first.json()['state'] == 'completed', first.text
            saved = deepcopy(h.db.trainer_package_purchases.rows[0])
            assert saved['lesson_credits_remaining'] == 3 and len(saved['lesson_credit_events']) == 1
            assert (await client.post('/editor-commands/lesson_completion/complete', json=body)).json() == first.json()
            assert h.db.trainer_package_purchases.rows[0] == saved
            stop(h)
            undo = await command_body(client, 'request-undo', 'reopen')
            result = await client.post('/editor-commands/lesson_completion/reopen', json=undo)
            assert result.status_code == 200 and result.json()['state'] == 'completed', result.text
            assert (await client.post('/editor-commands/lesson_completion/reopen', json=undo)).json() == result.json()
            restored = h.db.trainer_package_purchases.rows[0]
            assert restored['lesson_credits_remaining'] == 4
            assert len(restored['lesson_credit_events']) == 1 and restored['lesson_credit_events'][0]['restored'] is True
            assert restored['lesson_credit_events'][0]['id'] == saved['lesson_credit_events'][0]['id']
            assert [row['event_type'] for row in h.db.lesson_training_events.rows] == ['lesson.completed', 'lesson.reopened']
            assert (await coverage.status(h.db, h.user, lesson(h)))['code'] == 'lesson_safety_stop'
    run(check())


def test_an_editor_request_id_is_not_taken_as_a_direct_request_id(h):
    """FF-15-R010 slice 2: the editor copies its own request id (6 characters may pass there) onto the route body;
    the direct-route identity ignores it, so the editor's receipts alone answer its retries."""
    async def check():
        async with client_for(h) as client:
            done = await client.post('/editor-commands/lesson_completion/complete', json=await command_body(client, 'ed-c01'))
            assert done.status_code == 200 and done.json()['state'] == 'completed', done.text
            assert lesson(h)['completed'] is True and lesson(h)['complete_request'] is None
            undo = await client.post('/editor-commands/lesson_completion/reopen', json=await command_body(client, 'ed-r01', 'reopen'))
            assert undo.status_code == 200 and undo.json()['state'] == 'completed', undo.text
            assert lesson(h)['completed'] is False and lesson(h)['reopen_request'] is None
    run(check())


@pytest.mark.parametrize('loss', ['receipt', 'commit'])
def test_unknown_success_reconciles_exact_evidence_without_reexecution(h, loss):
    async def check():
        package(h)
        async with client_for(h) as client:
            body = await command_body(client)
            if loss == 'receipt':
                h.db.fail_receipt_ack = True
                with pytest.raises(NetworkTimeout):
                    await client.post('/editor-commands/lesson_completion/complete', json=body)
            else:
                h.db.unknown_commit = True
                response = await client.post('/editor-commands/lesson_completion/complete', json=body)
                assert response.status_code == 503, response.text
            assert h.db[editor_commands.COLLECTION].rows[0]['state'] == 'pending'
            saved = deepcopy(h.db.trainer_package_purchases.rows[0])
            response = await client.get('/editor-commands/lesson_completion/complete/' + body['request_id'])
            assert response.status_code == 200 and response.json()['state'] == 'completed', response.text
            assert response.json()['result'] == {'ok': True, 'id': 'L2'}
            assert (await client.post('/editor-commands/lesson_completion/complete', json=body)).json() == response.json()
            assert h.db.trainer_package_purchases.rows[0] == saved
            assert saved['lesson_credits_remaining'] == 3 and len(h.db.lesson_training_events.rows) == 1
    run(check())


def test_readiness_default_off_hold_is_preserved_without_env_mutation(h, monkeypatch):
    async def check():
        package(h)
        monkeypatch.setattr(coverage, 'protocol_ready', lambda: False)
        with pytest.raises(HTTPException) as caught:
            await direct(h)
        assert caught.value.detail['code'] == 'lesson_coverage_protocol_unavailable'
        no_effects(h)
    run(check())


@pytest.mark.parametrize('revoke', [False, True])
def test_accepted_cover_is_current_at_execution(h, revoke):
    async def check():
        lesson(h)['trainer_id'] = 'other-trainer'
        h.db.seed('barn_privilege_grants', id='cover', barn_id='barn', kind='lesson_cover',
                  grantor_user_id='other-trainer', grantee_user_id='trainer', status='active')
        async with client_for(h) as client:
            body = await command_body(client)
            if revoke:
                h.db.before_transaction = lambda: h.db.barn_privilege_grants.rows[0].update(status='revoked')
            response = await client.post('/editor-commands/lesson_completion/complete', json=body)
            assert response.status_code == 200, response.text
            assert response.json()['state'] == ('rejected' if revoke else 'completed')
            if revoke:
                no_effects(h)
            else:
                assert lesson(h)['completed'] and len(h.db.lesson_training_events.rows) == 1
    run(check())


def test_accepted_potential_contract_still_holds_package_before_effects(h):
    async def check():
        package(h)
        h.db.seed('trainer_billing_programs', id='program', barn_id='barn', trainer_user_id='trainer', status='active')
        h.db.seed('trainer_billing_agreements', id='agreement', barn_id='barn', trainer_user_id='trainer', program_id='program',
                  versions=[{'version': 1, 'status': 'accepted', 'effective_from': '2026-10-01',
                             'beneficiary': {'kind': 'rider', 'id': 'rider'}, 'payer_user_id': 'payer', 'accepted_by': 'payer',
                             'source_hash': 'synthetic', 'accepted_source_hash': 'synthetic', 'allowance_count': 2,
                             'allowance_period': 'weekly'}])
        assert (await coverage.status(h.db, h.user, lesson(h)))['code'] == 'lesson_coverage_review_required'
        with pytest.raises(HTTPException) as caught:
            await direct(h)
        assert caught.value.detail['code'] == 'lesson_coverage_review_required'
        no_effects(h)
    run(check())


def test_lone_lesson_proof_cannot_ack_unknown_receipt(h):
    async def check():
        package(h)
        async with client_for(h) as client:
            body = await command_body(client)
            h.db.fail_receipt_ack = True
            with pytest.raises(NetworkTimeout):
                await client.post('/editor-commands/lesson_completion/complete', json=body)
            h.db.data['lesson_training_events'] = []
            saved = deepcopy(h.db.trainer_package_purchases.rows[0])
            response = await client.get('/editor-commands/lesson_completion/complete/' + body['request_id'])
            assert response.status_code == 200 and response.json()['state'] == 'pending', response.text
            assert (await client.post('/editor-commands/lesson_completion/complete', json=body)).json()['state'] == 'pending'
            assert h.db.trainer_package_purchases.rows[0] == saved
            assert not h.db.lesson_training_events.rows
    run(check())
