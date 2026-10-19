"""PIN02 adult ordinary API tranche: real loopback Mongo, current JWT, no providers.

The full messaging/guardian/UI acceptance procedures remain separate Not run.
"""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import base64
import hashlib
import json
import os
import uuid

import pytest
from fastapi import HTTPException
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core import participant_replies as replies
from core.communication_commands import request_key, fingerprint
from core import input_recovery as recovery
from test_participant_inbox_reads import seed, row, headers, guardian_record, ACTORS, BARN


def url(root='incoming-owner'):
    return '/api/messages/conversations/'+root


def payload(client,actor=('owner','horse_owner'),root='incoming-owner',request_id='reply-current-20261019',**extra):
    response=client.get(url(root),headers=headers(*actor));assert response.status_code==200,response.text
    return {'request_id':request_id,'parent_message_id':root,'expected_context_version':response.json()['context_version'],
            'body':'Synthetic ordinary adult reply','attachment_ids':[],**extra}


def counts(db):
    return {c:db[c].count_documents({}) for c in ('messages','message_send_commands','notifications')}


@pytest.mark.parametrize('actor',ACTORS)
def test_current_adult_replies_once_in_exact_root_with_fixed_author_and_no_channel_effect(client,isolated_app_database,actor):
    db=seed(isolated_app_database);uid,_=actor;root='incoming-'+uid
    original=deepcopy(db.messages.find_one({'id':root},{'_id':0}))
    body=payload(client,actor,root)
    response=client.post(url(root)+'/replies',headers=headers(*actor),json=body)
    assert response.status_code==201,response.text
    receipt=response.json();assert receipt['state']=='completed' and receipt['outcome']=='stored_in_app'
    assert receipt['notification']['status']=='not_emitted' and receipt['external_channels']=='not_requested'
    child=db.messages.find_one({'id':receipt['result']['id']},{'_id':0})
    assert child['from_user_id']==uid and child['to_user_id']=='trainer'
    assert child['inbox_root_id']==child['inbox_parent_id']==root
    assert child['body']==body['body'] and child['participant_user_ids']==sorted([uid,'trainer'])
    after=db.messages.find_one({'id':root},{'_id':0});after.pop(replies.SERIAL)
    assert after==original
    detail=client.get(url(root),headers=headers(*actor));assert detail.status_code==200,detail.text
    assert [m['id'] for m in detail.json()['messages']]==[root,child['id']]
    assert detail.json()['messages'][1]['parent_message_id']==root
    assert detail.json()['lineage_kind']=='legacy_root_with_replies'
    inbox=client.get('/api/messages/inbox',headers=headers(*actor)).json()
    assert [x['conversation_id'] for x in inbox['items']]==[root]
    assert counts(db)=={'messages':4,'message_send_commands':1,'notifications':0}


@pytest.mark.parametrize('override',[{'from_user_id':'peer'},{'to_user_id':'peer'},{'visibility':'owner_visible'},{'inbox_root_id':'incoming-peer'},{'role':'admin'}])
def test_callers_cannot_override_author_audience_or_classification(client,isolated_app_database,override):
    db=seed(isolated_app_database);body=payload(client);before=counts(db)
    assert client.post(url()+'/replies',headers=headers(),json={**body,**override}).status_code==422
    assert counts(db)==before


@pytest.mark.parametrize('change',['sender_revoked','recipient_revoked','recipient_pending','recipient_disabled','recipient_minor','recipient_unknown','facility_inactive'])
def test_current_authority_changes_hold_without_message_command_or_asset_effect(client,isolated_app_database,change):
    db=seed(isolated_app_database);body=payload(client);before=counts(db)
    if change in {'sender_revoked','recipient_revoked','recipient_pending'}:
        db.account_memberships.update_one({'user_id':'owner' if change=='sender_revoked' else 'trainer'},
            {'$set':{'membership_status':'pending_review' if change=='recipient_pending' else 'revoked'}})
    elif change=='facility_inactive':db.barns.update_one({'id':BARN},{'$set':{'status':'inactive'}})
    else:db.users.update_one({'id':'trainer'},{'$set':{'disabled':True} if change=='recipient_disabled' else {'minor_status':'minor_13_to_17' if change=='recipient_minor' else 'unknown'}})
    response=client.post(url()+'/replies',headers=headers(),json=body)
    assert response.status_code in {401,403,404,409},response.text
    assert counts(db)==before
    assert db.message_attachments.count_documents({})==0


