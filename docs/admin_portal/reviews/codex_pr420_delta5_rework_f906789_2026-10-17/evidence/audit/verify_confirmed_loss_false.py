import os,sys,json
from types import SimpleNamespace
os.environ['MONGO_URL']='mongodb://127.0.0.1:27017'
os.environ['DB_NAME']='codex_review_p01e'
sys.path[:0]=['/tmp/equinesync-pr420-f906789/source/backend','/tmp/equinesync-pr420-f906789/source/backend/tests']
from test_admin_audit_durability_p01e import _db,_app,PA,_FakeStripeOps,_AuditColl,billing,audit,_credit
results=[]
for kind in ['attempt','reconcile']:
    db=_db(); store=_AuditColl(); audit.db=SimpleNamespace(audit_log=store); audit.reset_health_for_tests()
    stripe=_FakeStripeOps(); billing.stripe_client=lambda key:stripe; billing.stripe_key_mode=lambda key:'test'
    c=_app(db,PA);op='confirmed-loss-'+kind;path='/api/admin/billing/operations/'+op
    field='audit' if kind=='attempt' else 'reconcile_audit'
    if kind=='reconcile':
        stripe.lose_reply_on={1};assert _credit(c,op=op).status_code==502
        c.get(path) # settle the original attempt's acknowledged uncertain outcome separately
    store.fail_on_call={store.calls+2}
    direct=_credit(c,op=op) if kind=='attempt' else c.post(path+'/reconcile')
    assert direct.status_code==200 and direct.json()['audit_outcome_recorded'] is False
    aid=direct.json()['audit_action_id']; reads=store.reads
    gets=[c.get(path).json() for _ in range(2)];rp=_credit(c,op=op).json()
    assert all(r[field]['audit_outcome_recorded'] is False and r[field]['audit_action_id']==aid for r in gets+[rp])
    assert store.reads==reads and rp['replayed'] is True
    assert len(stripe.create_calls)==1
    results.append({'case':kind,'direct_summary':{k:v for k,v in direct.json().items() if k.startswith('audit_')},
                    'GET_summary':gets[-1][field],'replay_summary':rp[field],'extra_audit_reads':store.reads-reads,
                    'provider_calls':len(stripe.create_calls)})
print(json.dumps(results,indent=2))
