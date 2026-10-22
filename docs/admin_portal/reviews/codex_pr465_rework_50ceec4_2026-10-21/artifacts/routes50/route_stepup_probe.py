"""PR465 50ceec4 independent in-memory route probe: no network or real database."""
import os, sys, socket, copy, json, asyncio
from pathlib import Path
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
os.environ.update(MONGO_URL="mongodb://127.0.0.1:1", DB_NAME="codex_pr465_fake_only", JWT_SECRET="codex-synthetic-jwt-key-only-20261021", TWILIO_ACCOUNT_SID="ACsynthetic", TWILIO_AUTH_TOKEN="synthetic", TWILIO_MESSAGING_SERVICE_SID="MGsynthetic")
def deny_network(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.bind", "socket.sendto", "subprocess.Popen", "os.system"}:
        raise RuntimeError("probe blocked external IO: " + event)
sys.addaudithook(deny_network)
ROOT = Path("/private/tmp/equinesync-pr465-50ceec4/source")
sys.path.insert(0, str(ROOT / "backend"))
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from core import privileged_session as ps, audit
from core.permissions import require_platform_role
import notifications
class Coll:
    def __init__(self): self.rows=[]
    def match(self, r, q): return all(r.get(k) == v for k,v in q.items())
    async def find_one(self, q, projection=None, **kw):
        return next((copy.deepcopy(r) for r in self.rows if self.match(r,q)), None)
    async def insert_one(self, r): self.rows.append(copy.deepcopy(r)); return SimpleNamespace(acknowledged=True, inserted_id=len(self.rows))
    async def update_one(self,q,u,**kw):
        for r in self.rows:
            if self.match(r,q):
                r.update(copy.deepcopy(u.get("$set",{})))
                for k in u.get("$unset",{}): r.pop(k,None)
                return SimpleNamespace(matched_count=1,modified_count=1,acknowledged=True)
        return SimpleNamespace(matched_count=0,modified_count=0,acknowledged=True)
class DB:
    def __init__(self): self.cols={}
    def __getitem__(self,k): return self.cols.setdefault(k, Coll())
    def __getattr__(self,k): return self[k]
db=DB()
now=datetime.now(timezone.utc)
actor={"id":"synthetic-founder","barn_id":"synthetic-barn","role":"horse_owner","platform_role":"super_admin","mfa_enabled":True,"mfa_enrolled_at":"synthetic-generation","session_version":3}
claims=asyncio.run(ps.open_session(db,actor,amr=["pwd","otp"],now=now))
session=db[ps.COLLECTION].rows[0]
session["step_up_at"]=(now-timedelta(minutes=11)).isoformat()
session["last_activity_at"]=now.isoformat()
effects={"sms":0,"drain":0,"control":0}
async def no_audit(**kwargs): return None
audit.record=no_audit
audit.record_denial=lambda *a,**k:None
ps.touch_activity=lambda *a,**k:None
notifications._sms_send_enabled=lambda:True
notifications._is_sms_configured=lambda:True
class ProviderStub:
    def __init__(self,*a,**k): pass
    async def __aenter__(self): return self
    async def __aexit__(self,*a): return False
    async def post(self,*a,**kw):
        effects["sms"]+=1
        return SimpleNamespace(status_code=201,json=lambda:{"sid":"SMsynthetic","status":"queued"})
notifications.httpx.AsyncClient=ProviderStub
async def drain(db): effects["drain"]+=1; return 1
notifications.drain_once=drain
async def auth(request:Request):
    user=copy.deepcopy(actor)
    payload=claims if request.headers.get("x-probe-bare")!="yes" else {}
    user[ps.VERDICT_KEY]=await ps.evaluate(db,user,payload,request.url.path,method=request.method)
    return user
app=FastAPI()
app.include_router(notifications.build_router(db,auth,include_sms_webhooks=False),prefix="/api")
from fastapi import Depends
@app.post("/api/admin/portal/users/{user_id}/suspend")
async def protected_control(user_id:str,user=Depends(auth)):
    require_platform_role(user)
    effects["control"]+=1
    return {"ok":True}
paths=[
("/api/notifications/sms/proof-send", {"phone_number":"+18165550100"}),
("/api/notifications/drain", {}),
("/api/editor-commands/notification_sms_proof/send", {"request_id":"synthetic-probe-0001","base_version":"new","context":{"subject_id":"synthetic-barn","source_version":"everyday-editor:v1"},"data":{"phone_number":"+18165550100","fresh_confirmed":True}}),
("/api/admin/portal/users/target/suspend", {})
]
out=[]
with TestClient(app) as client:
    for path,body in paths:
        before=copy.deepcopy(effects)
        r=client.post(path,json=body)
        out.append({"case":"11-minute-stepup","path":path,"requires_step_up":ps.requires_step_up("POST",path),"status":r.status_code,"header":r.headers.get(ps.HEADER),"effect_delta":{k:effects[k]-before[k] for k in effects},"body":r.json()})
    for path,body in paths[:2]:
        before=copy.deepcopy(effects)
        r=client.post(path,json=body,headers={"x-probe-bare":"yes"})
        out.append({"case":"bare-session","path":path,"status":r.status_code,"header":r.headers.get(ps.HEADER),"effect_delta":{k:effects[k]-before[k] for k in effects}})
    session["step_up_at"]=datetime.now(timezone.utc).isoformat()
    before=copy.deepcopy(effects)
    r=client.post(paths[0][0],json=paths[0][1])
    out.append({"case":"fresh-stepup","path":paths[0][0],"status":r.status_code,"effect_delta":{k:effects[k]-before[k] for k in effects}})
assert [r["status"] for r in out] == [200,200,200,403,403,403,200], out
assert effects == {"sms":3,"drain":1,"control":0}, effects
print(json.dumps({"head":"50ceec464dcdc3c964f8e5248a7b7500b862c589","cases":out,"total_effects":effects,"network":"all socket connections and subprocesses blocked; provider and drain replaced by counters; no application lifespan; in-memory database"},indent=2))
