"""Normal-JWT/real loopback Mongo controls for canonical writer transactions.

No guardian/minor reply is enabled. Provider/model/payment paths are not used.
"""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorCollection, AsyncIOMotorClient
from pymongo.errors import InvalidOperation
from core import student_contact_authority as authority
from core.minor_safety import GUARDIAN_AUTHORITY_SCOPES,WORKFLOW_ACCOUNT_CREATION
from test_participant_inbox_reads import seed,guardian_record,headers,membership,BARN
from test_participant_replies import counts

STUDENT='/api/student-profiles/student-teen'
SOURCES=('users','barns','account_memberships','student_profiles','guardian_links','guardian_workflow_consents','minor_contact_restrictions')


def setup(db):
    seed(db);guardian_record(db)
    db.guardian_links.update_many({}, {'$set':{'authority_scopes':sorted(GUARDIAN_AUTHORITY_SCOPES)}})
    db.users.insert_one({'id':'extra-parent','role':'parent','barn_id':BARN,'account_status':'active','role_status':'active','minor_status':'adult','email_verified':True})
    membership(db,'extra-parent','parent')
    return db


def snapshot(db):
    return {name:sorted(list(db[name].find({})),key=lambda row:str(row['_id'])) for name in SOURCES}


def create_guardian(client):
    return client.post(STUDENT+'/guardian-links',headers=headers('trainer','trainer'),json={'guardian_user_id':'extra-parent','relationship':'parent'})


def contact(client,actor=('guardian','parent'),barn=BARN):
    return client.post('/api/minor-contact-restrictions',headers=headers(*actor,barn),json={'student_profile_id':'student-teen','scope':'adult','adult_user_id':'owner','reason':'Synthetic guardian instruction'})


def test_current_guardian_create_duplicate_consent_restrict_lift_and_revoke_keep_history(client,isolated_app_database):
    db=setup(isolated_app_database)
    created=create_guardian(client);assert created.status_code in {200,201},created.text
    repeated=create_guardian(client);assert repeated.status_code in {200,201},repeated.text
    assert repeated.json()['id']==created.json()['id']
    assert db.guardian_links.count_documents({'guardian_user_id':'extra-parent'})==1
    consent=client.post(STUDENT+'/guardian-consents',headers=headers('trainer','trainer'),json={
        'guardian_user_id':'guardian','workflow':WORKFLOW_ACCOUNT_CREATION,'scope_reference':'synthetic-account-creation','policy_version':'existing-policy-v1'})
    assert consent.status_code in {200,201},consent.text
    restricted=client.post(STUDENT+'/guardian-links/link-guardian/restrict',headers=headers('trainer','trainer'),json={'restricted_scopes':['COMMUNICATION'],'reason':'Synthetic restriction evidence'})
    assert restricted.status_code==200,restricted.text
    lifted=client.post(STUDENT+'/guardian-links/link-guardian/restrict/lift',headers=headers('trainer','trainer'),json={'reason':'Synthetic authorized lift'})
    assert lifted.status_code==200,lifted.text
    revoked=client.post(STUDENT+'/guardian-links/link-guardian/revoke',headers=headers('trainer','trainer'),json={'reason':'Synthetic recorded revoke'})
    assert revoked.status_code==200,revoked.text
    row=db.guardian_links.find_one({'id':'link-guardian'})
    assert row['status']=='revoked' and row['version']==4
    assert [entry['action'] for entry in row['restriction_history']]==['restricted','lifted']
    assert row['revocation_reason_present'] is True
    assert db.guardian_workflow_consents.find_one({'id':consent.json()['id']})['status']=='revoked'
    assert db.guardian_links.find_one({'id':'link-other-guardian'})['status']=='active'
    assert db.student_profiles.find_one({'id':'student-teen'})['guardian_safeguarding_version']==5
    assert counts(db)=={'messages':4,'message_send_commands':0,'notifications':0}


def test_guardian_cross_facility_stop_create_and_withdraw_preserve_existing_link_authority(client,isolated_app_database):
    db=setup(isolated_app_database)
    db.users.update_one({'id':'guardian'},{'$set':{'barn_id':'other-barn'}})
    db.account_memberships.update_one({'user_id':'guardian'},{'$set':{'barn_id':'other-barn','account_id':'other-barn'}})
    created=contact(client,barn='other-barn');assert created.status_code==201,created.text
    identity=created.json()['id']
    removed=client.post('/api/minor-contact-restrictions/'+identity+'/withdraw',headers=headers('guardian','parent','other-barn'))
    assert removed.status_code==200,removed.text
    assert removed.json()['status']=='withdrawn' and removed.json()['withdrawn_by']=='guardian'
    assert db.minor_contact_restrictions.count_documents({})==1
    assert db.student_profiles.find_one({'id':'student-teen'})['guardian_safeguarding_version']==2
    assert counts(db)=={'messages':4,'message_send_commands':0,'notifications':0}


