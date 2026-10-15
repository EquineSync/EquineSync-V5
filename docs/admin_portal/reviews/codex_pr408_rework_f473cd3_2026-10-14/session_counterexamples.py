"""PR408 session probes: real verifier + builder fake classes, offline only.

No pytest/conftest, DB, network, credentials or repository writes. Counterexamples
state their injected conditions; they are not claims about observed staging.
"""
from pathlib import Path
import ast
import asyncio
from copy import deepcopy
import hashlib
import importlib.util
import json
import subprocess
from typing import Any, Dict, List

ROOT = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00')
SCRIPT = ROOT / 'backend/scripts/apg_staging_operator_verify.py'
TEST = ROOT / 'backend/tests/test_apg_staging_operator_verify.py'
spec = importlib.util.spec_from_file_location('offline_operator_verify', SCRIPT)
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)
UID, EMAIL = v.EXPECTED_USER_ID, v.EXPECTED_EMAIL
PASSWORD = 'offline-noncredential'
ns = {'v': v, 'UID': UID, 'EMAIL': EMAIL, 'PASSWORD': PASSWORD, 'Any': Any, 'Dict': Dict, 'List': List,
      'hashlib': hashlib, 'asyncio': asyncio}
tree = ast.parse(TEST.read_text())
keep = [n for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef)) and n.name in {'_sha','_Coll','FakeDB','_R','FakeHTTP'}]
exec(compile(ast.Module(body=keep, type_ignores=[]), str(TEST), 'exec'), ns)
FakeDB, FakeHTTP, Response, digest = (ns[x] for x in ('FakeDB','FakeHTTP','_R','_sha'))

class AppliedLoginLostResponse(FakeHTTP):
    def __init__(self, db, *, cancellation=False):
        super().__init__(db)
        self.cancellation = cancellation
    async def post(self, path, json=None, headers=None):
        if path == '/api/auth/login':
            await super().post(path, json=json, headers=headers)  # session was persisted
            if self.cancellation:
                raise asyncio.CancelledError()
            raise ConnectionError('offline: login persisted, response lost')
        return await super().post(path, json=json, headers=headers)

class ReturnExistingToken(FakeHTTP):
    def __init__(self, db, *, wrong_owner=False, logout='ok'):
        super().__init__(db, logout=logout)
        self.wrong_owner = wrong_owner
    async def post(self, path, json=None, headers=None):
        if path == '/api/auth/login':
            self.calls.append('POST /api/auth/login')
            # Simulate an unexpected login response containing an existing token.
            # The DB row existed before the verification and is NOT a run-issued row.
            owner = 'offline-unrelated-user' if self.wrong_owner else UID
            email = 'other@example.invalid' if self.wrong_owner else EMAIL
            return Response(200, {'token': self.access, 'refresh_token': self.refresh,
                                  'user': {'id': owner, 'email': email, 'platform_role': None}})
        return await super().post(path, json=json, headers=headers)

class AbsentReturnedToken(FakeHTTP):
    async def post(self, path, json=None, headers=None):
        if path == '/api/auth/login':
            self.calls.append('POST /api/auth/login')
            # A mismatched response token cannot identify the real created session.
            self.db.refresh_tokens.rows.append({'token_hash': 'unreturned-created-session', 'user_id': UID, 'revoked': False})
            return Response(200, {'token': self.access, 'refresh_token': self.refresh,
                                  'user': {'id': UID, 'email': EMAIL, 'platform_role': None}})
        return await super().post(path, json=json, headers=headers)

def rows_for_evidence(db, http):
    rows = []
    for row in db.refresh_tokens.rows:
        h = row['token_hash']
        label = ('returned-token-row' if h == digest(http.refresh) else
                 'preexisting-operator-row' if h == 'other-0' else
                 'extra-session-row' if h == 'elsewhere' else
                 'unreturned-created-session-row' if h == 'unreturned-created-session' else 'other')
        rows.append({'identity_label': label, 'owner': 'operator' if row['user_id'] == UID else 'unrelated-user',
                     'revoked': row['revoked']})
    return rows

async def run_case(name, db, http, condition):
    v._IGNORE_HOOK.clear()
    before = rows_for_evidence(db, http)
    result = await v.verify(db, http, email=EMAIL, password=PASSWORD)
    after = rows_for_evidence(db, http)
    code = v.EXIT_INTERRUPTED if result.get('outcome') == 'interrupted' else (v.EXIT_PASS if v.passed(result) else v.EXIT_FAIL)
    return {'case': name, 'injected_condition': condition, 'derived_main_exit_code': code,
            'passed': v.passed(result), 'session_summary': result['session'],
            'checks': result['checks'], 'errors': result['errors'], 'outcome': result['outcome'],
            'before_rows': before, 'after_rows': after, 'http_calls': http.calls}

