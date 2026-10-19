"""Current normal-JWT/Mongo controls for the independent malformed-status red.

The original reviewer module and all eleven probes are preserved unchanged in
the review packet. These add current-list and registered-before-claim controls,
plus legitimate pending/declined responses through the actual canonical API.
"""
import pytest
from tests.test_pc05_coverage_safety import api, ctx, command_body


@pytest.mark.parametrize('status',[None,'unknown',{'legacy':'accepted'},'__missing__'])
def test_unresolved_prior_acceptance_status_holds_list_registered_and_direct_without_effect(ctx,status):
    c=ctx;binding=c['agreement']();lesson=c['lesson']();db=c['db']
    query={'id':binding['agreement_id']}
    if status=='__missing__':
        db.trainer_billing_agreements.update_one(query,{'$unset':{'versions.0.status':''}})
    else:
        db.trainer_billing_agreements.update_one(query,{'$set':{'versions.0.status':status}})
    accepted=db.trainer_billing_agreements.find_one(query)['versions'][0]
    assert accepted['accepted_source_hash']==accepted['source_hash'] and accepted['accepted_by']
    before=db.trainer_package_purchases.find_one({'id':c['purchase']})
    rows=c['call']('GET','/lessons')
    assert rows.status_code==200,rows.text
    current=next(row for row in rows.json() if row['id']==lesson['id'])
    assert current['completed'] is False
    assert current['completion_review']['code']=='lesson_coverage_review_required'
    assert set(current['completion_review'])=={'code','message','effect'}
    body=command_body(c,lesson)
    registered=c['call']('POST','/editor-commands/lesson_completion/complete',body)
    assert registered.status_code==409,registered.text
    assert db.registered_editor_command_receipts.count_documents({'request_id':body['request_id']})==0
    direct=c['call']('POST',f"/lessons/{lesson['id']}/complete",{})
    assert direct.status_code==409,direct.text
    assert direct.json()['detail']['code']=='lesson_coverage_review_required'
    assert direct.json()['detail']['effect']=='not_recorded'
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})==before
    assert not db.lessons.find_one({'id':lesson['id']}).get('completed')
    assert db.lesson_training_events.count_documents({'record_id':lesson['id'],'event_type':'lesson.completed'})==0


@pytest.mark.parametrize('state',['pending','declined'])
def test_canonical_pending_or_declined_response_is_not_invented_accepted_coverage(ctx,state):
    c=ctx;binding=c['agreement'](accept=False)
    if state=='declined':
        response=c['call']('POST',f"/billing/trainer-bindings/agreements/{binding['agreement_id']}/respond",
            {'version':binding['version'],'accept':False,'confirmed':True},role='rider')
        assert response.status_code==200,response.text
    version=c['db'].trainer_billing_agreements.find_one({'id':binding['agreement_id']})['versions'][0]
    assert version['status']==state and not version.get('accepted_source_hash')
    lesson=c['lesson']();path=f"/lessons/{lesson['id']}"
    response=c['call']('POST',path+'/complete',{})
    assert response.status_code==200,response.text
    assert c['db'].trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==3
    assert c['call']('POST',path+'/reopen',{}).status_code==200
    assert c['db'].trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4
