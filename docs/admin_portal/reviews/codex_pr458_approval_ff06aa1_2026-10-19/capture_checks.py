#!/usr/bin/env python3
import datetime
import json
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

pack=Path(__file__).resolve().parent
repo='rianray2012-coder/EquineSync-V5'
snapshot=json.loads(subprocess.check_output(['gh','pr','view','458','--repo',repo,'--json',
    'number,url,state,headRefOid,baseRefOid,mergeStateStatus,mergeable,reviewDecision,autoMergeRequest,statusCheckRollup']))
snapshot['retrieved_at_utc']=datetime.datetime.now(datetime.timezone.utc).isoformat()
snapshot['main_sha']=subprocess.check_output(['gh','api',f'repos/{repo}/git/ref/heads/main','--jq','.object.sha'],text=True).strip()
r=subprocess.run(['gh','pr','checks','458','--repo',repo,'--required','--json','name,state,bucket'],capture_output=True,text=True)
snapshot['required_checks_command_exit']=r.returncode
snapshot['required_checks']=json.loads(r.stdout)
assert snapshot['headRefOid']=='ff06aa1720348c8c9f84dea22a913bbf4925651b'
assert snapshot['baseRefOid']==snapshot['main_sha']=='f2e898ffd6ba99a8ef45273b8f9bcc2cf5a8e6a0'
assert snapshot['autoMergeRequest'] is None
(pack/'evidence/github_final.json').write_text(json.dumps(snapshot,indent=2)+'\n')
root=ET.parse(pack/'evidence/focused_tests.xml').getroot()
totals={k:sum(int(s.attrib.get(k,0)) for s in root.iter('testsuite')) for k in ['tests','errors','failures','skipped']}
assert totals=={'tests':12,'errors':0,'failures':0,'skipped':0}
command={'cwd':str(pack.parent/'source/backend'),
 'interpreter':'/Users/rianray/EquineSync-V5/.venv/bin/python',
 'pytest_args':['tests/test_service_register_and_stead.py','tests/test_gate7_pilot_support_runbook.py','-q','--junitxml='+str(pack/'evidence/focused_tests.xml')],
 'environment':{'inherited':False,'PATH':'/usr/bin:/bin:/usr/sbin:/sbin','HOME':str(pack.parent),'TMPDIR':'/tmp','PYTHONDONTWRITEBYTECODE':'1','DB_NAME':'codex_pr458_ff06aa1_review','SCHEDULER_ENABLED':'false','ENABLE_SCHEDULER':'false'},
 'exit_code':0,'totals':totals,'limits':'Local documentation/runbook checks at exact head; no new runtime test, full-suite rerun, staging or provider validation.'}
(pack/'evidence/focused_test_command.json').write_text(json.dumps(command,indent=2)+'\n')
print(json.dumps({'head':snapshot['headRefOid'],'main':snapshot['main_sha'],'required_checks':snapshot['required_checks'],'local_tests':totals},indent=2))
