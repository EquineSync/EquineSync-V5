"""Independent exact-head PIN02A current-authority and atomicity probes."""
from motor.motor_asyncio import AsyncIOMotorCollection
from fastapi import HTTPException
import pytest
from core import participant_replies as replies
from core import recovery_attachments
from test_participant_inbox_reads import seed,headers,BARN
from test_participant_replies import url,payload,counts,open_draft,private_file,cipher

@pytest.mark.parametrize('change',['actor_membership','actor_age','facility_status'])
def test_completed_post_replay_rechecks_current_read_after_snapshot_lookup(client,isolated_app_database,monkeypatch,change):
    db=seed(isolated_app_database);body=payload(client);sent=client.post(url()+'/replies',headers=headers(),json=body);assert sent.status_code==201,sent.text
    mid=sent.json()['result']['id'];original=AsyncIOMotorCollection.find_one;changed=[]
    async def interleave(collection,query,*args,**kwargs):
        result=await original(collection,query,*args,**kwargs)
        if collection.name=='message_send_commands' and query.get('_id') and kwargs.get('session') is not None and not changed:
            changed.append(True)
            if change=='actor_membership':db.account_memberships.update_one({'user_id':'owner'},{'$set':{'membership_status':'revoked'}})
            elif change=='actor_age':db.users.update_one({'id':'owner'},{'$set':{'minor_status':'under_13'}})
            else:db.barns.update_one({'id':BARN},{'$set':{'status':'inactive'}})
        return result
    monkeypatch.setattr(AsyncIOMotorCollection,'find_one',interleave)
    response=client.post(url()+'/replies',headers=headers(),json=body)
    assert changed
    assert counts(db)=={'messages':4,'message_send_commands':1,'notifications':0}
    assert response.status_code in {401,403,404,409},response.text
    assert mid not in response.text

@pytest.mark.parametrize('change',['actor_membership','actor_disabled','facility_status'])
def test_detail_cannot_release_private_body_after_current_scope_revoked_during_child_reads(client,isolated_app_database,monkeypatch,change):
    db=seed(isolated_app_database);original=replies.children;changed=[]
    async def interleave(*args,**kwargs):
        rows=await original(*args,**kwargs)
        if not changed:
            changed.append(True)
            if change=='actor_membership':db.account_memberships.update_one({'user_id':'owner'},{'$set':{'membership_status':'revoked'}})
            elif change=='actor_disabled':db.users.update_one({'id':'owner'},{'$set':{'disabled':True}})
            else:db.barns.update_one({'id':BARN},{'$set':{'status':'inactive'}})
        return rows
    monkeypatch.setattr(replies,'children',interleave)
    response=client.get(url(),headers=headers())
    assert changed and counts(db)=={'messages':3,'message_send_commands':0,'notifications':0}
    assert response.status_code in {401,403,404,409},response.text
    assert 'Addressed content incoming-owner' not in response.text

@pytest.mark.parametrize('change',['actor_disabled','actor_role','root_internal'])
def test_new_send_current_change_before_authority_fences_yields_zero_effect(client,isolated_app_database,monkeypatch,change):
    db=seed(isolated_app_database);body=payload(client);original=replies.attachment_rows;changed=[]
    async def interleave(*args,**kwargs):
        rows=await original(*args,**kwargs)
        if not changed:
            changed.append(True)
            if change=='actor_disabled':db.users.update_one({'id':'owner'},{'$set':{'disabled':True}})
            elif change=='actor_role':db.account_memberships.update_one({'user_id':'owner'},{'$set':{'role':'trainer'}})
            else:db.messages.update_one({'id':'incoming-owner'},{'$set':{'visibility':'internal'}})
        return rows
    monkeypatch.setattr(replies,'attachment_rows',interleave)
    response=client.post(url()+'/replies',headers=headers(),json=body)
    assert changed and response.status_code in {401,403,404,409},response.text
    assert counts(db)=={'messages':3,'message_send_commands':0,'notifications':0}
    for collection in ['users','account_memberships','messages','barns']:assert db[collection].count_documents({replies.SERIAL:{'$exists':True}})==0


