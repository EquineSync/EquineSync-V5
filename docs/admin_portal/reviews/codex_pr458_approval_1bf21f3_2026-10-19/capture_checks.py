#!/usr/bin/env python3
import datetime
import json
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

pack = Path(__file__).resolve().parent
repo = 'rianray2012-coder/EquineSync-V5'
args = ['gh', 'pr', 'view', '458', '--repo', repo, '--json',
        'number,url,state,headRefOid,baseRefOid,mergeStateStatus,mergeable,reviewDecision,autoMergeRequest,statusCheckRollup']
snapshot = json.loads(subprocess.check_output(args))
snapshot['retrieved_at_utc'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
snapshot['main_sha'] = subprocess.check_output(['gh', 'api', f'repos/{repo}/git/ref/heads/main', '--jq', '.object.sha'], text=True).strip()
required = subprocess.run(['gh', 'pr', 'checks', '458', '--repo', repo, '--required', '--json', 'name,state,bucket'], capture_output=True, text=True)
snapshot['required_checks_command_exit'] = required.returncode
snapshot['required_checks'] = json.loads(required.stdout)
assert snapshot['headRefOid'] == '1bf21f315d3119eee8a512bfa3a4b1b59ff371d0'
assert snapshot['baseRefOid'] == snapshot['main_sha'] == 'f2e898ffd6ba99a8ef45273b8f9bcc2cf5a8e6a0'
assert snapshot['autoMergeRequest'] is None
(pack / 'evidence/github_final.json').write_text(json.dumps(snapshot, indent=2) + '\n')
root = ET.parse(pack / 'evidence/focused_tests.xml').getroot()
totals = {k: sum(int(x.attrib.get(k, 0)) for x in root.iter('testsuite')) for k in ['tests', 'errors', 'failures', 'skipped']}
assert totals == {'tests': 20, 'errors': 0, 'failures': 0, 'skipped': 0}
tests = {'cwd': str(pack.parent / 'source/backend'),
         'interpreter': '/Users/rianray/EquineSync-V5/.venv/bin/python',
         'pytest_args': ['tests/test_service_register_and_stead.py', 'tests/test_gate7_pilot_support_runbook.py', 'tests/test_store_subscriptions_lifecycle.py', '-q', '--junitxml=' + str(pack / 'evidence/focused_tests.xml')],
         'environment': {'inherited_environment': False, 'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': str(pack.parent), 'TMPDIR': '/tmp', 'PYTHONDONTWRITEBYTECODE': '1', 'DB_NAME': 'codex_pr458_1bf21f3_review', 'SCHEDULER_ENABLED': 'false', 'ENABLE_SCHEDULER': 'false'},
         'exit_code': 0, 'totals': totals,
         'scope_limit': 'Existing local guard/runbook/fake-provider regressions, not live service or new runtime behavior evidence. Full backend/frontend suites and RF19 artifact suite not rerun locally.'}
(pack / 'evidence/focused_test_command.json').write_text(json.dumps(tests, indent=2) + '\n')
print(json.dumps({'head': snapshot['headRefOid'], 'main': snapshot['main_sha'], 'required_checks': snapshot['required_checks'], 'local_tests': totals}, indent=2))
