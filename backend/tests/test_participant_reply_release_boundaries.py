"""Actual JWT/loopback Mongo regressions for final PIN02A source release."""
from motor.motor_asyncio import AsyncIOMotorCollection
import pytest
from core import participant_replies as replies
from test_participant_inbox_reads import seed,headers,BARN
from test_participant_replies import url,payload,counts,open_draft,private_file,cipher


@pytest.mark.parametrize('change',['membership','age','facility'])
def test_completed_duplicate_post_hides_result_after_actor_context_revoked(client,isolated_app_database,monkeypatch,change):
    db=seed(isolated_app_database);body=payload(client)
    sent=client.post(url()+'/replies',headers=headers(),json=body);assert sent.status_code==201,sent.text
    mid=sent.json()['result']['id'];original=AsyncIOMotorCollection.find_one;changed=[]
    async def interleave(collection,query,*args,**kwargs):
        result=await original(collection,query,*args,**kwargs)
        if collection.name=='message_send_commands' and query.get('_id') and kwargs.get('session') is not None and not changed:
            changed.append(True)
            if change=='membership':db.account_memberships.update_one({'user_id':'owner'},{'$set':{'membership_status':'revoked'}})
            elif change=='age':db.users.update_one({'id':'owner'},{'$set':{'minor_status':'under_13'}})
            else:db.barns.update_one({'id':BARN},{'$set':{'status':'inactive'}})
        return result
    monkeypatch.setattr(AsyncIOMotorCollection,'find_one',interleave)
    result=client.post(url()+'/replies',headers=headers(),json=body)
    assert changed and counts(db)=={'messages':4,'message_send_commands':1,'notifications':0}
    assert result.status_code in {401,403,404,409},result.text
    assert mid not in result.text


@pytest.mark.parametrize('change',['membership','age'])
def test_late_staff_authority_revoke_in_download_final_source_read_hides_bytes(client,isolated_app_database,monkeypatch,change):
    db=seed(isolated_app_database);body=payload(client);opened=open_draft(client,body);identity,content=private_file(client,opened)
    sent=client.post(url()+'/replies',headers=headers(),json={**body,'attachment_ids':[identity]});assert sent.status_code==201,sent.text
    mid=sent.json()['result']['id'];original=AsyncIOMotorCollection.find;reads=[];changed=[]
    class Cursor:
        def __init__(self,value):self.value=value
        async def to_list(self,*args,**kwargs):
            result=await self.value.to_list(*args,**kwargs)
            reads.append(True)
            if len(reads)==2:
                changed.append(True)
                if change=='membership':db.account_memberships.update_one({'user_id':'trainer'},{'$set':{'membership_status':'revoked'}})
                else:db.users.update_one({'id':'trainer'},{'$set':{'minor_status':'under_13'}})
            return result
    def interleave(collection,query,*args,**kwargs):
        result=original(collection,query,*args,**kwargs)
        return Cursor(result) if collection.name=='message_attachments' and query.get('id')==identity and query.get('barn_id')==BARN else result
    monkeypatch.setattr(AsyncIOMotorCollection,'find',interleave)
    result=client.get(f'/api/messages/{mid}/attachments/{identity}/download',headers=headers('trainer','trainer'))
    assert changed and counts(db)=={'messages':4,'message_send_commands':1,'notifications':0}
    assert result.status_code in {401,403,404,409},result.text
    assert content not in result.content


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


def test_receipt_hides_identifiers_when_scope_is_revoked_during_final_projection(client,isolated_app_database,monkeypatch):
    db=seed(isolated_app_database);body=payload(client)
    sent=client.post(url()+'/replies',headers=headers(),json=body);assert sent.status_code==201,sent.text
    mid=sent.json()['result']['id'];original=replies.children;reads=[];changed=[]
    async def interleave(*args,**kwargs):
        result=await original(*args,**kwargs);reads.append(True)
        if len(reads)==2:
            changed.append(True)
            db.account_memberships.update_one({'user_id':'owner'},{'$set':{'membership_status':'revoked'}})
        return result
    monkeypatch.setattr(replies,'children',interleave)
    result=client.get(url()+'/reply-receipts/'+body['request_id'],headers=headers())
    assert changed and counts(db)=={'messages':4,'message_send_commands':1,'notifications':0}
    assert result.status_code in {401,403,404,409},result.text
    assert mid not in result.text


def test_unsent_draft_hides_key_if_actor_revoked_after_final_contact_guard(client,isolated_app_database,monkeypatch):
    db=seed(isolated_app_database);body=payload(client);opened=open_draft(client,body)
    original=replies.authority;checks=[];changed=[]
    async def interleave(*args,**kwargs):
        result=await original(*args,**kwargs);checks.append(True)
        # Each authorize_recovery uses state augmentation then a fresh-contact
        # check; the fourth check is inside final snapshot validation.
        if len(checks)==4:
            changed.append(True)
            db.account_memberships.update_one({'user_id':'owner'},{'$set':{'membership_status':'revoked'}})
        return result
    monkeypatch.setattr(replies,'authority',interleave)
    result=client.get('/api/recovery-drafts/'+opened['draft_id'],headers=headers())
    assert changed and counts(db)=={'messages':3,'message_send_commands':0,'notifications':0}
    assert result.status_code in {401,403,404,409},result.text
    assert 'key_b64' not in result.text
