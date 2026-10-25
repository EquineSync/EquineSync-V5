import os,sys,json
from types import SimpleNamespace
os.environ['MONGO_URL']='mongodb://127.0.0.1:27017'
os.environ['DB_NAME']='codex_review_p01e'
sys.path[:0]=['/tmp/equinesync-pr420-f906789/source/backend','/tmp/equinesync-pr420-f906789/source/backend/tests']
from test_admin_audit_durability_p01e import _db,_app,PA,_credit,_FakeStripeOps,_AuditColl,billing,audit
results=[]
for drop_all in [False,True]:
    db=_db();store=_AuditColl();audit.db=SimpleNamespace(audit_log=store);audit.reset_health_for_tests()
    stripe=_FakeStripeOps();stripe.lose_reply_on={1}
    billing.stripe_client=lambda key:stripe;billing.stripe_key_mode=lambda key:'test'
    c=_app(db,PA);op='audit-reconcile-all' if drop_all else 'audit-reconcile-later'
    first=_credit(c,op=op);assert first.status_code==502
    original=db.admin_operations.update_one
    counts={'writes':0,'dropped':0}
    async def dropped_summary(q,u,*a,**kw):
        if isinstance(u.get('$set',{}).get('reconcile_audit'),dict) and u['$set']['reconcile_audit'].get('audit_outcome_recorded') is not None:
            counts['writes']+=1
            if drop_all or counts['writes']>=2:
                counts['dropped']+=1
                raise RuntimeError('synthetic operation summary write loss')
        return await original(q,u,*a,**kw)
    db.admin_operations.update_one=dropped_summary
    stripe.committed[0]['amount']=-50
    rec1=c.post('/api/admin/billing/operations/'+op+'/reconcile');assert rec1.json()['reconciled']=='insufficient_evidence'
    stripe.committed[0]['amount']=-1000
    store.fail_on_call={store.calls+2}
    rec2=c.post('/api/admin/billing/operations/'+op+'/reconcile');assert rec2.json()['reconciled']=='succeeded'
    db.admin_operations.update_one=original
    get=c.get('/api/admin/billing/operations/'+op)
    replay=_credit(c,op=op)
    summary={'scenario':'first_matching_outcome_recovered' if drop_all else 'previous_summary_retained',
      'first_reconciliation':{'verdict':rec1.json()['reconciled'],'audit_action_id':rec1.json()['audit_action_id'],'recorded':rec1.json()['audit_outcome_recorded']},
      'final_reconciliation':{'verdict':rec2.json()['reconciled'],'audit_action_id':rec2.json()['audit_action_id'],'recorded':rec2.json()['audit_outcome_recorded']},
      'GET_state':get.json()['state'],'GET_reconcile_audit':get.json()['reconcile_audit'],
      'replay_reconcile_audit':replay.json()['reconcile_audit'],'provider_calls':len(stripe.create_calls),
      'stored_reconciliation_outcomes':[{'id':r['metadata']['action_id'],'result':r['metadata'].get('result'),'outcome':r['outcome']} for r in store.by_action('admin.billing.credit.reconcile')],
      'summary_writes':counts, 'reconcile_audit_history':get.json()['reconcile_audit_history']}
    assert rec2.json()['audit_outcome_recorded'] is False
    assert get.json()['reconcile_audit']['audit_outcome_recorded'] is None
    reads_before=store.reads
    assert c.get('/api/admin/billing/operations/'+op).json()['reconcile_audit']['audit_outcome_recorded'] is None
    assert store.reads==reads_before+1
    assert get.json()['reconcile_audit']['audit_action_id']==rec2.json()['audit_action_id']!=rec1.json()['audit_action_id']
    assert replay.json()['reconcile_audit']==get.json()['reconcile_audit']
    assert [h['audit_action_id'] for h in get.json()['reconcile_audit_history']]==[rec1.json()['audit_action_id']]
    assert get.json()['reconcile_audit_history'][0]['audit_outcome_recorded'] is (None if drop_all else True)
    assert len(stripe.create_calls)==1
    results.append(summary)
print(json.dumps(results,indent=2))
