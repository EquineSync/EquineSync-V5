"""Normal-auth real-Mongo ordinary creation versus canonical delivery boundary.

The old four diagnostic requests are preserved as new rejection expectations;
the immutable diagnostic source/logs remain separate and unchanged.
"""
from uuid import uuid4
import secrets
import bcrypt
import pytest
from pydantic import TypeAdapter, ValidationError
from tests.test_pc05_coverage_safety import api, ctx, command_body


def request(c,client,mode,value='omitted',role='trainer'):
    body={'rider_id':c['rider'],'trainer_id':c['trainer'],'start_time':c['now'].isoformat(),
        'duration_min':45,'focus':'SYNTHETIC current creation diagnostic'}
    if value!='omitted':body['completed']=value
    headers={**c['headers'][role]};rid='create-boundary-'+uuid4().hex
    if mode=='quickadd':headers['X-Editor-Request-ID']=rid
    return client.post('/api/lessons',headers=headers,json=body),body,headers,rid


@pytest.mark.parametrize('mode',['raw','quickadd'])
@pytest.mark.parametrize('ready',[False,True])
def test_old_four_completed_create_requests_rejected_before_insert_or_claim(ctx,api,monkeypatch,mode,ready):
    c=ctx;client,db=api
    monkeypatch.setenv('LESSON_COVERAGE_WRITERS_READY','true' if ready else 'false')
    c['agreement']()  # Same accepted potential-contract fixture as the old4.
    before=db.trainer_package_purchases.find_one({'id':c['purchase']})
    response,body,headers,rid=request(c,client,mode,True)
    assert response.status_code==422,response.text
    # The assembled route returns the standard body-validation envelope for
    # both calls. Bind rejection to this exact field, not a generic wrapper
    # code that could describe an unrelated validation failure.
    detail=response.json()['detail']
    assert isinstance(detail,list)
    assert any(item.get('loc')==['body','completed'] and 'Mark complete' in item.get('msg','') for item in detail)
    # A Quick Add attempt also says it was refused before its receipt claim.
    assert response.json().get('code')==('quick_add_rejected' if mode=='quickadd' else None)
    assert db.lessons.count_documents({'rider_id':c['rider']})==0
    assert db.quick_add_command_receipts.count_documents({'request_id':rid})==0
    assert db.registered_editor_command_receipts.count_documents({})==0
    assert db.lesson_training_events.count_documents({})==0
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})==before
    # A repeated rejected creation cannot become a hidden pending command.
    assert client.post('/api/lessons',headers=headers,json=body).status_code==422
    assert db.quick_add_command_receipts.count_documents({'request_id':rid})==0
    assert db.lessons.count_documents({'rider_id':c['rider']})==0


@pytest.mark.parametrize('mode',['raw','quickadd'])
@pytest.mark.parametrize('value',[False,'omitted'])
def test_scheduled_creation_then_registered_completion_and_exact_restore(ctx,api,mode,value):
    c=ctx;client,db=api
    response,body,headers,rid=request(c,client,mode,value)
    assert response.status_code==200,response.text
    lesson=response.json();lid=lesson['id']
    assert lesson['completed'] is False and not lesson.get('completed_at')
    assert db.lesson_training_events.count_documents({'record_id':lid})==0
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4
    if mode=='quickadd':
        receipt=c['call']('GET','/quick-add-receipts/quick_add_lesson/'+rid)
        assert receipt.status_code==200 and receipt.json()['state']=='completed'
        assert client.post('/api/lessons',headers=headers,json=body).json()['id']==lid
    complete=command_body(c,lesson)
    completed=c['call']('POST','/editor-commands/lesson_completion/complete',complete)
    assert completed.status_code==200 and completed.json()['state']=='completed',completed.text
    assert c['call']('POST','/editor-commands/lesson_completion/complete',complete).json()['state']=='completed'
    saved=db.lessons.find_one({'id':lid})
    assert saved['completed'] is True and saved['completed_at'] and saved['completed_by_user_id']==c['trainer']
    assert saved['package_credit_event_id'] and saved['editor_proofs']
    assert db.lesson_training_events.count_documents({'record_id':lid,'event_type':'lesson.completed'})==1
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==3
    undo=command_body(c,saved,'reopen')
    reopened=c['call']('POST','/editor-commands/lesson_completion/reopen',undo)
    assert reopened.status_code==200 and reopened.json()['state']=='completed',reopened.text
    assert c['call']('POST','/editor-commands/lesson_completion/reopen',undo).json()['state']=='completed'
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4
    assert db.lesson_training_events.count_documents({'record_id':lid,'event_type':'lesson.reopened'})==1


