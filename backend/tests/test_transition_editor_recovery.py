"""Actual local Mongo transition receipts, current authority, and source races."""
import httpx
import pytest
from fastapi import FastAPI
from test_care_editor_recovery import run_db,quiet_audit
from test_input_recovery import config,encrypted
from core import barn_joining as bj,horse_moves as hm
from routes import barn_joining,horse_moves
from routes.input_recovery import build_router as recovery_router

async def seed(db):
    actor={'id':'actor','role':'horse_owner','email':'actor@example.test','full_name':'Synthetic Actor',**bj.signup_workspace_fields({'id':'actor'})}
    for row in [actor,{'id':'owner','role':'horse_owner','barn_id':'source','full_name':'Synthetic Owner'}, {'id':'manager','role':'barn_manager','barn_id':'source'}, {'id':'destination_manager','role':'barn_manager','barn_id':'destination'}, {'id':'trainer','role':'trainer','barn_id':'source','full_name':'Synthetic Trainer'}]:await db.users.insert_one(row)
    await db.barns.insert_many([{'id':'source','name':'Synthetic Source','status':'active'},{'id':'destination','name':'Synthetic Destination','status':'active'}])
    await db.horses.insert_one({'id':'horse','name':'Synthetic Horse','barn_id':'source','owner_id':'owner','trainer_id':None})


def app(db,uid):
    async def get_user():return await db.users.find_one({'id':uid},{'_id':0})
    instance=FastAPI()
    instance.include_router(barn_joining.build_router(db=db,get_current_user=get_user))
    instance.include_router(horse_moves.build_router(db=db,get_current_user=get_user))
    instance.include_router(recovery_router(db=db,get_current_user=get_user))
    return instance

async def command(client,name,action,subject,data,key='transition-request'):
    source=await client.get('/editor-sources/care_editor_'+name,params={'subject_id':subject});assert source.status_code==200,source.text
    body={'request_id':key,'context':{'subject_id':subject,'record_id':None,'source_version':'everyday-editor:v1'},'base_version':source.json()['source_version'],'data':data}
    return await client.post('/editor-commands/care_editor_'+name+'/'+action,json=body),body

@pytest.mark.requires_mongo
def test_barn_creation_receipt_survives_intentional_facility_change(_require_mongo):
 async def check(db):
    await seed(db)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db,'actor')),base_url='http://test') as client:
        descriptor={'adapter':'care_editor_barn_create','subject_id':'actor','record_id':None,'source_version':'everyday-editor:v1'}
        opened=await client.post('/recovery-drafts/open',json=descriptor);assert opened.status_code==200,opened.text
        draft=opened.json();saved=await client.put('/recovery-drafts/'+draft['draft_id'],json=encrypted(draft,{'form':{'name':'unfinished barn','kind':'training'},'baseVersion':'old','pendingCreate':None}));assert saved.status_code==200,saved.text
        response,body=await command(client,'barn_create','create','actor',{'name':'Synthetic New Facility','facility_type':'training','timezone':'America/Denver'})
        assert response.status_code==200,response.text
        assert response.json()['state']=='completed'
        assert (await db.barns.find_one({'created_by':'actor'}))['timezone']=='America/Denver'
        assert (await db.users.find_one({'id':'actor'}))['workspace']=='barn'
        repeated=await client.post('/editor-commands/care_editor_barn_create/create',json=body);assert repeated.json()==response.json(),repeated.text
        receipt=await client.get('/editor-commands/care_editor_barn_create/create/transition-request');assert receipt.json()==response.json(),receipt.text
        listing=await client.get('/barn-access/creation-receipts');assert listing.json()['receipts']==[response.json()]
        assert await db.barns.count_documents({'created_by':'actor'})==1
        assert (await db.private_input_recovery.find_one({'draft_id':draft['draft_id']}))['state']=='active'
        assert (await client.get('/recovery-drafts/'+draft['draft_id'])).status_code in {403,404}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db,'owner')),base_url='http://test') as client:
        assert (await client.get('/barn-access/creation-receipts')).json()['receipts']==[]
 run_db(check)

