"""Item 2: actual Mongo private input, domain commands and source CAS."""
import asyncio
import json
import os
from uuid import uuid4
import pytest
import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from motor.motor_asyncio import AsyncIOMotorClient
from fastapi import FastAPI
from core import audit, input_recovery, recovery_care_editors as registry, care_editor_commands as commands
from routes import horses, horse_ledger, care_lifecycle, safeguarding, community_help, horse_transfers, operations
from routes.input_recovery import build_router as recovery_router
from test_input_recovery import config, encrypted, _require_local_test_mongo


def run_db(check):
    uri = os.environ['MONGO_URL']; _require_local_test_mongo(uri)
    async def run():
        client = AsyncIOMotorClient(uri, directConnection=True, serverSelectionTimeoutMS=3000)
        name = 'es_care_editors_' + uuid4().hex
        try: await check(client[name])
        finally: await client.drop_database(name); client.close()
    asyncio.run(run())


async def seed(db):
    await db.barns.insert_one({'id': 'barn', 'status': 'active'})
    await db.horses.insert_one({'id': 'horse', 'barn_id': 'barn', 'owner_id': 'owner', 'name': 'Synthetic horse', 'status': 'active'})
    await db.tasks.insert_one({'id': 'task', 'barn_id': 'barn', 'title': 'Water', 'category': 'custom', 'payload': {'routine_care_type': 'water_refill'}, 'status': 'scheduled', 'linked_horse_ids': ['horse']})
    await db.incidents.insert_one({'id': 'incident', 'barn_id': 'barn', 'horse_id': 'horse', 'title': 'Synthetic', 'status': 'open'})
    await db.care_misses.insert_one({'id': 'miss', 'barn_id': 'barn', 'task_id': 'task'})
    await db.horse_ledger_alerts.insert_one({'id': 'alert', 'barn_id': 'barn', 'horse_id': 'horse', 'status': 'open'})
    await db.community_help_settings.insert_one({'id': 'settings', 'barn_id': 'barn', 'scope': 'facility', 'enabled': True})
    await db.community_help_members.insert_one({'barn_id': 'barn', 'user_id': 'owner', 'opted_in': True})


def make_app(db, user):
    async def get_user(): return user
    async def list_collection(name, query, sort_field=None): return await db[name].find(query, {'_id': 0}).to_list(1000)
    def clean(row): return {k: v for k, v in row.items() if k != '_id'}
    args = dict(db=db, get_current_user=get_user, list_collection=list_collection, clean=clean, new_id=lambda: uuid4().hex)
    app = FastAPI()
    app.include_router(recovery_router(db=db, get_current_user=get_user))
    app.include_router(horses.build_router(**args))
    app.include_router(operations.build_router(**args))
    app.include_router(horse_ledger.build_router(db=db, get_current_user=get_user))
    app.include_router(care_lifecycle.build_router(db=db, get_current_user=get_user, tenant_id='test'))
    app.include_router(safeguarding.build_router(db=db, get_current_user=get_user))
    app.include_router(community_help.build_router(db=db, get_current_user=get_user))
    app.include_router(horse_transfers.build_router(db=db, get_current_user=get_user, new_id=lambda: uuid4().hex))
    return app


@pytest.fixture(autouse=True)
def quiet_audit(monkeypatch):
    async def noop(**kwargs): return None
    monkeypatch.setattr(audit, 'record', noop)