@pytest.mark.parametrize('mode',['raw','quickadd'])
@pytest.mark.parametrize('value',[1,'true',0,'false'])
def test_actual_boolean_aliases_preserve_false_and_reject_true_before_claim(ctx,api,mode,value):
    c=ctx;client,db=api
    baseline=TypeAdapter(bool).validate_python(value)
    response,body,headers,rid=request(c,client,mode,value)
    if baseline is True:
        assert response.status_code==422,response.text
        assert db.lessons.count_documents({'rider_id':c['rider']})==0
        assert db.quick_add_command_receipts.count_documents({'request_id':rid})==0
    else:
        assert response.status_code==200,response.text
        assert db.lessons.find_one({'id':response.json()['id']})['completed'] is False
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4
    assert db.lesson_training_events.count_documents({})==0


@pytest.mark.parametrize('value',[False,0,0.0,'false','False','0','off','no',b'false'])
def test_false_model_coercions_retain_existing_boolean_contract(value):
    from routes.operations import LessonIn
    assert TypeAdapter(bool).validate_python(value) is False
    row=LessonIn(rider_id='synthetic',start_time='2026-10-19T14:00:00+00:00',completed=value)
    assert row.completed is False


@pytest.mark.parametrize('value',[True,1,1.0,'true','True','1','on','yes',b'true'])
def test_true_model_coercions_cannot_manufacture_delivery(value):
    from routes.operations import LessonIn
    assert TypeAdapter(bool).validate_python(value) is True
    with pytest.raises(ValidationError,match='Mark complete'):
        LessonIn(rider_id='synthetic',start_time='2026-10-19T14:00:00+00:00',completed=value)


@pytest.mark.parametrize('value',[None,[],{},'unknown',2,-1,.5])
def test_preexisting_invalid_boolean_inputs_remain_invalid(value):
    from routes.operations import LessonIn
    with pytest.raises(ValidationError):TypeAdapter(bool).validate_python(value)
    with pytest.raises(ValidationError):LessonIn(rider_id='synthetic',start_time='2026-10-19T14:00:00+00:00',completed=value)


@pytest.mark.parametrize('mode',['raw','quickadd'])
@pytest.mark.parametrize('role',['rider','provider','wrong_barn'])
def test_denied_roles_and_context_remain_denied_without_claim(ctx,api,mode,role):
    c=ctx;client,db=api;key=role
    if role=='provider':
        uid='create-provider-'+uuid4().hex;password=secrets.token_urlsafe(24)
        db.users.insert_one({'id':uid,'email':uid+'@example.invalid','role':'service_provider','barn_id':c['barn'],
            'minor_status':'adult','email_verified':True,'account_status':'active','role_status':'active','status':'active',
            'password_hash':bcrypt.hashpw(password.encode(),bcrypt.gensalt()).decode()})
        login=client.post('/api/auth/login',json={'email':uid+'@example.invalid','password':password});assert login.status_code==200
        c['headers']['provider']={'Authorization':'Bearer '+login.json()['token'],'X-Active-Barn':c['barn']}
    if role=='wrong_barn':
        key='trainer';c['headers']['trainer']['X-Active-Barn']='unrelated-create-barn'
    response,_,_,rid=request(c,client,mode,True,key)
    assert response.status_code==403,response.text
    assert db.lessons.count_documents({})==0 and db.quick_add_command_receipts.count_documents({'request_id':rid})==0


def test_existing_legacy_completed_history_is_not_rewritten_by_creation_guard(ctx):
    c=ctx;lesson=c['lesson']();db=c['db']
    # Explicit historical-state fixture only; this is no new product exception.
    db.lessons.update_one({'id':lesson['id']},{'$set':{'completed':True,'legacy_source_observation':'synthetic historical flag'}})
    before=db.lessons.find_one({'id':lesson['id']})
    assert c['call']('GET','/lessons').status_code==200
    mine=c['call']('GET','/my-lessons',role='rider');assert mine.status_code==200
    assert db.lessons.find_one({'id':lesson['id']})==before
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4
    assert db.lesson_training_events.count_documents({'record_id':lesson['id']})==0
