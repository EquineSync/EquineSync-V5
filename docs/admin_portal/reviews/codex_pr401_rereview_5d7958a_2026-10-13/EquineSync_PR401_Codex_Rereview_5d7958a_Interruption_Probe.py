"""Offline probe of interrupted MFA; all Render, Mongo and HTTP objects are fake."""
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

SOURCE = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/scripts/apg_p01a_staging_specimens.py')
OUT = Path(__file__).parent
spec = importlib.util.spec_from_file_location('reviewed_staging_script', SOURCE)
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)
os.environ['RENDER_API_KEY'] = 'offline_fake_render_key'
os.environ['APG_OPERATOR_PASSWORD'] = 'offline_fake_password'
os.environ.pop('MONGO_URL', None)
real_build = s.build_fixtures
s.build_fixtures = lambda run, now, hasher=None: real_build(run, now, hasher=lambda pw: 'offline_fake_bcrypt')

class Coll:
    def __init__(self): self.rows = []
    def match(self, row, query):
        return all(row.get(k) in v['$in'] if isinstance(v, dict) and '$in' in v else row.get(k) == v
                   for k, v in query.items())
    async def count_documents(self, q): return sum(self.match(r,q) for r in self.rows)
    async def insert_one(self, row): self.rows.append(copy.deepcopy(row))
    async def delete_many(self, q):
        keep = [r for r in self.rows if not self.match(r,q)]
        n = len(self.rows)-len(keep)
        self.rows = keep
        return SimpleNamespace(deleted_count=n)
class DB:
    def __init__(self): self.cols = {}
    def __getitem__(self,k): return self.cols.setdefault(k,Coll())
    def __getattr__(self,k): return self[k]
class Client:
    closed = False
    def close(self): self.closed = True
class HTTP:
    closed = False
    async def post(self,path,**kwargs):
        return SimpleNamespace(status_code=200,json=lambda:{'mfa_required':True,'challenge':'offline_fake_challenge'})
    async def aclose(self): self.closed = True

def interrupt(): raise KeyboardInterrupt('offline simulated MFA cancellation')

db,client,http = DB(),Client(),HTTP()
manifest = OUT/'interrupted_run_manifest_should_exist.json'
assert not manifest.exists()
origin='https://equinesync-api-app-development.onrender.com'
try:
    rc=s.main(['--api-origin',origin,'--db-name','staging_db','--confirm-db-name','staging_db',
               '--render-service-id','srv-offline','--operator-email','operator@fixtures.equinesync.invalid',
               '--evidence-out',str(manifest),'--apply'],deps={
        'render_fetch':lambda *a:({'id':'srv-offline','serviceDetails':{'url':origin}},[
            {'envVar':{'key':'MONGO_URL','value':'mongodb://offline.invalid/'}},
            {'envVar':{'key':'DB_NAME','value':'staging_db'}}]),
        'make_db':lambda *a:(client,db),'make_http':lambda *a:http,'mfa_prompt':interrupt})
    result={'return_code':rc}
except BaseException as exc:
    result={'escaped_exception':type(exc).__name__}
result.update({'manifest_written':manifest.exists(),'remaining_rows':{k:len(c.rows) for k,c in db.cols.items()},
               'database_client_closed':client.closed,'http_client_closed':http.closed})
report={'scope':'Offline fakes only; no Render, MongoDB or HTTP connection',
        'head':'5d7958ac10b9c09dbd5982395c4084d53a60d35a',
        'source_sha256':hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
        'case':'operator cancels MFA prompt with KeyboardInterrupt after seeding','result':result}
(OUT/'interruption_probe.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report,indent=2))
