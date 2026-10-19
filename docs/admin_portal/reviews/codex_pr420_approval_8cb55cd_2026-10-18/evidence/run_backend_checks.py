import os, re, sys, json, subprocess, uuid
from pathlib import Path
from datetime import datetime, timezone
from pymongo import MongoClient
root=Path('/tmp/equinesync-pr420-8cb55cd'); src=root/'source'; out=root/'evidence'
label=sys.argv[1]; modules=sys.argv[2:]
name='equinesync_test_codex_pr420_'+uuid.uuid4().hex
env={k:os.environ[k] for k in ('HOME','PATH','TMPDIR','LANG') if k in os.environ}
env.update(PYTHONDONTWRITEBYTECODE='1', PYTEST_DISABLE_PLUGIN_AUTOLOAD='1', PYTHON_DOTENV_DISABLED='1', PYTHONPATH=f'{src}/backend:{src}/backend/tests:{out}', APP_ENV='test', DB_NAME=name, MONGO_URL='mongodb://127.0.0.1:28017/?replicaSet=esPayerFix', JWT_SECRET='equinesync-test-jwt-secret-not-for-production-use', RATE_LIMIT_ENABLED='false', RESEND_API_KEY='', STRIPE_API_KEY='sk_test_equinesync_placeholder', STRIPE_WEBHOOK_SECRET='', TWILIO_SMS_ENABLED='false', AUTO_SEED='false', AUTO_SEED_ENABLED='false', REACT_APP_BACKEND_URL='http://127.0.0.1:1')
env['INPUT_RECOVERY_TEST_MONGO_URL']='mongodb://127.0.0.1:28017/?replicaSet=esPayerFix'
env['TRAINER_BINDING_TEST_MONGO_URL']='mongodb://127.0.0.1:28017/?replicaSet=esPayerFix'
for key in set(re.findall(r'DISABLE_[A-Z_]+',(src/'backend/core/lifespan.py').read_text())):env[key]='true'
env['PAYER_TEST_MONGO_URL']=env['MONGO_URL']
env['DISABLE_AI_WORKFLOW_CLEANUP']='true'
command=[sys.executable,'-m','pytest','-p','anyio','-p','asyncio',*modules,'-m','not live','-q','-p','no:cacheprovider','--basetemp',str(root/(label+'_tmp')),'--junitxml',str(out/(label+'.xml'))]
metadata={'head':'8cb55cd4e5708449669a081ec59c133d6befb643','base':'d93b6448bfac8cf84a5bf74ae2d78936a88944ed','command':command,'source':str(src),'started_utc':datetime.now(timezone.utc).isoformat(),'scope':'Corrected runner: explicit async plugins and isolated replica-set database, synthetic nonfunctional Stripe placeholder and other provider credentials empty, background loops disabled'}
metadata['tested_tree']=subprocess.check_output(['git','rev-parse','8cb55cd^{tree}'],cwd='/Users/rianray/EquineSync-V5',text=True).strip();metadata['snapshot_kind']='isolated archive of exact published head';metadata['workflow_cleanup_disabled']=True
client=MongoClient(env['MONGO_URL']);client.admin.command('ping');metadata['replica_set']=client.admin.command('hello').get('setName');assert metadata['replica_set']
try:
 result=subprocess.run(command,cwd=src,env=env,text=True,capture_output=True,timeout=300)
 (out/(label+'.log')).write_text(result.stdout+result.stderr)
 metadata['exit_code']=result.returncode
 print('\n'.join((result.stdout+result.stderr).splitlines()[-20:]),flush=True)
finally:
 client.drop_database(name);metadata['primary_database_removed']=name not in client.list_database_names();metadata['mongo_version']=client.server_info()['version'];client.close();metadata['finished_utc']=datetime.now(timezone.utc).isoformat();(out/(label+'_metadata.json')).write_text(json.dumps(metadata,indent=2)+'\n')
sys.exit(result.returncode)