def test_second_asset_fault_rolls_back_first_accepted_dependency_and_all_bindings(client,isolated_app_database,monkeypatch):
    db=seed(isolated_app_database);body=payload(client);opened=open_draft(client,body);first,_=private_file(client,opened);second,_=private_file(client,opened);body['attachment_ids']=[first,second]
    original=replies.accept_attachment;accepted=[];before_files=list(db.private_recovery_attachments.find({}));before_draft=db.private_input_recovery.find_one({'draft_id':opened['draft_id']})
    async def interleave(*args,**kwargs):
        if accepted:raise HTTPException(409,'Synthetic failure while accepting second asset')
        result=await original(*args,**kwargs);accepted.append(True);return result
    monkeypatch.setattr(replies,'accept_attachment',interleave)
    response=client.post(url()+'/replies',headers=headers(),json=body)
    assert accepted and response.status_code==409,response.text
    assert counts(db)=={'messages':3,'message_send_commands':0,'notifications':0}
    for identity in [first,second]:assert db.message_attachments.find_one({'id':identity})['message_id'] is None
    assert list(db.private_recovery_attachments.find({}))==before_files
    assert db.private_input_recovery.find_one({'draft_id':opened['draft_id']})==before_draft


def test_download_late_attachment_revocation_does_not_release_bytes(client,isolated_app_database,monkeypatch):
    db=seed(isolated_app_database);body=payload(client);opened=open_draft(client,body);identity,content=private_file(client,opened)
    sent=client.post(url()+'/replies',headers=headers(),json={**body,'attachment_ids':[identity]});assert sent.status_code==201,sent.text
    mid=sent.json()['result']['id'];original=recovery_attachments.raw_file;changed=[]
    async def interleave(*args,**kwargs):
        result=await original(*args,**kwargs)
        if not changed:changed.append(True);db.message_attachments.update_one({'id':identity},{'$set':{'status':'revoked'}})
        return result
    monkeypatch.setattr(recovery_attachments,'raw_file',interleave)
    response=client.get(f'/api/messages/{mid}/attachments/{identity}/download',headers=headers('trainer','trainer'))
    assert changed and response.status_code in {401,403,404,409},response.text
    assert content not in response.content and counts(db)=={'messages':4,'message_send_commands':1,'notifications':0}

@pytest.mark.parametrize('change',['actor_membership','root_internal'])
def test_completed_own_draft_rechecks_current_read_after_last_receipt_resolution(client,isolated_app_database,monkeypatch,change):
    db=seed(isolated_app_database);body=payload(client);opened=open_draft(client,body)
    saved=client.put('/api/recovery-drafts/'+opened['draft_id'],headers=headers(),json=cipher(opened,{'form':{'body':'Private continuity draft note','attachment_ids':[]},'pendingCreate':None}));assert saved.status_code==200,saved.text
    sent=client.post(url()+'/replies',headers=headers(),json=body);assert sent.status_code==201,sent.text
    original=AsyncIOMotorCollection.find_one;lookups=[];changed=[]
    async def interleave(collection,query,*args,**kwargs):
        result=await original(collection,query,*args,**kwargs)
        if collection.name=='message_send_commands' and query.get('action')==replies.ACTION and query.get('actor_id')=='owner' and query.get('source_version')==body['expected_context_version']:
            lookups.append(True)
            if len(lookups)==2:
                changed.append(True)
                if change=='actor_membership':db.account_memberships.update_one({'user_id':'owner'},{'$set':{'membership_status':'revoked'}})
                else:db.messages.update_one({'id':'incoming-owner'},{'$set':{'visibility':'internal'}})
        return result
    monkeypatch.setattr(AsyncIOMotorCollection,'find_one',interleave)
    response=client.get('/api/recovery-drafts/'+opened['draft_id'],headers=headers())
    assert changed and counts(db)=={'messages':4,'message_send_commands':1,'notifications':0}
    assert response.status_code in {401,403,404,409},response.text
    assert 'key_b64' not in response.text
