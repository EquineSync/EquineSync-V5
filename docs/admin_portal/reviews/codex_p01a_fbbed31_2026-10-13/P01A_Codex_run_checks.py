import datetime
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path('/Users/rianray/Documents/Codex/2026-10-13/hel')
WORK = ROOT / 'work/p01a_codex_review'
REPO = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-p01a')
APG = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00')
PYTHON = '/Users/rianray/EquineSync-V5/.venv/bin/python'

def run(label, repo, modules, extra=()):
    database = 'equinesync_test_codex_p01a_' + uuid.uuid4().hex
    env = {key: os.environ[key] for key in ('HOME', 'PATH', 'TMPDIR', 'LANG') if key in os.environ}
    env.update({
        'PYTHONDONTWRITEBYTECODE': '1', 'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1',
        'PYTHONPATH': str(repo / 'backend') + ':' + str(repo / 'backend/tests') + ':' + str(WORK),
        'APP_ENV': 'test', 'DB_NAME': database,
        'MONGO_URL': 'mongodb://127.0.0.1:27017/?serverSelectionTimeoutMS=5000',
        'JWT_SECRET': 'equinesync-test-jwt-secret-not-for-production-use',
        'RATE_LIMIT_ENABLED': 'false', 'RESEND_API_KEY': '', 'STRIPE_API_KEY': '',
        'STRIPE_WEBHOOK_SECRET': '', 'TWILIO_SMS_ENABLED': 'false',
        'AUTO_SEED': 'false', 'AUTO_SEED_ENABLED': 'false', 'PYTHON_DOTENV_DISABLED': '1',
        'REACT_APP_BACKEND_URL': 'http://127.0.0.1:1',
    })
    for flag in set(re.findall(r'DISABLE_[A-Z_]+', (repo / 'backend/core/lifespan.py').read_text())):
        env[flag] = 'true'
    cmd = [PYTHON, '-m', 'pytest', *modules, '-m', 'not live', '-q', '-rA',
           '-p', 'no:cacheprovider', '--basetemp', str(WORK / (label + '_tmp')),
           '--junitxml', str(WORK / (label + '.xml')), *extra]
    started = datetime.datetime.now(datetime.timezone.utc).isoformat()
    try:
        result = subprocess.run(cmd, cwd=repo, env=env, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=180)
        (WORK / (label + '.log')).write_text(result.stdout)
        meta = {'label': label, 'repo': str(repo), 'head': subprocess.check_output(
            ['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip(), 'started_at_utc': started,
            'command': cmd, 'exit_code': result.returncode, 'environment': env,
            'scope': 'Local MongoDB, isolated UUID database, synthetic data; no deployed API or provider exercised'}
        (WORK / (label + '_metadata.json')).write_text(json.dumps(meta, indent=2) + '\n')
        print(label, 'exit', result.returncode, flush=True)
        print('\n'.join(result.stdout.splitlines()[-12:]), flush=True)
    finally:
        from pymongo import MongoClient
        client = MongoClient(env['MONGO_URL'])
        client.drop_database(database)
        client.close()

if __name__ == '__main__':
    if sys.argv[1] == 'regression':
        names = ['test_assist_query_projection_p01a', 'test_equinesync_admin_console',
                 'test_admin_portal_admin1', 'test_admin_portal_admin7a', 'test_admin_portal_admin7a2',
                 'test_admin_portal_route_lock_guard', 'test_platform_role_isolation',
                 'test_role_scoping_audit_batch1', 'test_owner_sees_everything', 'test_identity_e5b',
                 'test_service_register_and_stead']
        run('regression', REPO, ['backend/tests/' + name + '.py' for name in names])
    elif sys.argv[1] == 'mutation':
        run('mutation', REPO, ['backend/tests/test_assist_query_projection_p01a.py'],
            ['-p', 'mutate_assist'])
    elif sys.argv[1] == 'apg00':
        run('apg00', APG, ['backend/tests/test_service_register_and_stead.py',
                         'backend/tests/test_platform_role_isolation.py'])