@pytest.mark.requires_mongo
@pytest.mark.parametrize('name,action,subject,uid,data',[
 ('barn_join','request','actor','actor',{'barn_id':'source','message':'Synthetic raw request'}),
 ('horse_move','facility','source','owner',{'horse_id':'horse','destination_barn_id':'destination','note':'Synthetic note'}),
 ('horse_move','trainer','source','owner',{'horse_id':'horse','new_trainer_user_id':'trainer','note':'Synthetic note'}),
])
def test_start_transition_receipt_is_safe_and_never_replayed(_require_mongo,name,action,subject,uid,data):
 async def check(db):
    await seed(db)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db,uid)),base_url='http://test') as client:
        response,body=await command(client,name,action,subject,data);assert response.status_code==200,response.text
        assert 'Synthetic' not in response.text
        repeated=await client.post('/editor-commands/care_editor_'+name+'/'+action,json=body);assert repeated.json()==response.json()
        assert await db.registered_editor_command_receipts.count_documents({})==1
 run_db(check)

@pytest.mark.requires_mongo
def test_move_approval_is_fresh_and_claimed_once(_require_mongo):
 async def check(db):
    await seed(db)
    row=await hm.start_trainer_move(db,await db.users.find_one({'id':'owner'}),horse_id='horse',new_trainer_user_id='trainer',note=None)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db,'trainer')),base_url='http://test') as client:
        rejected,_=await command(client,'horse_move_action','approve',row['id'],{});assert rejected.status_code==422,rejected.text
        assert await db.registered_editor_command_receipts.count_documents({})==0
        response,body=await command(client,'horse_move_action','approve',row['id'],{'confirmed':True});assert response.status_code==200,response.text
        assert response.json()['result']['status']=='completed'
        assert (await db.horses.find_one({'id':'horse'}))['trainer_id']=='trainer'
        assert (await client.post('/editor-commands/care_editor_horse_move_action/approve',json=body)).json()==response.json()
 run_db(check)

@pytest.mark.requires_mongo
def test_move_creation_rejects_owner_change_at_actual_write(_require_mongo):
 async def check(db):
    await seed(db);armed=False
    class RaceCollection:
        def __getattr__(self,key):return getattr(db.horses,key)
        async def update_one(self,query,update,**kwargs):
            nonlocal armed
            if armed:armed=False;await db.horses.update_one({'id':'horse'},{'$set':{'owner_id':'other'}})
            return await db.horses.update_one(query,update,**kwargs)
    class RaceDB:
        def __getitem__(self,key):return RaceCollection() if key=='horses' else db[key]
        def __getattr__(self,key):return self[key]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(RaceDB(),'owner')),base_url='http://test') as client:
        armed=True
        response,_=await command(client,'horse_move','facility','source',{'horse_id':'horse','destination_barn_id':'destination'})
        assert response.status_code==409,response.text
        assert await db[hm.COLLECTION].count_documents({})==0
        assert (await db.registered_editor_command_receipts.find_one({}))['state']=='pending'
 run_db(check)

@pytest.mark.requires_mongo
def test_creation_with_lost_after_effect_acknowledgement_reconciles_from_domain_proof(_require_mongo,monkeypatch):
 async def broken_audit(**kwargs):raise RuntimeError('synthetic after-effect audit interruption')
 async def check(db):
    await seed(db)
    monkeypatch.setattr('core.audit.record',broken_audit)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db,'actor'),raise_app_exceptions=False),base_url='http://test') as client:
        response,_=await command(client,'barn_create','create','actor',{'name':'Synthetic Facility','facility_type':'training'})
        assert response.status_code==500
        assert await db.barns.count_documents({'created_by':'actor'})==1
        current=await client.get('/barn-access/creation-receipts')
        assert current.json()['receipts'][0]['state']=='completed'
        receipt=await client.get('/editor-commands/care_editor_barn_create/create/transition-request')
        assert receipt.status_code==200,receipt.text
        assert receipt.json()['state']=='completed'
        assert await db.barns.count_documents({'created_by':'actor'})==1
 run_db(check)

@pytest.mark.requires_mongo
def test_receiving_facility_acceptance_and_membership_review_use_current_decisions(_require_mongo):
 async def check(db):
    await seed(db)
    owner=await db.users.find_one({'id':'owner'});row=await hm.start_facility_move(db,owner,horse_id='horse',destination_barn_id='destination',note=None)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db,'destination_manager')),base_url='http://test') as client:
        response,_=await command(client,'horse_move_action','approve',row['id'],{'confirmed':True})
        assert response.status_code==200,response.text
        assert (await db.horses.find_one({'id':'horse'}))['barn_id']=='destination'
        assert (await db.users.find_one({'id':'owner'}))['barn_id']=='destination'
    actor=await db.users.find_one({'id':'actor'});join=await bj.request_to_join(db,actor,barn_id='source',message=None)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db,'manager')),base_url='http://test') as client:
        response,_=await command(client,'barn_join_review','approve',join['id'],{'confirmed':True})
        assert response.status_code==200,response.text
        assert (await db.users.find_one({'id':'actor'}))['barn_id']=='source'
 run_db(check)

