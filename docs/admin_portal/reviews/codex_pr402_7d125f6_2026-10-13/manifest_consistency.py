"""Read-only artifact verification; no remote or database access and no repo writes.

Re-evaluation applies to retained SANITIZED response bodies. The raw-response
checks are stored attestations from the approved script, not raw wire data
available to this reviewer. No live deployment or provider state is inferred.
"""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import subprocess

ROOT = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00')
EVIDENCE = ROOT / 'docs/admin_portal/evidence/P01-A'
SCRIPT_REL = 'backend/scripts/apg_p01a_staging_specimens.py'
APPROVED = 'e21aed4713e487fb20984214952c57a6521f4f62'
HEAD = '7d125f6ff0125ed9b95658e88e111ee04fa8082d'
script = (ROOT / SCRIPT_REL).read_bytes()
approved = subprocess.check_output(['git', 'show', f'{APPROVED}:{SCRIPT_REL}'], cwd=ROOT)
assert script == approved
sha = hashlib.sha256(script).hexdigest()
assert sha == '81204f49e5210b113f4bb053c2920aa401286bd2bc8c9c3fdaa9ca96cc302b4e'
ns = {'__name__': 'offline_manifest_review', '__file__': str(ROOT / SCRIPT_REL)}
exec(compile(script, str(ROOT / SCRIPT_REL), 'exec'), ns)

def all_strings(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from all_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from all_strings(item)
    elif isinstance(value, str):
        yield value

results = []
for path in sorted(EVIDENCE.glob('P01-A_STAGING_MANIFEST_*.json')):
    raw_file = path.read_bytes()
    m = json.loads(raw_file)
    fx = ns['build_fixtures'](m['run'], m['created_at'], hasher=lambda _: 'not-a-password-hash')
    expected_ids = {coll: [r['id'] for r in rows] for coll, rows in fx['rows'].items()}
    expected_counts = {coll: len(values) for coll, values in expected_ids.items()}
    row = {'file': path.name, 'sha256': hashlib.sha256(raw_file).hexdigest(),
           'run': m['run'], 'outcome': m['outcome'], 'run_passed_by_approved_logic': ns['run_passed'](m),
           'created_at': m['created_at'], 'started_at': m['started_at'], 'ended_at': m['ended_at'],
           'binding': m['binding'], 'fixture_counts': expected_counts}
    assert datetime.fromisoformat(m['created_at']) <= datetime.fromisoformat(m['started_at']) <= datetime.fromisoformat(m['ended_at'])
    assert m['owned'] == expected_ids
    assert all(m['inserts'][c]['attempted'] == vals == m['inserts'][c]['confirmed'] and not m['inserts'][c]['uncertain'] for c, vals in expected_ids.items())
    assert all(m['cleanup']['removed'][c] == n and m['cleanup']['residual'][c] == 0 for c, n in expected_counts.items())
    assert not m['errors']['cleanup'] and not m['errors']['session_revocation']
    suspicious_values = [s for s in all_strings(m) if any(marker in s for marker in ('SENTINEL-', '[forbidden field present:', '[sentinel value removed]'))]
    assert not suspicious_values
    row.update(confirmed_fixture_inserts=7, fixture_removals=7,
               fixture_residuals=m['cleanup']['residual'], sessions=m['sessions'],
               fixture_refresh_removals=m['cleanup']['removed']['refresh_tokens(fixture users)'],
               sentinel_or_forbidden_removal_markers=0)
    if m['outcome'] == 'failed':
        assert m['errors']['primary']['message'] == 'sign-in failed (status 401)'
        assert m['sessions'] == [] and 'responses' not in m and not ns['run_passed'](m)
        row['limit'] = 'Manifest records sign-in 401, not whether the login was absent versus its password invalid.'
    else:
        responses = m['responses']
        assert len(responses) == 7
        assert not ns['forbidden_paths'](responses)
        recalculated = ns['evaluate'](responses, fx['ids'])
        assert recalculated == m['checks']
        assert len(recalculated) == 13 and all(c['result'] == 'PASS' for c in recalculated)
        assert ns['run_passed'](m)
        assert m['errors']['primary'] is None
        assert len(m['sessions']) == 3 and all(x['state'] == 'confirmed' and x['logout_http'] == 200 for x in m['sessions'])
        assert {i['id'] for i in responses['search']['body']['items']} == set(expected_ids['users'])
        assert responses['search']['body']['count'] == 4
        account = responses['account']['body']
        horse = responses['horse']['body']
        facility = responses['facility']['body']
        assert account['user']['id'] == fx['ids']['secret']
        assert account['horses']['followed'][0]['id'] == fx['ids']['horse']
        assert horse['owner']['id'] == fx['ids']['owner'] and horse['trainer']['id'] == fx['ids']['secret']
        assert facility['horse_count'] == 1 and facility['member_count'] == 3
        assert facility['support_tickets_open'][0]['submitter_user_id'] == fx['ids']['owner']
        assert facility['support_tickets_open'][0]['id'] == expected_ids['support_tickets'][0]
        assert set(m['audit_readback']['actions']) == {'admin.assist.read.' + x for x in ('search','account','horse','facility')}
        row.update(retained_response_checks_recomputed_identically=13,
                   retained_response_forbidden_paths=[],
                   account_user_field_names=sorted(account['user']),
                   search_fixture_count=4, facility_member_count=3, facility_horse_count=1,
                   facility_ticket_count=1, account_memberships_count=len(account['memberships']),
                   account_owned_horses_count=len(account['horses']['owned']),
                   account_followed_horses_count=len(account['horses']['followed']),
                   account_support_tickets_count=len(account['support_tickets']),
                   account_recent_audit_count=len(account['recent_audit']),
                   audit_readback=m['audit_readback'], sender_check=m['sender_check'],
                   limit='Recomputed sanitized-body checks match the stored raw-response check results; raw HTTP bodies and actor/target audit rows are intentionally not retained.')
    results.append(row)
assert [r['run_passed_by_approved_logic'] for r in results] == [False, False, True]
report = {'reviewed_head': HEAD, 'approved_script_head': APPROVED, 'script_sha256': sha,
          'approved_script_byte_identical': True,
          'scope': 'Local stored artifact consistency and approved-source comparison only. No live database, endpoint or provider calls.',
          'runs': results,
          'wording_limits': [
              {'file': 'P01-A_STAGING_SPECIMENS_2026-10-13.md', 'line': 20,
               'claim': 'no such account on this database', 'correction': 'Sign-in returned 401; the underlying reason is not established by the retained manifest.'},
              {'file': 'P01-A_STAGING_SPECIMENS_2026-10-13.md', 'lines': [51,66],
               'claim': 'no mail activity at all; No mail was attempted to the fixtures',
               'correction': 'No matching email or fixture log lines were reported for the specified service/window; zero fixture notifications were counted. This is bounded observation, not exhaustive provider-delivery proof.'}
          ]}
out = Path(__file__).with_suffix('.json')
out.write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps({'evidence': str(out), 'script_sha256': sha, 'approved_script_byte_identical': True,
                  'runs': [{'file': r['file'], 'run_passed': r['run_passed_by_approved_logic'],
                            'checks': r.get('retained_response_checks_recomputed_identically', 0)} for r in results]}, indent=2))
