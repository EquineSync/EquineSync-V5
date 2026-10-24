import json, uuid
from pathlib import Path
from test_admin_action_claims_p01e2 import actor, _ticket, _fault, _hdr, _provider, _ledger

RESULTS = Path('/private/tmp/equinesync-pr487-945a5ca/evidence/runtime/probe_results.json')
def save(key,value):
    data=json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    data[key]=value
    RESULTS.write_text(json.dumps(data,indent=2,default=str))

def test_delayed_status_write_must_not_overwrite_a_later_action(actor,monkeypatch):
    db=actor.db
    oid,url=_ticket(db)
    url=url.rsplit('/',1)[0]+'/status'
    state=_fault(monkeypatch,'support_tickets',mode='before')
    key='review-delay-'+uuid.uuid4().hex
    first=actor.client.post(url,headers=_hdr(actor,key),json={'status':'resolved'})
    retry=actor.client.post(url,headers=_hdr(actor,key),json={'status':'resolved'})
    later=actor.client.post(url,headers=_hdr(actor,'review-new-'+uuid.uuid4().hex),json={'status':'in_progress'})
    before=db.support_tickets.find_one({'_id':oid})['status']
    args,kwargs=state['delayed']
    late=db.support_tickets.update_one(*args,**kwargs)
    after=db.support_tickets.find_one({'_id':oid})['status']
    save('delayed_set',{'statuses':[first.status_code,retry.status_code,later.status_code],
        'before_late':before,'after_late':after,'late_matched_count':late.matched_count,'delayed_filter':args[0],
        'retry_action_id':retry.json().get('audit_action_id'),'later_action_id':later.json().get('audit_action_id')})
    assert [first.status_code,retry.status_code,later.status_code]==[503,200,200]
    assert before=='in_progress'
    assert late.matched_count==0 and after=='in_progress', 'a delayed first write reapplied an already completed action'

def test_new_payload_must_not_change_prior_actions_ledger(actor,monkeypatch):
    db=actor.db
    uid,url=_provider(db)
    _fault(monkeypatch,'users',mode='after')
    first=actor.client.put(url,headers=_hdr(actor,'old-'+uuid.uuid4().hex),json={'tier':'pro','reason':'original intent'})
    first_aid=first.json()['detail']['action_id']
    second=actor.client.put(url,headers=_hdr(actor,'new-'+uuid.uuid4().hex),json={'tier':'standard','reason':'different intent'})
    rows=_ledger(db,uid)
    prior=next(r for r in rows if r['audit_action_id']==first_aid)
    intent=db.audit_log.find_one({'metadata.action_id':first_aid,'metadata.phase':'intent'})
    resolution=db.audit_log.find_one({'metadata.action_id':first_aid,'metadata.phase':'resolution'})
    save('sibling_new_payload',{'statuses':[first.status_code,second.status_code],
        'original_intent':intent['metadata'],'original_action_ledger':prior,'resolution':resolution['metadata'] if resolution else None,
        'all_ledgers':rows})
    assert [first.status_code,second.status_code]==[503,200]
    assert prior['new_fee_tier']=='pro' and prior['reason']=='original intent', 'reconciliation wrote the later request payload under the first action id'


def test_completed_suspend_replay_must_not_revoke_new_sessions_after_demotion(actor):
    db=actor.db
    target='review-target-'+uuid.uuid4().hex
    db.users.insert_one({'id':target,'email':'target@example.invalid','role':'horse_owner','role_status':'active','account_status':'active','barn_id':actor.barn})
    url=f'/api/admin/portal/users/{target}/suspend'
    key='suspend-'+uuid.uuid4().hex
    first=actor.client.post(url,headers=_hdr(actor,key))
    assert first.status_code==200,first.text
    db.users.update_one({'id':target},{'$set':{'account_status':'active'}})
    db.refresh_tokens.insert_one({'user_id':target,'token_hash':'synthetic-review-only-'+uuid.uuid4().hex,'revoked_at':None})
    db.users.update_one({'id':actor.uid},{'$set':{'platform_role':'support_admin'}})
    replay=actor.client.post(url,headers=_hdr(actor,key))
    fresh=actor.client.post(url,headers=_hdr(actor,'fresh-'+uuid.uuid4().hex))
    token_row=db.refresh_tokens.find_one({'user_id':target})
    save('suspend_replay',{'first_status':first.status_code,'replay_status':replay.status_code,'replay_body':replay.json(),
        'fresh_status':fresh.status_code,'fresh_body':fresh.json(),'new_session_revoked':token_row.get('revoked_at') is not None,
        'target_status':db.users.find_one({'id':target})['account_status']})
    assert fresh.status_code==403
    assert replay.status_code==403 and token_row.get('revoked_at') is None, 'completed action replay bypassed current authority and revoked a new session'

def test_uncertain_seed_retry_must_not_delete_post_action_data(actor,monkeypatch):
    db=actor.db
    monkeypatch.setenv('ALLOW_SEED_ROUTE','true')
    db.horses.insert_one({'id':'original-horse','name':'Old fixture'})
    # Loss after the last destructive collection has been emptied; prior horse deletion landed.
    _fault(monkeypatch,'barns',mode='after',method='update_one')
    key='seed-review-'+uuid.uuid4().hex
    first=actor.client.post('/api/seed',headers=_hdr(actor,key),json={'confirm':'SEED'})
    assert first.status_code==503,first.text
    assert db.horses.count_documents({})==0
    db.horses.insert_one({'id':'post-reset-horse','name':'New independent fixture'})
    retry=actor.client.post('/api/seed',headers=_hdr(actor,key),json={'confirm':'SEED'})
    survived=db.horses.find_one({'id':'post-reset-horse'}) is not None
    save('seed_retry',{'statuses':[first.status_code,retry.status_code],'survived':survived,
        'action_id':first.json()['detail']['action_id'],'retry_action_id':retry.json().get('audit_action_id')})
    assert survived, 'retry of old reset destroyed a record created after its destructive work had landed'


def test_sibling_scan_must_not_hide_an_uncertain_action_after_twenty_noops(actor,monkeypatch):
    db=actor.db
    uid,url=_provider(db)
    for i in range(20):
        r=actor.client.put(url,headers=_hdr(actor,'noop-'+uuid.uuid4().hex),json={'tier':'standard','reason':'history'})
        assert r.status_code==200 and r.json().get('noop'),r.text
    _fault(monkeypatch,'users',mode='after')
    first=actor.client.put(url,headers=_hdr(actor,'uncertain-'+uuid.uuid4().hex),json={'tier':'pro','reason':'new assignment'})
    assert first.status_code==503,first.text
    aid=first.json()['detail']['action_id']
    again=actor.client.put(url,headers=_hdr(actor,'reconcile-'+uuid.uuid4().hex),json={'tier':'pro','reason':'new assignment'})
    ledger=_ledger(db,uid)
    save('sibling_scan_cap',{'open_history':20,'statuses':[first.status_code,again.status_code],'new_response':again.json(),
        'prior_action_ledger_count':sum(r.get('audit_action_id')==aid for r in ledger),
        'prior_claim_state':db.admin_action_claims.find_one({'action_id':aid})['state']})
    assert len(ledger)==1, 'twenty old noops hid the landed uncertain action from sibling reconciliation'
