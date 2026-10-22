"""Real-Mongo deterministic interleaving of the new P01-D step-up handler.
Synthetic rows only; no network outside localhost or provider calls.
The barrier pauses only AFTER each independent Mongo read has completed,
representing two concurrent requests both reading before either writes.
"""
import asyncio, copy, json, os, sys, uuid
from pathlib import Path
from datetime import datetime, timezone, timedelta
ROOT=Path('/tmp/equinesync-pr465-bddc715/source')
sys.path[:0]=[str(ROOT/'backend'),str(ROOT/'backend/tests')]
os.environ.update(APP_ENV='test', JWT_SECRET='equinesync-test-jwt-secret-not-for-production-use',MONGO_URL='mongodb://127.0.0.1:27017',DB_NAME='equinesync_test_pr465_auth_race_unused',RATE_LIMIT_ENABLED='false',SCHEDULER_ENABLED='false')
from motor.motor_asyncio import AsyncIOMotorClient
from starlette.requests import Request
from core import privileged_session as ps, mfa
from routes import auth

class UsersWithReadBarrier:
    def __init__(self, coll): self.coll=coll; self.waiting=0; self.gate=asyncio.Event(); self.enabled=True
    def __getattr__(self,k): return getattr(self.coll,k)
    async def find_one(self,*args,**kwargs):
        row=await self.coll.find_one(*args,**kwargs)
        if self.enabled:
            self.waiting+=1
            if self.waiting==2: self.gate.set()
            await asyncio.wait_for(self.gate.wait(),5)
        return row
class DB:
    def __init__(self, real): self.real=real; self.users=UsersWithReadBarrier(real.users)
    def __getattr__(self,k): return getattr(self.real,k)
    def __getitem__(self,k): return self.users if k=='users' else self.real[k]

async def one_case(db, same):
    await db.users.delete_many({}); await db[ps.COLLECTION].delete_many({})
    codes, hashes=mfa.new_recovery_codes()
    user={'id':'synthetic-operator','role':'horse_owner','platform_role':'super_admin','mfa_enabled':True,'mfa_secret':mfa.generate_secret(),'mfa_recovery_hashes':hashes}
    await db.users.insert_one(copy.deepcopy(user))
    now=datetime.now(timezone.utc)
    sessions=[await ps.open_session(db,user,amr=['pwd','otp'],now=now-timedelta(minutes=11)) for _ in range(2)]
    users=[]
    for session in sessions:
        u=copy.deepcopy(user); u[ps.VERDICT_KEY]=await ps.evaluate(db,u,session,'/api/auth/mfa/step-up',now=now); assert u[ps.VERDICT_KEY]['ok']; users.append(u)
    wrapped=DB(db)
    route=next(r for r in auth.build_router(wrapped).routes if r.path=='/auth/mfa/step-up')
    request=Request({'type':'http','method':'POST','path':'/api/auth/mfa/step-up','headers':[],'client':('127.0.0.1',1234),'scheme':'http','server':('local',80),'query_string':b''})
    selected=[codes[0], codes[0] if same else codes[1]]
    responses=await asyncio.gather(*(route.endpoint(body=auth.MfaCodeBody(code=selected[i]),request=request,user=users[i]) for i in range(2)))
    stored=await db.users.find_one({'id':user['id']})
    result={'case':'same_code_two_sessions' if same else 'distinct_codes_resurrection','both_handlers_verified':all(r['verified'] for r in responses),'both_used_recovery':all(r['recovery_code_used'] for r in responses),'recovery_codes_left':len(stored['mfa_recovery_hashes']), 'two_session_stepups_advanced':await db[ps.COLLECTION].count_documents({'user_id':user['id'],'step_up_at':{'$gt':(now-timedelta(seconds=1)).isoformat()}})==2}
    if not same:
        resurrected=next(c for c in selected if mfa.hash_recovery(c) in stored['mfa_recovery_hashes'])
        wrapped.users.enabled=False
        # Evaluate again, rather than reusing the request's already-mutated verdict.
        u=copy.deepcopy(user);u[ps.VERDICT_KEY]=await ps.evaluate(db,u,sessions[0],'/api/auth/mfa/step-up')
        third=await route.endpoint(body=auth.MfaCodeBody(code=resurrected),request=request,user=u)
        result['previously_successful_code_reused_successfully']=third['verified'] and third['recovery_code_used']
        result['expected_remaining_after_two_distinct_single_use_codes']=6
    return result

async def main():
    client=AsyncIOMotorClient('mongodb://127.0.0.1:27017',serverSelectionTimeoutMS=3000)
    name='equinesync_test_pr465_auth_'+uuid.uuid4().hex
    db=client[name]
    async def no_audit(**kwargs): pass
    prior=auth.audit.record;auth.audit.record=no_audit
    try:
        out={'source_head':'bddc7152bed8bed366f8c913bcb69f187ee8b1b2','database':'local disposable synthetic MongoDB','audit_stub':'no-op audit writer only; actual endpoint and session evaluator execute','results':[await one_case(db,True),await one_case(db,False)]}
        print(json.dumps(out,indent=2))
    finally:
        auth.audit.record=prior
        await client.drop_database(name);client.close()

asyncio.run(main())