CASES = [
    ('plan_change', 'horse', None, {'reason': 'unfinished', 'value': '1.'}),
    ('miss', 'miss', None, {'reason': 'weather', 'action': 'left safely indoors'}),
    ('emergency', 'horse', None, {'max_amount': 'not yet known'}),
    ('correction', 'horse', None, {'field': 'age', 'value': '1.'}),
    ('reconcile', 'horse', None, {'reason': 'checking source'}),
    ('passport', 'horse', None, {'passport_number': 'unfinished'}),
    ('incident', 'incident', None, {'evText': 'unfinished statement'}),
    ('stall_start', 'horse', None, {'hand_walk_minutes': '1.'}),
    ('stall_end', 'horse', None, {'endReason': 'awaiting review'}),
    ('task_evidence', 'task', None, {'files': []}),
    ('provider', 'horse', None, {'email': 'not yet valid'}),
    ('assignment', 'horse', None, {'interval_days': '1.'}),
    ('visibility', 'horse', None, {'allow': {'feeding': ['grain_feed_type']}}),
    ('visibility_template', 'barn', None, {'allow': {'feeding': ['grain_feed_type']}}),
    ('alert_close', 'horse', 'alert', {'note': 'care observed'}),
    ('owner_status', 'horse', None, {'requestId': 'request', 'status': 'in_progress'}),
    ('profile', 'horse', 'feeding', {'amount_value': '1.', 'prep_instructions': 'soak first'}),
    ('equipment', 'horse', None, {'fit_notes': 'unfinished'}),
    ('community_task', 'task', None, {'notes': 'partial actual work'}),
    ('community_alert', 'barn', None, {'message': 'observed issue'}),
    ('community_review', 'barn', None, {'notes': {'report': 'reviewing'}}),
    ('transfer', 'horse', None, {'newOwnerUserId': 'draft identity', 'categories': ['identity_public']}),
]


@pytest.mark.requires_mongo
@pytest.mark.parametrize('name,subject,record,form', CASES)
def test_every_care_editor_preserves_raw_input_and_rechecks_authority(_require_mongo, name, subject, record, form):
    async def check(db):
        await seed(db)
        owner = name in {'emergency', 'community_task', 'community_alert', 'transfer'}
        user = {'id': 'owner' if owner else 'manager', 'barn_id': 'barn', 'role': 'horse_owner' if owner else 'barn_manager'}
        descriptor = {'adapter': 'care_editor_' + name, 'subject_id': subject, 'record_id': record, 'source_version': registry.SOURCE_VERSION}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=make_app(db, user)), base_url='http://test') as client:
            opened = await client.post('/recovery-drafts/open', json=descriptor)
            assert opened.status_code == 200, opened.text
            payload = {'form': form, 'baseVersion': 'old-source', 'pendingCreate': None, 'acknowledged': {'action':'save','input_hash':'a'*64,'data_hash':'b'*64}, 'submittedAction': None}
            saved = await client.put('/recovery-drafts/' + opened.json()['draft_id'], json=encrypted(opened.json(), payload))
            assert saved.status_code == 200, saved.text
            stored = await db.private_input_recovery.find_one({})
            assert 'unfinished' not in str(stored) and 'not yet' not in str(stored)
            assert await db.registered_editor_command_receipts.count_documents({}) == 0
            user['role'] = 'rider' if not owner else 'vet'
            if name in {'emergency', 'transfer'}: await db.horses.update_one({'id': 'horse'}, {'$set': {'owner_id': 'different-owner'}})
            assert (await client.post('/recovery-drafts/open', json=descriptor)).status_code in {403, 404}
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize('name,action,data,collection', [
    ('passport', 'save', {'passport_number': 'P-private'}, 'horse_passports'),
    ('correction', 'save', {'reason': 'verified registry', 'updates': {'color': 'bay'}}, 'horse_corrections'),
    ('provider', 'create', {'category': 'vet', 'name': 'Synthetic Vet'}, 'service_providers'),
    ('equipment', 'create', {'category': 'saddle', 'label': 'Private label'}, 'horse_equipment'),
    ('plan_change', 'save', {'sections': {'feeding': {'grain_feed_type': 'Senior'}}, 'reason': 'actual change', 'notify_owner': False}, 'care_plan_changes'),
])
def test_registered_care_commands_create_once_and_receipts_are_scoped(_require_mongo, name, action, data, collection):
    async def check(db):
        await seed(db)
        user = {'id': 'manager', 'barn_id': 'barn', 'role': 'barn_manager'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=make_app(db, user)), base_url='http://test') as client:
            adapter = 'care_editor_' + name
            source = await client.get('/editor-sources/' + adapter, params={'subject_id': 'horse'})
            assert source.status_code == 200, source.text
            body = {'request_id': 'care-request-1', 'context': {'subject_id': 'horse', 'record_id': None, 'source_version': registry.SOURCE_VERSION}, 'base_version': source.json()['source_version'], 'data': data}
            path = '/editor-commands/' + adapter + '/' + action
            response = await client.post(path, json=body)
            assert response.status_code == 200, response.text
            assert response.json()['state'] == 'completed'
            repeated = await client.post(path, json=body)
            assert repeated.json() == response.json()
            assert await db[collection].count_documents({}) == 1
            claim = await db.registered_editor_command_receipts.find_one({})
            assert 'Synthetic' not in str(claim) and 'P-private' not in str(claim) and 'Private label' not in str(claim)
            assert (await client.get(path + '/care-request-1')).json() == response.json()
            user['id'] = 'other'
            assert (await client.get(path + '/care-request-1')).status_code == 404
    run_db(check)


