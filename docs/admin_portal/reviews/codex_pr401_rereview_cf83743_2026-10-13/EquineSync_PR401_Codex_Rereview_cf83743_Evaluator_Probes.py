"""Offline PR401 evaluator probes. No app imports, network, DB, or repository writes.

The evaluator's existing list-shape bug is deliberately bypassed in cases 2-4
to isolate its independent weaknesses; case 1 uses the actual API envelope.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

REPO = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00')
SCRIPT = REPO / 'backend/scripts/apg_p01a_staging_specimens.py'
OUT = Path(__file__).with_suffix('.json')
source = SCRIPT.read_text()
namespace = {'__name__': 'offline_specimen_probe', '__file__': str(SCRIPT)}
exec(compile(source, str(SCRIPT), 'exec'), namespace)
evaluate = namespace['evaluate']
redact = namespace['redact']
SID = 'apg-p01a-offline-u-secret'

def nominal_list_results():
    user = {key: 'synthetic-present' for key in namespace['REQUIRED_ACCOUNT_FIELDS']}
    user.update(id=SID, profile={'notes': 'synthetic [stripe_id_redacted]'})
    return {
        'search': {'status': 200, 'body': [{'id': SID}]},
        'account': {'status': 200, 'body': {
            'user': user, 'memberships': [], 'horses': {'owned': [], 'followed': []},
            'support_tickets': [],
        }},
        'horse': {'status': 200, 'body': {'horse': {'id': 'apg-p01a-offline-h-1'}}},
        'facility': {'status': 200, 'body': {'facility': {'id': 'apg-p01a-offline-b-1'}}},
        'no_reason': {'status': 422},
        'denied_customer': {'status': 403},
        'denied_barn_admin': {'status': 403},
    }

def probe(name, results, *, bypass=False):
    checks = evaluate(results, SID)
    return {'name': name, 'existing_search_list_bug_deliberately_bypassed': bypass,
            'input_results': results, 'checks': checks,
            'all_checks_pass': all(c['result'] == 'PASS' for c in checks)}

cases = []
actual = nominal_list_results()
actual['search']['body'] = {'decision': 'FD-2026-09-09-31', 'items': [{'id': SID}],
                          'count': 1, 'limit': 25}
cases.append(probe('Actual search API envelope fails despite seeded ID', actual))
assert cases[-1]['checks'][0]['result'] == 'FAIL'

version = nominal_list_results()
version['account']['body']['user']['session_version'] = 0
cases.append(probe('Forbidden session_version integer is accepted', version, bypass=True))
assert cases[-1]['all_checks_pass']

missing = nominal_list_results()
missing['account']['body'] = {'user': missing['account']['body']['user']}
missing['horse']['body'] = {}
missing['facility']['body'] = {}
cases.append(probe('Empty horse/facility and missing required account collections accepted', missing, bypass=True))
assert cases[-1]['all_checks_pass']

raw = nominal_list_results()
raw['account']['body']['user']['token'] = 'SENTINEL-token-DO-NOT-RETURN'
raw_case = probe('Raw sentinel token is detected before evidence redaction', raw, bypass=True)
assert not raw_case['all_checks_pass']
retained = deepcopy(raw)
for result in retained.values():
    if 'body' in result:
        result['body'] = redact(result['body'])
redacted_case = probe('Same leaked token hidden by redact-before-evaluate flow', retained, bypass=True)
assert redacted_case['all_checks_pass']
cases.extend([raw_case, redacted_case])

evidence = {
    'reviewed_head': 'cf8374326a5ef2f1918389fae56186e164d2bc76',
    'source_script': str(SCRIPT),
    'source_sha256': hashlib.sha256(source.encode()).hexdigest(),
    'scope': 'Pure offline evaluator and evidence-redaction probes. No staging or application test.',
    'actual_search_envelope_source': 'backend/routes/admin_portal/assist.py:42',
    'redaction_before_evaluation_source': 'backend/scripts/apg_p01a_staging_specimens.py:249-251',
    'cases': cases,
}
OUT.write_text(json.dumps(evidence, indent=2) + '\n')
print(json.dumps({'evidence': str(OUT), 'cases': [{'name': c['name'], 'all_checks_pass': c['all_checks_pass']}
                                               for c in cases]}, indent=2))