@pytest.mark.requires_mongo
@pytest.mark.parametrize('name,uid,subject,form',[
 ('barn_create','actor','actor',{'name':'unfinished private name','kind':'training'}),
 ('barn_join','actor','actor',{'query':'partial','message':'unfinished private note'}),
 ('barn_join_review','manager','join',{'reason':'unfinished private reason'}),
 ('horse_move','owner','source',{'horseId':'horse','note':'unfinished private move'}),
 ('horse_move_action','owner','move',{'verb':'decline','reason':'unfinished private decision'}),
])
def test_transition_raw_input_is_private_and_cannot_execute_on_restore(_require_mongo,name,uid,subject,form):
 async def check(db):
    await seed(db)
    await db.barn_join_requests.insert_one({'id':'join','barn_id':'source','user_id':'actor','status':'pending'})
    await db[hm.COLLECTION].insert_one({'id':'move','horse_id':'horse','source_barn_id':'source','destination_barn_id':'destination','initiated_by_user_id':'owner','owner_user_ids':['owner'],'status':'awaiting_destination','kind':'facility'})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db,uid)),base_url='http://test') as client:
        descriptor={'adapter':'care_editor_'+name,'subject_id':subject,'record_id':None,'source_version':'everyday-editor:v1'}
        opened=await client.post('/recovery-drafts/open',json=descriptor);assert opened.status_code==200,opened.text
        draft=opened.json();response=await client.put('/recovery-drafts/'+draft['draft_id'],json=encrypted(draft,{'form':form,'baseVersion':'stale','pendingCreate':None}));assert response.status_code==200,response.text
        assert 'unfinished private' not in str(await db.private_input_recovery.find_one({}))
        assert await db.registered_editor_command_receipts.count_documents({})==0
    other='owner' if uid=='actor' else 'actor'
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db,other)),base_url='http://test') as client:
        assert (await client.get('/recovery-drafts/'+draft['draft_id'])).status_code in {403,404}
 run_db(check)

@pytest.mark.requires_mongo
def test_creation_checks_exact_private_account_at_write_before_creating_facility(_require_mongo):
 async def check(db):
    await seed(db);armed=False
    class RaceCollection:
        def __getattr__(self,key):return getattr(db.users,key)
        async def update_one(self,query,update,**kwargs):
            nonlocal armed
            if armed:armed=False;await db.users.update_one({'id':'actor'},{'$set':{'workspace':'barn','barn_id':'source'}})
            return await db.users.update_one(query,update,**kwargs)
    class RaceDB:
        def __getitem__(self,key):return RaceCollection() if key=='users' else db[key]
        def __getattr__(self,key):return self[key]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(RaceDB(),'actor')),base_url='http://test') as client:
        armed=True
        response,_=await command(client,'barn_create','create','actor',{'name':'Synthetic Facility'})
        assert response.status_code==409,response.text
        assert await db.barns.count_documents({'created_by':'actor'})==0
        assert (await db.users.find_one({'id':'actor'}))['barn_id']=='source'
 run_db(check)

@pytest.mark.requires_mongo
def test_retained_deletion_does_not_remove_a_record_with_a_new_concurrent_field(_require_mongo):
 async def check(db):
    from core import transition_editor_commands as te
    from fastapi import HTTPException
    await db.synthetic_retained.insert_one({'id':'retained','horse_id':'horse','note':'original'})
    class RaceCollection:
        def __getattr__(self,key):return getattr(db.synthetic_retained,key)
        async def delete_many(self,query):
            await db.synthetic_retained.update_one({'id':'retained'},{'$set':{'new_concurrent_fact':'must survive'}})
            return await db.synthetic_retained.delete_many(query)
    class RaceDB:
        def __getitem__(self,key):return RaceCollection()
    token=te.CURRENT.set('synthetic-delete')
    try:
        with pytest.raises(HTTPException) as error:await te.delete_many(RaceDB(),'synthetic_retained',{'horse_id':'horse'})
        assert error.value.status_code==409
    finally:te.CURRENT.reset(token)
    assert (await db.synthetic_retained.find_one({'id':'retained'}))['new_concurrent_fact']=='must survive'
 run_db(check)