@pytest.mark.requires_mongo
def test_visibility_template_command_reuses_startup_unique_index(_require_mongo):
    async def check(db):
        await seed(db)
        # Production startup creates this named index before any template exists.
        await db.horse_owner_visibility_templates.create_index(
            "barn_id", unique=True, name="hovt_barn_unique",
        )
        user = {'id': 'manager', 'barn_id': 'barn', 'role': 'barn_manager'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=make_app(db, user)), base_url='http://test') as client:
            source = await client.get('/editor-sources/care_editor_visibility_template', params={'subject_id': 'barn'})
            assert source.status_code == 200, source.text
            body = {
                'request_id': 'template-startup-index',
                'context': {'subject_id': 'barn', 'record_id': None, 'source_version': registry.SOURCE_VERSION},
                'base_version': source.json()['source_version'],
                'data': {'sections': {'feeding': {'allowlist': ['grain_feed_type']}}},
            }
            path = '/editor-commands/care_editor_visibility_template/save'
            saved = await client.post(path, json=body)
            assert saved.status_code == 200, saved.text
            assert saved.json()['state'] == 'completed'
            assert (await client.post(path, json=body)).json() == saved.json()
        template = await db.horse_owner_visibility_templates.find_one({'barn_id': 'barn'})
        assert template['sections']['feeding']['allowlist'] == ['grain_feed_type']
        assert await db.horse_owner_visibility_templates.count_documents({}) == 1
        indexes = await db.horse_owner_visibility_templates.index_information()
        assert indexes['hovt_barn_unique']['unique'] is True
        assert 'barn_id_1' not in indexes
    run_db(check)


@pytest.mark.requires_mongo
def test_actual_care_write_cas_holds_race_between_preflight_and_update(_require_mongo):
    async def check(db):
        await seed(db)
        await db.horse_care_profiles.insert_one({'id': 'profile', 'horse_id': 'horse', 'barn_id': 'barn', 'feeding': {'grain_feed_type': 'Before'}})
        user = {'id': 'manager', 'barn_id': 'barn', 'role': 'barn_manager'}
        armed = False
        class RacingCollection:
            def __getattr__(self, name): return getattr(db.horse_care_profiles, name)
            async def update_one(self, query, update, **kwargs):
                nonlocal armed
                if armed:
                    armed = False
                    await db.horse_care_profiles.update_one({'id': 'profile'}, {'$set': {'feeding.grain_feed_type': 'Concurrent authoritative change'}})
                return await db.horse_care_profiles.update_one(query, update, **kwargs)
        class RaceDb:
            def __getitem__(self, name): return RacingCollection() if name == 'horse_care_profiles' else db[name]
            def __getattr__(self, name): return self[name]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=make_app(RaceDb(), user)), base_url='http://test') as client:
            source = (await client.get('/editor-sources/care_editor_profile', params={'subject_id': 'horse', 'record_id': 'feeding'})).json()
            body = {'request_id': 'race-request-1', 'context': {'subject_id': 'horse', 'record_id': 'feeding', 'source_version': registry.SOURCE_VERSION}, 'base_version': source['source_version'], 'data': {'feeding': {'grain_feed_type': 'Draft change'}}}
            armed = True
            result = await client.post('/editor-commands/care_editor_profile/save', json=body)
            assert result.status_code == 409, result.text
            assert (await db.horse_care_profiles.find_one({'id': 'profile'}))['feeding']['grain_feed_type'] == 'Concurrent authoritative change'
            receipt = await client.get('/editor-commands/care_editor_profile/save/race-request-1')
            assert receipt.json()['state'] == 'pending'
            assert (await client.post('/editor-commands/care_editor_profile/save', json=body)).json()['state'] == 'pending'
    run_db(check)

