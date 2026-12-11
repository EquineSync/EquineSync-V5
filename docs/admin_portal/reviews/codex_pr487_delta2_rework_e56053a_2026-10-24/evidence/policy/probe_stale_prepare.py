"""Actual claims.run/audit, controlled in-memory store; no .env/lifespan/services.
Regresses previously reproduced same-key KYC-review-style plan ids across expired claim ownership.
"""
import asyncio, copy, json, os, sys, types
from datetime import datetime,timedelta,timezone
from pathlib import Path
os.environ['APP_ENV']='test'
sys.path.insert(0,'/private/tmp/equinesync-pr487-e56053a/source/backend')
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
    db=types.SimpleNamespace(); coll=AuditColl();audit.db=types.SimpleNamespace(audit_log=coll)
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
            effect_rows.setdefault(ident,{'action_id':attempt.action_id,'label':label})
            events.append([label,'effect',ident]);return True
        async def complete(attempt):
            attempt.note(review_id=attempt.plan['review_id'])
            return {'review_id':attempt.plan['review_id']}
        return await claims.run(db,request=request,user=user,action='admin.billing.kyc.review',resource_type='stripe_connect_account',resource_id='synthetic_acct',payload={'outcome':'cleared','note':'same_payload'},prepare=prepare,effect=effect,complete=complete,receipt=complete,landed=landed)
    a=asyncio.create_task(invoke('A'));await prepared_a.wait()
    tick+=timedelta(seconds=claims.LEASE_SECONDS+1)
    b=asyncio.create_task(invoke('B'));await entered_b.wait()
    resume_a.set()
    try:ra=await a
    except Exception as exc:ra={'status':getattr(exc,'status_code',None),'detail':getattr(exc,'detail',str(exc))}
    resume_b.set();rb=await b
    store=claims._store(db);row=next(iter(store.rows.values()))
    output={'A':ra,'B':rb,'stored_claim_plan':row['plan'],'claim_state':row['state'],'effect_rows':effect_rows,'events':events,'audit_rows':[{'action':r['action'],'outcome':r['outcome'],'metadata':r['metadata']} for r in coll.rows.values()]}
    assert ra['status']==409 and ra['detail']['code']=='admin_action_in_progress'
    assert len(effect_rows)==1 and effect_rows['review_B']['label']=='B'
    assert row['plan']['review_id']=='review_B'
    print(json.dumps(output,indent=2))
asyncio.run(main())
