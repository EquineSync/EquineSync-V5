"""Offline-only PR401 raw evaluator and orchestration regression probes.

Loads the reviewed script as a module but uses only its pure functions and
injected in-memory fake HTTP/database. No network, app import, staging, or
repository modification occurs. HTTP responses below are contract-shaped
stand-ins, not a live endpoint test; reviewed repo tests separately invoke
real Assist routes. Session state simulates auth_security's hashed tokens.
"""
import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

ROOT = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00')
SCRIPT = ROOT / 'backend/scripts/apg_p01a_staging_specimens.py'
source = SCRIPT.read_text()
ns = {'__name__': 'offline_probe', '__file__': str(SCRIPT)}
exec(compile(source, str(SCRIPT), 'exec'), ns)
fx = ns['build_fixtures']('offline', '2026-10-13T20:00:00+00:00', hasher=lambda _: 'fake-hash')
ids = fx['ids']
OP = 'synthetic-operator-id'
OP_EMAIL = 'operator@example.invalid'

def nominal():
    user = {f: 'present' for f in ns['REQUIRED_ACCOUNT_FIELDS']}
    user.update(id=ids['secret'], profile={'notes': 'synthetic fixture [stripe_id_redacted]'})
    return {
        'search': {'status': 200, 'body': {'decision': 'FD-2026-09-09-31', 'items': [{'id': ids['secret']}], 'count': 1, 'limit': 25}},
        'account': {'status': 200, 'body': {'user': user, 'memberships': [], 'horses': {'owned': []}, 'support_tickets': [], 'recent_audit': []}},
        'horse': {'status': 200, 'body': {'horse': {'id': ids['horse']}, 'trainer': {'id': ids['secret']}, 'owner': {'id': ids['owner']}}},
        'facility': {'status': 200, 'body': {'facility': {'id': ids['barn']}, 'members': [{'id': ids['secret']}, {'id': ids['owner']}]}},
        'no_reason': {'status': 422, 'body': {'detail': 'reason required'}},
        'denied_customer': {'status': 403, 'body': {'detail': 'forbidden'}},
        'denied_barn_admin': {'status': 403, 'body': {'detail': 'forbidden'}},
    }

def evaluate_case(name, mutate=None):
    raw = nominal()
    if mutate:
        mutate(raw)
    checks = ns['evaluate'](raw, ids)
    return {'case': name, 'all_checks_pass': all(c['result'] == 'PASS' for c in checks),
            'failed_checks': [c['check'] for c in checks if c['result'] == 'FAIL']}

cases = [evaluate_case('actual_search_envelope_and_nominal_complete_responses')]
assert cases[-1]['all_checks_pass']
mutations = [
    ('session_version_zero', lambda r: r['account']['body']['user'].update(session_version=0)),
    ('sentinel_under_token_key', lambda r: r['account']['body']['user'].update(token='SENTINEL-raw-token')),
    ('sentinel_under_innocent_nested_key', lambda r: r['facility']['body'].update(notes=[{'text': 'SENTINEL-mfa-copy'}])),
    ('missing_required_collections', lambda r: r['account']['body'].pop('recent_audit')),
    ('empty_horse', lambda r: r['horse'].update(body={})),
    ('missing_facility_member', lambda r: r['facility']['body'].update(members=[{'id': ids['secret']}])),
    ('bare_search_list', lambda r: r['search'].update(body=r['search']['body']['items'])),
    ('wrong_account_id', lambda r: r['account']['body']['user'].update(id='wrong')),
    ('missing_denial_response', lambda r: r.pop('denied_customer')),
]
for name, mutate in mutations:
    cases.append(evaluate_case(name, mutate))
    assert not cases[-1]['all_checks_pass'], name

raw = nominal()
raw['account']['body']['user']['token'] = 'SENTINEL-raw-token'
raw_failure = ns['evaluate'](raw, ids)
retained = ns['sanitize'](raw)
redaction_evidence = {'raw_checks_fail': any(c['result'] == 'FAIL' for c in raw_failure),
                      'retained_evidence_omits_sentinel': 'SENTINEL-' not in json.dumps(retained),
                      'script_order_evaluate_before_sanitize': source.index('m["checks"] = evaluate(raw, ids)') < source.index('m["responses"] = sanitize(raw)')}
assert all(redaction_evidence.values())

def matches(row, query):
    for key, expected in query.items():
        if isinstance(expected, dict) and '$in' in expected:
            if row.get(key) not in expected['$in']:
                return False
        elif row.get(key) != expected:
            return False
    return True

class Collection:
    def __init__(self):
        self.rows = []
    async def count_documents(self, query):
        return sum(matches(r, query) for r in self.rows)
    async def insert_one(self, row):
        self.rows.append(deepcopy(row))
    async def delete_many(self, query):
        prior = len(self.rows)
        self.rows = [r for r in self.rows if not matches(r, query)]
        return SimpleNamespace(deleted_count=prior - len(self.rows))

class DB:
    def __init__(self):
        self.collections = {}
    def __getitem__(self, key):
        return self.collections.setdefault(key, Collection())
    def __getattr__(self, key):
        return self[key]

