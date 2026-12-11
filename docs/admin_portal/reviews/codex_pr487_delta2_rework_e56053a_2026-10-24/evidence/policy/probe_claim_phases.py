"""Synthetic exact-head real runner probes, no providers/lifespan/DB service."""
import asyncio,copy,json,os,sys,types
from datetime import datetime,timedelta,timezone
os.environ['APP_ENV']='test'
sys.path.insert(0,'/private/tmp/equinesync-pr487-e56053a/source/backend')
sys.modules['core.db']=types.SimpleNamespace(db=None)
from core import admin_action_claims as claims,audit
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
class AuditColl:
 def __init__(self):self.rows={}
 async def insert_one(self,doc):
  doc=copy.deepcopy(doc);ident=doc.get('_id',str(len(self.rows)))
  if ident in self.rows:raise DuplicateKeyError('synthetic duplicate')
  self.rows[ident]=doc;return types.SimpleNamespace(acknowledged=True)
async def phase(mode):
 db=types.SimpleNamespace();coll=AuditColl();audit.db=types.SimpleNamespace(audit_log=coll)
 tick=datetime(2026,10,23,10,tzinfo=timezone.utc);claims._now=lambda:tick
 entered=asyncio.Event();resume=asyncio.Event();effects=[];proofs=set();events=[]
 user={'id':'synthetic-operator','platform_role':'super_admin'};request=types.SimpleNamespace(headers={'Idempotency-Key':'same_key_123'},client=None)
 async def call(label):
  async def prepare():return {'planned_by':label,'intent':{'synthetic':True}}
  async def landed(attempt):return attempt.proof_key in proofs
  async def effect(attempt):
   if label=='A':entered.set();await resume.wait()
   if attempt.proof_key in proofs:return False
   effects.append({'label':label,'plan':attempt.plan,'action':attempt.action_id});proofs.add(attempt.proof_key)
   return True
  async def complete(attempt):return {'planned_by':attempt.plan.get('planned_by')}
  try:
   return await claims.run(db,request=request,user=user,action='synthetic_action',resource_type='synthetic',resource_id='row',payload={'unchanged':1},prepare=prepare,effect=effect,complete=complete,receipt=complete,landed=landed if mode=='single_record' else None)
  except HTTPException as ex:return {'status':ex.status_code,'detail':ex.detail}
 a=asyncio.create_task(call('A'));await entered.wait();tick+=timedelta(seconds=121)
 b=await call('B');resume.set();av=await a
 row=next(iter(claims._store(db).rows.values()))
 if mode=='single_record':
  assert len(effects)==1 and effects[0]['label']=='B'
  assert effects[0]['plan']['planned_by']=='A' and row['plan']['planned_by']=='A'
  assert av['audit_action_id']==b['audit_action_id'] and row['state']=='completed'
 else:
  assert b['status']==409 and b['detail']['code']=='admin_action_unresolved'
  assert len(effects)==1 and effects[0]['label']=='A'
 return {'mode':mode,'A':av,'B':b,'effects':effects,'final_state':row['state'],'audit_phases':[r['metadata']['phase'] for r in coll.rows.values()]}
async def main():print(json.dumps([await phase('single_record'),await phase('rederivation')],indent=2))
asyncio.run(main())
