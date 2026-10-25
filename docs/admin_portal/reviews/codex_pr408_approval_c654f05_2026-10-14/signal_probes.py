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
import threading
from datetime import datetime, timezone

sys.dont_write_bytecode = True
SOURCE = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/scripts/apg_staging_operator_verify.py')
OUTPUT = Path(__file__).resolve().parent


def child(phase, record_path):
    spec = importlib.util.spec_from_file_location('signal_verifier', SOURCE)
    v = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(v)
    events = []
    late_threads = []
    run_id = '0123456789abcdef0123456789abcdef'
    defer_seconds = 20.0 if phase == 'hung_login_default_bound' else 0.2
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

    class Cursor:
        def __init__(self, rows):
            self.rows = rows
        def __aiter__(self):
            async def gen():
                for row in self.rows:
                    yield row
            return gen()

        async def to_list(self, length=None):
            return self.rows[:length] if length else self.rows

    class Collection:
        def __init__(self, name, rows):
            self.name, self.rows, self.reads = name, rows, 0

        async def find_one(self, query, projection=None):
            self.reads += 1
            if self.name == 'users' and self.reads > 1 and phase == 'transport_after_read_error':
                raise OSError('offline: after account read failed')
            if self.name == 'users' and self.reads == 1 and phase == 'preflight':
                await point('preflight')
            return next((dict(row) for row in self.rows if matches(row, query)), None)

        def find(self, query, projection=None):
            return Cursor([dict(row) for row in self.rows if matches(row, query)])

        async def count_documents(self, query):
            return sum(matches(row, query) for row in self.rows)

        async def update_one(self, query, update):
            if phase == 'recover_signal':
                mark('recovery_update')
                await asyncio.sleep(0.5)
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
    def issue(ua):
        db.refresh_tokens.rows.append({'token_hash': digest, 'user_id': v.EXPECTED_USER_ID,
                                       'user_agent': ua, 'created_at': datetime.now(timezone.utc).isoformat(),
                                       'revoked': False})
    if phase == 'recover_signal':
        issue(v.marker_for(run_id))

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
                if phase not in ('late_insert', 'transport_no_rows'):
                    issue(headers['User-Agent'])
                if phase.startswith('transport_'):
                    raise ConnectionError('offline: login response lost')
                if phase == 'login_response':
                    mark('login_response')
                    await asyncio.sleep(0.1)
                if phase in ('hung_login', 'hung_login_default_bound', 'late_insert'):
                    mark('login_in_flight')
                    try:
                        await asyncio.sleep(60)
                    except asyncio.CancelledError:
                        if phase == 'late_insert':
                            def server_finishes_later():
                                time.sleep(0.2)
                                issue(headers['User-Agent'])
                                mark('server_insert_after_cleanup')
                            t = threading.Thread(target=server_finishes_later)
                            late_threads.append(t)
                            t.start()
                        raise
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
    def install(loop, ctl):
        ctl.defer_seconds = defer_seconds
        v._install_signals(loop, ctl)

    captured = io.StringIO()
    begun = time.monotonic()
    with contextlib.redirect_stdout(captured):
        code = v.main(['--recover-run', run_id] if phase == 'recover_signal' else [], deps={'render_key': key, 'render_fetch': lambda *a: (service, env),
                               'vault_read': lambda field: v.EXPECTED_EMAIL if field == 'username' else 'offline-password',
                               'make_db': lambda *a: (Client(), db), 'make_http': lambda *a: HTTP(),
                               'install_signals': install, 'run_id': lambda: run_id})
    elapsed = time.monotonic() - begun
    for t in late_threads:
        t.join(timeout=2)
    this_row = next((r for r in db.refresh_tokens.rows if r['token_hash'] == digest), None)
    result = {'code': code, 'summary': json.loads(captured.getvalue()), 'events': events, **state,
              'this_session_created': this_row is not None,
              'this_session_revoked': None if this_row is None else this_row['revoked'],
              'unrelated_session_unchanged': db.refresh_tokens.rows[0]['revoked'] is False}
    result['elapsed_seconds'] = elapsed
    result['defer_seconds'] = defer_seconds
    if phase == 'late_insert':
        result['late_row_explicit_recovery'] = asyncio.run(v.recover(db, run_id))
        result['late_row_revoked_after_explicit_recovery'] = next(r for r in db.refresh_tokens.rows if r['token_hash'] == digest)['revoked']
    record_path.write_text(json.dumps(result, indent=2) + '\n')
    return code