class Response:
    def __init__(self, code, body):
        self.status_code = code
        self.body = body
    def json(self):
        return deepcopy(self.body)

class HTTP:
    def __init__(self, db, logout_status=200, persist_operator=False, use_mfa=False):
        self.db = db
        self.logout_status = logout_status
        self.persist_operator = persist_operator
        self.use_mfa = use_mfa
        self.logout_calls = 0
        self.mfa_contract_matched = False
    async def issue(self, uid):
        raw = 'offline-only-refresh-' + uid
        await self.db.refresh_tokens.insert_one({'user_id': uid, 'token_hash': hashlib.sha256(raw.encode()).hexdigest(), 'revoked': False})
        return Response(200, {'token': 'offline-access-' + uid, 'refresh_token': raw})
    async def post(self, path, *, json, headers=None):
        if path == '/api/auth/login':
            if json['email'] == OP_EMAIL:
                if self.use_mfa:
                    return Response(200, {'mfa_required': True, 'challenge': 'offline-only-challenge'})
                return await self.issue(OP)
            uid = json['email'].split('@')[0]
            return await self.issue(uid)
        if path == '/api/auth/mfa/verify':
            assert json == {'challenge': 'offline-only-challenge', 'code': '123456'}
            self.mfa_contract_matched = True
            return await self.issue(OP)
        assert path == '/api/auth/logout', path
        self.logout_calls += 1
        th = hashlib.sha256(json['refresh_token'].encode()).hexdigest()
        if self.logout_status == 200:
            for row in self.db.refresh_tokens.rows:
                if row['token_hash'] == th and not (self.persist_operator and row['user_id'] == OP):
                    row['revoked'] = True
        return Response(self.logout_status, {'ok': self.logout_status == 200})
    async def get(self, path, *, params, headers):
        if path == '/api/admin/portal/audit-logs':
            return Response(200, {'items': [], 'total': 0})
        if path.endswith('/search'):
            key = 'search'
        elif '/accounts/' in path:
            access = headers['Authorization']
            if access.endswith(ids['cust']):
                key = 'denied_customer'
            elif access.endswith(ids['badmin']):
                key = 'denied_barn_admin'
            elif not params.get('reason'):
                key = 'no_reason'
            else:
                key = 'account'
        elif '/horses/' in path:
            key = 'horse'
        else:
            assert '/facilities/' in path
            key = 'facility'
        payload = nominal()[key]
        return Response(payload['status'], payload['body'])

async def orchestration_case(label, **options):
    db = DB()
    http = HTTP(db, **options)
    m = await ns['orchestrate'](db, http, fx, operator_email=OP_EMAIL, operator_password='offline-password',
                              mfa_prompt=lambda: '123456', now=lambda: '2026-10-13T20:00:00+00:00')
    return {'case': label, 'run_passed': ns['run_passed'](m), 'outcome': m['outcome'],
            'all_response_checks_pass': all(c['result'] == 'PASS' for c in m.get('checks', [])),
            'logout_calls': http.logout_calls, 'session_revocation_errors': m['errors']['session_revocation'],
            'operator_active_refresh_rows_after_cleanup': sum(r['user_id'] == OP and not r['revoked'] for r in db.refresh_tokens.rows),
            'fixture_refresh_rows_after_cleanup': sum(r['user_id'] != OP for r in db.refresh_tokens.rows),
            'fixture_residuals': m['cleanup']['residual'], 'mfa_contract_matched': http.mfa_contract_matched}

async def main():
    results = [await orchestration_case('normal_session_revocation_positive_control', use_mfa=True),
               await orchestration_case('logout_HTTP_500_ignored', logout_status=500),
               await orchestration_case('logout_HTTP_200_but_DB_revoke_failed', persist_operator=True)]
    assert results[0]['run_passed'] and results[0]['operator_active_refresh_rows_after_cleanup'] == 0 and results[0]['mfa_contract_matched']
    for result in results[1:]:
        assert result['run_passed'] and result['operator_active_refresh_rows_after_cleanup'] == 1
        assert result['session_revocation_errors'] == [] and result['fixture_refresh_rows_after_cleanup'] == 0
    out = {'reviewed_head': '5d7958ac10b9c09dbd5982395c4084d53a60d35a',
           'source': str(SCRIPT), 'source_sha256': hashlib.sha256(source.encode()).hexdigest(),
           'scope': 'Offline pure evaluator and injected HTTP/database probes only; no staging or actual auth endpoint invocation.',
           'source_basis_for_silent_logout_failure': 'backend/routes/auth.py:928-938 and backend/auth_security.py:73-75',
           'evaluator_cases': cases, 'redaction_evidence': redaction_evidence, 'orchestration_cases': results}
    dest = Path(__file__).with_suffix('.json')
    dest.write_text(json.dumps(out, indent=2) + '\n')
    print(json.dumps({'evidence': str(dest), 'evaluator_cases': cases, 'orchestration_cases': results}, indent=2))

asyncio.run(main())
