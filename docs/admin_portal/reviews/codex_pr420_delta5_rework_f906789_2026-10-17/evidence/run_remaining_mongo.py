import os, re, sys, json, subprocess, uuid
from pathlib import Path
from datetime import datetime, timezone
from pymongo import MongoClient
root=Path('/tmp/equinesync-pr420-f906789'); src=root/'source'; out=root/'evidence'
label=sys.argv[1]; modules=sys.argv[2:]
name='equinesync_test_codex_pr420_'+uuid.uuid4().hex
env={k:os.environ[k] for k in ('HOME','PATH','TMPDIR','LANG') if k in os.environ}
env.update(PYTHONDONTWRITEBYTECODE='1', PYTEST_DISABLE_PLUGIN_AUTOLOAD='1', PYTHON_DOTENV_DISABLED='1', PYTHONPATH=f'{src}/backend:{src}/backend/tests:{out}', APP_ENV='test', DB_NAME=name, MONGO_URL='mongodb://127.0.0.1:27017/?serverSelectionTimeoutMS=5000', JWT_SECRET='equinesync-test-jwt-secret-not-for-production-use', RATE_LIMIT_ENABLED='false', RESEND_API_KEY='', STRIPE_API_KEY='sk_test_equinesync_placeholder', STRIPE_WEBHOOK_SECRET='', TWILIO_SMS_ENABLED='false', AUTO_SEED='false', AUTO_SEED_ENABLED='false', REACT_APP_BACKEND_URL='http://127.0.0.1:1')
env['INPUT_RECOVERY_TEST_MONGO_URL']='mongodb://127.0.0.1:27017/?serverSelectionTimeoutMS=5000'
env['TRAINER_BINDING_TEST_MONGO_URL']='mongodb://127.0.0.1:27017/?serverSelectionTimeoutMS=5000'
for key in set(re.findall(r'DISABLE_[A-Z_]+',(src/'backend/core/lifespan.py').read_text())):env[key]='true'
command=[sys.executable,'-m','pytest',*modules,'-m','not live','-q','-p','no:cacheprovider','--basetemp',str(root/(label+'_tmp')),'--junitxml',str(out/(label+'.xml'))]
metadata={'head':'f90678981fa43d7e9f7bde7a743207aa8a21e813','base':'a97a1c07018a88bad728a7d1f2ac6a7ad3f3e3b4','command':command,'source':str(src),'started_utc':datetime.now(timezone.utc).isoformat(),'scope':'Local isolated test database, synthetic nonfunctional Stripe placeholder and other provider credentials empty, background loops disabled'}
client=MongoClient(env['MONGO_URL']);client.admin.command('ping')
try:
 result=subprocess.run(command,cwd=src,env=env,text=True,capture_output=True,timeout=240)
 (out/(label+'.log')).write_text(result.stdout+result.stderr)
 metadata['exit_code']=result.returncode
 print('\n'.join((result.stdout+result.stderr).splitlines()[-20:]),flush=True)
finally:
 client.drop_database(name);metadata['primary_database_removed']=name not in client.list_database_names();metadata['mongo_version']=client.server_info()['version'];client.close();metadata['finished_utc']=datetime.now(timezone.utc).isoformat();(out/(label+'_metadata.json')).write_text(json.dumps(metadata,indent=2)+'\n')
sys.exit(result.returncode)
