"""Offline PR401 R-S01 closure probes; no network or repository mutations.

Reuse prior diagnostic definitions, not its obsolete success assertions. All
HTTP and database operations are injected in-memory stand-ins. Prior proof
files are read only and retained unchanged. This does not exercise staging.
"""
from pathlib import Path
PRIOR = Path('/Users/rianray/Documents/Codex/2026-10-13/hel/work/pr401_rereview_5d7958a/evaluator_auth_probes.py')
exec(compile(PRIOR.read_text().split('async def main():')[0], str(PRIOR), 'exec'))

async def find_one(self, query, projection=None):
    self.queries.append(('find', deepcopy(query)))
    if getattr(self, 'read_fail', False):
        raise RuntimeError('offline readback unavailable')
    return next((deepcopy(r) for r in self.rows if matches(r, query)), None)

async def update_one(self, query, update):
    self.queries.append(('update', deepcopy(query)))
    if getattr(self, 'write_fail', False):
        raise RuntimeError('offline revocation write unavailable')
    if getattr(self, 'write_noop', False):
        return None
    for row in self.rows:
        if matches(row, query):
            row.update(update['$set'])
            return None

Collection.find_one = find_one
Collection.update_one = update_one

class ProbeHTTP(HTTP):
    def __init__(self, *args, logout_throw=False, missing_refresh=False, absent_row=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.logout_throw, self.missing_refresh, self.absent_row = logout_throw, missing_refresh, absent_row
    async def issue(self, uid):
        response = await super().issue(uid)
        if uid == OP and self.missing_refresh:
            response.body.pop('refresh_token')
        if self.absent_row:
            self.db.refresh_tokens.rows = [r for r in self.db.refresh_tokens.rows if r['token_hash'] == UNRELATED_HASH]
        return response
    async def post(self, path, *, json, headers=None):
        if path == '/api/auth/logout' and self.logout_throw:
            raise RuntimeError('offline logout transport unavailable')
        return await super().post(path, json=json, headers=headers)

UNRELATED_HASH = hashlib.sha256(b'offline-unrelated-session').hexdigest()
RUN_HASHES = {hashlib.sha256(('offline-only-refresh-' + uid).encode()).hexdigest() for uid in (OP, ids['cust'], ids['badmin'])}

async def probe(name, *, read_fail=False, write_fail=False, write_noop=False, **http_options):
    db = DB()
    coll = db.refresh_tokens
    coll.queries, coll.read_fail, coll.write_fail, coll.write_noop = [], read_fail, write_fail, write_noop
    unrelated = {'user_id': OP, 'token_hash': UNRELATED_HASH, 'revoked': False}
    coll.rows.append(deepcopy(unrelated))
    http = ProbeHTTP(db, **http_options)
    m = await ns['orchestrate'](db, http, fx, operator_email=OP_EMAIL, operator_password='offline-password',
                              mfa_prompt=lambda: '123456', now=lambda: '2026-10-13T20:00:00+00:00')
    retained = json.dumps(ns['sanitize'](m))
    sensitive_values = list(RUN_HASHES) + [UNRELATED_HASH] + ['offline-only-refresh-', 'offline-access-', 'offline-only-challenge']
    result = {'case': name, 'run_passed': ns['run_passed'](m), 'outcome': m['outcome'],
              'sessions': m['sessions'], 'session_errors': m['errors']['session_revocation'],
              'active_operator_run_rows': sum(r['user_id'] == OP and r['token_hash'] in RUN_HASHES and not r['revoked'] for r in coll.rows),
              'unrelated_operator_session_preserved': unrelated in coll.rows,
              'all_session_reads_writes_scoped_to_received_token_hash': all(set(q) == {'token_hash'} and q['token_hash'] in RUN_HASHES for _, q in coll.queries),
              'session_hashes_or_tokens_retained': any(value in retained for value in sensitive_values),
              'fixture_residuals': m['cleanup']['residual']}
    assert result['unrelated_operator_session_preserved']
    assert result['all_session_reads_writes_scoped_to_received_token_hash']
    assert not result['session_hashes_or_tokens_retained']
    return result

async def main():
    results = []
    for name, kw, expected_pass in [
        ('successful_logout_with_MFA', {'use_mfa': True}, True),
        ('HTTP_500_then_exact_row_direct_revocation', {'logout_status': 500}, True),
        ('HTTP_200_no_revocation_then_direct_revocation', {'persist_operator': True}, True),
        ('readback_unavailable', {'read_fail': True, 'persist_operator': True}, False),
        ('direct_write_unavailable', {'write_fail': True, 'persist_operator': True}, False),
        ('direct_write_noop', {'write_noop': True, 'persist_operator': True}, False),
        ('transport_error_then_successful_direct_cleanup', {'logout_throw': True}, False),
        ('session_row_absent', {'absent_row': True}, True),
        ('missing_returned_refresh_token', {'missing_refresh': True}, False),
    ]:
        r = await probe(name, **kw)
        assert r['run_passed'] == expected_pass, (name, r)
        if expected_pass:
            assert r['active_operator_run_rows'] == 0
        results.append(r)
    evidence = {'reviewed_head': 'e21aed4713e487fb20984214952c57a6521f4f62',
                'source': str(SCRIPT), 'source_sha256': hashlib.sha256(source.encode()).hexdigest(),
                'scope': 'Offline in-memory stand-ins. No staging, provider, MongoDB or real auth endpoint connection.',
                'prior_definition_source': str(PRIOR), 'prior_definition_sha256': hashlib.sha256(PRIOR.read_bytes()).hexdigest(),
                'evaluator_cases': cases, 'redaction_evidence': redaction_evidence,
                'session_cases': results}
    output = Path(__file__).with_suffix('.json')
    output.write_text(json.dumps(evidence, indent=2) + '\n')
    print(json.dumps({'evidence': str(output), 'evaluator_cases': len(cases),
                      'session_cases': [{'case': r['case'], 'run_passed': r['run_passed'],
                                        'active_operator_run_rows': r['active_operator_run_rows'],
                                        'states': [x['state'] for x in r['sessions']]} for r in results]}, indent=2))

asyncio.run(main())
