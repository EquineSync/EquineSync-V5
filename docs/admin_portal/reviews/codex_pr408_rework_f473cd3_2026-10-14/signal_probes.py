"""Actual Unix signals against local subprocesses running PR408 with fake DB/HTTP.

No network, real credentials, real DB, or source mutation. Only child PIDs
created by this program are signalled. Run under Python 3.11.
"""
import argparse
import asyncio
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import time

sys.dont_write_bytecode = True
SOURCE = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/scripts/apg_staging_operator_verify.py')
OUTPUT = Path(__file__).resolve().parent


def child(phase, record_path):
    spec = importlib.util.spec_from_file_location('signal_verifier', SOURCE)
    v = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(v)
    events = []
    state = {'db_closed': False, 'http_closed': False, 'login_attempted': False, 'logout_attempted': False}
    raw_refresh = 'offline-refresh'
    digest = v._token_hash(raw_refresh)

    def mark(name):
        events.append(name)
        sys.__stdout__.write(json.dumps({'event': name}) + '\n')
        sys.__stdout__.flush()

    async def point(name):
        mark(name)
        await asyncio.sleep(30)

    def matches(row, query):
        return all(row.get(k) != val['$ne'] if isinstance(val, dict) and '$ne' in val else row.get(k) == val
                   for k, val in query.items())

    class Collection:
        def __init__(self, name, rows):
            self.name, self.rows, self.reads = name, rows, 0

        async def find_one(self, query, projection=None):
            self.reads += 1
            if self.name == 'users' and self.reads == 1 and phase == 'preflight':
                await point('preflight')
            return next((dict(row) for row in self.rows if matches(row, query)), None)

        async def count_documents(self, query):
            return sum(matches(row, query) for row in self.rows)

        async def update_one(self, query, update):
            for row in self.rows:
                if matches(row, query):
                    row.update(update.get('$set', {}))
                    return

    class DB:
        def __init__(self):
            self.users = Collection('users', [{'id': v.EXPECTED_USER_ID, 'email': v.EXPECTED_EMAIL}])
            self.refresh_tokens = Collection('refresh_tokens', [
                {'token_hash': 'unrelated-row', 'user_id': v.EXPECTED_USER_ID, 'revoked': False}])

    db = DB()

    class Client:
        def close(self):
            state['db_closed'] = True

    class Response:
        def __init__(self, code, body):
            self.status_code, self.body = code, body

        def json(self):
            return self.body

    class HTTP:
        async def post(self, path, json=None, headers=None):
            if path == '/api/auth/login':
                state['login_attempted'] = True
                db.refresh_tokens.rows.append({'token_hash': digest, 'user_id': v.EXPECTED_USER_ID, 'revoked': False})
                if phase == 'login_response':
                    await point('login_response')
                return Response(200, {'token': 'offline-access', 'refresh_token': raw_refresh,
                                      'user': {'id': v.EXPECTED_USER_ID, 'email': v.EXPECTED_EMAIL}})
            if path == '/api/auth/logout':
                state['logout_attempted'] = True
                mark('cleanup')
                # Long enough for a real second signal to be delivered during cleanup.
                await asyncio.sleep(0.5)
                await db.refresh_tokens.update_one({'token_hash': digest}, {'$set': {'revoked': True}})
                return Response(200, {'ok': True})
            raise AssertionError(path)

        async def get(self, path, **kwargs):
            if phase in ('portal', 'portal_then_cleanup') and path.endswith('/me'):
                await point('portal')
            return Response(403, {})

        async def aclose(self):
            state['http_closed'] = True

    def key():
        if phase == 'key':
            mark('key')
            time.sleep(30)
        return 'offline-render-key'

    service = {'id': v.SERVICE_ID, 'serviceDetails': {'url': v.API_ORIGIN}}
    env = [{'envVar': {'key': 'MONGO_URL', 'value': 'mongodb+srv://offline.example.invalid/'}},
           {'envVar': {'key': 'DB_NAME', 'value': v.DB_NAME}}]
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        code = v.main([], deps={'render_key': key, 'render_fetch': lambda *a: (service, env),
                               'vault_read': lambda field: v.EXPECTED_EMAIL if field == 'username' else 'offline-password',
                               'make_db': lambda *a: (Client(), db), 'make_http': lambda *a: HTTP()})
    this_row = next((r for r in db.refresh_tokens.rows if r['token_hash'] == digest), None)
    result = {'code': code, 'summary': json.loads(captured.getvalue()), 'events': events, **state,
              'this_session_created': this_row is not None,
              'this_session_revoked': None if this_row is None else this_row['revoked'],
              'unrelated_session_unchanged': db.refresh_tokens.rows[0]['revoked'] is False}
    record_path.write_text(json.dumps(result, indent=2) + '\n')
    return code


