"""PIN01 addressed read/lineage contract: normal JWT, isolated local Mongo.

No send, seen, acknowledgment, reply, download, provider or UI activation.
"""
from copy import deepcopy
import json
import pytest
from core.auth import create_token

BARN = 'participant_inbox_audit'
ACTORS = [('owner','horse_owner'),('rider','rider'),('guardian','parent')]


def headers(uid='owner', role='horse_owner', barn=BARN):
    return {'Authorization': 'Bearer '+create_token(uid,role,BARN), 'X-Active-Barn':barn}


def membership(db,uid,role,barn=BARN,status='active'):
    db.account_memberships.insert_one({'id':f'member-{uid}-{barn}','user_id':uid,'account_id':barn,'barn_id':barn,'account_type':'facility','role':role,'role_status':'active','membership_status':status})


def row(identity,recipient,**extra):
    return {'id':identity,'barn_id':BARN,'from_user_id':'trainer','to_user_id':recipient,'subject':'Lesson plans','body':f'Addressed content {identity}','visibility':'staff_only','created_at':'2026-10-19T01:00:00Z','read':False,'read_by':[],**extra}


def seed(db):
    db.barns.insert_many([{'id':BARN,'name':'Synthetic barn','status':'active'},{'id':'other-barn','name':'Other barn','status':'active'}])
    for uid,role in ACTORS+[('trainer','trainer'),('peer','horse_owner'),('other-guardian','parent'),('teen','rider')]:
        db.users.insert_one({'id':uid,'barn_id':BARN,'role':role,'full_name':uid.title(),'email':uid+'@example.invalid','email_verified':True,'account_status':'active','role_status':'active','minor_status':'minor_13_to_17' if uid=='teen' else 'adult'})
        membership(db,uid,role)
    db.messages.insert_many([row('incoming-'+uid,uid) for uid,_ in ACTORS])
    return db


def list_body(client,actor=('owner','horse_owner'),**params):
    response=client.get('/api/messages/inbox',headers=headers(*actor),params=params)
    assert response.status_code==200,response.text
    return response.json()


@pytest.mark.parametrize('actor',ACTORS)
def test_current_addressed_read_and_own_outgoing_have_separate_immutable_roots(client,isolated_app_database,actor):
    db=seed(isolated_app_database);uid,_=actor
    db.messages.insert_one(row('outgoing-'+uid,'trainer',from_user_id=uid,thread_id='same-untrusted-hint',in_reply_to='another-household',horse_id='shared-horse'))
    before=list(db.messages.find({}, {'_id':0}))
    inbox=list_body(client,actor)
    assert {item['conversation_id'] for item in inbox['items']}=={'incoming-'+uid,'outgoing-'+uid}
    for item in inbox['items']:
        response=client.get('/api/messages/conversations/'+item['conversation_id'],headers=headers(*actor))
        assert response.status_code==200,response.text
        body=response.json()
        assert body['conversation_id']==body['root_message_id']==item['conversation_id']
        assert len(body['messages'])==1 and body['messages'][0]['id']==item['conversation_id']
        assert body['lineage_kind']=='legacy_message_root'
        # The independently addressed adult root is reply-capable. The
        # separate outgoing horse-purpose root remains held in PIN02A.
        assert body['capabilities']=={'reply':item['conversation_id']=='incoming-'+uid,'acknowledge':False,'download_attachments':False}
    assert list(db.messages.find({}, {'_id':0}))==before
    assert db.message_send_commands.count_documents({})==db.notifications.count_documents({})==0


def test_unaddressed_role_notices_internal_and_peer_rows_are_not_conversations(client,isolated_app_database):
    db=seed(isolated_app_database)
    db.messages.insert_many([row('peer-private','peer'),row('role-notice',None,to_role='horse_owner'),row('barn-notice',None,visibility='owner_visible'),row('internal','owner',visibility='internal'),row('announcement','owner',announcement_id='broadcast-root'),row('protected','owner',communication_class='safeguarding'),row('cross-barn','owner',barn_id='other-barn')])
    body=list_body(client)
    assert [item['conversation_id'] for item in body['items']]==['incoming-owner']
    for identity in ['peer-private','role-notice','barn-notice','internal','announcement','protected','cross-barn','missing']:
        response=client.get('/api/messages/conversations/'+identity,headers=headers())
        assert response.status_code==404,response.text
        assert 'Addressed content' not in response.text