def run_case(name, phase, target, first, second=None):
    record = OUTPUT / (name + '.json')
    proc = subprocess.Popen([sys.executable, '-u', str(Path(__file__).resolve()), '--child', phase, str(record)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    seen, sent, timed_out = [], [], False
    selector = selectors.DefaultSelector()
    selector.register(proc.stdout, selectors.EVENT_READ)
    deadline = time.monotonic() + (25 if phase == 'hung_login_default_bound' else 8)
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
    cases = [
        run_case('late_insert_SIGINT', 'late_insert', 'login_in_flight', 'SIGINT'),
        run_case('hung_login_reconciled_SIGINT', 'hung_login', 'login_in_flight', 'SIGINT'),
        run_case('transport_no_rows', 'transport_no_rows', 'not_reached', None),
        run_case('transport_reconciled', 'transport_reconciled', 'not_reached', None),
        run_case('transport_after_read_error', 'transport_after_read_error', 'not_reached', None),
        run_case('recover_SIGTERM', 'recover_signal', 'recovery_update', 'SIGTERM'),
    ]
    for c in cases:
        assert not c['timed_out'], c['name']
        r = c['record']; summary = r['summary']
        assert r['unrelated_session_unchanged'] and r['db_closed'], c['name']
        if c['name'] == 'recover_SIGTERM':
            assert c['process_returncode'] == 0 and summary['outcome'] == 'recovered'
            assert summary['interrupt_noted'] == ['SIGTERM'] and r['this_session_revoked'] is True
        else:
            assert summary['login_uncertain'] and '--recover-run 0123456789abcdef0123456789abcdef' in summary['recovery']
            assert r['http_closed']
            assert c['process_returncode'] == (130 if c['signals'] else 1)
            if c['name'] == 'late_insert_SIGINT':
                assert summary['session']['state'].startswith('unknown')
                assert summary['after']['new_active_sessions'] == 0
                assert r['this_session_revoked'] is False
                assert r['late_row_revoked_after_explicit_recovery'] is True
                assert r['late_row_explicit_recovery']['revoked_confirmed'] == 1
            elif c['name'] == 'transport_no_rows':
                assert summary['session']['state'].startswith('unknown') and not r['this_session_created']
            else:
                assert r['this_session_revoked'] is True and summary['session']['state'] == 'confirmed'
                if c['name'] == 'transport_after_read_error':
                    assert {'phase': 'after', 'type': 'OSError'} in summary['diagnostics']
    result = {'head': 'c654f054f84d56193026885110ba5ef74646bb45', 'source': str(SOURCE),
              'source_sha256': hashlib.sha256(SOURCE.read_bytes()).hexdigest(), 'python': sys.version,
              'scope': 'Six targeted local subprocess probes: actual SIGINT and SIGTERM, fake DB/HTTP, 0.2s deferral, delayed fake-server insert. No network or real database. Prior unchanged signal-path coverage at d37759b is carried forward explicitly; default20s bound not rerun.',
              'assertions': 'all passed', 'cases': cases}
    (OUTPUT / 'signal_probes.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps([{'case': c['name'], 'exit': c['process_returncode'], 'signals': c['signals'],
                       'revoked': (c['record'] or {}).get('this_session_revoked'),
                       'outcome': ((c['record'] or {}).get('summary') or {}).get('outcome'),
                       'recovery_present': bool(((c['record'] or {}).get('summary') or {}).get('recovery')),
                       'timed_out': c['timed_out']} for c in cases], indent=2))
