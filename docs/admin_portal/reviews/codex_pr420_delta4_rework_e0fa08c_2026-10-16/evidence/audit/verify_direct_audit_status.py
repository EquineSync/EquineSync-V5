import os,sys,json
from types import SimpleNamespace
os.environ['MONGO_URL']='mongodb://127.0.0.1:27017';os.environ['DB_NAME']='codex_review_p01e'
sys.path[:0]=['/tmp/equinesync-pr420-e0fa08c/source/backend','/tmp/equinesync-pr420-e0fa08c/source/backend/tests']
from test_admin_audit_durability_p01e import _db,_app,PA,_FakeStripeOps,_AuditColl,billing,audit,REFUND
results=[]
for state in ['pending','failed','succeeded']:
    store=_AuditColl();audit.db=SimpleNamespace(audit_log=store);audit.reset_health_for_tests()
    stripe=_FakeStripeOps();stripe.refund_status=state
    if state=='succeeded':stripe.omit_fields={'amount'}
    billing.stripe_client=lambda key:stripe;billing.stripe_key_mode=lambda key:'test'
    c=_app(_db(),PA)
    r=c.post(REFUND,json={'operation_id':'audit-status-'+state,'amount_cents':1000,'reason':'synthetic review'})
    row=store.by_action('admin.billing.refund')[0]
    assert r.status_code in (202,409,502) and row['status_code']==r.status_code
    results.append({'provider_state':state,'omitted_fields':list(stripe.omit_fields),'HTTP_status':r.status_code,'response_outcome':r.json()['audit_outcome'],'audit_outcome':row['outcome'],'audit_status_code':row['status_code']})
print(json.dumps(results,indent=2))
