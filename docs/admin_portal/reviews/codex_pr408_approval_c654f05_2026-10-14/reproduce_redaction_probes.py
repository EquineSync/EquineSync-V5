#!/usr/bin/env python3
"""Offline PR408 R-V04 review. Uses test fakes; no pytest/conftest or network.

Run: /Users/rianray/EquineSync-V5/.venv/bin/python -B reproduce_redaction_probes.py
Writes redaction_probes.json beside this program. All values are synthetic.
"""
import contextlib
import io
import json
from pathlib import Path
import runpy
import socket
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00')
HEAD = 'c654f054f84d56193026885110ba5ef74646bb45'
assert subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip() == HEAD

def denied(*a, **k):
    raise AssertionError('network/DNS forbidden')

socket.create_connection = socket.socket.connect = socket.socket.connect_ex = socket.getaddrinfo = denied
t = runpy.run_path(str(ROOT / 'backend/tests/test_apg_staging_operator_verify.py'))
v, DB, HTTP = t['v'], t['FakeDB'], t['FakeHTTP']
SECRET = 'synthetic-quote"-slash\\-line\n-end'

def invoke(db, http, *, overrides=None, recovery=False):
    deps = {'render_fetch': lambda *a: (t['_service'](), t['_env']()),
            'render_key': lambda: t['RENDER_KEY'],
            'vault_read': lambda f: t['EMAIL'] if f == 'username' else SECRET,
            'make_db': lambda *a: (None, db), 'make_http': lambda *a: http,
            'install_signals': lambda *a: None, 'run_id': lambda: t['RUN']}
    deps.update(overrides or {})
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = v.main(['--recover-run', t['RUN']] if recovery else [], deps=deps)
    return code, json.loads(out.getvalue()), out.getvalue() + err.getvalue()

results = []
for phase in ('setup', 'login', 'primary', 'logout', 'cleanup_read', 'revoke', 'after', 'recovery'):
    db, overrides = DB(), {}
    http = HTTP(db)
    message = 'synthetic error: ' + SECRET + ' ' + t['URI'] + ' ' + http.access + ' ' + http.refresh
    def fail(*a, **k):
        raise RuntimeError(message)
    async def fail_async(*a, **k):
        raise RuntimeError(message)
    if phase == 'setup':
        overrides['make_db'] = fail
    elif phase == 'login':
        original = http.post
        async def login_fail(path, **kwargs):
            if path == '/api/auth/login':
                raise RuntimeError(message)
            return await original(path, **kwargs)
        http.post = login_fail
    elif phase == 'primary':
        http.on_probe = fail_async
    elif phase == 'logout':
        original = http.post
        async def logout_fail(path, **kwargs):
            if path == '/api/auth/logout':
                raise RuntimeError(message)
            return await original(path, **kwargs)
        http.post = logout_fail
    elif phase == 'cleanup_read':
        original = db.refresh_tokens.find
        counter = [0]
        def cleanup_fail(q, projection):
            if 'user_agent' in q:
                counter[0] += 1
                if counter[0] == 2:
                    raise RuntimeError(message)
            return original(q, projection)
        db.refresh_tokens.find = cleanup_fail
    elif phase == 'revoke':
        http.logout = 500
        db.refresh_tokens.fail_update = RuntimeError(message)
    elif phase == 'after':
        original = db.users.find_one
        counter = [0]
        async def after_fail(*a, **k):
            counter[0] += 1
            if counter[0] > 1:
                raise RuntimeError(message)
            return await original(*a, **k)
        db.users.find_one = after_fail
    elif phase == 'recovery':
        db.refresh_tokens.find = fail
    code, m, text = invoke(db, http, overrides=overrides, recovery=phase == 'recovery')
    values = (SECRET, json.dumps(SECRET)[1:-1], t['URI'], http.access, http.refresh, 'synthetic error:')
    results.append({'case': phase + '_exception', 'exit': code, 'diagnostics': m.get('diagnostics'),
                    'exception_text_absent': all(s not in text for s in values)})

import h11
db = DB()
http = HTTP(db)
http.access = 'synthetic-bearer\ninvalid'
async def validate(path, headers):
    h11.Request(method='GET', target=path, headers=[('Host', 'example.invalid'), ('Authorization', headers['Authorization'])])
http.on_probe = validate
code, m, text = invoke(db, http)
results.append({'case': 'real_h11_exception', 'exit': code, 'diagnostics': m.get('diagnostics'),
                'exception_text_absent': 'synthetic-bearer' not in text})

for name, value in [('raw', SECRET), ('repr', repr(SECRET)), ('json_encoded', json.dumps(SECRET)),
                    ('unicode_escape', SECRET.encode('unicode_escape').decode())]:
    db = DB(user_id=value)
    code, m, text = invoke(db, HTTP(db))
    results.append({'case': 'dynamic_user_id_' + name, 'exit': code,
                    'known_secret_redacted': m['before']['user_id'] != value,
                    'note': 'Known password copied into an unexpected dynamic id field as a synthetic defensive probe; not a normal deployed response claim'})

report = {'head': HEAD, 'scope': 'Direct offline fake dependency calls; network/DNS disabled; no credentials or real DB',
          'results': results}
path = Path(__file__).with_name('redaction_probes.json')
path.write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps(report, indent=2))
