import os,sys,json
from types import SimpleNamespace
os.environ['MONGO_URL']='mongodb://127.0.0.1:27017'
os.environ['DB_NAME']='codex_review_p01e'
sys.path[:0]=['/tmp/equinesync-pr420-b7d1026/source/backend','/tmp/equinesync-pr420-b7d1026/source/backend/tests']
from test_admin_audit_durability_p01e import _db,_app,PA,_credit,_FakeStripeOps,_AuditColl,billing,audit
class Store(_AuditColl):
    def __init__(self,fail_outcome):super().__init__();self.fail_outcome=fail_outcome
    async def insert_one(self,row):
        if self.fail_outcome and row['action']=='admin.billing.credit.reconcile':
            raise RuntimeError('synthetic reconciliation outcome write failure')
        return await super().insert_one(row)
results=[]
for fail in [False,True]:
    db=_db();store=Store(fail);audit.db=SimpleNamespace(audit_log=store);audit.reset_health_for_tests()
    stripe=_FakeStripeOps();stripe.lose_reply_on={1}
    billing.stripe_client=lambda key:stripe
    billing.stripe_key_mode=lambda key:'test'
    c=_app(db,PA)
    op='reconcile-audit-fail' if fail else 'reconcile-audit-ok'
    first=_credit(c,op=op)
    response=c.post('/api/admin/billing/operations/'+op+'/reconcile')
    receipt=c.get('/api/admin/billing/operations/'+op)
    replay=_credit(c,op=op)
    rec=response.json(); rows=[r for r in store.rows if r['action']=='admin.billing.credit.reconcile']
    result={'fail_reconciliation_outcome':fail,'first_status':first.status_code,'reconcile_status':response.status_code,
        'reconcile_body':rec,'stored_get_status':receipt.status_code,'stored_get_body':receipt.json(),
        'replay_status':replay.status_code,'replay_body':replay.json(),'provider_calls':len(stripe.create_calls),
        'reconciliation_outcome_rows':len(rows),'audit_health':audit.health()}
    assert first.status_code==502 and response.status_code==200
    assert rec['audit_outcome_recorded'] is None and rec['audit_outcome'] is None
    assert len(rows)==(0 if fail else 1) and len(stripe.create_calls)==1
    results.append(result)
print(json.dumps(results,indent=2))
