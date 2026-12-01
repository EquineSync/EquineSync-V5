"""Normal assembled authentication + dedicated loopback Mongo PC05 diagnostics.

Run with the separately retained no-provider runner. Synthetic package settled
status is test data, never provider/payment acceptance evidence.
"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import os
import secrets
import bcrypt
import pytest

@pytest.fixture
def api(app_client,app_database):
    import server
    assert not server.app.dependency_overrides
    return app_client,app_database

@pytest.fixture
def ctx(api,isolated_app_database,monkeypatch):
    # One isolated assembled source has exactly the inventoried current writers.
    # This synthetic operator declaration is not production/fleet evidence.
    monkeypatch.setenv('LESSON_COVERAGE_WRITERS_READY','true')
    client,db=api
    key='pc05-'+uuid4().hex[:12]
    barn=key+'-barn';trainer=key+'-trainer';payer=key+'-payer';rider=key+'-rider'
    db.barns.insert_one({'id':barn,'status':'active'})
    headers={}
    for uid,role in ((trainer,'trainer'),(payer,'rider')):
        password=secrets.token_urlsafe(24)
        db.users.insert_one({'id':uid,'email':uid+'@example.invalid','full_name':'Synthetic '+role,'role':role,
            'barn_id':barn,'minor_status':'adult','email_verified':True,'account_status':'active','role_status':'active',
            'status':'active','password_hash':bcrypt.hashpw(password.encode(),bcrypt.gensalt()).decode()})
        db.account_memberships.insert_one({'id':uid+'-membership','user_id':uid,'account_type':'facility','account_id':barn,
            'barn_id':barn,'role':role,'membership_status':'active','role_status':'active'})
        response=client.post('/api/auth/login',json={'email':uid+'@example.invalid','password':password})
        assert response.status_code==200,response.text
        headers[role]={'Authorization':'Bearer '+response.json()['token'],'X-Active-Barn':barn}
    db.riders.insert_one({'id':rider,'barn_id':barn,'full_name':'Synthetic adult','minor_status':'adult','age':30,
        'account_user_id':payer,'trainer_id':trainer,'status':'active'})
    purchase=key+'-purchase'
    now=datetime.now(timezone.utc)
    db.trainer_package_purchases.insert_one({'id':purchase,'barn_id':barn,'rider_id':rider,'trainer_user_id':trainer,
        'purchased_by_user_id':payer,'package_name':'Synthetic settled-status fixture only','status':'active','settlement_status':'settled',
        'activated_at':(now-timedelta(days=1)).isoformat(),'lesson_credits_total':4,'lesson_credits_remaining':4,
        'lesson_credit_events':[],'refunded_credits':0,'financial_effect':None,'amount_cents':20000})
    def call(method,path,payload=None,role='trainer'):
        return client.request(method,'/api'+path,headers=headers[role],**({'json':payload} if payload is not None else {}))
    def agreement(accept=True,issuer_role='trainer',**overrides):
        terms={'request_id':key+'-'+uuid4().hex,'program_name':'Synthetic contract','payer_user_id':payer,
            'beneficiary':{'kind':'rider','id':rider},'source_reference':'SYNTHETIC-PC05','source_version':'1',
            'reviewed_terms':'Synthetic monthly price includes two private lessons per week for this named rider.',
            'price_cents':30000,'currency':'USD','cadence':'monthly','allowance_count':2,'allowance_unit':'private lessons',
            'allowance_period':'weekly','effective_from':(now-timedelta(days=7)).date().isoformat(),
            'effective_through':(now+timedelta(days=90)).date().isoformat(),'issuer_review_confirmed':True,**overrides}
        response=call('POST','/billing/trainer-bindings',terms,role=issuer_role);assert response.status_code==200,response.text
        row=response.json()
        if accept:
            response=call('POST',f"/billing/trainer-bindings/agreements/{row['agreement_id']}/respond",{'version':row['version'],'accept':True,'confirmed':True},role='rider')
            assert response.status_code==200,response.text
        return row
    def lesson():
        response=call('POST','/lessons',{'rider_id':rider,'trainer_id':trainer,'start_time':now.isoformat(),'duration_min':45,'focus':'Synthetic delivered lesson'})
        assert response.status_code==200,response.text
        return response.json()
    return dict(db=db,call=call,agreement=agreement,lesson=lesson,purchase=purchase,barn=barn,rider=rider,trainer=trainer,headers=headers,now=now)


def test_accepted_contract_holds_before_all_completion_effects_and_safe_read(ctx):
    c=ctx;c['agreement']();lesson=c['lesson']();db=c['db']
    before_lesson=db.lessons.find_one({'id':lesson['id']});before_package=db.trainer_package_purchases.find_one({'id':c['purchase']})
    events=db.lesson_training_events.count_documents({'record_id':lesson['id']})
    response=c['call']('POST',f"/lessons/{lesson['id']}/complete",{})
    assert response.status_code==409,response.text
    assert response.json()['detail']['code']=='lesson_coverage_review_required'
    assert response.json()['detail']['effect']=='not_recorded'
    assert db.lessons.find_one({'id':lesson['id']})==before_lesson
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})==before_package
    assert db.lesson_training_events.count_documents({'record_id':lesson['id']})==events
    assert db.audit_log.count_documents({'resource_id':lesson['id'],'action':'lesson.completed'})==0
    rows=c['call']('GET','/lessons').json();row=next(x for x in rows if x['id']==lesson['id'])
    assert row['completion_review']['code']=='lesson_coverage_review_required'
    assert set(row['completion_review'])=={'code','message','effect'}
    assert c['call']('POST',f"/lessons/{lesson['id']}/complete",{}).status_code==409
    assert c['call']('POST',f"/lessons/{lesson['id']}/reopen",{}).status_code==409
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})==before_package

@pytest.mark.parametrize('kind',['none','pending','not_included','future','expired'])
def test_proven_no_cover_preserves_exact_package_once_restore_and_cancel(ctx,kind):
    c=ctx
    if kind=='pending':c['agreement'](accept=False)
    if kind=='not_included':c['agreement'](allowance_count=0,allowance_period='not_included')
    if kind=='future':c['agreement'](effective_from=(c['now']+timedelta(days=1)).date().isoformat())
    if kind=='expired':c['agreement'](effective_through=(c['now']-timedelta(days=1)).date().isoformat())
    lesson=c['lesson']();path=f"/lessons/{lesson['id']}"
    response=c['call']('POST',path+'/complete',{});assert response.status_code==200,response.text
    package=c['db'].trainer_package_purchases.find_one({'id':c['purchase']})
    assert package['lesson_credits_remaining']==3 and len(package['lesson_credit_events'])==1
    assert c['call']('POST',path+'/complete',{}).status_code==409
    assert c['call']('POST',path+'/reopen',{}).status_code==200
    restored=c['db'].trainer_package_purchases.find_one({'id':c['purchase']})
    assert restored['lesson_credits_remaining']==4 and len(restored['lesson_credit_events'])==1
    assert restored['lesson_credit_events'][0]['id']==package['lesson_credit_events'][0]['id']
    assert restored['lesson_credit_events'][0]['restored'] is True
    assert c['call']('POST',path+'/reopen',{}).status_code==409
    assert c['call']('POST',path+'/cancel',{'reason':'Synthetic single cancellation'}).status_code==200
    assert c['db'].trainer_package_purchases.find_one({'id':c['purchase']})==restored


def test_substituted_participant_cannot_debit_original_purchase(ctx):
    c=ctx;lesson=c['lesson']();replacement=c['rider']+'-replacement'
    c['db'].riders.insert_one({'id':replacement,'barn_id':c['barn'],'full_name':'Synthetic replacement adult','minor_status':'adult','age':30,'status':'active'})
    response=c['call']('POST',f"/lessons/{lesson['id']}/substitute",{'substitute_rider_id':replacement,'reason':'Synthetic participant replacement'})
    assert response.status_code==200,response.text
    before=c['db'].trainer_package_purchases.find_one({'id':c['purchase']})
    response=c['call']('POST',f"/lessons/{lesson['id']}/complete",{})
    assert response.status_code==409,response.text
    assert response.json()['detail']['code']=='lesson_parties_review_required'
    assert c['db'].trainer_package_purchases.find_one({'id':c['purchase']})==before
    assert not c['db'].lessons.find_one({'id':lesson['id']}).get('completed')


def command_body(c,lesson,action='complete',request_id=None):
    source=c['call']('GET',f"/editor-sources/lesson_completion?subject_id={lesson['id']}&record_id={lesson['id']}")
    assert source.status_code==200,source.text
    return {'request_id':request_id or 'pc05-command-'+uuid4().hex,'base_version':source.json()['source_version'],
        'context':{'subject_id':lesson['id'],'record_id':lesson['id'],'source_version':'everyday-editor:v1'},
        'data':{'target_id':lesson['id'],'payload':{}}}


def test_registered_success_receipt_exact_once_and_loss_reconcile_no_replay(ctx,monkeypatch):
    from pymongo.errors import NetworkTimeout
    from motor.motor_asyncio import AsyncIOMotorCollection
    c=ctx;lesson=c['lesson']();body=command_body(c,lesson);original=AsyncIOMotorCollection.update_one
    failed=[]
    async def lose_ack(self,query,change,*args,**kwargs):
        if self.name=='registered_editor_command_receipts' and change.get('$set',{}).get('state')=='completed' and not failed:
            failed.append(True);raise NetworkTimeout('Synthetic result loss after actual domain transaction')
        return await original(self,query,change,*args,**kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection,'update_one',lose_ack)
    # Return server errors as responses only in this explicit transport-fault
    # observation; authentication and domain dependencies are never replaced.
    with pytest.raises(NetworkTimeout):c['call']('POST','/editor-commands/lesson_completion/complete',body)
    monkeypatch.setattr(AsyncIOMotorCollection,'update_one',original)
    db=c['db'];purchase=db.trainer_package_purchases.find_one({'id':c['purchase']})
    assert purchase['lesson_credits_remaining']==3 and len(purchase['lesson_credit_events'])==1
    receipt=c['call']('GET','/editor-commands/lesson_completion/complete/'+body['request_id'])
    assert receipt.status_code==200 and receipt.json()['state']=='completed',receipt.text
    assert receipt.json()['result']=={'ok':True,'id':lesson['id']}
    replay=c['call']('POST','/editor-commands/lesson_completion/complete',body)
    assert replay.status_code==200 and replay.json()['state']=='completed',replay.text
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})==purchase
    assert db.lesson_training_events.count_documents({'record_id':lesson['id'],'event_type':'lesson.completed'})==1
    rows=c['call']('GET','/lessons').json();row=next(x for x in rows if x['id']==lesson['id'])
    assert row['completion_state']=={'delivery':'recorded','allocation':'used'}
    undo=command_body(c,row,'reopen')
    result=c['call']('POST','/editor-commands/lesson_completion/reopen',undo)
    assert result.status_code==200 and result.json()['state']=='completed',result.text
    assert c['call']('POST','/editor-commands/lesson_completion/reopen',undo).status_code==200
    restored=db.trainer_package_purchases.find_one({'id':c['purchase']})
    assert restored['lesson_credits_remaining']==4 and len(restored['lesson_credit_events'])==1
    assert db.lesson_training_events.count_documents({'record_id':lesson['id'],'event_type':'lesson.reopened'})==1


def test_raw_no_effect_detail_never_supplies_server_witness(ctx,monkeypatch):
    from core import lesson_coverage_safety as safety
    from fastapi import HTTPException
    c=ctx;lesson=c['lesson']();body=command_body(c,lesson)
    async def forged(*args,**kwargs):
        raise HTTPException(409,{'code':'lesson_coverage_review_required','message':'Untrusted detail','effect':'not_recorded'})
    monkeypatch.setattr(safety,'transaction',forged)
    response=c['call']('POST','/editor-commands/lesson_completion/complete',body)
    assert response.status_code==409
    row=c['db'].registered_editor_command_receipts.find_one({'request_id':body['request_id']})
    assert row['state']=='pending' and 'no_effect_proof' not in row
    receipt=c['call']('GET','/editor-commands/lesson_completion/complete/'+body['request_id'])
    assert receipt.status_code==200 and receipt.json()['state']=='pending'
    assert c['db'].trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4


def test_source_read_failure_cannot_fall_through_to_package_debit(ctx,monkeypatch):
    from core import lesson_coverage_safety as safety
    from pymongo.errors import NetworkTimeout
    c=ctx;lesson=c['lesson']();before=c['db'].trainer_package_purchases.find_one({'id':c['purchase']})
    async def fail(*args,**kwargs):raise NetworkTimeout('Synthetic source read unavailable')
    monkeypatch.setattr(safety,'needs_review',fail)
    response=c['call']('POST',f"/lessons/{lesson['id']}/complete",{})
    assert response.status_code==503,response.text
    assert response.json()['detail']['effect']=='unconfirmed'
    assert not c['db'].lessons.find_one({'id':lesson['id']}).get('completed')
    assert c['db'].trainer_package_purchases.find_one({'id':c['purchase']})==before


def test_accepted_after_outer_claim_known_transaction_abort_has_exact_rejected_receipt(ctx,monkeypatch):
    import asyncio
    from threading import Event
    from concurrent.futures import ThreadPoolExecutor
    from motor.motor_asyncio import AsyncIOMotorCollection
    c=ctx;binding=c['agreement'](accept=False);lesson=c['lesson']();body=command_body(c,lesson)
    inserted=Event();release=Event();original=AsyncIOMotorCollection.insert_one
    async def pause(self,doc,*args,**kwargs):
        result=await original(self,doc,*args,**kwargs)
        if self.name=='registered_editor_command_receipts' and doc.get('request_id')==body['request_id']:
            inserted.set();assert await asyncio.to_thread(release.wait,5)
        return result
    monkeypatch.setattr(AsyncIOMotorCollection,'insert_one',pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        completing=pool.submit(c['call'],'POST','/editor-commands/lesson_completion/complete',body)
        assert inserted.wait(5)
        accepted=c['call']('POST',f"/billing/trainer-bindings/agreements/{binding['agreement_id']}/respond",{'version':1,'accept':True,'confirmed':True},role='rider')
        assert accepted.status_code==200,accepted.text
        release.set();response=completing.result(timeout=10)
    assert response.status_code==200,response.text
    assert response.json()['state']=='rejected' and response.json()['rejection_code']=='lesson_completion_not_applied'
    row=c['db'].registered_editor_command_receipts.find_one({'request_id':body['request_id']})
    assert row['no_effect_proof']=={'actor_id':c['trainer'],'barn_id':c['barn'],'request_id':body['request_id'],
        'lesson_id':lesson['id'],'action':'complete','effect':'not_recorded'}
    assert not c['db'].lessons.find_one({'id':lesson['id']}).get('completed')
    assert c['db'].trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4
    assert c['call']('GET','/editor-commands/lesson_completion/complete/'+body['request_id']).json()['state']=='rejected'
    assert c['call']('POST','/editor-commands/lesson_completion/complete',body).json()['state']=='rejected'


def test_acceptance_transaction_serializes_completion_and_no_phantom_debit(ctx,monkeypatch):
    import asyncio,time
    from threading import Event
    from concurrent.futures import ThreadPoolExecutor
    from motor.motor_asyncio import AsyncIOMotorCollection
    c=ctx;binding=c['agreement'](accept=False);lesson=c['lesson']()
    touched=Event();release=Event();original=AsyncIOMotorCollection.update_one
    async def pause(self,query,change,*args,**kwargs):
        result=await original(self,query,change,*args,**kwargs)
        if self.name=='trainer_billing_agreements' and change.get('$set',{}).get('versions.$[v].status')=='accepted' and not touched.is_set():
            touched.set();assert await asyncio.to_thread(release.wait,5)
        return result
    monkeypatch.setattr(AsyncIOMotorCollection,'update_one',pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        accepting=pool.submit(c['call'],'POST',f"/billing/trainer-bindings/agreements/{binding['agreement_id']}/respond",{'version':1,'accept':True,'confirmed':True},'rider')
        assert touched.wait(5)
        completing=pool.submit(c['call'],'POST',f"/lessons/{lesson['id']}/complete",{})
        time.sleep(.15);assert not completing.done()
        release.set();assert accepting.result(timeout=10).status_code==200
        response=completing.result(timeout=10)
    assert response.status_code==409,response.text
    assert c['db'].trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4
    assert not c['db'].lessons.find_one({'id':lesson['id']}).get('completed')


@pytest.mark.parametrize('source',['actor_role','actor_suspended','facility_disabled'])
def test_positive_authority_revoked_after_snapshot_forces_retry_denial(ctx,monkeypatch,source):
    import asyncio
    from threading import Event
    from concurrent.futures import ThreadPoolExecutor
    from core import billing_responsibility as br
    from core import lesson_coverage_safety as safety
    c=ctx;lesson=c['lesson']();read=Event();release=Event();original=br.member_in_context
    async def pause(db,user,target):
        value=await original(db,user,target)
        if isinstance(db,safety._SessionDB) and target==c['trainer'] and not read.is_set():
            read.set();assert await asyncio.to_thread(release.wait,5)
        return value
    monkeypatch.setattr(br,'member_in_context',pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        completing=pool.submit(c['call'],'POST',f"/lessons/{lesson['id']}/complete",{})
        assert read.wait(5)
        if source=='actor_role':c['db'].users.update_one({'id':c['trainer']},{'$set':{'role':'rider'}})
        elif source=='actor_suspended':c['db'].users.update_one({'id':c['trainer']},{'$set':{'account_status':'suspended'}})
        else:c['db'].barns.update_one({'id':c['barn']},{'$set':{'status':'disabled'}})
        release.set();response=completing.result(timeout=10)
    assert response.status_code in {403,409},response.text
    assert not c['db'].lessons.find_one({'id':lesson['id']}).get('completed')
    assert c['db'].trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4


def test_private_pending_command_actual_encrypted_recovery_and_current_scope_denial(ctx):
    import json,base64
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from core import input_recovery as recovery
    c=ctx;lesson=c['lesson']();context={'adapter':'lesson_completion','subject_id':lesson['id'],'record_id':lesson['id'],'source_version':'everyday-editor:v1'}
    opened=c['call']('POST','/recovery-drafts/open',context)
    assert opened.status_code==200,opened.text
    opened=opened.json();payload={'form':{},'baseVersion':'source-in-progress','pendingCreate':{'request_id':'private-pc05-command','action':'complete','state':'unknown'}}
    nonce=secrets.token_bytes(12)
    cipher=AESGCM(recovery.unb64(opened['key_b64'])).encrypt(nonce,recovery.canonical(payload),recovery.canonical({**opened['binding'],'revision':1}))
    saved=c['call']('PUT','/recovery-drafts/'+opened['draft_id'],{'expected_revision':0,'write_id':'private-command-save',
        'nonce_b64':recovery.b64(nonce),'ciphertext_b64':recovery.b64(cipher)})
    assert saved.status_code==200,saved.text
    restored=c['call']('GET','/recovery-drafts/'+opened['draft_id'])
    assert restored.status_code==200,restored.text
    value=restored.json();snapshot=value['snapshot']
    plaintext=AESGCM(recovery.unb64(value['key_b64'])).decrypt(recovery.unb64(snapshot['nonce_b64']),recovery.unb64(snapshot['ciphertext_b64']),recovery.canonical({**value['binding'],'revision':1}))
    assert json.loads(plaintext)==payload
    stored=c['db'][recovery.COLLECTION].find_one({'id':opened['draft_id']}) or c['db'][recovery.COLLECTION].find_one({'_id':opened['draft_id']})
    assert stored and 'private-pc05-command' not in str(stored)
    denied=c['call']('GET','/recovery-drafts/'+opened['draft_id'],role='rider')
    assert denied.status_code in {403,404},denied.text
    c['db'].users.update_one({'id':c['trainer']},{'$set':{'role':'rider'}})
    assert c['call']('GET','/recovery-drafts/'+opened['draft_id']).status_code in {403,409}


@pytest.mark.parametrize('mutation',['malformed_versions','missing_acceptance','program_mismatch','unknown_period'])
def test_relevant_uncertain_contract_never_becomes_silent_no_coverage(ctx,mutation):
    c=ctx;binding=c['agreement']();lesson=c['lesson']();db=c['db']
    if mutation=='malformed_versions':db.trainer_billing_agreements.update_one({'id':binding['agreement_id']},{'$set':{'versions':'unreviewed legacy'}})
    if mutation=='missing_acceptance':db.trainer_billing_agreements.update_one({'id':binding['agreement_id']},{'$unset':{'versions.0.accepted_by':''}})
    if mutation=='program_mismatch':db.trainer_billing_agreements.update_one({'id':binding['agreement_id']},{'$set':{'trainer_user_id':'unavailable-trainer'}})
    if mutation=='unknown_period':db.trainer_billing_agreements.update_one({'id':binding['agreement_id']},{'$set':{'versions.0.allowance_period':'unknown'}})
    result=c['call']('POST',f"/lessons/{lesson['id']}/complete",{})
    assert result.status_code==409,result.text
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4
    assert not db.lessons.find_one({'id':lesson['id']}).get('completed')


def test_other_barn_and_participant_cannot_read_completion_source_or_receipt(ctx):
    c=ctx;lesson=c['lesson']();body=command_body(c,lesson)
    assert c['call']('POST','/editor-commands/lesson_completion/complete',body).status_code==200
    for path in [f"/editor-sources/lesson_completion?subject_id={lesson['id']}&record_id={lesson['id']}",'/editor-commands/lesson_completion/complete/'+body['request_id']]:
        denied=c['call']('GET',path,role='rider');assert denied.status_code in {403,404},denied.text
    # A requested unrelated facility is denied by ordinary active-barn auth.
    original=c['headers']['trainer']['X-Active-Barn'];c['headers']['trainer']['X-Active-Barn']='unrelated-barn'
    denied=c['call']('GET',f"/editor-sources/lesson_completion?subject_id={lesson['id']}&record_id={lesson['id']}")
    assert denied.status_code==403,denied.text
    c['headers']['trainer']['X-Active-Barn']=original
    source=c['call']('GET',f"/editor-sources/lesson_completion?subject_id={lesson['id']}&record_id={lesson['id']}&review=true")
    assert source.status_code==200
    encoded=str(source.json())
    for private in ['reviewed_terms','payer_user_id','allowance_count','price_cents','lesson_credit_events']:
        assert private not in encoded


def test_selected_other_facility_membership_revocation_is_bound_at_write(ctx,monkeypatch):
    import asyncio
    from threading import Event
    from concurrent.futures import ThreadPoolExecutor
    from core import billing_responsibility as br,lesson_coverage_safety as safety
    c=ctx;db=c['db'];other=c['barn']+'-selected'
    db.barns.insert_one({'id':other,'status':'active'})
    membership={'id':c['trainer']+'-selected','user_id':c['trainer'],'account_type':'facility','account_id':other,'barn_id':other,
        'role':'trainer','membership_status':'active','role_status':'active'}
    db.account_memberships.insert_one(membership)
    db.riders.update_one({'id':c['rider']},{'$set':{'barn_id':other}})
    db.trainer_package_purchases.update_one({'id':c['purchase']},{'$set':{'barn_id':other}})
    c['headers']['trainer']['X-Active-Barn']=other
    lesson=c['lesson']();read=Event();release=Event();original=br.member_in_context
    async def pause(store,user,target):
        value=await original(store,user,target)
        if isinstance(store,safety._SessionDB) and not read.is_set():read.set();assert await asyncio.to_thread(release.wait,5)
        return value
    monkeypatch.setattr(br,'member_in_context',pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(c['call'],'POST',f"/lessons/{lesson['id']}/complete",{})
        assert read.wait(5)
        db.account_memberships.update_one({'id':membership['id']},{'$set':{'membership_status':'inactive'}})
        release.set();response=future.result(timeout=10)
    assert response.status_code in {403,409},response.text
    assert not db.lessons.find_one({'id':lesson['id']}).get('completed')
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4


def test_actual_accepted_cover_and_current_revoke_race_no_effect(ctx,api,monkeypatch):
    import asyncio
    from threading import Event
    from concurrent.futures import ThreadPoolExecutor
    from core import billing_responsibility as br,lesson_coverage_safety as safety
    c=ctx;client,db=api;lesson=c['lesson']();coverer=c['trainer']+'-coverer';password=secrets.token_urlsafe(24)
    db.users.insert_one({'id':coverer,'email':coverer+'@example.invalid','full_name':'Synthetic covering trainer','role':'trainer','barn_id':c['barn'],
        'minor_status':'adult','email_verified':True,'status':'active','account_status':'active','role_status':'active',
        'password_hash':bcrypt.hashpw(password.encode(),bcrypt.gensalt()).decode()})
    logged=client.post('/api/auth/login',json={'email':coverer+'@example.invalid','password':password});assert logged.status_code==200
    headers={'Authorization':'Bearer '+logged.json()['token'],'X-Active-Barn':c['barn']}
    offered=c['call']('POST','/barn-grants/lesson-cover',{'trainer_user_id':coverer});assert offered.status_code==201,offered.text
    gid=offered.json()['id']
    accepted=client.post(f'/api/barn-grants/{gid}/accept',headers=headers);assert accepted.status_code==200,accepted.text
    read=Event();release=Event();original=br.member_in_context
    async def pause(store,user,target):
        value=await original(store,user,target)
        if isinstance(store,safety._SessionDB) and target==coverer and not read.is_set():read.set();assert await asyncio.to_thread(release.wait,5)
        return value
    monkeypatch.setattr(br,'member_in_context',pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(client.post,f"/api/lessons/{lesson['id']}/complete",headers=headers,json={})
        assert read.wait(5)
        revoked=c['call']('POST',f'/barn-grants/{gid}/revoke',{});assert revoked.status_code==200,revoked.text
        release.set();response=future.result(timeout=10)
    assert response.status_code in {403,404,409},response.text
    assert not db.lessons.find_one({'id':lesson['id']}).get('completed')
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4


def test_new_adapter_rejects_unregistered_input_before_claim_without_changing_direct_schema(ctx):
    c=ctx;lesson=c['lesson']();body=command_body(c,lesson);body['data']['payload']={'notes':'Not a registered empty-click input'}
    result=c['call']('POST','/editor-commands/lesson_completion/complete',body)
    assert result.status_code==422,result.text
    assert c['db'].registered_editor_command_receipts.count_documents({'request_id':body['request_id']})==0
    direct=c['call']('POST',f"/lessons/{lesson['id']}/complete",{'notes':'Existing typed direct input is preserved'})
    assert direct.status_code==200,direct.text
    assert c['db'].lessons.find_one({'id':lesson['id']})['completion_notes']=='Existing typed direct input is preserved'


@pytest.mark.parametrize('field,value',[('substitution_state','unknown'),('substitution_state',{}),('substitute_rider_id',0),('substitute_trainer_id',False),('substitute_horse_id',[])])
def test_unknown_substitution_evidence_holds_without_guessing_parties(ctx,field,value):
    c=ctx;lesson=c['lesson']();c['db'].lessons.update_one({'id':lesson['id']},{'$set':{field:value}})
    response=c['call']('POST',f"/lessons/{lesson['id']}/complete",{})
    assert response.status_code==409,response.text
    assert response.json()['detail']['code']=='lesson_parties_review_required'
    assert c['db'].trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4


def test_proposal_amendment_response_and_revoke_share_canonical_revision(ctx):
    c=ctx;first=c['agreement']();today=c['now'].date().isoformat()
    amended=c['agreement'](accept=False,agreement_id=first['agreement_id'],program_id=first['program_id'],
        source_version='2',effective_from=today,allowance_count=0,allowance_period='not_included')
    assert amended['version']==2
    accepted=c['call']('POST',f"/billing/trainer-bindings/agreements/{first['agreement_id']}/respond",{'version':2,'accept':True,'confirmed':True},role='rider')
    assert accepted.status_code==200,accepted.text
    fence=c['db'].lesson_coverage_revisions.find_one({'_id':c['barn']+':'+c['trainer']})
    assert fence['revision']==4
    # The current valid explicitly-not-included amendment supersedes the old
    # source; no financial allowance count is treated as a running balance.
    lesson=c['lesson']();result=c['call']('POST',f"/lessons/{lesson['id']}/complete",{})
    assert result.status_code==200,result.text
    agreement=c['db'].trainer_billing_agreements.find_one({'id':first['agreement_id']})
    revoked=c['call']('POST',f"/billing/trainer-bindings/agreements/{first['agreement_id']}/revoke",{'revision':agreement['revision'],'reason':'Synthetic authority end','confirmed':True})
    assert revoked.status_code==200,revoked.text
    assert c['db'].lesson_coverage_revisions.find_one({'_id':fence['_id']})['revision']==6


def test_delivery_without_package_does_not_invent_contract_consumption(ctx):
    c=ctx;c['agreement']();c['db'].trainer_package_purchases.delete_one({'id':c['purchase']})
    lesson=c['lesson']();result=c['call']('POST',f"/lessons/{lesson['id']}/complete",{})
    assert result.status_code==200,result.text
    saved=c['db'].lessons.find_one({'id':lesson['id']})
    assert saved['completed'] is True and not saved.get('package_credit_purchase_id')
    assert not any('contract' in key or 'agreement' in key for key in saved)


@pytest.mark.parametrize('change',[{'settlement_status':'processing'},{'financial_effect':{'state':'unknown'}},{'lesson_credits_total':1},{'lesson_credits_remaining':1.5}])
def test_existing_package_projection_hold_precedes_delivery(ctx,change):
    c=ctx;c['db'].trainer_package_purchases.update_one({'id':c['purchase']},{'$set':change});lesson=c['lesson']()
    before=c['db'].trainer_package_purchases.find_one({'id':c['purchase']})
    result=c['call']('POST',f"/lessons/{lesson['id']}/complete",{})
    assert result.status_code==409,result.text
    assert result.json()['detail']['code']=='lesson_package_review_required'
    assert c['db'].trainer_package_purchases.find_one({'id':c['purchase']})==before
    assert not c['db'].lessons.find_one({'id':lesson['id']}).get('completed')


def test_home_authority_ignores_inserted_home_membership_under_existing_auth_semantics(ctx,monkeypatch):
    import asyncio
    from threading import Event
    from concurrent.futures import ThreadPoolExecutor
    from core import billing_responsibility as br,lesson_coverage_safety as safety
    c=ctx;lesson=c['lesson']();read=Event();release=Event();original=br.member_in_context
    async def pause(store,user,target):
        value=await original(store,user,target)
        if isinstance(store,safety._SessionDB) and not read.is_set():read.set();assert await asyncio.to_thread(release.wait,5)
        return value
    monkeypatch.setattr(br,'member_in_context',pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        completing=pool.submit(c['call'],'POST',f"/lessons/{lesson['id']}/complete",{})
        assert read.wait(5)
        c['db'].account_memberships.insert_one({'id':'home-insert-'+uuid4().hex,'user_id':c['trainer'],'barn_id':c['barn'],
            'account_id':c['barn'],'account_type':'facility','role':'rider','membership_status':'inactive'})
        release.set();result=completing.result(timeout=10)
    assert result.status_code==200,result.text
    assert c['db'].trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==3


def test_raw_postcommit_no_effect_detail_cannot_reclassify_applied_delivery(ctx,monkeypatch):
    from core import lesson_coverage_safety as safety
    from fastapi import HTTPException
    c=ctx;lesson=c['lesson']();body=command_body(c,lesson);original=safety.transaction
    async def lose_result(*args,**kwargs):
        await original(*args,**kwargs)
        raise HTTPException(409,{'code':'lesson_coverage_review_required','message':'Synthetic raw postcommit detail','effect':'not_recorded'})
    monkeypatch.setattr(safety,'transaction',lose_result)
    response=c['call']('POST','/editor-commands/lesson_completion/complete',body)
    assert response.status_code==409
    row=c['db'].registered_editor_command_receipts.find_one({'request_id':body['request_id']})
    assert row['state']=='pending' and 'no_effect_proof' not in row
    assert c['db'].trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==3
    receipt=c['call']('GET','/editor-commands/lesson_completion/complete/'+body['request_id'])
    assert receipt.status_code==200 and receipt.json()['state']=='completed',receipt.text
    assert c['db'].lesson_training_events.count_documents({'record_id':lesson['id'],'event_type':'lesson.completed'})==1


def test_concurrent_direct_completion_has_one_exact_allocation_and_event(ctx):
    from concurrent.futures import ThreadPoolExecutor
    c=ctx;lesson=c['lesson']()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures=[pool.submit(c['call'],'POST',f"/lessons/{lesson['id']}/complete",{}) for _ in range(2)]
        responses=[future.result(timeout=10) for future in futures]
    assert sorted(r.status_code for r in responses)==[200,409],[r.text for r in responses]
    purchase=c['db'].trainer_package_purchases.find_one({'id':c['purchase']})
    assert purchase['lesson_credits_remaining']==3 and len(purchase['lesson_credit_events'])==1
    assert c['db'].lesson_training_events.count_documents({'record_id':lesson['id'],'event_type':'lesson.completed'})==1


def test_legacy_missing_optional_assignment_and_event_fields_keep_exact_package_flow(ctx):
    c=ctx;lesson=c['lesson']()
    c['db'].lessons.update_one({'id':lesson['id']},{'$set':{'trainer_user_id':c['trainer']},'$unset':{'trainer_id':'','substitution_state':'','updated_at':''}})
    c['db'].trainer_package_purchases.update_one({'id':c['purchase']},{'$unset':{'lesson_credit_events':''}})
    result=c['call']('POST',f"/lessons/{lesson['id']}/complete",{});assert result.status_code==200,result.text
    assert c['call']('POST',f"/lessons/{lesson['id']}/reopen",{}).status_code==200
    purchase=c['db'].trainer_package_purchases.find_one({'id':c['purchase']})
    assert purchase['lesson_credits_remaining']==4 and len(purchase['lesson_credit_events'])==1 and purchase['lesson_credit_events'][0]['restored'] is True



def test_valid_other_rider_contract_is_not_a_blanket_training_hold(ctx):
    c=ctx;other=c['rider']+'-other'
    c['db'].riders.insert_one({'id':other,'barn_id':c['barn'],'full_name':'Other synthetic adult rider','minor_status':'adult','age':30,'status':'active'})
    c['agreement'](beneficiary={'kind':'rider','id':other})
    lesson=c['lesson']();response=c['call']('POST',f"/lessons/{lesson['id']}/complete",{})
    assert response.status_code==200,response.text
    assert c['db'].trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==3


def test_valid_other_trainer_agreement_does_not_choose_another_program(ctx,api):
    c=ctx;client,db=api;uid=c['trainer']+'-other';password=secrets.token_urlsafe(24)
    db.users.insert_one({'id':uid,'email':uid+'@example.invalid','role':'trainer','barn_id':c['barn'],'minor_status':'adult',
        'email_verified':True,'account_status':'active','role_status':'active','status':'active',
        'password_hash':bcrypt.hashpw(password.encode(),bcrypt.gensalt()).decode()})
    response=client.post('/api/auth/login',json={'email':uid+'@example.invalid','password':password});assert response.status_code==200
    c['headers']['othertrainer']={'Authorization':'Bearer '+response.json()['token'],'X-Active-Barn':c['barn']}
    c['agreement'](issuer_role='othertrainer')
    lesson=c['lesson']();response=c['call']('POST',f"/lessons/{lesson['id']}/complete",{})
    assert response.status_code==200,response.text
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==3


@pytest.mark.parametrize('configured',[None,'false',''])
def test_default_off_writer_readiness_holds_before_all_effects_but_not_history_restore(ctx,monkeypatch,configured):
    c=ctx;lesson=c['lesson']()
    if configured is None:monkeypatch.delenv('LESSON_COVERAGE_WRITERS_READY',raising=False)
    else:monkeypatch.setenv('LESSON_COVERAGE_WRITERS_READY',configured)
    before=c['db'].trainer_package_purchases.find_one({'id':c['purchase']})
    result=c['call']('POST',f"/lessons/{lesson['id']}/complete",{})
    assert result.status_code==409 and result.json()['detail']['code']=='lesson_coverage_protocol_unavailable',result.text
    assert c['db'].trainer_package_purchases.find_one({'id':c['purchase']})==before
    assert not c['db'].lessons.find_one({'id':lesson['id']}).get('completed')
    assert c['db'].lesson_training_events.count_documents({'record_id':lesson['id']})==0
    rows=c['call']('GET','/lessons').json();assert next(row for row in rows if row['id']==lesson['id'])['completion_review']['effect']=='not_recorded'
    monkeypatch.setenv('LESSON_COVERAGE_WRITERS_READY','true')
    assert c['call']('POST',f"/lessons/{lesson['id']}/complete",{}).status_code==200
    monkeypatch.delenv('LESSON_COVERAGE_WRITERS_READY',raising=False)
    assert c['call']('POST',f"/lessons/{lesson['id']}/reopen",{}).status_code==200
    assert c['db'].trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4


@pytest.mark.parametrize('damage',['missing_event','duplicate_event','missing_exact_allocation'])
def test_pending_receipt_does_not_ack_lone_lesson_proof_or_ambiguous_history(ctx,monkeypatch,damage):
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import NetworkTimeout
    c=ctx;lesson=c['lesson']();body=command_body(c,lesson);original=AsyncIOMotorCollection.update_one
    async def fail_ack(self,query,change,*args,**kwargs):
        if self.name=='registered_editor_command_receipts' and change.get('$set',{}).get('state')=='completed':
            raise NetworkTimeout('Synthetic lost outer acknowledgement')
        return await original(self,query,change,*args,**kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection,'update_one',fail_ack)
    with pytest.raises(NetworkTimeout):c['call']('POST','/editor-commands/lesson_completion/complete',body)
    monkeypatch.setattr(AsyncIOMotorCollection,'update_one',original)
    db=c['db']
    if damage=='missing_event':db.lesson_training_events.delete_many({'record_id':lesson['id']})
    if damage=='duplicate_event':
        row=db.lesson_training_events.find_one({'record_id':lesson['id']});row.pop('_id');db.lesson_training_events.insert_one(row)
    if damage=='missing_exact_allocation':db.trainer_package_purchases.update_one({'id':c['purchase']},{'$set':{'lesson_credit_events':[]}})
    result=c['call']('GET','/editor-commands/lesson_completion/complete/'+body['request_id'])
    assert result.status_code==200 and result.json()['state']=='pending',result.text
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==3


def test_actual_transaction_commits_but_driver_outcome_unknown_is_read_only_reconciled(ctx,monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClientSession
    from pymongo.errors import OperationFailure
    c=ctx;lesson=c['lesson']();body=command_body(c,lesson);original=AsyncIOMotorClientSession.with_transaction
    async def lose_commit_result(self,*args,**kwargs):
        await original(self,*args,**kwargs)
        raise OperationFailure('Synthetic driver result loss after actual committed transaction',details={'errorLabels':['UnknownTransactionCommitResult']})
    monkeypatch.setattr(AsyncIOMotorClientSession,'with_transaction',lose_commit_result)
    response=c['call']('POST','/editor-commands/lesson_completion/complete',body)
    assert response.status_code==503 and response.json()['detail']['effect']=='unconfirmed',response.text
    assert c['db'].registered_editor_command_receipts.find_one({'request_id':body['request_id']})['state']=='pending'
    monkeypatch.setattr(AsyncIOMotorClientSession,'with_transaction',original)
    receipt=c['call']('GET','/editor-commands/lesson_completion/complete/'+body['request_id'])
    assert receipt.status_code==200 and receipt.json()['state']=='completed',receipt.text
    purchase=c['db'].trainer_package_purchases.find_one({'id':c['purchase']})
    assert purchase['lesson_credits_remaining']==3 and len(purchase['lesson_credit_events'])==1


def test_participant_current_lesson_status_omits_internal_command_provenance_after_reopen(ctx):
    c=ctx;lesson=c['lesson']();body=command_body(c,lesson)
    result=c['call']('POST','/editor-commands/lesson_completion/complete',body)
    assert result.status_code==200,result.text
    assert c['db'].lessons.find_one({'id':lesson['id']}).get('editor_proofs')
    row=next(row for row in c['call']('GET','/lessons',role='rider').json() if row['id']==lesson['id'])
    assert row['completed'] is True and row['rider_id']==c['rider']
    assert 'editor_proofs' not in row and 'completion_review' not in row
    assert c['call']('POST',f"/lessons/{lesson['id']}/reopen",{}).status_code==200
    # An old exact receipt is historical acknowledgement, not current status.
    replay=c['call']('POST','/editor-commands/lesson_completion/complete',body)
    assert replay.status_code==200 and replay.json()['state']=='completed',replay.text
    current=next(row for row in c['call']('GET','/lessons',role='rider').json() if row['id']==lesson['id'])
    assert current['completed'] is False and current['rider_id']==c['rider']
    assert 'editor_proofs' not in current
    purchase=c['db'].trainer_package_purchases.find_one({'id':c['purchase']})
    assert purchase['lesson_credits_remaining']==4 and len(purchase['lesson_credit_events'])==1


def test_direct_explicit_same_completion_time_after_reopen_keeps_distinct_exact_history(ctx):
    c=ctx;lesson=c['lesson']();path=f"/lessons/{lesson['id']}";payload={'completed_at':c['now'].isoformat(),'notes':'Retained exact delivered time'}
    ids=[]
    for _ in range(2):
        response=c['call']('POST',path+'/complete',payload)
        assert response.status_code==200,response.text
        ids.append(response.json()['package_credit_event_id'])
        response=c['call']('POST',path+'/reopen',{})
        assert response.status_code==200,response.text
    purchase=c['db'].trainer_package_purchases.find_one({'id':c['purchase']})
    assert purchase['lesson_credits_remaining']==4 and len(purchase['lesson_credit_events'])==2
    assert len(set(ids))==2 and all(row['restored'] is True for row in purchase['lesson_credit_events'])


@pytest.mark.parametrize('revoke_during',[False,True])
def test_actual_training_delegation_current_positive_source_and_revocation(ctx,api,monkeypatch,revoke_during):
    import asyncio
    from threading import Event
    from concurrent.futures import ThreadPoolExecutor
    from core import billing_responsibility as br,lesson_coverage_safety as safety
    c=ctx;client,db=api;lesson=c['lesson']();uid=c['trainer']+'-groom';password=secrets.token_urlsafe(24)
    db.users.insert_one({'id':uid,'email':uid+'@example.invalid','full_name':'Synthetic delegate','role':'groom','barn_id':c['barn'],
        'minor_status':'adult','email_verified':True,'account_status':'active','role_status':'active','status':'active',
        'password_hash':bcrypt.hashpw(password.encode(),bcrypt.gensalt()).decode()})
    grant=c['call']('POST','/delegations',{'to_user_id':uid,'capabilities':['training:write'],
        'starts_at':(c['now']-timedelta(days=1)).isoformat(),'ends_at':(c['now']+timedelta(days=1)).isoformat(),'reason':'Synthetic scoped training cover'})
    assert grant.status_code==201,grant.text
    login=client.post('/api/auth/login',json={'email':uid+'@example.invalid','password':password});assert login.status_code==200
    headers={'Authorization':'Bearer '+login.json()['token'],'X-Active-Barn':c['barn']}
    if not revoke_during:
        result=client.post(f"/api/lessons/{lesson['id']}/complete",headers=headers,json={})
        assert result.status_code==200,result.text
        assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==3
        return
    read=Event();release=Event();original=br.member_in_context
    async def pause(store,user,target):
        value=await original(store,user,target)
        if isinstance(store,safety._SessionDB) and target==uid and not read.is_set():read.set();assert await asyncio.to_thread(release.wait,5)
        return value
    monkeypatch.setattr(br,'member_in_context',pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(client.post,f"/api/lessons/{lesson['id']}/complete",headers=headers,json={})
        assert read.wait(5)
        revoked=c['call']('POST',f"/delegations/{grant.json()['id']}/revoke",{'reason':'Synthetic revocation during held read'})
        assert revoked.status_code==200,revoked.text
        release.set();result=future.result(timeout=10)
    assert result.status_code in {403,409},result.text
    assert not db.lessons.find_one({'id':lesson['id']}).get('completed')
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4


@pytest.mark.parametrize('own_window',[False,True],ids=['end_to_end','lesson_cover_own_window'])
@pytest.mark.parametrize('case',['end ahead, sent in -05:00','start ahead, sent in -05:00','end just passed, sent in +05:00',
                                  'start passed, sent in +05:00'])
def test_a_delegation_sent_in_another_offset_covers_a_lesson_exactly_between_its_real_instants(ctx,api,monkeypatch,case,
                                                                                               own_window):
    """#1761: grant stores the delegation's window in UTC, so the delegate completes the lesson while the real window
    is open, and not before or after it. End to end, the session merge (which compares the stored text with the time
    now in UTC) refuses first when the window is shut. With the merge stood in for as always granting, lesson cover's
    own window query, the same text comparison, is what decides."""
    import os
    tokens=[t.strip() for t in os.environ.get('IDENTITY_FEATURES','').split(',') if t.strip() and t.strip()!='delegation_acceptance']
    if tokens: monkeypatch.setenv('IDENTITY_FEATURES',','.join(tokens))
    else: monkeypatch.delenv('IDENTITY_FEATURES',raising=False)
    c=ctx;client,db=api;lesson=c['lesson']();uid=c['trainer']+'-groom';password=secrets.token_urlsafe(24)
    db.users.insert_one({'id':uid,'email':uid+'@example.invalid','full_name':'Synthetic delegate','role':'groom','barn_id':c['barn'],
        'minor_status':'adult','email_verified':True,'account_status':'active','role_status':'active','status':'active',
        'password_hash':bcrypt.hashpw(password.encode(),bcrypt.gensalt()).decode()})
    login=client.post('/api/auth/login',json={'email':uid+'@example.invalid','password':password});assert login.status_code==200
    headers={'Authorization':'Bearer '+login.json()['token'],'X-Active-Barn':c['barn']}
    now=datetime.now(timezone.utc);west=timezone(timedelta(hours=-5));east=timezone(timedelta(hours=5))
    if case=='end ahead, sent in -05:00':
        starts,ends,live=(now-timedelta(minutes=1)).isoformat(),(now+timedelta(minutes=30)).astimezone(west).isoformat(),True
    elif case=='start ahead, sent in -05:00':
        starts,ends,live=(now+timedelta(minutes=30)).astimezone(west).isoformat(),(now+timedelta(days=1)).isoformat(),False
    elif case=='end just passed, sent in +05:00':  # grant accepts an end that has already passed, so nothing waits
        starts,ends,live=(now-timedelta(minutes=10)).isoformat(),(now-timedelta(minutes=1)).astimezone(east).isoformat(),False
    else:
        starts,ends,live=(now-timedelta(minutes=1)).astimezone(east).isoformat(),(now+timedelta(days=1)).isoformat(),True
    grant=c['call']('POST','/delegations',{'to_user_id':uid,'capabilities':['training:write'],'starts_at':starts,'ends_at':ends,
        'reason':'Synthetic scoped training cover'})
    assert grant.status_code==201,grant.text
    if own_window:
        from core import delegation
        async def always(db_,user_): return ['training:write'] if user_.get('id')==uid else []
        monkeypatch.setattr(delegation,'active_delegated_capabilities',always)
    result=client.post(f"/api/lessons/{lesson['id']}/complete",headers=headers,json={})
    if live:
        assert result.status_code==200,(case,result.text)
        assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==3
    else:
        assert result.status_code==403,(case,result.text)
        # End to end, the route's capability check (the session merge) refuses first; with the merge stood in for,
        # lesson cover's own window query does.
        want='Current lesson delegation needs review' if own_window else 'Insufficient permissions'
        assert result.json()['detail']==want,(case,result.text)
        assert not db.lessons.find_one({'id':lesson['id']}).get('completed')
        assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4


@pytest.mark.parametrize('change',[{'account_status':'suspended'},{'account_status':'disabled'},{'disabled':True},{'status':'deleted'}],
                         ids=['suspended','disabled-status','disabled-flag','deleted'])
@pytest.mark.parametrize('during',[False,True],ids=['before','during-held-read'])
def test_training_delegation_from_a_delegator_who_is_no_longer_current_does_not_complete(ctx,api,monkeypatch,change,during):
    """Identity (25 Oct): a delegation pauses while its delegator is suspended and
    ends when the delegator is deleted or disabled. The delegator's row is fenced,
    so a change committing during the completion transaction conflicts.

    'before' is a regression guard (the route's current-user check already
    refuses it); 'during-held-read' proves the fence in bind_authority."""
    import asyncio
    from threading import Event
    from concurrent.futures import ThreadPoolExecutor
    from core import billing_responsibility as br,lesson_coverage_safety as safety
    c=ctx;client,db=api;lesson=c['lesson']();uid=c['trainer']+'-groom';password=secrets.token_urlsafe(24)
    db.users.insert_one({'id':uid,'email':uid+'@example.invalid','full_name':'Synthetic delegate','role':'groom','barn_id':c['barn'],
        'minor_status':'adult','email_verified':True,'account_status':'active','role_status':'active','status':'active',
        'password_hash':bcrypt.hashpw(password.encode(),bcrypt.gensalt()).decode()})
    grant=c['call']('POST','/delegations',{'to_user_id':uid,'capabilities':['training:write'],
        'starts_at':(c['now']-timedelta(days=1)).isoformat(),'ends_at':(c['now']+timedelta(days=1)).isoformat(),'reason':'Synthetic scoped training cover'})
    assert grant.status_code==201,grant.text
    delegator=grant.json()['from_user_id']
    login=client.post('/api/auth/login',json={'email':uid+'@example.invalid','password':password});assert login.status_code==200
    headers={'Authorization':'Bearer '+login.json()['token'],'X-Active-Barn':c['barn']}
    if not during:
        db.users.update_one({'id':delegator},{'$set':change})
        result=client.post(f"/api/lessons/{lesson['id']}/complete",headers=headers,json={})
    else:
        read=Event();release=Event();original=br.member_in_context
        async def pause(store,user,target):
            value=await original(store,user,target)
            if isinstance(store,safety._SessionDB) and target==uid and not read.is_set():read.set();assert await asyncio.to_thread(release.wait,5)
            return value
        monkeypatch.setattr(br,'member_in_context',pause)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(client.post,f"/api/lessons/{lesson['id']}/complete",headers=headers,json={})
            assert read.wait(5)
            db.users.update_one({'id':delegator},{'$set':change})
            release.set();result=future.result(timeout=10)
        assert read.is_set()
    # The fenced attempt conflicts and its retry sees the paused delegation.
    assert result.status_code==403,result.text
    assert not db.lessons.find_one({'id':lesson['id']}).get('completed')
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==4
    assert db.lesson_training_events.count_documents({'record_id':lesson['id']})==0


def test_undo_by_a_delegate_conflicts_when_the_delegator_is_suspended_mid_transaction(ctx,api,monkeypatch):
    import asyncio
    from threading import Event
    from concurrent.futures import ThreadPoolExecutor
    from core import billing_responsibility as br,lesson_coverage_safety as safety
    c=ctx;client,db=api;lesson=c['lesson']();uid=c['trainer']+'-groom';password=secrets.token_urlsafe(24)
    db.users.insert_one({'id':uid,'email':uid+'@example.invalid','full_name':'Synthetic delegate','role':'groom','barn_id':c['barn'],
        'minor_status':'adult','email_verified':True,'account_status':'active','role_status':'active','status':'active',
        'password_hash':bcrypt.hashpw(password.encode(),bcrypt.gensalt()).decode()})
    grant=c['call']('POST','/delegations',{'to_user_id':uid,'capabilities':['training:write'],
        'starts_at':(c['now']-timedelta(days=1)).isoformat(),'ends_at':(c['now']+timedelta(days=1)).isoformat(),'reason':'Synthetic scoped training cover'})
    assert grant.status_code==201,grant.text
    delegator=grant.json()['from_user_id']
    login=client.post('/api/auth/login',json={'email':uid+'@example.invalid','password':password});assert login.status_code==200
    headers={'Authorization':'Bearer '+login.json()['token'],'X-Active-Barn':c['barn']}
    done=client.post(f"/api/lessons/{lesson['id']}/complete",headers=headers,json={})
    assert done.status_code==200,done.text
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==3
    read=Event();release=Event();original=br.member_in_context
    async def pause(store,user,target):
        value=await original(store,user,target)
        if isinstance(store,safety._SessionDB) and target==uid and not read.is_set():read.set();assert await asyncio.to_thread(release.wait,5)
        return value
    monkeypatch.setattr(br,'member_in_context',pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(client.post,f"/api/lessons/{lesson['id']}/reopen",headers=headers,json={})
        assert read.wait(5)
        db.users.update_one({'id':delegator},{'$set':{'account_status':'suspended'}})
        release.set();result=future.result(timeout=10)
    assert result.status_code==403,result.text
    assert db.lessons.find_one({'id':lesson['id']}).get('completed') is True
    assert db.trainer_package_purchases.find_one({'id':c['purchase']})['lesson_credits_remaining']==3