@pytest.mark.parametrize('change',['membership','adult_age','facility'])
def test_revocation_between_snapshot_guard_and_fence_cannot_commit(client,isolated_app_database,monkeypatch,change):
    db=seed(isolated_app_database);body=payload(client);original=replies.attachment_rows;changed=[]
    async def interleave(*args,**kwargs):
        result=await original(*args,**kwargs)
        if not changed:
            changed.append(True)
            if change=='membership':db.account_memberships.update_one({'user_id':'trainer'},{'$set':{'membership_status':'revoked'}})
            elif change=='adult_age':db.users.update_one({'id':'trainer'},{'$set':{'minor_status':'under_13'}})
            else:db.barns.update_one({'id':BARN},{'$set':{'status':'inactive'}})
        return result
    monkeypatch.setattr(replies,'attachment_rows',interleave)
    response=client.post(url()+'/replies',headers=headers(),json=body)
    assert changed and response.status_code in {403,404,409},response.text
    assert counts(db)=={'messages':3,'message_send_commands':0,'notifications':0}
    for name in ('users','account_memberships','barns','messages'):
        assert db[name].count_documents({replies.SERIAL:{'$exists':True}})==0


def test_concurrent_identical_request_is_once_only_and_mismatch_never_overwrites(client,isolated_app_database):
    db=seed(isolated_app_database);body=payload(client)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:client.post(url()+'/replies',headers=headers(),json=body),range(2)))
    assert [x.status_code for x in results]==[201,201],[x.text for x in results]
    assert results[0].json()['result']==results[1].json()['result']
    assert counts(db)=={'messages':4,'message_send_commands':1,'notifications':0}
    wrong=client.post(url()+'/replies',headers=headers(),json={**body,'body':'Different attempted body'})
    assert wrong.status_code==409 and counts(db)['messages']==4


def test_stale_version_and_foreign_parent_or_root_cannot_create_reply(client,isolated_app_database):
    db=seed(isolated_app_database);body=payload(client);before=counts(db)
    assert client.post(url()+'/replies',headers=headers(),json={**body,'expected_context_version':'0'*64}).status_code==409
    assert client.post(url()+'/replies',headers=headers(),json={**body,'parent_message_id':'incoming-rider'}).status_code==404
    assert client.post(url('incoming-rider')+'/replies',headers=headers(),json=body).status_code==404
    assert counts(db)==before


def test_unknown_response_after_commit_is_reconciled_without_another_send(client,isolated_app_database,monkeypatch):
    db=seed(isolated_app_database);body=payload(client);original=replies.transact
    async def response_lost(*args):
        await original(*args)
        raise HTTPException(503,{'code':'synthetic_response_lost_after_commit'})
    monkeypatch.setattr(replies,'transact',response_lost)
    assert client.post(url()+'/replies',headers=headers(),json=body).status_code==503
    receipt=client.get(url()+'/reply-receipts/'+body['request_id'],headers=headers())
    assert receipt.status_code==200 and receipt.json()['state']=='completed'
    assert 'body' not in receipt.json() and counts(db)=={'messages':4,'message_send_commands':1,'notifications':0}
    monkeypatch.setattr(replies,'transact',original)
    replay=client.post(url()+'/replies',headers=headers(),json=body)
    assert replay.status_code==201 and replay.json()['replayed'] is True
    assert counts(db)['messages']==4


@pytest.mark.parametrize('root_extra',[{'horse_id':'any-horse'},{'student_profile_id':'student'},{'program_id':'any-program'}])
def test_unfinished_contextual_contact_writer_fences_are_truthfully_held(client,isolated_app_database,root_extra):
    db=seed(isolated_app_database);db.messages.update_one({'id':'incoming-owner'},{'$set':root_extra})
    result=client.get(url(),headers=headers())
    # An unresolved student pointer is held by existing read authority too.
    if result.status_code==200:
        assert result.json()['capabilities']['reply'] is False
        response=client.post(url()+'/replies',headers=headers(),json={
            'request_id':'reply-held-20261019','parent_message_id':'incoming-owner','expected_context_version':result.json()['context_version'],'body':'Must stay private','attachment_ids':[]})
        assert response.status_code in {403,404,409}
    else:assert result.status_code==404
    assert counts(db)=={'messages':3,'message_send_commands':0,'notifications':0}