@pytest.mark.parametrize('actor',[('owner','horse_owner'),('trainer','trainer')])
def test_non_guardian_cannot_create_contact_authority_or_write_any_fence(client,isolated_app_database,actor):
    db=setup(isolated_app_database);before=snapshot(db)
    result=contact(client,actor);assert result.status_code==403,result.text
    assert snapshot(db)==before


@pytest.mark.parametrize('collection',['guardian_links','guardian_workflow_consents','minor_contact_restrictions'])
def test_fault_after_source_insert_rolls_back_authority_source_and_every_fence(client,isolated_app_database,monkeypatch,collection):
    db=setup(isolated_app_database);before=snapshot(db);original=AsyncIOMotorCollection.insert_one;reached=[]
    async def fault(current,document,*args,**kwargs):
        result=await original(current,document,*args,**kwargs)
        if current.name==collection and kwargs.get('session') is not None:
            reached.append(True);raise HTTPException(409,'Synthetic fault before transaction commit')
        return result
    monkeypatch.setattr(AsyncIOMotorCollection,'insert_one',fault)
    if collection=='guardian_links':result=create_guardian(client)
    elif collection=='minor_contact_restrictions':result=contact(client)
    else:result=client.post(STUDENT+'/guardian-consents',headers=headers('trainer','trainer'),json={
        'guardian_user_id':'guardian','workflow':WORKFLOW_ACCOUNT_CREATION,'scope_reference':'synthetic-create-account','policy_version':'existing-policy-v1'})
    assert reached and result.status_code==409,result.text
    assert snapshot(db)==before
    assert counts(db)=={'messages':4,'message_send_commands':0,'notifications':0}


def test_revoke_mid_mutation_fault_restores_link_consents_student_and_actor_fences(client,isolated_app_database,monkeypatch):
    db=setup(isolated_app_database)
    db.guardian_workflow_consents.insert_one({'id':'existing-consent','barn_id':BARN,'student_profile_id':'student-teen','guardian_user_id':'guardian','status':'granted','version':1})
    before=snapshot(db);original=AsyncIOMotorCollection.update_many;reached=[]
    async def fault(collection,query,updates,*args,**kwargs):
        result=await original(collection,query,updates,*args,**kwargs)
        if collection.name=='guardian_workflow_consents' and kwargs.get('session') is not None:
            reached.append(True);raise HTTPException(409,'Synthetic revoke fault after consent phase')
        return result
    monkeypatch.setattr(AsyncIOMotorCollection,'update_many',fault)
    result=client.post(STUDENT+'/guardian-links/link-guardian/revoke',headers=headers('trainer','trainer'),json={'reason':'Synthetic revoke'})
    assert reached and result.status_code==409,result.text
    assert snapshot(db)==before


def test_transaction_unavailable_never_falls_back_to_sequential_source_changes(client,isolated_app_database,monkeypatch):
    db=setup(isolated_app_database);before=snapshot(db)
    async def unavailable(*args,**kwargs):raise InvalidOperation('Synthetic unavailable transaction topology')
    monkeypatch.setattr(AsyncIOMotorClient,'start_session',unavailable)
    result=create_guardian(client)
    assert result.status_code==503 and result.json()['detail']['code']=='student_authority_outcome_unknown'
    assert snapshot(db)==before


def test_competing_contact_creates_serialize_one_canonical_restriction(client,isolated_app_database):
    db=setup(isolated_app_database)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:contact(client),range(2)))
    assert [r.status_code for r in results]==[201,201],[r.text for r in results]
    assert results[0].json()['id']==results[1].json()['id']
    assert db.minor_contact_restrictions.count_documents({})==1
    assert counts(db)=={'messages':4,'message_send_commands':0,'notifications':0}


def registered(client,name,action,data,actor=('trainer','trainer')):
    prefix='/api/student-profiles' if name=='access_guardian' else '/api'
    source=client.get(prefix+'/editor-sources/care_editor_'+name,headers=headers(*actor),params={'subject_id':'student-teen'})
    assert source.status_code==200,source.text
    return {'request_id':'guardian-registered-'+action,'base_version':source.json()['source_version'],
            'context':{'subject_id':'student-teen','record_id':None,'source_version':'everyday-editor:v1'},'data':data}


def test_registered_restrict_replay_preserves_one_effect_and_final_student_proof(client,isolated_app_database):
    db=setup(isolated_app_database)
    body=registered(client,'access_guardian','restrict',{'link_id':'link-guardian','restricted_scopes':['COMMUNICATION'],'reason':'Synthetic reviewed restriction'})
    path='/api/student-profiles/editor-commands/care_editor_access_guardian/restrict'
    first=client.post(path,headers=headers('trainer','trainer'),json=body);assert first.status_code==200,first.text
    assert first.json()['state']=='completed'
    after=snapshot(db)
    second=client.post(path,headers=headers('trainer','trainer'),json=body);assert second.status_code==200,second.text
    assert second.json()['result']==first.json()['result'] and snapshot(db)==after
    receipt=client.get(path+'/'+body['request_id'],headers=headers('trainer','trainer'));assert receipt.status_code==200,receipt.text
    assert receipt.json()['state']=='completed' and snapshot(db)==after
    assert db.guardian_links.find_one({'id':'link-guardian'})['version']==2
    proof=db.student_profiles.find_one({'id':'student-teen'}).get('access_command_proofs') or {}
    assert len(proof)==1