@pytest.mark.requires_mongo
@pytest.mark.parametrize('name,action,subject,record,data,owner,prefix', [
    ('miss', 'acknowledge', 'miss', None, {'reason': 'weather', 'action_taken': 'kept inside'}, False, ''),
    ('emergency', 'save', 'horse', None, {'authorized': True, 'max_amount': 1200, 'call_owner_first': True}, True, ''),
    ('stall_start', 'start', 'horse', None, {'reason': 'recovery', 'turnout': 'none'}, False, ''),
    ('profile', 'save', 'horse', 'feeding', {'feeding': {'grain_feed_type': 'Senior'}}, False, ''),
    ('visibility', 'save', 'horse', None, {'sections': {'feeding': {'allowlist': ['grain_feed_type']}}}, False, ''),
    ('visibility_template', 'save', 'barn', None, {'sections': {'feeding': {'allowlist': ['grain_feed_type']}}}, False, ''),
    ('alert_close', 'close', 'horse', 'alert', {'status': 'closed', 'resolution_note': 'checked'}, False, ''),
    ('incident', 'evidence', 'incident', None, {'kind': 'statement', 'text': 'Observed synthetic event'}, False, ''),
    ('incident', 'resolve', 'incident', None, {'resolution': 'Verified resolution'}, False, ''),
    ('community_task', 'report', 'task', None, {'client_report_id': 'report-client', 'outcome': 'done', 'notes': 'Observed actual water'}, True, '/community-help'),
    ('community_alert', 'alert', 'barn', None, {'horse_id': 'horse', 'kind': 'issue', 'message': 'Observed synthetic issue'}, True, '/community-help'),
])
def test_registered_remaining_care_commands_return_readable_safe_receipt(_require_mongo, name, action, subject, record, data, owner, prefix):
    async def check(db):
        await seed(db)
        user = {'id': 'owner' if owner else 'manager', 'barn_id': 'barn', 'role': 'horse_owner' if owner else 'barn_manager'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=make_app(db, user)), base_url='http://test') as client:
            adapter = 'care_editor_' + name
            source = await client.get(prefix + '/editor-sources/' + adapter, params={'subject_id': subject, **({'record_id': record} if record else {})})
            assert source.status_code == 200, source.text
            assert source.headers['cache-control'] == 'no-store'
            body = {'request_id': 'care-request-expanded', 'context': {'subject_id': subject, 'record_id': record, 'source_version': registry.SOURCE_VERSION}, 'base_version': source.json()['source_version'], 'data': data}
            path = prefix + '/editor-commands/' + adapter + '/' + action
            response = await client.post(path, json=body)
            assert response.status_code == 200, response.text
            assert response.json()['state'] == 'completed', response.text
            assert response.json()['result'], response.text
            assert (await client.get(path + '/care-request-expanded')).json() == response.json()
            assert (await client.post(path, json=body)).json() == response.json()
    run_db(check)