def run_case(name, phase, target, first, second=None):
    record = OUTPUT / (name + '.json')
    proc = subprocess.Popen([sys.executable, '-u', str(Path(__file__).resolve()), '--child', phase, str(record)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    seen, sent, timed_out = [], [], False
    selector = selectors.DefaultSelector()
    selector.register(proc.stdout, selectors.EVENT_READ)
    deadline = time.monotonic() + 8
    try:
        while proc.poll() is None:
            if time.monotonic() > deadline:
                timed_out = True
                proc.kill()  # only this program's own fake child
                break
            for key, _ in selector.select(0.05):
                line = key.fileobj.readline()
                if not line:
                    continue
                event = json.loads(line).get('event')
                seen.append(event)
                if event == target and not sent:
                    os.kill(proc.pid, getattr(signal, first))
                    sent.append(first)
                elif event == 'cleanup' and second and len(sent) == 1:
                    os.kill(proc.pid, getattr(signal, second))
                    sent.append(second)
        remaining, stderr = proc.communicate(timeout=2)
    finally:
        selector.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    return {'name': name, 'phase': phase, 'signals': sent, 'events_seen': seen,
            'process_returncode': proc.returncode, 'timed_out': timed_out, 'stderr': stderr,
            'record': json.loads(record.read_text()) if record.exists() else None}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--child', nargs=2, metavar=('PHASE', 'RECORD'))
    args = parser.parse_args()
    if args.child:
        sys.exit(child(args.child[0], Path(args.child[1])))
    cases = []
    for sig in ('SIGINT', 'SIGTERM', 'SIGHUP'):
        cases.append(run_case('portal_' + sig, 'portal', 'portal', sig))
    for sig in ('SIGINT', 'SIGTERM', 'SIGHUP'):
        cases.append(run_case('second_' + sig, 'portal_then_cleanup', 'portal', 'SIGINT', sig))
    cases.append(run_case('preflight_SIGINT', 'preflight', 'preflight', 'SIGINT'))
    cases.append(run_case('login_response_SIGINT', 'login_response', 'login_response', 'SIGINT'))
    cases.append(run_case('first_during_cleanup_SIGTERM', 'cleanup_only', 'cleanup', 'SIGTERM'))
    for sig in ('SIGINT', 'SIGTERM', 'SIGHUP'):
        cases.append(run_case('early_key_' + sig, 'key', 'key', sig))
    result = {'head': 'f473cd31ed4118f4595926e958f4c4d75d6ee8a5', 'source': str(SOURCE),
              'source_sha256': hashlib.sha256(SOURCE.read_bytes()).hexdigest(), 'python': sys.version,
              'scope': 'Real OS signals sent only to locally spawned fake-service subprocesses; no network or real DB',
              'cases': cases}
    (OUTPUT / 'signal_probes.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps([{'case': c['name'], 'exit': c['process_returncode'], 'signals': c['signals'],
                       'revoked': (c['record'] or {}).get('this_session_revoked'),
                       'outcome': ((c['record'] or {}).get('summary') or {}).get('outcome'),
                       'timed_out': c['timed_out']} for c in cases], indent=2))
