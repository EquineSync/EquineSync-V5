import json
import os
import re
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from pymongo import MongoClient

repo, head, label, dest = map(str, sys.argv[1:5])
repo, dest = Path(repo), Path(dest)
dest.mkdir(parents=True, exist_ok=True)
modules = sys.argv[5:]
name = 'equinesync_test_codex_delta_' + uuid.uuid4().hex
env = {k: os.environ[k] for k in ('HOME', 'PATH', 'TMPDIR', 'LANG') if k in os.environ}
env.update(PYTHONDONTWRITEBYTECODE='1', PYTEST_DISABLE_PLUGIN_AUTOLOAD='1',
           PYTHONPATH=f'{repo}/backend:{repo}/backend/tests:{dest}',
           APP_ENV='test', DB_NAME=name,
           MONGO_URL='mongodb://127.0.0.1:27017/?serverSelectionTimeoutMS=5000',
           JWT_SECRET='equinesync-test-jwt-secret-not-for-production-use',
           RATE_LIMIT_ENABLED='false', RESEND_API_KEY='', STRIPE_API_KEY='',
           STRIPE_WEBHOOK_SECRET='', TWILIO_SMS_ENABLED='false', AUTO_SEED='false',
           AUTO_SEED_ENABLED='false', PYTHON_DOTENV_DISABLED='1',
           REACT_APP_BACKEND_URL='http://127.0.0.1:1')
for key in set(re.findall(r'DISABLE_[A-Z_]+', (repo/'backend/core/lifespan.py').read_text())):
    env[key] = 'true'
command = [sys.executable, '-m', 'pytest', *modules, '-m', 'not live', '-q', '-rA',
           '-p', 'no:cacheprovider', '--basetemp', str(dest/(label+'_tmp')),
           '--junitxml', str(dest/(label+'.xml'))]
metadata = {'head': head, 'repo': str(repo), 'command': command, 'environment': env,
            'started_utc': datetime.now(timezone.utc).isoformat(),
            'scope': 'Local MongoDB only; isolated synthetic database; providers disabled',
            'source_kind': 'Exact git archive' if label=='guards' else 'Existing clean checkout'}
try:
    result = subprocess.run(command, cwd=repo, env=env, text=True, capture_output=True, timeout=180)
    (dest/(label+'.log')).write_text(result.stdout+result.stderr)
    metadata['exit_code'] = result.returncode
    print('\n'.join((result.stdout+result.stderr).splitlines()[-14:]), flush=True)
finally:
    client = MongoClient(env['MONGO_URL'])
    client.drop_database(name)
    metadata['primary_synthetic_database_removed'] = name not in client.list_database_names()
    metadata['mongo_version'] = client.server_info()['version']
    client.close()
    metadata['finished_utc'] = datetime.now(timezone.utc).isoformat()
    (dest/(label+'_metadata.json')).write_text(json.dumps(metadata, indent=2)+'\n')
sys.exit(result.returncode)
