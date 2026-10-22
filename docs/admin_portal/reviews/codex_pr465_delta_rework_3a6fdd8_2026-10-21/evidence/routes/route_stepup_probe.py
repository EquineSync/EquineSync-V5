"""PR465 3a6fdd8 independent in-memory route probe: no network or real database."""
import os, sys, socket, copy, json, asyncio
from pathlib import Path
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
os.environ.update(MONGO_URL="mongodb://127.0.0.1:1", DB_NAME="codex_pr465_fake_only", JWT_SECRET="codex-synthetic-jwt-key-only-20261021", TWILIO_ACCOUNT_SID="ACsynthetic", TWILIO_AUTH_TOKEN="synthetic", TWILIO_MESSAGING_SERVICE_SID="MGsynthetic")
network_attempts=[]
def deny_network(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.bind", "socket.sendto", "subprocess.Popen", "os.system"}:
        network_attempts.append(event)
        raise RuntimeError("probe blocked external IO: " + event)
sys.addaudithook(deny_network)
ROOT = Path("/private/tmp/equinesync-pr465-3a6fdd8/source")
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
assert [r["status"] for r in out] == [403,403,403,403,403,403,200], out
assert [r["header"] for r in out[:4]] == ["step_up_required"]*4
assert all(not any(r["effect_delta"].values()) for r in out[:6])
assert len(db.sms_delivery_events.rows)==1
assert effects == {"sms":1,"drain":0,"control":0}, effects

# Additional coverage: bare alias, fresh drain and alias, and direct shared-handler
# calls evaluated on an unlisted path to separate handler enforcement from matching.
extra=[]
with TestClient(app) as client:
    for path,body in paths[2:3]:
        before=copy.deepcopy(effects)
        r=client.post(path,json=body,headers={"x-probe-bare":"yes"})
        assert r.status_code==403 and r.headers.get(ps.HEADER)=="no_session",r.text
        assert effects==before
        extra.append({"case":"bare-alias","path":path,"status":r.status_code,"header":r.headers.get(ps.HEADER)})
    for path,body in paths[1:3]:
        before=copy.deepcopy(effects)
        r=client.post(path,json=body)
        assert r.status_code==200,r.text
        delta={k:effects[k]-before[k] for k in effects}
        assert sum(delta.values())==1,delta
        extra.append({"case":"fresh-stepup","path":path,"status":r.status_code,"effect_delta":delta})

async def direct_stale():
    from fastapi import HTTPException
    user=copy.deepcopy(actor)
    session["step_up_at"]=(datetime.now(timezone.utc)-timedelta(minutes=11)).isoformat()
    user[ps.VERDICT_KEY]=await ps.evaluate(db,user,claims,"/api/unlisted/shared-caller",method="POST")
    assert user[ps.VERDICT_KEY]["ok"] and not user[ps.VERDICT_KEY]["step_up_needed"]
    for path in ("/api/notifications/sms/proof-send","/api/notifications/drain"):
        endpoint=next(r.endpoint for r in app.routes if getattr(r,"path",None)==path)
        before=copy.deepcopy(effects)
        try:
            if path.endswith("proof-send"):
                await endpoint(notifications.SmsProofSendIn(phone_number="+18165550100"),user=user)
            else:
                await endpoint(user=user)
        except HTTPException as exc:
            assert exc.status_code==403 and exc.headers[ps.HEADER]=="step_up_required"
            extra.append({"case":"direct-handler-unlisted-caller","path":path,"status":exc.status_code,"header":exc.headers[ps.HEADER]})
        else:
            raise AssertionError("direct shared call passed stale stepup")
        assert effects==before
asyncio.run(direct_stale())

# The named self-device exception continues to accept a stale step-up, while
# refusing a bare session and never selecting another user's token.
effects["push"]=0
class PushProvider(ProviderStub):
    async def post(self,url,**kwargs):
        assert url==notifications.EXPO_PUSH_SEND_URL
        assert kwargs["json"]["to"]=="ExponentPushToken[synthetic-own]"
        effects["push"]+=1
        return SimpleNamespace(status_code=200,headers={"content-type":"application/json"},json=lambda:{"data":{"status":"ok","id":"synthetic-ticket"}})
notifications.httpx.AsyncClient=PushProvider
db[notifications.PUSH_TOKEN_COLLECTION].rows.extend([
    {"user_id":"another-user","enabled":True,"provider":"expo","expo_push_token":"ExponentPushToken[synthetic-other]","token_hash":"other"},
    {"user_id":actor["id"],"enabled":True,"provider":"expo","expo_push_token":"ExponentPushToken[synthetic-own]","token_hash":"own"},
])
with TestClient(app) as client:
    path="/api/notifications/push-proof/send-me"
    assert not ps.requires_step_up("POST",path)
    r=client.post(path,headers={"x-probe-bare":"yes"})
    assert r.status_code==403 and r.headers.get(ps.HEADER)=="no_session",r.text
    assert effects["push"]==0
    extra.append({"case":"bare-self-push","path":path,"status":r.status_code,"header":r.headers.get(ps.HEADER)})
    r=client.post(path)
    assert r.status_code==200,r.text
    assert effects["push"]==1
    extra.append({"case":"stale-self-push-exception","path":path,"status":r.status_code,"effect_delta":{"push":1}})
assert not network_attempts,network_attempts
print(json.dumps({"head":"3a6fdd83db6c1dc2705bbb929cb3451a2e45c82a","original_seven_cases":out,"additional_cases":extra,"total_cases":len(out)+len(extra),"total_effects":effects,"network_process_attempts":network_attempts,"limits":"real routes and epoch/privileged-session helpers; in-memory DB and synthetic authenticated actor dependency; no application lifespan, real DB, actual login or provider call"},indent=2))