def test_a_provider_message_is_a_conversation_for_the_reader_it_names_only(client,isolated_app_database):
    # G-096: a service provider's message about a horse (core/provider_messaging.send_provider_message) reads here for
    # the person it names, read only. It once read for nobody, so the owner never saw it. Another owner here, never
    # named, still doesn't.
    db=seed(isolated_app_database)
    db.users.insert_one({'id':'vet','barn_id':'other-barn','role':'veterinarian','full_name':'Vet','account_status':'active','role_status':'active','minor_status':'adult'})
    db.messages.insert_one(row('provider','owner',from_user_id='vet',participant_user_ids=['owner','vet'],visibility='provider',horse_id='shared-horse',horse_name='Comet',provider_user_id='vet',provider_message=True))
    assert [item['conversation_id'] for item in list_body(client)['items']]==['provider','incoming-owner']
    response=client.get('/api/messages/conversations/provider',headers=headers())
    assert response.status_code==200,response.text
    assert response.json()['capabilities']['reply'] is False
    assert 'provider' not in {item['conversation_id'] for item in list_body(client,('peer','horse_owner'))['items']}
    response=client.get('/api/messages/conversations/provider',headers=headers('peer'))
    assert response.status_code==404,response.text
    assert 'Addressed content' not in response.text

@pytest.mark.parametrize('change',['revoked','pending_review','other_facility_only','wrong_role','disabled_user'])
def test_current_membership_dominates_stale_home_profile(client,isolated_app_database,change):
    db=seed(isolated_app_database)
    if change=='disabled_user':db.users.update_one({'id':'owner'},{'$set':{'disabled':True}})
    else:
        update={'membership_status':'revoked' if change=='revoked' else 'pending_review' if change=='pending_review' else 'active'}
        if change=='other_facility_only':update.update(barn_id='other-barn',account_id='other-barn')
        if change=='wrong_role':update['role']='trainer'
        db.account_memberships.update_one({'user_id':'owner'},{'$set':update})
    for path in ['/api/messages/inbox','/api/messages/conversations/incoming-owner']:
        response=client.get(path,headers=headers())
        assert response.status_code in {401,403,404},response.text
        assert 'Addressed content' not in response.text
    assert db.messages.count_documents({})==3


@pytest.mark.parametrize('actor',[('trainer','trainer'),('missing-user','horse_owner')])
def test_new_read_adapter_does_not_grant_staff_or_unknown_identity(client,isolated_app_database,actor):
    seed(isolated_app_database)
    assert client.get('/api/messages/inbox',headers=headers(*actor)).status_code in {401,403}


def test_selected_context_is_exact_and_cursor_cannot_select_another_context(client,isolated_app_database):
    db=seed(isolated_app_database);membership(db,'owner','horse_owner','other-barn')
    db.messages.insert_many([row('more-owner','owner'),row('other-current','owner',barn_id='other-barn')])
    first=list_body(client,limit=1)
    assert len(first['items'])==1 and first['next_cursor']
    second=client.get('/api/messages/inbox',headers=headers(barn='other-barn'))
    assert second.status_code==200 and [item['conversation_id'] for item in second.json()['items']]==['other-current']
    denied=client.get('/api/messages/inbox',headers=headers(barn='other-barn'),params={'cursor':first['next_cursor']})
    assert denied.status_code==422 and 'Addressed content' not in denied.text
    assert client.get('/api/messages/conversations/incoming-owner',headers=headers(barn='other-barn')).status_code==404


def test_private_context_is_truthful_and_never_falls_back_to_primary(client,isolated_app_database):
    db=seed(isolated_app_database)
    db.users.update_one({'id':'owner'},{'$set':{'workspace':'private','barn_id':'personal-owner'}})
    db.account_memberships.delete_many({'user_id':'owner'})
    db.account_memberships.insert_one({'id':'private-owner','user_id':'owner','account_id':'personal-owner','account_type':'individual_owner','barn_id':None,'role':'horse_owner','membership_status':'active'})
    db.messages.insert_one(row('primary-trap','owner',barn_id='primary'))
    response=client.get('/api/messages/inbox',headers={'Authorization':headers()['Authorization']})
    assert response.status_code==200,response.text
    assert response.json()['state']=='context_required' and response.json()['items']==[]
    assert client.get('/api/messages/conversations/primary-trap',headers={'Authorization':headers()['Authorization']}).status_code==404


def guardian_record(db):
    db.student_profiles.insert_one({'id':'student-teen','barn_id':BARN,'user_id':'teen','minor_status':'minor_13_to_17'})
    for guardian in ['guardian','other-guardian']:
        db.guardian_links.insert_one({'id':'link-'+guardian,'barn_id':BARN,'student_profile_id':'student-teen','guardian_user_id':guardian,'status':'active','authority_scopes':['COMMUNICATION'],'version':1})
    db.messages.insert_one(row('guarded','teen',participant_user_ids=['trainer','teen','guardian','other-guardian'],guardian_user_ids=['guardian','other-guardian'],student_profile_id='student-teen',student_profile_ids=['student-teen']))


