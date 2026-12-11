"""Actual claims.run/audit, controlled in-memory store; no .env/lifespan/services.
Reproduces same-key KYC-review-style plan ids across expired claim ownership.
"""
import asyncio, copy, json, os, sys, types
from datetime import datetime,timedelta,timezone
from pathlib import Path
os.environ['APP_ENV']='test'
import socket
_real_connect=socket.socket.connect
def guarded(self,addr):
    if isinstance(addr,tuple) and (addr[0] not in ('127.0.0.1','localhost','::1') or addr[1]!=27187):raise RuntimeError('external socket blocked')
    return _real_connect(self,addr)
socket.socket.connect=guarded
sys.path.insert(0,'/private/tmp/equinesync-pr487-945a5ca/source/backend')
sys.modules['core.db']=types.SimpleNamespace(db=None)
from core import admin_action_claims as claims, audit
from pymongo.errors import DuplicateKeyError
class AuditColl:
    def __init__(self):self.rows={}
    async def insert_one(self,doc):
        doc=copy.deepcopy(doc); ident=doc.get('_id',str(len(self.rows)))
        if ident in self.rows:raise DuplicateKeyError('synthetic duplicate')
        self.rows[ident]=doc;return types.SimpleNamespace(acknowledged=True)
async def main():
    from motor.motor_asyncio import AsyncIOMotorClient
    client=AsyncIOMotorClient('mongodb://127.0.0.1:27187'); db=client['codex_pr487_claim_race']
    await client.drop_database(db.name)
    audit.db=db
    tick=datetime(2026,10,23,10,tzinfo=timezone.utc);claims._now=lambda:tick
    prepared_a=asyncio.Event();resume_a=asyncio.Event();entered_b=asyncio.Event();resume_b=asyncio.Event()
    user={'id':'synthetic-operator','role':'admin','platform_role':'super_admin'}
    request=types.SimpleNamespace(headers={'Idempotency-Key':'same_key_123'},client=None)
    effect_rows={};events=[]
    async def invoke(label):
        async def prepare():
            plan={'review_id':'review_'+label,'intent':{'label':label}}
            events.append([label,'prepared',plan['review_id']])
            if label=='A':prepared_a.set();await resume_a.wait()
            return plan
        async def landed(attempt):return attempt.plan.get('review_id') in effect_rows
        async def effect(attempt):
            if label=='B':entered_b.set();await resume_b.wait()
            ident=attempt.plan['review_id']
            await claims.insert_once(db.review_rows,{'_id':ident,'action_id':attempt.action_id,'label':label})
            effect_rows[ident]={'action_id':attempt.action_id,'label':label}
            events.append([label,'effect',ident]);return True
        async def complete(attempt):
            attempt.note(review_id=attempt.plan['review_id'])
            return {'review_id':attempt.plan['review_id']}
        return await claims.run(db,request=request,user=user,action='admin.billing.kyc.review',resource_type='stripe_connect_account',resource_id='synthetic_acct',payload={'outcome':'cleared','note':'same_payload'},prepare=prepare,effect=effect,complete=complete,landed=landed)
    a=asyncio.create_task(invoke('A'));await prepared_a.wait()
    tick+=timedelta(seconds=claims.LEASE_SECONDS+1)
    b=asyncio.create_task(invoke('B'));await entered_b.wait()
    resume_a.set();ra=await a
    resume_b.set();rb=await b
    store=claims._store(db);row=await store.find_one({})
    output={'A':ra,'B':rb,'stored_claim_plan':row['plan'],'claim_state':row['state'],'effect_rows':effect_rows,'events':events,'audit_rows':[{'action':r['action'],'outcome':r['outcome'],'metadata':r['metadata']} for r in await db.audit_log.find({}).to_list(None)]}
    assert ra['audit_action_id']==rb['audit_action_id']
    assert len(effect_rows)==2
    assert row['plan']['review_id']=='review_B'
    output['mongo_review_rows']=await db.review_rows.find({}).to_list(None)
    print(json.dumps(output,indent=2,default=str))
    await client.drop_database(db.name)
    client.close()
asyncio.run(main())
