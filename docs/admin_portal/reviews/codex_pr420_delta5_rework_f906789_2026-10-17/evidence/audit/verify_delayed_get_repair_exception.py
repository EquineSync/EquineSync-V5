import os,sys,json,asyncio
from types import SimpleNamespace
import httpx
os.environ['MONGO_URL']='mongodb://127.0.0.1:27017';os.environ['DB_NAME']='codex_review_p01e'
sys.path[:0]=['/tmp/equinesync-pr420-f906789/source/backend','/tmp/equinesync-pr420-f906789/source/backend/tests']
from test_admin_audit_durability_p01e import _db,_app,PA,_credit,_FakeStripeOps,_AuditColl,billing,audit
async def main():
 db=_db();store=_AuditColl();audit.db=SimpleNamespace(audit_log=store);audit.reset_health_for_tests()
 stripe=_FakeStripeOps();stripe.lose_reply_on={1}
 billing.stripe_client=lambda key:stripe;billing.stripe_key_mode=lambda key:'test'
 app=_app(db,PA).app;op='stale-audit-get';path='/api/admin/billing/operations/'+op
 original=db.admin_operations.update_one;dropped=[]
 async def drop_first(q,u,*a,**kw):
  if isinstance(u.get('$set',{}).get('reconcile_audit'),dict) and u['$set']['reconcile_audit'].get('audit_outcome_recorded') is not None and not dropped:
   dropped.append(True);raise RuntimeError('first summary write loss')
  return await original(q,u,*a,**kw)
 db.admin_operations.update_one=drop_first
 async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
  assert (await c.post('/api/admin/billing/subscriptions/sub_x/credit',json={'operation_id':op,'amount_cents':1000,'reason':'synthetic'})).status_code==502
  stripe.committed[0]['amount']=-50
  rec1=await c.post(path+'/reconcile');assert rec1.json()['reconciled']=='insufficient_evidence'
  gate=asyncio.Event();release=asyncio.Event();original_lookup=audit.outcome_status
  async def delay_old_result(action_id,_db=None):
   result=await original_lookup(action_id,_db=_db)
   if action_id==rec1.json()['audit_action_id']:
    gate.set();await release.wait()
   return result
  audit.outcome_status=delay_old_result
  reading=asyncio.create_task(c.get(path));await asyncio.wait_for(gate.wait(),3)
  stripe.committed[0]['amount']=-1000;store.fail_on_call={store.calls+2}
  rec2=await c.post(path+'/reconcile')
  before=dict(db.admin_operations.rows[0]['reconcile_audit'])
  assert before['audit_outcome_recorded'] is False and before['audit_action_id']==rec2.json()['audit_action_id']
  async def fail_repair(q,u,*a,**kw):
   if q.get('reconcile_audit.audit_action_id')==rec1.json()['audit_action_id']:
    raise RuntimeError('synthetic lost stale-repair write response')
   return await original(q,u,*a,**kw)
  db.admin_operations.update_one=fail_repair
  release.set();read=await reading
  after=db.admin_operations.rows[0]['reconcile_audit']
  assert after['audit_outcome_recorded'] is False and after['audit_action_id']==rec2.json()['audit_action_id']
  assert read.json()['reconcile_audit']['audit_action_id']==rec1.json()['audit_action_id']
  assert read.json()['reconcile_audit']['audit_outcome_recorded'] is True
  assert read.json()['state']=='uncertain'
  followup=await c.get(path)
  assert followup.json()['reconcile_audit']==after
  print(json.dumps({'old_reconciliation_id':rec1.json()['audit_action_id'],'latest_reconciliation_id':rec2.json()['audit_action_id'],'before_delayed_GET_write':before,'after_delayed_GET_write':after,'GET_result':read.json()['reconcile_audit'],'GET_snapshot_state':read.json()['state'],'next_GET_result':followup.json()['reconcile_audit'],'operation_state':db.admin_operations.rows[0]['state'],'provider_calls':len(stripe.create_calls),'reconcile_audit_history':read.json()['reconcile_audit_history']},indent=2))
asyncio.run(main())