def test_current_guardians_read_only_their_explicit_guarded_root_without_direct_minor_activation(client,isolated_app_database):
    db=seed(isolated_app_database);guardian_record(db)
    for actor in [('guardian','parent'),('other-guardian','parent')]:
        response=client.get('/api/messages/conversations/guarded',headers=headers(*actor))
        assert response.status_code==200,response.text
        assert response.json()['capabilities']['reply'] is False
        assert len(response.json()['participants'])==4
    assert client.get('/api/messages/conversations/guarded',headers=headers('teen','rider')).status_code in {403,404}
    assert 'guarded' not in {item['conversation_id'] for item in list_body(client)['items']}


@pytest.mark.parametrize('change',['revoked_link','missing_scope','expired','new_guardian_missing_from_original','unproved_cross_barn_link','unknown_student','missing_student'])
def test_guardian_link_and_every_guardian_source_is_current(client,isolated_app_database,change):
    db=seed(isolated_app_database);guardian_record(db)
    if change=='revoked_link':db.guardian_links.update_one({'guardian_user_id':'guardian'},{'$set':{'status':'revoked'}})
    if change=='missing_scope':db.guardian_links.update_one({'guardian_user_id':'guardian'},{'$set':{'authority_scopes':['BILLING_PAYMENT']}})
    if change=='expired':db.guardian_links.update_one({'guardian_user_id':'guardian'},{'$set':{'expires_at':'2020-01-01T00:00:00Z'}})
    if change=='new_guardian_missing_from_original':
        db.guardian_links.insert_one({'id':'new-link','barn_id':BARN,'student_profile_id':'student-teen','guardian_user_id':'owner','status':'active','authority_scopes':['COMMUNICATION'],'version':1})
    if change=='unproved_cross_barn_link':db.guardian_links.update_one({'guardian_user_id':'guardian'},{'$set':{'barn_id':'other-barn'}})
    if change=='unknown_student':db.student_profiles.update_one({'id':'student-teen'},{'$set':{'minor_status':'unknown'}})
    if change=='missing_student':db.student_profiles.delete_many({})
    response=client.get('/api/messages/conversations/guarded',headers=headers('guardian','parent'))
    assert response.status_code==404,response.text
    assert 'guarded' not in {item['conversation_id'] for item in list_body(client,('guardian','parent'))['items']}
    assert db.messages.find_one({'id':'guarded'})['body']=='Addressed content guarded'


def test_safe_projection_excludes_internals_and_unbound_attachment_metadata(client,isolated_app_database):
    db=seed(isolated_app_database)
    db.messages.update_one({'id':'incoming-owner'},{'$set':{'from_name':'trainer-secret@example.invalid','student_profile_ids':[], 'staff_note':'PRIVATE-INTERNAL','policy':{'secret':'PRIVATE-POLICY'},'delivery_recipient_policy':{'email':'PRIVATE-ADDRESS'},'send_command_key':'PRIVATE-COMMAND','storage_key':'PRIVATE-KEY','attachments':[{'id':'valid-file'},{'id':'other-file','filename':'PRIVATE-FILENAME'}]}})
    db.message_attachments.insert_many([{'id':'valid-file','message_id':'incoming-owner','barn_id':BARN,'status':'uploaded','filename':'Current care.pdf','mime_type':'application/pdf','byte_size':21,'object_key':'PRIVATE-STORAGE'}, {'id':'other-file','message_id':'incoming-peer','barn_id':BARN,'status':'uploaded','filename':'PRIVATE-FILENAME','mime_type':'application/pdf','byte_size':10}])
    response=client.get('/api/messages/conversations/incoming-owner',headers=headers())
    assert response.status_code==200,response.text
    body=response.json();text=json.dumps(body)
    assert set(body['messages'][0])=={'id','author','subject','body','created_at','state','attachments'}
    assert body['messages'][0]['author']=={'name':'Trainer','is_self':False}
    assert body['messages'][0]['attachments']==[{'id':'valid-file','filename':'Current care.pdf','mime_type':'application/pdf','byte_size':21}]
    for value in ['PRIVATE-','@example.invalid','student_profile','guardian_user','delivery_recipient','read_by','from_user_id','to_user_id','object_key','storage_key']:
        assert value not in text
    assert body['capabilities']['download_attachments'] is False
    assert response.headers['cache-control']=='no-store, private'