def test_guarded_minor_root_remains_readable_to_current_guardian_but_cannot_reply(client,isolated_app_database):
    db=seed(isolated_app_database);guardian_record(db)
    read=client.get(url('guarded'),headers=headers('guardian','parent'));assert read.status_code==200,read.text
    assert read.json()['capabilities']['reply'] is False
    result=client.post(url('guarded')+'/replies',headers=headers('guardian','parent'),json={
        'request_id':'reply-held-guardian','parent_message_id':'guarded','expected_context_version':read.json()['context_version'],'body':'Held minor reply','attachment_ids':[]})
    assert result.status_code==409,result.text
    assert counts(db)=={'messages':4,'message_send_commands':0,'notifications':0}


def open_draft(client,body,root='incoming-owner'):
    response=client.post('/api/recovery-drafts/open',headers=headers(),json={'adapter':'participant_reply','subject_id':root,
        'record_id':body['parent_message_id'],'source_version':body['expected_context_version']})
    assert response.status_code==200,response.text
    return response.json()


def cipher(opened,payload):
    nonce=os.urandom(12);revision=opened['revision']+1
    aad=recovery.canonical({**opened['binding'],'revision':revision})
    data=AESGCM(recovery.unb64(opened['key_b64'])).encrypt(nonce,recovery.canonical(payload),aad)
    return {'expected_revision':opened['revision'],'write_id':'reply-private-write-20261019','nonce_b64':recovery.b64(nonce),'ciphertext_b64':recovery.b64(data)}


def private_file(client,opened):
    attachment_id=str(uuid.uuid4());content=b'synthetic private attachment';nonce=os.urandom(12)
    key=recovery.unb64(opened['key_b64']);draft=opened['draft_id']
    from core.recovery_attachments import aad
    def encrypt(part,data):
        nonce=os.urandom(12)
        return {'nonce_b64':recovery.b64(nonce),'ciphertext_b64':recovery.b64(AESGCM(key).encrypt(nonce,data,aad(draft,attachment_id,part)))}
    manifest={'name':'Synthetic.pdf','type':'application/pdf','size':len(content),'sha256':hashlib.sha256(content).hexdigest(),'chunks':1}
    path=f'/api/recovery-drafts/{draft}/attachments/{attachment_id}'
    for suffix,data in [('',encrypt('manifest',recovery.canonical(manifest))),('/chunks/0',encrypt('0',content))]:
        response=client.put(path+suffix,headers=headers(),json=data);assert response.status_code==200,response.text
    response=client.post(path+'/complete',headers=headers());assert response.status_code==200,response.text
    prepared=client.post(path+'/message-attachment',headers=headers());assert prepared.status_code==200,prepared.text
    return prepared.json()['attachment_id'],content


def test_conversation_draft_is_private_recovers_unsent_and_revocation_holds_key_release(client,isolated_app_database):
    db=seed(isolated_app_database);body=payload(client);opened=open_draft(client,body)
    saved=client.put('/api/recovery-drafts/'+opened['draft_id'],headers=headers(),json=cipher(opened,{'form':{'body':'Interrupted PRIVATE REPLY','attachment_ids':[]},'pendingCreate':None}))
    assert saved.status_code==200,saved.text
    restored=client.get('/api/recovery-drafts/'+opened['draft_id'],headers=headers());assert restored.status_code==200,restored.text
    snap=restored.json()['snapshot'];plain=AESGCM(recovery.unb64(restored.json()['key_b64'])).decrypt(recovery.unb64(snap['nonce_b64']),recovery.unb64(snap['ciphertext_b64']),recovery.canonical({**restored.json()['binding'],'revision':1}))
    assert json.loads(plain)['form']['body']=='Interrupted PRIVATE REPLY'
    assert client.get('/api/recovery-drafts/'+opened['draft_id'],headers=headers('peer','horse_owner')).status_code==404
    db.account_memberships.update_one({'user_id':'trainer'},{'$set':{'membership_status':'revoked'}})
    denied=client.get('/api/recovery-drafts/'+opened['draft_id'],headers=headers())
    assert denied.status_code in {403,404,409} and 'key_b64' not in denied.text and 'PRIVATE REPLY' not in denied.text
    assert db.private_input_recovery.count_documents({})==1 and counts(db)=={'messages':3,'message_send_commands':0,'notifications':0}