@pytest.mark.requires_mongo
@pytest.mark.parametrize('kind',['create','join','move_start','move_approve','join_approve'])
def test_final_domain_marker_survives_separate_proof_write_failure(_require_mongo,kind):
 async def check(db):
    await seed(db)
    class BrokenProof:
        def __getattr__(self,key):return getattr(db.transition_effect_proofs,key)
        async def update_one(self,*args,**kwargs):raise RuntimeError('synthetic proof write interruption')
    class ProofDB:
        def __getitem__(self,key):return BrokenProof() if key=='transition_effect_proofs' else db[key]
        def __getattr__(self,key):return self[key]
    uid='actor';name='barn_create';action='create';subject='actor';data={'name':'Synthetic Facility'}
    if kind=='join':name='barn_join';action='request';data={'barn_id':'source'}
    if kind=='move_start':uid='owner';name='horse_move';action='trainer';subject='source';data={'horse_id':'horse','new_trainer_user_id':'trainer'}
    if kind=='move_approve':
        row=await hm.start_trainer_move(db,await db.users.find_one({'id':'owner'}),horse_id='horse',new_trainer_user_id='trainer',note=None)
        uid='trainer';name='horse_move_action';action='approve';subject=row['id'];data={'confirmed':True}
    if kind=='join_approve':
        row=await bj.request_to_join(db,await db.users.find_one({'id':'actor'}),barn_id='source',message=None)
        uid='manager';name='barn_join_review';action='approve';subject=row['id'];data={'confirmed':True}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(ProofDB(),uid),raise_app_exceptions=False),base_url='http://test') as client:
        response,body=await command(client,name,action,subject,data)
        assert response.status_code==500,response.text
        assert await db.transition_effect_proofs.count_documents({})==0
        receipt=await client.get('/editor-commands/care_editor_'+name+'/'+action+'/transition-request')
        assert receipt.status_code==200,receipt.text
        assert receipt.json()['state']=='completed',receipt.text
        repeated=await client.post('/editor-commands/care_editor_'+name+'/'+action,json=body)
        assert repeated.json()==receipt.json()
 run_db(check)

@pytest.mark.requires_mongo
def test_creation_with_missing_membership_phase_stays_held(_require_mongo,monkeypatch):
 async def interrupted(*args,**kwargs):raise RuntimeError('synthetic membership phase interruption')
 async def check(db):
    await seed(db);monkeypatch.setattr(bj,'backfill_account_memberships_from_users',interrupted)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db,'actor'),raise_app_exceptions=False),base_url='http://test') as client:
        response,body=await command(client,'barn_create','create','actor',{'name':'Synthetic Facility'})
        assert response.status_code==500
        receipt=await client.get('/editor-commands/care_editor_barn_create/create/transition-request')
        assert receipt.json()['state']=='pending'
        assert await db.barns.count_documents({'created_by':'actor'})==1
        assert await db.account_memberships.count_documents({'user_id':'actor','source':'users_mirror'})==0
        repeated=await client.post('/editor-commands/care_editor_barn_create/create',json=body)
        assert repeated.status_code==200 and repeated.json()["state"]=="pending"
        assert await db.barns.count_documents({'created_by':'actor'})==1
 run_db(check)


@pytest.mark.requires_mongo
def test_care_held_move_is_rejected_before_any_receipt(_require_mongo):
 """Care W1: a move held by a versioned care instruction is refused in validation,
 so no editor receipt is left pending for a move that cannot proceed."""
 async def check(db):
    await seed(db)
    owner=await db.users.find_one({'id':'owner'});row=await hm.start_facility_move(db,owner,horse_id='horse',destination_barn_id='destination',note=None)
    await db.task_templates.insert_one({'id':'tpl-w1','barn_id':'source','active':True,'linked_horse_ids':['horse'],'care_instruction_binding_id':'cib-1'})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db,'destination_manager')),base_url='http://test') as client:
        response,_=await command(client,'horse_move_action','approve',row['id'],{'confirmed':True})
        assert response.status_code==409,response.text and 'care_assignment_held' in response.text
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db,'owner')),base_url='http://test') as client:
        await db[hm.COLLECTION].update_one({'id':row['id']},{'$set':{'status':'cancelled'}})
        started,_=await command(client,'horse_move','facility','source',{'horse_id':'horse','destination_barn_id':'destination'},key='transition-second')
        assert started.status_code==409,started.text
    assert await db.registered_editor_command_receipts.count_documents({})==0
    assert (await db.horses.find_one({'id':'horse'}))['barn_id']=='source'
 run_db(check)
