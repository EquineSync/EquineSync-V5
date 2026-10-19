"""Prospective guardian-admission fence probes, not enabled minor replies.

Supported normal-JWT writers interleave with a separate real Mongo snapshot
transaction. The observer may store only an isolated proof row. Actual guarded
reply POST remains held; no application message/provider contact is created.
"""
import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern
from core import participant_inbox as inbox, participant_replies as replies
from core import minor_contact_restrictions as restrictions
from test_participant_inbox_reads import seed,headers,guardian_record,membership,BARN
from test_participant_replies import counts


@pytest.mark.parametrize('change',['create_guardian','revoke_guardian','restrict_guardian','new_stop_contact'])
def test_canonical_writer_cannot_publish_new_authority_ahead_of_common_student_fence(client,isolated_app_database,monkeypatch,change):
    db=seed(isolated_app_database);guardian_record(db)
    db.messages.update_one({'id':'guarded'},{'$addToSet':{'participant_user_ids':'owner'}})
    db.users.insert_one({'id':'extra-parent','barn_id':BARN,'role':'parent','full_name':'Synthetic extra guardian','minor_status':'adult','account_status':'active','role_status':'active','email_verified':True})
    membership(db,'extra-parent','parent')
    actor='guardian' if change in {'revoke_guardian','restrict_guardian'} else 'owner'
    actor_role='parent' if actor=='guardian' else 'horse_owner'
    read=client.get('/api/messages/conversations/guarded',headers=headers(actor,actor_role));assert read.status_code==200,read.text
    body={'request_id':'guarded-contact-still-held','parent_message_id':'guarded','expected_context_version':read.json()['context_version'],'body':'No actual minor contact','attachment_ids':[]}
    assert read.json()['capabilities']['reply'] is False
    assert client.post('/api/messages/conversations/guarded/replies',headers=headers(actor,actor_role),json=body).status_code==409
    original_insert=AsyncIOMotorCollection.insert_one;original_update=AsyncIOMotorCollection.update_one
    state={'seen':False,'guard_allowed_before_mutation':False,'invalid_accepted':0,'proof_committed':False,'source_visible_at_probe':False}

    async def begin(collection):
        session=await collection.database.client.start_session()
        session.start_transaction(read_concern=ReadConcern('snapshot'),write_concern=WriteConcern('majority'))
        store=replies._SessionDB(collection.database,session)
        user=await store.users.find_one({'id':actor})
        context=await inbox.current_context(store,user)
        root=await store.messages.find_one({'id':'guarded','barn_id':BARN})
        people,_=await inbox.authorize_row(store,user,context,root)
        resolved=await inbox.minors.resolve_minor_recipients(store,barn_id=BARN,user_ids=sorted(people))
        assert not await restrictions.find_violations(store,actor_user=user,resolved=resolved)
        student=await store.student_profiles.find_one({'id':'student-teen','barn_id':BARN})
        state['guard_allowed_before_mutation']=True
        return session,student

    async def finish(collection,session,student,visible_query):
        # This query deliberately has no session: did the canonical source
        # become visible before the other transaction's admission fence?
        state['source_visible_at_probe']=bool(await collection.find_one(visible_query))
        try:
            await collection.database.student_profiles.update_one({'_id':student['_id']},{'$inc':{'guardian_safeguarding_version':1}},session=session)
            await original_insert(collection.database.participant_guarded_admission_probes,{'id':'prospective-'+change,'actor':actor,'root':'guarded','source_visible_at_probe':state['source_visible_at_probe']},session=session)
            await session.commit_transaction()
            state['proof_committed']=True
            state['invalid_accepted']=int(state['source_visible_at_probe'])
        except PyMongoError as error:
            # A common transactional fence may serialize this observer before
            # the writer, or force a write-conflict abort. Other failures are
            # fixture/infrastructure errors, never a successful safety result.
            if error.code not in {112,244,251} and not error.has_error_label('TransientTransactionError'):raise
            if session.in_transaction:await session.abort_transaction()
        finally:
            await session.end_session()

    async def insert(collection,document,*args,**kwargs):
        target=(change=='create_guardian' and collection.name=='guardian_links' and document.get('guardian_user_id')=='extra-parent') or (change=='new_stop_contact' and collection.name=='minor_contact_restrictions')
        if not target or state['seen']:return await original_insert(collection,document,*args,**kwargs)
        state['seen']=True;session,student=await begin(collection)
        result=await original_insert(collection,document,*args,**kwargs)
        await finish(collection,session,student,{'id':document['id']})
        return result

    def names_link(query):
        return query.get('id')=='link-guardian' or any(names_link(item) for item in query.get('$and',[]) if isinstance(item,dict))

    async def update(collection,query,updates,*args,**kwargs):
        target=change in {'revoke_guardian','restrict_guardian'} and collection.name=='guardian_links' and names_link(query)
        if not target or state['seen']:return await original_update(collection,query,updates,*args,**kwargs)
        state['seen']=True;session,student=await begin(collection)
        result=await original_update(collection,query,updates,*args,**kwargs)
        visible={'id':'link-guardian','status':'revoked'} if change=='revoke_guardian' else {'id':'link-guardian','restricted_scopes':'COMMUNICATION'}
        await finish(collection,session,student,visible)
        return result

    monkeypatch.setattr(AsyncIOMotorCollection,'insert_one',insert)
    monkeypatch.setattr(AsyncIOMotorCollection,'update_one',update)
    if change=='create_guardian':
        result=client.post('/api/student-profiles/student-teen/guardian-links',headers=headers('trainer','trainer'),json={'guardian_user_id':'extra-parent','relationship':'parent'})
    elif change=='new_stop_contact':
        result=client.post('/api/minor-contact-restrictions',headers=headers('guardian','parent'),json={'student_profile_id':'student-teen','scope':'adult','adult_user_id':'owner','reason':'Synthetic current-contact restriction'})
    else:
        path='/api/student-profiles/student-teen/guardian-links/link-guardian/'+('revoke' if change=='revoke_guardian' else 'restrict')
        data={'reason':'Synthetic authority change'}
        if change=='restrict_guardian':data['restricted_scopes']=['COMMUNICATION']
        result=client.post(path,headers=headers('trainer','trainer'),json=data)
    assert result.status_code in {200,201},result.text
    assert state['seen'] and state['guard_allowed_before_mutation'],state
    assert counts(db)=={'messages':4,'message_send_commands':0,'notifications':0}
    after=client.post('/api/messages/conversations/guarded/replies',headers=headers(actor,actor_role),json=body)
    assert after.status_code in {403,404,409},after.text
    assert counts(db)=={'messages':4,'message_send_commands':0,'notifications':0}
    assert state['invalid_accepted']==0,state