def test_a_barn_owner_acknowledges_a_miss_and_starts_and_ends_stall_rest_through_the_editors(_require_mongo):
    """C75 (founder, 3 Nov 2026): the barn owner holds care:acknowledge_miss and stall_rest:manage, so the editors the
    page uses (CareWatch, StallRestPanel) complete for them as for a manager."""
    async def check(db):
        await seed(db)
        user = {'id': 'barn-owner', 'barn_id': 'barn', 'role': 'barn_owner', 'full_name': 'Barn Owner'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=make_app(db, user)), base_url='http://test') as client:
            for name, action, subject, data in (
                    ('miss', 'acknowledge', 'miss', {'reason': 'weather', 'action_taken': 'kept inside'}),
                    ('stall_start', 'start', 'horse', {'reason': 'recovery', 'turnout': 'none'}),
                    ('stall_end', 'end', 'horse', {'reason': 'vet cleared', 'outcome': 'returned_to_work'})):
                adapter = 'care_editor_' + name
                source = await client.get('/editor-sources/' + adapter, params={'subject_id': subject})
                assert source.status_code == 200, (name, source.text)
                body = {'request_id': 'c75-' + name, 'context': {'subject_id': subject, 'record_id': None,
                        'source_version': registry.SOURCE_VERSION}, 'base_version': source.json()['source_version'], 'data': data}
                response = await client.post('/editor-commands/' + adapter + '/' + action, json=body)
                assert response.status_code == 200, (name, response.text)
                assert response.json()['state'] == 'completed', (name, response.text)
        assert (await db.care_misses.find_one({'id': 'miss'}))['acknowledged_by_user_id'] == 'barn-owner'
        assert (await db.horses.find_one({'id': 'horse'}))['status'] == 'active'
        assert await db.stall_rest_orders.count_documents({'horse_id': 'horse', 'ended_at': {'$ne': None}}) == 1
    run_db(check)


def test_a_removed_custodian_cannot_open_or_acknowledge_a_miss_on_that_horse_through_the_editor(_require_mongo):
    """FD-27 (lead, 3 Nov 2026): the miss editor refuses a custodian the horse's owner removed, as the route does."""
    async def check(db):
        await seed(db)
        await db.horses.update_one({'id': 'horse'}, {'$set': {'removed_custodian_user_ids': ['manager']}})
        await db.care_misses.update_one({'id': 'miss'}, {'$set': {'horse_ids': ['horse']}})
        user = {'id': 'manager', 'barn_id': 'barn', 'role': 'barn_manager'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=make_app(db, user)), base_url='http://test') as client:
            source = await client.get('/editor-sources/care_editor_miss', params={'subject_id': 'miss'})
            assert source.status_code == 404, source.text
            body = {'request_id': 'fd27-miss', 'context': {'subject_id': 'miss', 'record_id': None,
                    'source_version': registry.SOURCE_VERSION}, 'base_version': 'x',
                    'data': {'reason': 'weather', 'action_taken': 'kept inside'}}
            response = await client.post('/editor-commands/care_editor_miss/acknowledge', json=body)
            assert response.status_code == 404, response.text
        assert (await db.care_misses.find_one({'id': 'miss'})).get('acknowledged_at') is None
        # Fenced from another horse only: this horse's miss is theirs to acknowledge.
        await db.horses.update_one({'id': 'horse'}, {'$set': {'removed_custodian_user_ids': []}})
        await db.horses.insert_one({'id': 'other', 'barn_id': 'barn', 'name': 'Other', 'removed_custodian_user_ids': ['manager']})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=make_app(db, user)), base_url='http://test') as client:
            source = await client.get('/editor-sources/care_editor_miss', params={'subject_id': 'miss'})
            assert source.status_code == 200, source.text
            body = {**body, 'request_id': 'fd27-miss-2', 'base_version': source.json()['source_version']}
            response = await client.post('/editor-commands/care_editor_miss/acknowledge', json=body)
            assert response.status_code == 200 and response.json()['state'] == 'completed', response.text
    run_db(check)


# #1888, Question 1 (approved 9 Dec 2026): a held care-plan save keeps its exact input on its attempt in the private draft,
# so the editor can send the identical command again once its receipt read finds the claim. Only the save's own fields,
# with their kinds, are kept; no other care editor keeps an input on its attempt.
PLAN_DATA = {'sections': {'turnout': {'turnout_group': 'Quiet paddock'}}, 'reason': 'Bullied in the big group', 'effective_date': None,
             'notify_owner': True, 'owner_copy': 'Care plan updated (turnout)', 'owner_reviewed_version': 'v7', 'owner_audience_user_ids': ['own']}
NO_INPUT = object()