def test_private_attachment_binds_atomically_to_reply_and_download_rechecks_current_root(client,isolated_app_database):
    db=seed(isolated_app_database);body=payload(client);opened=open_draft(client,body);identity,content=private_file(client,opened)
    body['attachment_ids']=[identity]
    sent=client.post(url()+'/replies',headers=headers(),json=body);assert sent.status_code==201,sent.text
    mid=sent.json()['result']['id'];bound=db.message_attachments.find_one({'id':identity});assert bound['message_id']==mid
    assert db.private_recovery_attachments.find_one({'draft_id':opened['draft_id']})['dependencies'][-1]['state']=='accepted'
    download=f'/api/messages/{mid}/attachments/{identity}/download'
    received=client.get(download,headers=headers('trainer','trainer'));assert received.status_code==200,received.text
    assert received.content==content
    db.account_memberships.update_one({'user_id':'trainer'},{'$set':{'membership_status':'revoked'}})
    denied=client.get(download,headers=headers('trainer','trainer'))
    assert denied.status_code in {401,403,404} and content.decode() not in denied.text
    assert counts(db)['messages']==4


def test_unrelated_or_previously_bound_asset_has_no_reply_or_generic_composer_bridge(client,isolated_app_database):
    db=seed(isolated_app_database);body=payload(client);opened=open_draft(client,body);identity,_=private_file(client,opened)
    before=counts(db)
    other=row('another-root','owner');db.messages.insert_one(other)
    wrong=payload(client,root='another-root',request_id='reply-other-root-20261019',attachment_ids=[identity])
    assert client.post(url('another-root')+'/replies',headers=headers(),json=wrong).status_code==409
    generic=client.post('/api/messages',headers=headers(),json={'subject':'Legacy bridge','body':'Not a participant command','to_user_id':'trainer','attachment_ids':[identity]})
    assert generic.status_code==422,generic.text
    assert db.message_attachments.find_one({'id':identity})['message_id'] is None
    assert db.messages.count_documents({})==before['messages']+1
    assert db.message_send_commands.count_documents({})==0


def test_new_adapter_supports_current_256char_message_ids_without_widening_old_adapter_limits(client,isolated_app_database):
    db=seed(isolated_app_database);root='R'*256;db.messages.insert_one(row(root,'owner'))
    body=payload(client,root=root);opened=open_draft(client,body,root)
    assert opened['binding']['subject_id']==root and opened['binding']['record_id']==root
    prior=client.post('/api/recovery-drafts/open',headers=headers(),json={'adapter':'message_composer','subject_id':'x'*201})
    assert prior.status_code==422


def test_restricted_root_blocks_receipt_private_restore_and_existing_asset_download(client,isolated_app_database):
    db=seed(isolated_app_database);body=payload(client);opened=open_draft(client,body);identity,_=private_file(client,opened)
    body['attachment_ids']=[identity]
    saved=client.post(url()+'/replies',headers=headers(),json=body);assert saved.status_code==201,saved.text
    mid=saved.json()['result']['id']
    db.messages.update_one({'id':'incoming-owner'},{'$set':{'visibility':'internal'}})
    for path in [url(),url()+'/reply-receipts/'+body['request_id'],'/api/recovery-drafts/'+opened['draft_id'],f'/api/messages/{mid}/attachments/{identity}/download']:
        result=client.get(path,headers=headers())
        assert result.status_code in {403,404,409},result.text
        assert 'key_b64' not in result.text and 'Synthetic.pdf' not in result.text and 'synthetic private attachment' not in result.text
    assert counts(db)=={'messages':4,'message_send_commands':1,'notifications':0}