async def main():
    cases = []
    db = FakeDB(other_tokens=1)
    cases.append(await run_case('normal_positive_control', db, FakeHTTP(db), 'Normal login/logout; one unrelated preexisting operator session.'))
    assert cases[-1]['passed'] and cases[-1]['after_rows'][0]['revoked'] is False
    for cancellation in (False, True):
        db = FakeDB()
        http = AppliedLoginLostResponse(db, cancellation=cancellation)
        cases.append(await run_case('login_applied_then_' + ('cancelled' if cancellation else 'response_lost'), db, http,
                                    'Login persisted its refresh row, then the response was interrupted before the client received it.'))
        assert not cases[-1]['passed'] and cases[-1]['session_summary'] is None
        assert cases[-1]['after_rows'] == [{'identity_label': 'returned-token-row', 'owner': 'operator', 'revoked': False}]
        assert not any('logout' in p for p in http.calls)
    db = FakeDB()
    http = ReturnExistingToken(db, wrong_owner=True, logout=500)
    db.refresh_tokens.rows.append({'token_hash': digest(http.refresh), 'user_id': 'offline-unrelated-user', 'revoked': False})
    cases.append(await run_case('wrong_owner_mutated_before_ownership_rejection', db, http,
                                'Unexpected login identity/token belongs to another preexisting user; logout returns 500, triggering direct fallback.'))
    assert not cases[-1]['passed'] and cases[-1]['after_rows'][0]['revoked'] is True
    assert any(c['name'] == 'revoked_row_belongs_to_operator' and c['result'] == 'FAIL' for c in cases[-1]['checks'])
    assert any('GET /api/admin/portal' in p for p in http.calls)
    db = FakeDB()
    http = ReturnExistingToken(db)
    db.refresh_tokens.rows.append({'token_hash': digest(http.refresh), 'user_id': UID, 'revoked': False})
    cases.append(await run_case('preexisting_same_operator_token_revoked_and_passed', db, http,
                                'Unexpected login response returns a token for a session already present before this invocation.'))
    assert cases[-1]['passed'] and cases[-1]['after_rows'][0]['revoked'] is True
    for absent in (False, True):
        db = FakeDB(other_tokens=1)
        def concurrent_close(_path):
            db.refresh_tokens.rows[0]['revoked'] = True
        http = AbsentReturnedToken(db, on_probe=concurrent_close) if absent else FakeHTTP(db, extra_session=True, on_probe=concurrent_close)
        cases.append(await run_case('absent_returned_row_and_count_offset' if absent else 'extra_active_row_hidden_by_count_offset', db, http,
                                    ('Login persists a row different from the returned token; ' if absent else 'A second new session is present; ') +
                                    'one preexisting operator session ends concurrently, leaving equal before/after active counts.'))
        assert cases[-1]['passed']
        assert any(not row['revoked'] for row in cases[-1]['after_rows'])
        assert any(c['name']=='after_no_new_active_sessions' and c['result']=='PASS' for c in cases[-1]['checks'])
    approved = subprocess.check_output(['git','show','e21aed4713e487fb20984214952c57a6521f4f62:backend/scripts/apg_p01a_staging_specimens.py'], cwd=ROOT)
    capture = (ROOT/'backend/scripts/apg_p01a_staging_specimens.py').read_bytes()
    assert approved == capture
    evidence = {'head': 'f473cd31ed4118f4595926e958f4c4d75d6ee8a5', 'source_sha256': hashlib.sha256(SCRIPT.read_bytes()).hexdigest(),
                'builder_fake_source_sha256': hashlib.sha256(TEST.read_bytes()).hexdigest(),
                'approved_capture_script_unchanged': True, 'approved_capture_script_sha256': hashlib.sha256(capture).hexdigest(),
                'scope': 'Offline injection probes; no staging/provider calls. Cases specify unexpected response and concurrency assumptions.',
                'cases': cases}
    dest = Path(__file__).with_suffix('.json')
    dest.write_text(json.dumps(evidence, indent=2)+'\n')
    print(json.dumps({'evidence':str(dest),'cases':[{'case':c['case'],'passed':c['passed'],'exit':c['derived_main_exit_code'],
                                                 'session':c['session_summary'],'after_rows':c['after_rows']} for c in cases]},indent=2))

asyncio.run(main())
