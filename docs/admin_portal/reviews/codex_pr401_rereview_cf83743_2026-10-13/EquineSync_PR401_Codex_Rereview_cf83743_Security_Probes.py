"""Offline reviewer probes. No real MongoDB/httpx objects or network are used."""
import asyncio
import hashlib
import importlib.util
import json
import os
import sys
import types
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.dont_write_bytecode = True
SCRIPT = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/scripts/apg_p01a_staging_specimens.py')
OUT = Path(__file__).with_name('security_probes.json')
spec = importlib.util.spec_from_file_location('reviewed_specimens', SCRIPT)
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)
os.environ['MONGO_URL'] = 'mongodb://unused.invalid/'


class Coll:
    def __init__(self, name, db):
        self.name, self.db, self.rows = name, db, []

    async def count_documents(self, query):
        return sum(r.get('id') in query['id']['$in'] for r in self.rows)

    async def insert_many(self, rows):
        self.rows.extend(rows)

    async def insert_one(self, row):
        if self.name == 'barns' and self.db.seed_failure:
            raise RuntimeError('seed failure')
        self.rows.append(row)

    async def delete_many(self, query):
        self.db.cleanup_calls.append(self.name)
        if self.name == 'users' and self.db.cleanup_failure:
            raise RuntimeError('cleanup failure')
        old = len(self.rows)
        self.rows = [r for r in self.rows if not (
            r.get('apg_run_id') == query['apg_run_id']
            and r.get('fixture_provenance') == query['fixture_provenance']
            and r.get('id') in query['id']['$in'])]
        return SimpleNamespace(deleted_count=old - len(self.rows))


class DB:
    def __init__(self, seed_failure=False, cleanup_failure=False):
        self.seed_failure, self.cleanup_failure = seed_failure, cleanup_failure
        self.cleanup_calls = []
        self.cols = {name: Coll(name, self) for name in s.COLLECTIONS}

    def __getitem__(self, key):
        return self.cols[key]

    def __getattr__(self, key):
        return self.cols[key]


class Client:
    def __init__(self, db):
        self.db, self.closed = db, False

    def __getitem__(self, name):
        return self.db

    def close(self):
        self.closed = True


def fixtures():
    fx = s.build_fixtures('abcd1234', '2026-10-13T00:00:00Z')
    fx['make_login_actor'] = lambda suffix, role, barn: ({
        'id': f'apg-p01a-abcd1234-{suffix}',
        'email': f'{suffix}@fixtures.equinesync.invalid',
        'apg_run_id': 'abcd1234', 'fixture_provenance': 'apg_synthetic',
    }, 'synthetic-only')
    return fx


def install_fakes(db):
    client = Client(db)
    motor = types.ModuleType('motor')
    sub = types.ModuleType('motor.motor_asyncio')
    sub.AsyncIOMotorClient = lambda *args, **kwargs: client
    motor.motor_asyncio = sub
    sys.modules['motor'] = motor
    sys.modules['motor.motor_asyncio'] = sub
    http = types.ModuleType('httpx')

    class FailingHTTP:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            raise RuntimeError('capture connection failure')

        async def __aexit__(self, *args):
            pass

    http.AsyncClient = FailingHTTP
    sys.modules['httpx'] = http
    return client


args = SimpleNamespace(
    db_name='staging_db',
    api_origin='https://equinesync-api-app-development.onrender.com',
    operator_email='operator@fixtures.equinesync.invalid',
)
results = []
for case in ('collision', 'cleanup_failure', 'capture_failure'):
    fx = fixtures()
    db = DB(seed_failure=(case == 'cleanup_failure'), cleanup_failure=(case == 'cleanup_failure'))
    if case == 'collision':
        db.users.rows.append(dict(fx['targets'][0]))
    before = {key: len(coll.rows) for key, coll in db.cols.items()}
    client = install_fakes(db)
    evidence_returned = False
    try:
        evidence = asyncio.run(s._apply(args, fx))
        outcome = 'returned evidence'
        evidence_returned = True
    except BaseException as exc:
        outcome = f'{type(exc).__name__}: {exc}'
    results.append({
        'case': case, 'outcome': outcome, 'before_rows': before,
        'remaining_rows': {key: len(coll.rows) for key, coll in db.cols.items()},
        'cleanup_calls': db.cleanup_calls, 'client_closed': client.closed,
        'evidence_returned': evidence_returned,
    })

live_search = {'status': 200, 'body': {
    'decision': 'FD-2026-09-09-31', 'items': [{'id': 'seeded-fixture'}], 'count': 1, 'limit': 25,
}}
results.append({'case': 'search_envelope', 'input': live_search,
                'canary_check': s.evaluate({'search': live_search}, 'seeded-fixture')[0]})
uri = 'mongodb+srv://production-cluster.example.invalid/'
try:
    s.validate_target(args.api_origin, 'customer_data', 'customer_data', uri)
    target_outcome = 'ACCEPTED'
except BaseException as exc:
    target_outcome = f'{type(exc).__name__}: {exc}'
results.append({'case': 'unbound_uri', 'api_origin': args.api_origin, 'db_name': 'customer_data',
                'mongo_uri': uri, 'outcome': target_outcome, 'connection_attempted': False})

report = {
    'scope': 'Offline source extraction and fully fake Mongo/HTTP objects; no network or real database',
    'reviewed_head': 'cf8374326a5ef2f1918389fae56186e164d2bc76',
    'script': str(SCRIPT), 'script_sha256': hashlib.sha256(SCRIPT.read_bytes()).hexdigest(),
    'recorded_at_utc': datetime.now(timezone.utc).isoformat(), 'results': results,
}
OUT.write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps(report, indent=2))
