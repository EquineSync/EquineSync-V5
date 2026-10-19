import os,sys,json
from types import SimpleNamespace
from copy import deepcopy
os.environ['MONGO_URL']='mongodb://127.0.0.1:27017'
os.environ['DB_NAME']='codex_review_p01e'
sys.path[:0]=['/tmp/equinesync-pr420-f906789/source/backend','/tmp/equinesync-pr420-f906789/source/backend/tests']
from test_admin_audit_durability_p01e import _db,_app,PA,_FakeStripeOps,_AuditColl,billing,audit,_credit
results=[]
for commit_before_raise in [False,True]:
    db=_db();store=_AuditColl();audit.db=SimpleNamespace(audit_log=store);audit.reset_health_for_tests()
    stripe=_FakeStripeOps();billing.stripe_client=lambda key:stripe;billing.stripe_key_mode=lambda key:'test'
    c=_app(db,PA);op='get-repair-'+str(commit_before_raise).lower();path='/api/admin/billing/operations/'+op
    original=db.admin_operations.update_one;failures=[]
    async def dropping(q,u,*a,**kw):
        summary=u.get('$set',{}).get('audit')
        if isinstance(summary,dict) and summary.get('audit_intent_recorded') is True:
            raise RuntimeError('synthetic final summary write loss')
        if 'audit.audit_action_id' in q and isinstance(summary,dict) and summary.get('audit_outcome_recorded') is True:
            failures.append(deepcopy(q))
            if commit_before_raise:
                await original(q,u,*a,**kw)
            raise RuntimeError('synthetic GET repair response lost')
        return await original(q,u,*a,**kw)
    db.admin_operations.update_one=dropping
    direct=_credit(c,op=op);assert direct.status_code==200 and direct.json()['audit_outcome_recorded'] is True
    assert db.admin_operations.rows[0]['audit']['audit_outcome_recorded'] is None
    got=c.get(path);assert got.status_code==200
    aid=direct.json()['audit_action_id'];assert got.json()['audit']['audit_outcome_recorded'] is True and got.json()['audit']['audit_action_id']==aid
    after_fault=deepcopy(db.admin_operations.rows[0]['audit'])
    assert after_fault['audit_outcome_recorded'] is (True if commit_before_raise else None)
    db.admin_operations.update_one=original
    later=c.get(path);assert later.json()['audit']['audit_outcome_recorded'] is True
    assert db.admin_operations.rows[0]['audit']['audit_outcome_recorded'] is True
    assert len(stripe.create_calls)==1 and len(failures)==1
    results.append({'commit_before_raise':commit_before_raise,'GET_status':got.status_code,'GET_summary':got.json()['audit'],
                    'stored_summary_after_exception':after_fault,'later_GET_summary':later.json()['audit'],
                    'repair_predicate':failures[0],'provider_calls':len(stripe.create_calls)})
print(json.dumps(results,indent=2))
