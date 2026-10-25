import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from pymongo import MongoClient

root = Path('/tmp/equinesync-pr420-8cb55cd')
evidence = root / 'evidence'
dbpath = root / 'mongo_disposable'
dbpath.mkdir(exist_ok=False)
sock = socket.socket()
sock.bind(('127.0.0.1', 28017))
sock.close()
record = {'only_started_own_process': True, 'port': 28017, 'dbpath': str(dbpath), 'replica_set': 'esPayerFix', 'existing_27017_not_modified': True}
proc = subprocess.Popen(['/opt/homebrew/bin/mongod', '--dbpath', str(dbpath), '--port', '28017', '--bind_ip', '127.0.0.1', '--replSet', 'esPayerFix', '--logpath', str(root / 'mongo.log')], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
record['pid'] = proc.pid
client = MongoClient('mongodb://127.0.0.1:28017/?directConnection=true', serverSelectionTimeoutMS=500)
code = 1
try:
    for _ in range(50):
        if proc.poll() is not None:
            raise RuntimeError('Disposable Mongo exited before readiness')
        try:
            client.admin.command('ping')
            break
        except Exception:
            time.sleep(.2)
    client.admin.command('replSetInitiate', {'_id': 'esPayerFix', 'members': [{'_id': 0, 'host': '127.0.0.1:28017'}]})
    for _ in range(100):
        if client.admin.command('hello').get('isWritablePrimary'):
            break
        time.sleep(.2)
    assert client.admin.command('hello')['isWritablePrimary']
    modules = json.loads((evidence / 'module_list.json').read_text())
    result = subprocess.run([sys.executable, str(evidence / 'run_backend_checks.py'), 'backend_focused', *modules], timeout=360)
    code = result.returncode
    record['test_exit_code'] = code
finally:
    client.close()
    proc.terminate()
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    record['own_process_stopped'] = proc.poll() is not None
    record['mongo_exit_code'] = proc.returncode
    (evidence / 'mongo_isolation.json').write_text(json.dumps(record, indent=2) + '\n')
sys.exit(code)
