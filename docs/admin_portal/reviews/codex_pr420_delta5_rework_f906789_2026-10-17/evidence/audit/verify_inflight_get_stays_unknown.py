import os, sys, json, asyncio
from copy import deepcopy
from types import SimpleNamespace
import httpx
os.environ['MONGO_URL']='mongodb://127.0.0.1:27017'
os.environ['DB_NAME']='codex_review_p01e'
sys.path[:0]=['/tmp/equinesync-pr420-f906789/source/backend','/tmp/equinesync-pr420-f906789/source/backend/tests']
from test_admin_audit_durability_p01e import _db,_app,PA,_FakeStripeOps,_AuditColl,billing,audit,CREDIT

async def case(kind):
    db=_db(); store=_AuditColl(); audit.db=SimpleNamespace(audit_log=store); audit.reset_health_for_tests()
    stripe=_FakeStripeOps(); billing.stripe_client=lambda key:stripe; billing.stripe_key_mode=lambda key:'test'
    op='inflight-get-'+kind; path='/api/admin/billing/operations/'+op
    field='audit' if kind=='attempt' else 'reconcile_audit'
    action='admin.billing.credit'+('' if kind=='attempt' else '.reconcile')
    entered=asyncio.Event(); release=asyncio.Event()
    insert_original=store.insert_one; update_original=db.admin_operations.update_one
    captures=[]; dropped=[]
    async def paused_outcome(doc):
        if doc.get('action')==action and doc.get('metadata',{}).get('phase')=='outcome':
            captures.append(doc['metadata']['action_id']); entered.set(); await release.wait()
        return await insert_original(doc)
    async def drop_final_summary(q,u,*a,**kw):
        summary=u.get('$set',{}).get(field)
        if isinstance(summary,dict) and summary.get('audit_intent_recorded') is True:
            dropped.append(deepcopy(summary)); raise RuntimeError('synthetic final audit summary write loss')
        return await update_original(q,u,*a,**kw)
    store.insert_one=paused_outcome
    db.admin_operations.update_one=drop_final_summary
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(db,PA).app,raise_app_exceptions=False),base_url='http://test') as c:
        payload={'operation_id':op,'amount_cents':1000,'reason':'synthetic review'}
        if kind=='reconcile':
            stripe.lose_reply_on={1}
            first=await c.post(CREDIT,json=payload); assert first.status_code==502, first.text
            pending=asyncio.create_task(c.post(path+'/reconcile'))
        else:
            pending=asyncio.create_task(c.post(CREDIT,json=payload))
        await asyncio.wait_for(entered.wait(),5)
        before=deepcopy(db.admin_operations.rows[0]); aid=captures[0]
        assert before[field]['audit_action_id']==aid and before[field]['audit_outcome_recorded'] is None
        early=await c.get(path); assert early.status_code==200,early.text
        assert early.json()[field]['audit_outcome_recorded'] is None
        assert db.admin_operations.rows[0][field]['audit_outcome_recorded'] is None
        release.set(); response=await pending
        assert response.status_code==200 and response.json()['audit_outcome_recorded'] is True,response.text
        assert any(r['metadata'].get('action_id')==aid and r['metadata'].get('phase')=='outcome' for r in store.rows)
        reads_before=store.reads
        gets=[(await c.get(path)).json() for _ in range(2)]
        assert all(r[field]['audit_action_id']==aid and r[field]['audit_outcome_recorded'] is True for r in gets)
        assert store.reads==reads_before+1
        replay=(await c.post(CREDIT,json=payload)).json()
        assert replay['replayed'] is True and replay[field]['audit_outcome_recorded'] is True
        assert len(stripe.create_calls)==1 and len(dropped)==1
        return {'scenario':kind,'paused_before_outcome_insert_state':before['state'],'declared_summary':before[field],
                'early_GET_summary':early.json()[field], 'direct_response_recorded':response.json()['audit_outcome_recorded'],
                'outcome_row_confirmed_in_store':True,'final_summary_write_dropped':dropped[0],
                'later_GET_summaries':[r[field] for r in gets], 'later_GET_audit_reads':store.reads-reads_before,
                'replay_summary':replay[field], 'stored_state':db.admin_operations.rows[0]['state'],
                'provider_calls':len(stripe.create_calls)}

async def main():
    print(json.dumps([await case('attempt'),await case('reconcile')],indent=2))
asyncio.run(main())