@pytest.mark.requires_mongo
@pytest.mark.parametrize('name,data,status', [
    ('plan_change', PLAN_DATA, 200),
    ('plan_change', {'sections': {'feeding': {'grain_feed_type': 'Senior'}}, 'reason': 'Vet advised', 'effective_date': '2026-12-10', 'notify_owner': False}, 200),
    ('plan_change', NO_INPUT, 200),
    ('plan_change', {**PLAN_DATA, 'unregistered': 'x'}, 422),
    ('plan_change', 'not an object', 422),
    ('plan_change', {**PLAN_DATA, 'notify_owner': 'yes'}, 422),
    ('plan_change', {**PLAN_DATA, 'owner_audience_user_ids': 'own'}, 422),
    ('plan_change', {**PLAN_DATA, 'owner_audience_user_ids': ['own', 7]}, 422),
    ('plan_change', {**PLAN_DATA, 'sections': ['turnout']}, 422),
    ('plan_change', {**PLAN_DATA, 'sections': {'turnout': 'Quiet paddock'}}, 422),
    ('plan_change', {**PLAN_DATA, 'sections': {'turnout': {'turnout_group': {'nested': 'Quiet paddock'}}}}, 422),
    ('plan_change', {**PLAN_DATA, 'sections': {'turnout': {'buddies': ['Bo', 'Lark']}}}, 200),
    ('plan_change', {**PLAN_DATA, 'reason': 7}, 422),
    ('plan_change', {**PLAN_DATA, 'effective_date': 20261210}, 422),
    ('passport', {'passport_number': 'P-1'}, 422),
    ('passport', PLAN_DATA, 422),
    ('passport', NO_INPUT, 200),
], ids=['told', 'plain', 'no_input', 'unregistered_field', 'not_an_object', 'notify_not_a_choice', 'audience_not_a_list',
        'audience_not_ids', 'sections_not_an_object', 'section_not_an_object', 'field_not_a_value', 'field_a_list_of_values', 'reason_not_text', 'date_not_text', 'another_editor', 'another_editor_with_a_plan_input', 'another_editor_no_input'])
def test_only_a_held_care_plan_save_keeps_its_exact_input_on_its_attempt(_require_mongo, name, data, status):
    async def check(db):
        await seed(db)
        user = {'id': 'manager', 'barn_id': 'barn', 'role': 'barn_manager'}
        # The manager's own current account: a held Tell-the-owner input is kept only for someone who may tell the
        # owner now (#1888, the B12 recheck of 93696836, correction 2).
        await db.users.insert_one({**user, 'full_name': 'Synthetic manager', 'account_status': 'active', 'role_status': 'active'})
        descriptor = {'adapter': 'care_editor_' + name, 'subject_id': 'horse', 'record_id': None, 'source_version': registry.SOURCE_VERSION}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=make_app(db, user)), base_url='http://test') as client:
            opened = await client.post('/recovery-drafts/open', json=descriptor)
            assert opened.status_code == 200, opened.text
            pending = {'request_id': 'care-request-1', 'action': 'save', 'state': 'unknown', **({} if data is NO_INPUT else {'data': data})}
            payload = {'form': {}, 'baseVersion': 'source-1', 'pendingCreate': pending, 'acknowledged': None, 'submittedAction': None}
            saved = await client.put('/recovery-drafts/' + opened.json()['draft_id'], json=encrypted(opened.json(), payload))
            assert saved.status_code == status, saved.text
            if status == 200:   # the attempt reads back exactly as kept
                reopened = (await client.post('/recovery-drafts/open', json=descriptor)).json()
                snap = reopened['snapshot']
                plain = AESGCM(input_recovery.unb64(reopened['key_b64'])).decrypt(
                    input_recovery.unb64(snap['nonce_b64']), input_recovery.unb64(snap['ciphertext_b64']),
                    input_recovery.canonical({**reopened['binding'], 'revision': reopened['revision']}))
                assert json.loads(plain)['pendingCreate'] == pending
            stored = await db.private_input_recovery.find_one({})
            assert 'Quiet paddock' not in str(stored) and 'Care plan updated' not in str(stored)
            assert await db.registered_editor_command_receipts.count_documents({}) == 0
    run_db(check)
