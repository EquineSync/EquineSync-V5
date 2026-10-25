"""Offline PR401 5d7958a safety probes; no network, real DB, or credentials.

Only imports the staging script (stdlib at import) and uses injected fakes.
Output is next to this file; no repository file is changed.
"""
import asyncio
import copy
import hashlib
import importlib.util
import json
import os
import sys
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True
SOURCE = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/scripts/apg_p01a_staging_specimens.py')
spec = importlib.util.spec_from_file_location('offline_staging_script', SOURCE)
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)
ORIGIN = 'https://equinesync-api-app-development.onrender.com'
URI = 'mongodb+srv://fake:fake@staging.example.invalid/'
SERVICE = {'id': 'srv-offline', 'name': 'offline', 'serviceDetails': {'url': ORIGIN}}
ENV = [{'envVar': {'key': 'MONGO_URL', 'value': URI}},
       {'envVar': {'key': 'DB_NAME', 'value': 'staging_db'}}]
NOW = lambda: '2026-10-13T00:00:00+00:00'


class WriteConcernError(Exception):
    """Fake of a write accepted by the server, whose acknowledgement fails."""


def match(row, query):
    return all(row.get(k) in v['$in'] if isinstance(v, dict) and '$in' in v
               else row.get(k) == v for k, v in query.items())


class Collection:
    def __init__(self, db, name):
        self.db, self.name, self.rows = db, name, []

    async def count_documents(self, query):
        self.db.calls.append([self.name, 'count', copy.deepcopy(query)])
        return sum(match(row, query) for row in self.rows)

    async def insert_one(self, row):
        self.db.calls.append([self.name, 'insert'])
        self.db.insert_count += 1
        self.rows.append(copy.deepcopy(row))
        if self.db.apply_then_raise_at == self.db.insert_count:
            raise WriteConcernError('offline: server accepted insert; acknowledgement failed')

    async def delete_many(self, query):
        self.db.calls.append([self.name, 'delete', copy.deepcopy(query)])
        if self.name in self.db.fail_delete:
            raise RuntimeError('offline: cleanup delete failed on ' + self.name)
        kept = [row for row in self.rows if not match(row, query)]
        result = type('DeleteResult', (), {'deleted_count': len(self.rows) - len(kept)})()
        self.rows = kept
        return result


class DB:
    def __init__(self, apply_then_raise_at=None, fail_delete=()):
        self.colls, self.calls, self.insert_count = {}, [], 0
        self.apply_then_raise_at, self.fail_delete = apply_then_raise_at, set(fail_delete)

    def __getitem__(self, name):
        if name not in self.colls:
            self.colls[name] = Collection(self, name)
        return self.colls[name]

    def __getattr__(self, name):
        return self[name]

    def mutation_calls(self):
        return [call for call in self.calls if call[1] in ('insert', 'delete')]

    def row_counts(self):
        return {name: len(coll.rows) for name, coll in self.colls.items()}


class HTTP:
    async def post(self, *args, **kwargs):
        return type('Response', (), {'status_code': 401, 'json': lambda self: {'detail': 'offline login failure'}})()

    async def aclose(self):
        pass


def fixtures():
    return s.build_fixtures('offline01', NOW(), hasher=lambda value: '[offline hash]')


def run(db, fx=None):
    return asyncio.run(s.orchestrate(db, HTTP(), fx or fixtures(), operator_email='operator@example.invalid',
                                    operator_password='offline password', mfa_prompt=lambda: '000000', now=NOW))


@contextmanager
def fake_environment():
    keys = ('RENDER_API_KEY', 'APG_OPERATOR_PASSWORD', 'MONGO_URL')
    previous = {k: os.environ.get(k) for k in keys}
    os.environ['RENDER_API_KEY'] = 'offline-key'
    os.environ['APG_OPERATOR_PASSWORD'] = 'offline-password'
    os.environ.pop('MONGO_URL', None)
    try:
        yield
    finally:
        for k, value in previous.items():
            if value is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = value