def test_stop_contact_does_not_delete_guardian_retained_history_or_grant_new_send(client,isolated_app_database):
    db=seed(isolated_app_database);guardian_record(db)
    db.minor_contact_restrictions.insert_one({'id':'stop-contact','student_profile_id':'student-teen','barn_id':BARN,'scope':'adult','adult_user_id':'trainer','guardian_user_id':'guardian','status':'active','reason':'PRIVATE-REASON'})
    response=client.get('/api/messages/conversations/guarded',headers=headers('guardian','parent'))
    assert response.status_code==200,response.text
    assert response.json()['capabilities']=={'reply':False,'acknowledge':False,'download_attachments':False}
    assert 'PRIVATE-REASON' not in response.text
    assert db.message_send_commands.count_documents({})==0


@pytest.mark.parametrize('change',['guardian_revoked','reader_membership_revoked'])
def test_authority_change_while_projection_loads_cannot_release_stale_private_content(client,isolated_app_database,monkeypatch,change):
    from motor.motor_asyncio import AsyncIOMotorCollection
    db=seed(isolated_app_database);guardian_record(db)
    original=AsyncIOMotorCollection.find
    changed=[]
    class Cursor:
        def __init__(self,value):self.value=value
        async def to_list(self,*args,**kwargs):
            rows=await self.value.to_list(*args,**kwargs)
            if not changed:
                changed.append(True)
                if change=='guardian_revoked':db.guardian_links.update_one({'guardian_user_id':'guardian'},{'$set':{'status':'revoked'}})
                else:db.account_memberships.update_one({'user_id':'guardian'},{'$set':{'membership_status':'revoked'}})
            return rows
    def find(collection,query,*args,**kwargs):
        value=original(collection,query,*args,**kwargs)
        return Cursor(value) if collection.name=='users' and isinstance(query.get('id'),dict) and '$in' in query['id'] else value
    monkeypatch.setattr(AsyncIOMotorCollection,'find',find)
    response=client.get('/api/messages/conversations/guarded',headers=headers('guardian','parent'))
    assert changed and response.status_code in {403,404},response.text
    assert 'Addressed content' not in response.text
    assert db.message_send_commands.count_documents({})==0


@pytest.mark.parametrize('field,value',[('visibility',{'private':'PRIVATE-DATA'}),('guardian_user_ids','guardian'),('body',{'private':'PRIVATE-DATA'})])
def test_malformed_legacy_row_is_held_without_private_projection_or_500(client,isolated_app_database,field,value):
    db=seed(isolated_app_database)
    db.messages.update_one({'id':'incoming-owner'},{'$set':{field:value}})
    assert client.get('/api/messages/conversations/incoming-owner',headers=headers()).status_code==404
    assert list_body(client)['items']==[]


def test_ambiguous_duplicate_legacy_identity_is_not_guessed_or_merged(client,isolated_app_database):
    db=seed(isolated_app_database)
    db.messages.insert_one(row('incoming-owner','owner',body='Different ambiguous authored content'))
    assert client.get('/api/messages/conversations/incoming-owner',headers=headers()).status_code==404
    assert list_body(client)['items']==[]
    assert db.messages.count_documents({'id':'incoming-owner'})==2


def test_protected_guardian_exception_does_not_cross_into_ordinary_history_read(client,isolated_app_database):
    from core.safeguarding import REPORTS_COLLECTION, REPORT_OPEN
    db=seed(isolated_app_database);guardian_record(db)
    db[REPORTS_COLLECTION].insert_one({'id':'protected-source','student_profile_id':'student-teen','status':REPORT_OPEN,'guardian_notice_exception':True,'about_user_id':'guardian','narrative':'PRIVATE-PROTECTED'})
    response=client.get('/api/messages/conversations/guarded',headers=headers('guardian','parent'))
    assert response.status_code==404 and 'PRIVATE-' not in response.text
    assert 'guarded' not in {item['conversation_id'] for item in list_body(client,('guardian','parent'))['items']}


@pytest.mark.parametrize('field,value',[('message_type','formal_notice'),('message_class','protected_report'),('visibility','unknown_future_class')])
def test_unknown_or_formal_class_is_not_reclassified_as_ordinary_chat(client,isolated_app_database,field,value):
    db=seed(isolated_app_database)
    db.messages.update_one({'id':'incoming-owner'},{'$set':{field:value}})
    assert client.get('/api/messages/conversations/incoming-owner',headers=headers()).status_code==404
    assert list_body(client)['items']==[]
    assert db.messages.find_one({'id':'incoming-owner'})[field]==value