def test_attachment_custody_revocation_after_guard_aborts_entire_reply(client,isolated_app_database,monkeypatch):
    db=seed(isolated_app_database);body=payload(client);opened=open_draft(client,body);identity,_=private_file(client,opened);body['attachment_ids']=[identity]
    original=replies.accept_attachment;changed=[]
    async def interleave(*args,**kwargs):
        if not changed:
            changed.append(True)
            db.private_recovery_attachments.update_one({'draft_id':opened['draft_id']},{'$set':{'state':'discarded'}})
        return await original(*args,**kwargs)
    monkeypatch.setattr(replies,'accept_attachment',interleave)
    result=client.post(url()+'/replies',headers=headers(),json=body)
    assert changed and result.status_code in {403,404,409},result.text
    assert counts(db)=={'messages':3,'message_send_commands':0,'notifications':0}
    assert db.message_attachments.find_one({'id':identity})['message_id'] is None
    assert not any(dep.get('state')=='accepted' for dep in db.private_recovery_attachments.find_one({'draft_id':opened['draft_id']})['dependencies'])


def test_exception_after_message_insert_rolls_back_domain_receipt_and_authority_markers(client,isolated_app_database,monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection
    db=seed(isolated_app_database);body=payload(client);original=AsyncIOMotorCollection.insert_one;reached=[]
    async def insert(collection,document,*args,**kwargs):
        result=await original(collection,document,*args,**kwargs)
        if collection.name=='messages' and document.get(replies.MARKER):
            reached.append(True)
            raise HTTPException(409,'Synthetic fault after insert before commit')
        return result
    monkeypatch.setattr(AsyncIOMotorCollection,'insert_one',insert)
    result=client.post(url()+'/replies',headers=headers(),json=body)
    assert reached and result.status_code==409,result.text
    assert counts(db)=={'messages':3,'message_send_commands':0,'notifications':0}
    for name in ('users','account_memberships','barns','messages'):
        assert db[name].count_documents({replies.SERIAL:{'$exists':True}})==0
    receipt=client.get(url()+'/reply-receipts/'+body['request_id'],headers=headers())
    assert receipt.status_code==200 and receipt.json()['state']=='unknown'


def test_completed_own_receipt_is_retained_history_not_permission_for_fresh_reply(client,isolated_app_database):
    db=seed(isolated_app_database);body=payload(client);opened=open_draft(client,body)
    saved=client.post(url()+'/replies',headers=headers(),json=body);assert saved.status_code==201,saved.text
    db.account_memberships.update_one({'user_id':'trainer'},{'$set':{'membership_status':'revoked'}})
    receipt=client.get(url()+'/reply-receipts/'+body['request_id'],headers=headers())
    assert receipt.status_code==200 and receipt.json()['state']=='completed'
    restored=client.get('/api/recovery-drafts/'+opened['draft_id'],headers=headers());assert restored.status_code==200,restored.text
    second=client.post(url()+'/replies',headers=headers(),json={**body,'request_id':'fresh-forbidden-reply'})
    assert second.status_code==409,second.text
    assert counts(db)=={'messages':4,'message_send_commands':1,'notifications':0}


def test_root_reclassified_while_loading_children_cannot_release_original_body(client,isolated_app_database,monkeypatch):
    db=seed(isolated_app_database);original=replies.children;changed=[]
    async def interleave(*args,**kwargs):
        result=await original(*args,**kwargs)
        if not changed:
            changed.append(True)
            db.messages.update_one({'id':'incoming-owner'},{'$set':{'visibility':'internal'}})
        return result
    monkeypatch.setattr(replies,'children',interleave)
    result=client.get(url(),headers=headers())
    assert changed and result.status_code in {404,409},result.text
    assert 'Addressed content' not in result.text


def test_child_reclassified_after_projection_cannot_release_reply_body(client,isolated_app_database,monkeypatch):
    db=seed(isolated_app_database);body=payload(client)
    saved=client.post(url()+'/replies',headers=headers(),json=body);assert saved.status_code==201,saved.text
    child=saved.json()['result']['id'];original=replies.authority;changed=[]
    async def interleave(*args,**kwargs):
        result=await original(*args,**kwargs)
        if not changed:
            changed.append(True)
            db.messages.update_one({'id':child},{'$set':{'visibility':'internal'}})
        return result
    monkeypatch.setattr(replies,'authority',interleave)
    result=client.get(url(),headers=headers())
    assert changed and result.status_code in {404,409},result.text
    assert body['body'] not in result.text


def test_root_reclassified_while_loading_receipt_cannot_release_paired_identifiers(client,isolated_app_database,monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection
    db=seed(isolated_app_database);body=payload(client)
    saved=client.post(url()+'/replies',headers=headers(),json=body);assert saved.status_code==201,saved.text
    child=saved.json()['result']['id'];original=AsyncIOMotorCollection.find_one;changed=[]
    async def interleave(collection,query,*args,**kwargs):
        result=await original(collection,query,*args,**kwargs)
        if collection.name=='message_send_commands' and query.get('actor_id')=='owner' and not changed:
            changed.append(True)
            db.messages.update_one({'id':'incoming-owner'},{'$set':{'visibility':'internal'}})
        return result
    monkeypatch.setattr(AsyncIOMotorCollection,'find_one',interleave)
    result=client.get(url()+'/reply-receipts/'+body['request_id'],headers=headers())
    assert changed and result.status_code in {404,409},result.text
    assert child not in result.text


def test_root_reclassified_after_draft_owned_check_cannot_release_recovery_key(client,isolated_app_database,monkeypatch):
    db=seed(isolated_app_database);body=payload(client);opened=open_draft(client,body)
    original=recovery.RecoveryStore._decrypt_snapshot;changed=[]
    def interleave(*args,**kwargs):
        result=original(*args,**kwargs)
        if not changed:
            changed.append(True)
            db.messages.update_one({'id':'incoming-owner'},{'$set':{'visibility':'internal'}})
        return result
    monkeypatch.setattr(recovery.RecoveryStore,'_decrypt_snapshot',interleave)
    result=client.get('/api/recovery-drafts/'+opened['draft_id'],headers=headers())
    assert changed and result.status_code in {404,409},result.text
    assert 'key_b64' not in result.text


def test_root_reclassified_during_file_read_cannot_release_existing_download_bytes(client,isolated_app_database,monkeypatch):
    from core import recovery_attachments
    db=seed(isolated_app_database);body=payload(client);opened=open_draft(client,body);identity,content=private_file(client,opened)
    sent=client.post(url()+'/replies',headers=headers(),json={**body,'attachment_ids':[identity]});assert sent.status_code==201,sent.text
    mid=sent.json()['result']['id'];original=recovery_attachments.raw_file;changed=[]
    async def interleave(*args,**kwargs):
        result=await original(*args,**kwargs)
        if not changed:
            changed.append(True)
            db.messages.update_one({'id':'incoming-owner'},{'$set':{'visibility':'internal'}})
        return result
    monkeypatch.setattr(recovery_attachments,'raw_file',interleave)
    result=client.get(f'/api/messages/{mid}/attachments/{identity}/download',headers=headers('trainer','trainer'))
    assert changed and result.status_code in {404,409},result.text
    assert content not in result.content


def test_competing_distinct_commands_at_one_context_commit_only_one_reply(client,isolated_app_database):
    db=seed(isolated_app_database);body=payload(client)
    commands=[{**body,'request_id':'distinct-reply-'+str(i)} for i in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses=list(pool.map(lambda value:client.post(url()+'/replies',headers=headers(),json=value),commands))
    assert sorted(r.status_code for r in responses)==[201,409],[r.text for r in responses]
    assert counts(db)=={'messages':4,'message_send_commands':1,'notifications':0}


def test_transaction_unavailable_does_not_fall_back_to_sequential_domain_writes(client,isolated_app_database,monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    from pymongo.errors import InvalidOperation
    db=seed(isolated_app_database);body=payload(client)
    async def unavailable(*args,**kwargs):raise InvalidOperation('Synthetic transaction unavailable')
    monkeypatch.setattr(AsyncIOMotorClient,'start_session',unavailable)
    result=client.post(url()+'/replies',headers=headers(),json=body)
    assert result.status_code==503 and result.json()['detail']['code']=='participant_reply_unknown'
    assert counts(db)=={'messages':3,'message_send_commands':0,'notifications':0}