def main_probe(*, render_error=False, http_constructor_error=False, db=None):
    db = db or DB()
    counters = {'make_db': 0, 'db_client_closed': False}
    class Client:
        def close(self):
            counters['db_client_closed'] = True
    def render_fetch(*args):
        if render_error:
            raise TimeoutError('offline Render transport timeout')
        return SERVICE, ENV
    def make_db(*args):
        counters['make_db'] += 1
        return Client(), db
    def make_http(*args):
        if http_constructor_error:
            raise RuntimeError('offline HTTP client construction failure')
        return HTTP()
    saved_build = s.build_fixtures
    s.build_fixtures = lambda run_id, now, hasher=None: saved_build(run_id, now, hasher=lambda value: '[offline hash]')
    try:
        with TemporaryDirectory() as temporary, fake_environment(), redirect_stdout(StringIO()):
            out = Path(temporary) / 'evidence.json'
            argv = ['--api-origin', ORIGIN, '--db-name', 'staging_db', '--confirm-db-name', 'staging_db',
                    '--render-service-id', 'srv-offline', '--operator-email', 'operator@example.invalid',
                    '--evidence-out', str(out), '--apply']
            result = {'return_code': None, 'escaped_exception': None}
            try:
                result['return_code'] = s.main(argv, deps={'render_fetch': render_fetch, 'make_db': make_db,
                                                         'make_http': make_http, 'mfa_prompt': lambda: '000000'})
            except Exception as exc:
                result['escaped_exception'] = {'type': type(exc).__name__, 'message': str(exc)}
            result.update(counters)
            result.update({'evidence_written': out.exists(), 'manifest': json.loads(out.read_text()) if out.exists() else None,
                           'database_row_counts': db.row_counts(), 'mutation_calls': db.mutation_calls()})
            return result
    finally:
        s.build_fixtures = saved_build


result = {'head': '5d7958ac10b9c09dbd5982395c4084d53a60d35a', 'source_path': str(SOURCE),
          'source_sha256': hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
          'created_at': datetime.now(timezone.utc).isoformat(),
          'scope': 'offline fake-only probes; no external network or real database'}

fx = fixtures()
db = DB()
existing = copy.deepcopy(fx['rows']['users'][0])
db['users'].rows.append(existing)
manifest = run(db, fx)
result['collision_resolved'] = {'outcome': manifest['outcome'], 'mutation_calls': db.mutation_calls(),
                                'preexisting_preserved': db['users'].rows == [existing]}
assert result['collision_resolved']['preexisting_preserved'] and not db.mutation_calls()

db = DB(fail_delete=('users',))
manifest = run(db)
result['independent_cleanup_resolved'] = {'manifest': manifest, 'database_row_counts': db.row_counts(),
                                          'mutation_calls': db.mutation_calls()}
assert manifest['errors']['primary']['message'] == 'sign-in failed (status 401)'
assert manifest['cleanup']['residual']['users'] == 4
assert all(manifest['cleanup']['residual'][name] == 0 for name in ('barns', 'horses', 'support_tickets'))

result['binding_mismatch_resolved'] = []
for uri in ('mongodb+srv://other.example.invalid/', None):
    try:
        if uri is None:
            s.resolve_binding(ORIGIN, 'staging_db', SERVICE, [], None)
        else:
            s.resolve_binding(ORIGIN, 'staging_db', SERVICE, ENV, uri)
    except s.Refused as exc:
        result['binding_mismatch_resolved'].append({'case': 'missing' if uri is None else 'mismatch', 'refused': str(exc)})
    else:
        raise AssertionError('Expected refusal')

result['accepted_insert_then_acknowledgement_failure'] = main_probe(db=DB(apply_then_raise_at=1))
ambiguous = result['accepted_insert_then_acknowledgement_failure']
assert ambiguous['return_code'] == 1 and ambiguous['evidence_written']
assert ambiguous['database_row_counts']['users'] == 1
assert ambiguous['manifest']['owned']['users'] == []
assert ambiguous['manifest']['cleanup']['residual']['users'] == 0

result['render_transport_failure'] = main_probe(render_error=True)
assert not result['render_transport_failure']['evidence_written']
assert result['render_transport_failure']['make_db'] == 0

result['http_constructor_failure'] = main_probe(http_constructor_error=True)
assert result['http_constructor_failure']['evidence_written']
assert result['http_constructor_failure']['make_db'] == 1
assert not result['http_constructor_failure']['db_client_closed']
assert result['http_constructor_failure']['mutation_calls'] == []

output = Path(__file__).with_suffix('.json')
output.write_text(json.dumps(result, indent=2) + '\n')
print(json.dumps({'output': str(output), 'cases': list(result)[5:]}))