def test_registered_original_reviewed_source_survives_transaction_retry(client,isolated_app_database,monkeypatch):
    db=setup(isolated_app_database)
    body=registered(client,'access_guardian','restrict',{'link_id':'link-guardian','restricted_scopes':['COMMUNICATION'],'reason':'Synthetic reviewed restriction'})
    original=authority.current_actor;changed=[]
    async def interleave(*args,**kwargs):
        result=await original(*args,**kwargs)
        if not changed:
            changed.append(True)
            db.student_profiles.update_one({'id':'student-teen'},{'$set':{'notes':'Concurrent new reviewed source'}})
        return result
    monkeypatch.setattr(authority,'current_actor',interleave)
    result=client.post('/api/student-profiles/editor-commands/care_editor_access_guardian/restrict',headers=headers('trainer','trainer'),json=body)
    assert changed and result.status_code==409,result.text
    assert db.guardian_links.find_one({'id':'link-guardian'})['version']==1
    assert not db.student_profiles.find_one({'id':'student-teen'}).get('access_command_proofs')
    assert db.registered_editor_command_receipts.count_documents({'state':'completed'})==0
    for name in ('users','barns','account_memberships'):
        assert db[name].count_documents({authority.SERIAL:{'$exists':True}})==0


def test_transient_after_insert_reuses_stable_id_and_rolls_back_prior_fences(client,isolated_app_database,monkeypatch):
    from pymongo.errors import OperationFailure
    db=setup(isolated_app_database);original=AsyncIOMotorCollection.insert_one;ids=[]
    async def transient(collection,document,*args,**kwargs):
        result=await original(collection,document,*args,**kwargs)
        if collection.name=='guardian_links' and document.get('guardian_user_id')=='extra-parent' and kwargs.get('session') is not None:
            ids.append(document['id'])
            if len(ids)==1:raise OperationFailure('Synthetic transient after insert',112,{'errorLabels':['TransientTransactionError']})
        return result
    monkeypatch.setattr(AsyncIOMotorCollection,'insert_one',transient)
    result=create_guardian(client);assert result.status_code in {200,201},result.text
    assert len(ids)==2 and ids[0]==ids[1]==result.json()['id']
    assert db.guardian_links.count_documents({'guardian_user_id':'extra-parent'})==1
    assert db.student_profiles.find_one({'id':'student-teen'})['guardian_safeguarding_version']==1
    assert db.users.find_one({'id':'trainer'})[authority.SERIAL]==1
    assert counts(db)=={'messages':4,'message_send_commands':0,'notifications':0}


def test_retry_after_target_cas_cannot_consume_original_reviewed_link_baseline(client,isolated_app_database,monkeypatch):
    from pymongo.errors import OperationFailure
    db=setup(isolated_app_database)
    body=registered(client,'access_guardian','restrict',{'link_id':'link-guardian','restricted_scopes':['COMMUNICATION'],'reason':'Original reviewed request'})
    original_update=AsyncIOMotorCollection.update_one;original_actor=authority.current_actor;faulted=[];changed=[]
    def target(query):
        return query.get('id')=='link-guardian' or any(target(item) for item in query.get('$and',[]) if isinstance(item,dict))
    async def transient(collection,query,updates,*args,**kwargs):
        result=await original_update(collection,query,updates,*args,**kwargs)
        if collection.name=='guardian_links' and target(query) and kwargs.get('session') is not None and not faulted:
            faulted.append(True)
            raise OperationFailure('Synthetic transient after target CAS',112,{'errorLabels':['TransientTransactionError']})
        return result
    async def actor(*args,**kwargs):
        result=await original_actor(*args,**kwargs)
        if faulted and not changed:
            changed.append(True)
            db.guardian_links.update_one({'id':'link-guardian'},{'$set':{'concurrent_source_note':'Separate source change'},'$inc':{'version':1}})
        return result
    monkeypatch.setattr(AsyncIOMotorCollection,'update_one',transient)
    monkeypatch.setattr(authority,'current_actor',actor)
    result=client.post('/api/student-profiles/editor-commands/care_editor_access_guardian/restrict',headers=headers('trainer','trainer'),json=body)
    assert faulted and changed and result.status_code==409,result.text
    row=db.guardian_links.find_one({'id':'link-guardian'})
    assert row['version']==2 and row['concurrent_source_note']=='Separate source change'
    assert not row.get('restriction_history') and row.get('restricted_scopes') is None
    assert not db.student_profiles.find_one({'id':'student-teen'}).get('access_command_proofs')
    assert db.registered_editor_command_receipts.count_documents({'state':'completed'})==0
    for name in ('users','barns','account_memberships'):
        assert db[name].count_documents({authority.SERIAL:{'$exists':True}})==0
