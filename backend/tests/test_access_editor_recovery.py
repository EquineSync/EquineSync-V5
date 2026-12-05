"""Current-source raw access inputs and explicit, receipt-bearing decisions."""
from uuid import uuid4
import httpx
import pytest
from test_care_editor_recovery import run_db, seed, make_app, quiet_audit
from test_input_recovery import config, encrypted
from core.recovery_care_editors import SOURCE_VERSION
from routes import barn_grants, delegations, student_guardians, minor_contact_restrictions, leasee_grants, horse_ledger_grants

async def access_seed(db):
    await seed(db)
    for uid,role in [('manager','barn_manager'),('trainer','trainer'),('owner','horse_owner'),('parent','parent'),('teen','rider'),('vet','veterinarian'),('rider','rider')]:
        # 'rider' is an adult; an unknown-age rider is told only through guardians (FF-07-R008).
        await db.users.insert_one({'id':uid,'barn_id':'barn','role':role,'full_name':'Synthetic '+uid,'email':uid+'@example.test','account_status':'active',**({'minor_status':'adult'} if uid=='rider' else {})})
    await db.student_profiles.insert_one({'id':'student','barn_id':'barn','birthdate':'2011-05-01','minor_status':'minor_13_17','status':'lesson_ready','user_id':'teen','full_name':'Synthetic teen'})
    await db.guardian_links.insert_one({'id':'guardian','barn_id':'barn','student_profile_id':'student','guardian_user_id':'parent','status':'active','relationship':'parent','version':1})
    await db.safeguarding_reports.insert_one({'id':'report','barn_id':'barn','about_user_id':'trainer','reported_by_user_id':'owner','details':'Synthetic protected concern','status':'open'})


def access_app(db,user):
    app=make_app(db,user)
    async def get_user():return user
    async def mailer_send(**kwargs):raise AssertionError('No external delivery allowed')
    for mod in (barn_grants,delegations,leasee_grants,horse_ledger_grants):app.include_router(mod.build_router(db=db,get_current_user=get_user))
    app.include_router(minor_contact_restrictions.build_router(db=db,get_current_user=get_user,new_id=lambda:uuid4().hex))
    app.include_router(student_guardians.build_router(db=db,get_current_user=get_user,mailer_send=mailer_send,base_url_from_request=lambda r:'http://test',new_id=lambda:uuid4().hex))
    return app


async def _reviewed(client,prefix,name,action,subject,data):
    """FF-07-R003: a ledger share is issued with a purpose and the version of its review."""
    if name!='access_ledger' or action!='create':return data
    data={'purpose':'Synthetic share purpose',**data}
    r=await client.post(f'{prefix}/horses/{subject}/ledger-access/review',json=data)
    return {**data,'projection_version':r.json().get('projection_version')} if r.status_code==200 else data


CASES=[
 ('access_barn','barn','manager','barn_manager',{'invoiceTrainer':'trainer'}),
 ('access_delegation','barn','manager','barn_manager',{'ends_at':'unfinished date','reason':'raw note'}),
 ('access_guardian','student','manager','barn_manager',{'reason':'raw restriction note','picked':['LESSON_PARTICIPATION']}),
 ('access_contact','student','parent','parent',{'reason':'raw private guardian note','scope':'adult'}),
 ('access_ledger','horse','owner','horse_owner',{'grant':{'target':'unfinished@email','note':'raw access note'},'revokeReason':'raw reason'}),
 ('access_sharing','horse','owner','horse_owner',{'groups':{'care':True}}),
 ('access_lease','horse','owner','horse_owner',{'grant':{'target':'unfinished@email'}}),
 ('access_report','barn','owner','horse_owner',{'details':'raw private report','about':'not submitted'}),
 ('access_report_close','report','manager','barn_manager',{'note':'raw outcome note'}),
 ('access_guardian_selection','barn','manager','barn_manager',{'studentId':'student'}),
 ('access_contact_selection','barn','parent','parent',{'studentId':'student'}),
]
@pytest.mark.requires_mongo
@pytest.mark.parametrize('name,subject,uid,role,form',CASES)
def test_access_raw_private_roundtrip_current_authority(_require_mongo,name,subject,uid,role,form):
 async def check(db):
    await access_seed(db);user={'id':uid,'barn_id':'barn','role':role}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db,user)),base_url='http://test') as client:
        ctx={'adapter':'care_editor_'+name,'subject_id':subject,'record_id':None,'source_version':SOURCE_VERSION}
        opened=await client.post('/recovery-drafts/open',json=ctx);assert opened.status_code==200,opened.text
        saved=await client.put('/recovery-drafts/'+opened.json()['draft_id'],json=encrypted(opened.json(),{'form':form,'baseVersion':'old','pendingCreate':None}));assert saved.status_code==200,saved.text
        assert 'raw private' not in str(await db.private_input_recovery.find_one({}))
        if name in {'access_ledger','access_lease','access_sharing'}:await db.horses.update_one({'id':'horse'},{'$set':{'owner_id':'different'}})
        elif name in {'access_contact','access_contact_selection'}:await db.guardian_links.update_one({'id':'guardian'},{'$set':{'status':'revoked'}})
        elif name=='access_report':user['barn_id']='other'
        else:user['role']='rider'
        denied=await client.post('/recovery-drafts/open',json=ctx);assert denied.status_code in {403,404},denied.text
 run_db(check)

COMMANDS=[
 ('access_barn','invoice','barn','manager','barn_manager',{'trainer_user_id':'trainer'},''),
 ('access_delegation','grant','barn','manager','barn_manager',{'to_user_id':'trainer','capabilities':['training:write'],'starts_at':'2026-10-14T00:00:00Z','ends_at':'2026-10-20T00:00:00Z','reason':'Synthetic coverage'},''),
 ('access_guardian','restrict','student','manager','barn_manager',{'link_id':'guardian','restricted_scopes':['LESSON_PARTICIPATION'],'reason':'Synthetic restriction'},'/student-profiles'),
 ('access_contact','create','student','parent','parent',{'student_profile_id':'student','scope':'adult','adult_user_id':'trainer','reason':'Synthetic private guardian reason'},''),
 ('access_ledger','create','horse','owner','horse_owner',{'category':'provider','user_id':'vet','redactions':[],'note':'Synthetic private note'},''),
 ('access_lease','create','horse','owner','horse_owner',{'user_id':'rider','note':'Synthetic private lease note'},''),
 ('access_sharing','save','horse','owner','horse_owner',{'care':True},''),
 ('access_report','create','barn','owner','horse_owner',{'details':'Synthetic sensitive report text','about_user_id':'trainer','anonymous':True},''),
 ('access_report_close','close','report','manager','barn_manager',{'outcome':'referred_externally','note':'Synthetic private closing note'},''),
]
@pytest.mark.requires_mongo
@pytest.mark.parametrize('name,action,subject,uid,role,data,prefix',COMMANDS)
def test_access_explicit_commands_safe_receipts_no_replay(_require_mongo,name,action,subject,uid,role,data,prefix):
 async def check(db):
    await access_seed(db);user={'id':uid,'barn_id':'barn','role':role}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db,user)),base_url='http://test') as client:
        adapter='care_editor_'+name
        source=await client.get(prefix+'/editor-sources/'+adapter,params={'subject_id':subject});assert source.status_code==200,source.text
        body={'request_id':'access-explicit-command','context':{'subject_id':subject,'record_id':None,'source_version':SOURCE_VERSION},'base_version':source.json()['source_version'],'data':await _reviewed(client,prefix,name,action,subject,data)}
        path=prefix+'/editor-commands/'+adapter+'/'+action
        response=await client.post(path,json=body);assert response.status_code==200,response.text
        assert response.json()['state']=='completed',response.text
        assert 'Synthetic' not in str(response.json())
        assert (await client.post(path,json=body)).json()==response.json()
        assert (await client.get(path+'/access-explicit-command')).json()==response.json()
        claim=await db.registered_editor_command_receipts.find_one({});assert 'Synthetic' not in str(claim)
 run_db(check)

@pytest.mark.requires_mongo
def test_access_grant_race_cannot_activate_a_stale_grant(_require_mongo):
 async def check(db):
    await access_seed(db)
    user={'id':'owner','barn_id':'barn','role':'horse_owner'}
    armed=False
    class RacingCollection:
        def __getattr__(self,key):return getattr(db.horses,key)
        async def update_one(self,query,update,**kwargs):
            nonlocal armed
            if armed:
                armed=False
                await db.horses.update_one({'id':'horse'},{'$set':{'owner_id':'new-owner'}})
            return await db.horses.update_one(query,update,**kwargs)
    class RaceDb:
        def __getitem__(self,key):return RacingCollection() if key=='horses' else db[key]
        def __getattr__(self,key):return self[key]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(RaceDb(),user)),base_url='http://test') as client:
        source=(await client.get('/editor-sources/care_editor_access_ledger',params={'subject_id':'horse'})).json()['source_version']
        body={'request_id':'access-source-race','context':{'subject_id':'horse','record_id':None,'source_version':SOURCE_VERSION},'base_version':source,'data':await _reviewed(client,'','access_ledger','create','horse',{'category':'provider','user_id':'vet','redactions':[]})}
        armed=True
        response=await client.post('/editor-commands/care_editor_access_ledger/create',json=body)
        assert response.status_code==409,response.text
        assert await db.horse_access_grants.count_documents({'status':'active'})==0
        assert 'vet' not in (await db.horses.find_one({'id':'horse'})).get('ledger_viewer_user_ids',[])
        claim=await db.registered_editor_command_receipts.find_one({});assert claim['state']=='pending'
 run_db(check)

@pytest.mark.requires_mongo
def test_review_projection_excludes_unrelated_private_fields(_require_mongo):
 async def check(db):
    await access_seed(db)
    await db.horses.update_one({'id':'horse'},{'$set':{'billing_secret':'must-not-appear','internal_private_notes':'must-not-appear'}})
    user={'id':'owner','barn_id':'barn','role':'horse_owner'}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db,user)),base_url='http://test') as client:
        response=await client.get('/editor-sources/care_editor_access_ledger',params={'subject_id':'horse','review':'true'})
        assert response.status_code==200,response.text
        assert response.json()['review']
        assert 'must-not-appear' not in response.text
        assert 'billing_secret' not in response.text
 run_db(check)

@pytest.mark.requires_mongo
def test_contact_withdraw_cannot_target_another_student(_require_mongo):
 async def check(db):
    await access_seed(db)
    await db.minor_contact_restrictions.insert_one({'id':'other-student-restriction','student_profile_id':'other-student','guardian_user_id':'parent','status':'active','barn_id':'barn'})
    user={'id':'parent','barn_id':'barn','role':'parent'}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db,user)),base_url='http://test') as client:
        source=(await client.get('/editor-sources/care_editor_access_contact',params={'subject_id':'student'})).json()['source_version']
        response=await client.post('/editor-commands/care_editor_access_contact/withdraw',json={'request_id':'wrong-student-request','context':{'subject_id':'student','record_id':None,'source_version':SOURCE_VERSION},'base_version':source,'data':{'restriction_id':'other-student-restriction'}})
        assert response.status_code==404,response.text
        assert await db.registered_editor_command_receipts.count_documents({})==0
        assert (await db.minor_contact_restrictions.find_one({'id':'other-student-restriction'}))['status']=='active'
 run_db(check)


async def contact_effects(db):
    """Canonical contact/guardian state; receipts may reconcile independently."""
    return {name: await db[name].find({}).sort("_id", 1).to_list(100)
            for name in ("users", "barns", "student_profiles", "guardian_links", "minor_contact_restrictions")}


class ReceiptLossDb:
    """Fail the acknowledgement after the canonical domain effects persisted."""
    def __init__(self, db): self.db=db; self.armed=True
    def __getitem__(self, name):
        outer=self;coll=self.db[name]
        if name!='registered_editor_command_receipts':return coll
        class ReceiptCollection:
            def __getattr__(self,key):return getattr(coll,key)
            async def update_one(self,query,update,**kwargs):
                if outer.armed and update.get('$set',{}).get('state')=='completed':
                    outer.armed=False
                    raise RuntimeError('synthetic acknowledgement failure after domain completion')
                return await coll.update_one(query,update,**kwargs)
        return ReceiptCollection()
    def __getattr__(self,name):
        if name in {"client", "name"}:return getattr(self.db,name)
        return self[name]


@pytest.mark.requires_mongo
@pytest.mark.parametrize('name,action,subject,uid,role,data,prefix',COMMANDS)
def test_access_final_effect_recovers_lost_acknowledgement(_require_mongo,name,action,subject,uid,role,data,prefix):
 async def check(db):
    await access_seed(db);user={'id':uid,'barn_id':'barn','role':role}
    wrapped=ReceiptLossDb(db)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(wrapped,user),raise_app_exceptions=False),base_url='http://test') as client:
        adapter='care_editor_'+name
        source=await client.get(prefix+'/editor-sources/'+adapter,params={'subject_id':subject});assert source.status_code==200,source.text
        body={'request_id':'access-lost-final-ack','context':{'subject_id':subject,'record_id':None,'source_version':SOURCE_VERSION},'base_version':source.json()['source_version'],'data':await _reviewed(client,prefix,name,action,subject,data)}
        path=prefix+'/editor-commands/'+adapter+'/'+action
        response=await client.post(path,json=body);assert response.status_code==500,response.text
        assert (await db.registered_editor_command_receipts.find_one({}))['state']=='pending'
        notices=await db.notifications.count_documents({})
        domain_before_recovery=await contact_effects(db) if name in {'access_guardian','access_contact'} else None
        recovered=await client.get(path+'/access-lost-final-ack');assert recovered.status_code==200,recovered.text
        assert recovered.json()['state']=='completed',recovered.text
        assert 'Synthetic' not in recovered.text and 'reason' not in recovered.text
        assert (await client.get(path+'/access-lost-final-ack')).json()==recovered.json()
        assert (await client.post(path,json=body)).json()==recovered.json()
        assert await db.notifications.count_documents({})==notices
        if name in {'access_guardian','access_contact'}:
            unchanged=await contact_effects(db)==domain_before_recovery
            assert unchanged, 'Receipt reads/replay must not repeat committed contact authority effects'
            assert (await db.student_profiles.find_one({'id':'student'}))['guardian_safeguarding_version']==1
            assert not wrapped.armed, 'Acknowledgement loss must occur after committed domain completion'
        if name=='access_guardian':assert (await db.guardian_links.find_one({'id':'guardian'}))['restricted_scopes']==['LESSON_PARTICIPATION']
        if name=='access_contact':assert await db.minor_contact_restrictions.count_documents({'status':'active','student_profile_id':'student'})==1
        user['barn_id']='other'
        assert (await client.get(path+'/access-lost-final-ack')).status_code==404
 run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize('name,grantee,field',[('access_ledger','vet','ledger_viewer_user_ids'),('access_lease','rider','lessee_user_ids')])
def test_access_revocation_final_notice_recovers_lost_ack(_require_mongo,name,grantee,field):
 async def check(db):
    await access_seed(db);user={'id':'owner','barn_id':'barn','role':'horse_owner'}
    wrapped=ReceiptLossDb(db);wrapped.armed=False
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(wrapped,user),raise_app_exceptions=False),base_url='http://test') as client:
        adapter='care_editor_'+name;path='/editor-commands/'+adapter
        async def run(action,data,request_id):
            source=(await client.get('/editor-sources/'+adapter,params={'subject_id':'horse'})).json()['source_version']
            return await client.post(path+'/'+action,json={'request_id':request_id,'context':{'subject_id':'horse','record_id':None,'source_version':SOURCE_VERSION},'base_version':source,'data':await _reviewed(client,'',name,action,'horse',data)})
        created=await run('create',{'user_id':grantee,**({'category':'provider','redactions':[]} if name=='access_ledger' else {})},'create-before-revoke')
        assert created.status_code==200,created.text
        grant_id=created.json()['result']['id'];wrapped.armed=True
        revoked=await run('revoke',{'grant_id':grant_id,'reason':'Synthetic access revoked'},'revoke-lost-final-ack')
        assert revoked.status_code==500,revoked.text
        assert grantee not in (await db.horses.find_one({'id':'horse'})).get(field,[])
        recovered=await client.get(path+'/revoke/revoke-lost-final-ack')
        assert recovered.json()['state']=='completed',recovered.text
        assert recovered.json()['result']['status']=='revoked'
        assert await db.notifications.count_documents({})==2
 run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize('phase',['horse','guardian_version','first_notice','last_notice'])
def test_access_partial_effect_never_becomes_completed_from_first_write(_require_mongo,phase):
 async def check(db):
    await access_seed(db)
    if phase=='last_notice':await db.users.insert_one({'id':'second-lead','barn_id':'barn','role':'barn_manager'})
    count=0; guardian_failure_hits=[]
    class FailingDb:
        def __getitem__(self,name):
            coll=db[name]
            class Collection:
                def __getattr__(self,key):return getattr(coll,key)
                async def update_one(self,query,update,**kwargs):
                    nonlocal count
                    # Guardian changes are now atomic. Fail their final proof
                    # write after both link and safeguarding revision changed
                    # inside the same transaction, then require full rollback.
                    guardian_final=(phase=='guardian_version' and name=='student_profiles'
                                    and any(key.startswith('access_command_proofs.') for key in update.get('$set',{})))
                    hit=(phase=='horse' and name=='horses') or guardian_final
                    if name=='notifications':
                        count+=1
                        hit=hit or (phase=='first_notice') or (phase=='last_notice' and count==2)
                    if hit:
                        if guardian_final:
                            session=kwargs.get('session');assert session is not None
                            inside=await db.guardian_links.find_one({'id':'guardian'},session=session)
                            assert inside['restricted_scopes']==['LESSON_PARTICIPATION']
                            inside_student=await db.student_profiles.find_one({'id':'student'},session=session)
                            assert inside_student['guardian_safeguarding_version']==1
                            guardian_failure_hits.append('after_link_and_version_before_commit')
                        raise RuntimeError('synthetic partial domain effect failure')
                    return await coll.update_one(query,update,**kwargs)
            return Collection()
        def __getattr__(self,name):
            if name in {"client", "name"}:return getattr(db,name)
            return self[name]
    if phase=='guardian_version':name,action,subject,uid,role,data,prefix=COMMANDS[2]
    elif phase=='horse':name,action,subject,uid,role,data,prefix=COMMANDS[4]
    else:name,action,subject,uid,role,data,prefix=COMMANDS[7]
    user={'id':uid,'barn_id':'barn','role':role};adapter='care_editor_'+name
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(FailingDb(),user),raise_app_exceptions=False),base_url='http://test') as client:
        source=(await client.get(prefix+'/editor-sources/'+adapter,params={'subject_id':subject})).json()['source_version']
        path=prefix+'/editor-commands/'+adapter+'/'+action
        body={'request_id':'access-partial-effect','context':{'subject_id':subject,'record_id':None,'source_version':SOURCE_VERSION},'base_version':source,'data':await _reviewed(client,prefix,name,action,subject,data)}
        before_contact=await contact_effects(db) if phase=='guardian_version' else None
        result=await client.post(path,json=body);assert result.status_code==500,result.text
        recovered=await client.get(path+'/access-partial-effect');assert recovered.status_code==200,recovered.text
        assert recovered.json()['state']=='pending',recovered.text
        assert (await client.post(path,json=body)).json()['state']=='pending'
        if phase=='horse':assert (await db.horse_access_grants.find_one({}))['status']=='editor_pending'
        if phase=='guardian_version':
            assert guardian_failure_hits==['after_link_and_version_before_commit']
            unchanged=await contact_effects(db)==before_contact
            assert unchanged, 'Aborted guardian transaction must restore link, revision, actor and facility fences'
            assert await db.notifications.count_documents({})==0
            assert (await db.registered_editor_command_receipts.find_one({}))['state']=='pending'
        if phase=='last_notice':assert await db.notifications.count_documents({})==1
 run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize('changed',['none','source','recipient','actor','actor_disabled'])
def test_explicit_local_notice_repair_never_repeats_access_or_external_delivery(_require_mongo,changed):
 async def check(db):
    await access_seed(db)
    await db.users.insert_one({'id':'second-lead','barn_id':'barn','role':'barn_manager'})
    user={'id':'owner','barn_id':'barn','role':'horse_owner'};count=0
    class FailingDb:
        def __getitem__(self,name):
            coll=db[name]
            if name!='notifications':return coll
            class Collection:
                def __getattr__(self,key):return getattr(coll,key)
                async def update_one(self,query,update,**kwargs):
                    nonlocal count
                    count+=1
                    if count==2:raise RuntimeError('synthetic outage before final notice')
                    return await coll.update_one(query,update,**kwargs)
            return Collection()
        def __getattr__(self,name):return self[name]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(FailingDb(),user),raise_app_exceptions=False),base_url='http://test') as client:
        adapter='care_editor_access_report';source=(await client.get('/editor-sources/'+adapter,params={'subject_id':'barn'})).json()['source_version']
        path='/editor-commands/'+adapter+'/create'
        response=await client.post(path,json={'request_id':'local-notice-repair','context':{'subject_id':'barn','record_id':None,'source_version':SOURCE_VERSION},'base_version':source,'data':{'details':'Synthetic protected report to leads','about_user_id':'trainer','anonymous':True}})
        assert response.status_code==500,response.text
        assert await db.notifications.count_documents({})==1
        plan=await db.access_local_notice_plans.find_one({});assert len(plan['notices'])==2
        assert 'details' not in str(plan) and 'Synthetic protected report' not in str(plan)
        assert (await client.get(path+'/local-notice-repair')).json()['state']=='pending'
        repairpath=path+'/local-notice-repair/local-notices'
        if changed=='source':await db.safeguarding_reports.update_one({'id':plan['result']['id']},{'$set':{'status':'closed'}})
        if changed=='recipient':await db.users.update_one({'id':'second-lead'},{'$set':{'role':'trainer'}})
        if changed=='actor':user['id']='different-owner'
        if changed=='actor_disabled':await db.users.update_one({'id':'owner'},{'$set':{'account_status':'suspended'}})
        inspected=await client.get(repairpath)
        if changed!='none':
            assert inspected.status_code in {403,404,409},inspected.text
            repaired=await client.post(repairpath,json={});assert repaired.status_code in {403,404,409},repaired.text
            assert await db.notifications.count_documents({})==1
            return
        assert inspected.json()=={'available':True,'count':2}
        repaired=await client.post(repairpath,json={});assert repaired.status_code==200,repaired.text
        # Read acknowledgement remains read-only; no second report or new notices.
        receipt=await client.get(path+'/local-notice-repair');assert receipt.json()['state']=='completed',receipt.text
        assert await db.safeguarding_reports.count_documents({})==2  # seeded + exact single creation
        assert await db.notifications.count_documents({})==2
        await db.notifications.update_one({'id':(await db.notifications.find_one({}))['id']},{'$set':{'read_at':'read-marker'}})
        assert (await client.post(repairpath,json={})).status_code==200
        assert await db.notifications.count_documents({})==2
        assert await db.notifications.count_documents({'read_at':'read-marker'})==1
 run_db(check)

EXTRA_EFFECTS=[
 ('access_barn','accept','barn','trainer','trainer',{'grant_id':'privilege'},''),
 ('access_barn','decline','barn','trainer','trainer',{'grant_id':'privilege'},''),
 ('access_barn','revoke','barn','manager','barn_manager',{'grant_id':'privilege'},''),
 ('access_delegation','revoke','barn','manager','barn_manager',{'delegation_id':'delegation','reason':'Synthetic reason'},''),
 ('access_guardian','lift','student','manager','barn_manager',{'link_id':'guardian','reason':'Synthetic resolved restriction'},'/student-profiles'),
 ('access_contact','withdraw','student','parent','parent',{'restriction_id':'restriction'},''),
 ('access_ledger','listing','horse','owner','horse_owner',{'state':'for_sale'},''),
 ('access_ledger','request_removal','horse','owner','horse_owner',{'target_user_id':'trainer','reason':'Synthetic transfer of care for this horse','successor_user_id':'manager'},''),
 ('access_ledger','request_removal','horse','manager','barn_manager',{'target_user_id':'trainer','reason':'Synthetic transfer of care for this horse','successor_user_id':'manager'},''),
 ('access_ledger','approve_removal','horse','owner','horse_owner',{'removal_id':'removal','successor_user_id':'manager'},''),
 ('access_ledger','cancel_removal','horse','owner','horse_owner',{'removal_id':'removal','reason':'Synthetic cancelled transfer'},''),
 ('access_lease','create','horse','owner','horse_owner',{'email':'unregistered@example.test'},''),
 ('access_lease','revoke','horse','owner','horse_owner',{'grant_id':'email-grant','reason':'Synthetic revoked pending invitation'},''),
 ('access_ledger','create','horse','owner','horse_owner',{'category':'provider','email':'unregistered@example.test','redactions':[]},''),
 ('access_ledger','revoke','horse','owner','horse_owner',{'grant_id':'email-grant','reason':'Synthetic revoked pending invitation'},''),
]
@pytest.mark.requires_mongo
@pytest.mark.parametrize('name,action,subject,uid,role,data,prefix',EXTRA_EFFECTS)
def test_all_remaining_access_final_effects_recover_without_new_decisions(_require_mongo,name,action,subject,uid,role,data,prefix):
 async def check(db):
    await access_seed(db)
    await db.horses.update_one({'id':'horse'},{'$set':{'trainer_id':'trainer'}})
    await db.account_memberships.insert_one({'user_id':'owner','account_type':'individual_owner','membership_status':'active'})
    await db.barn_privilege_grants.insert_one({'id':'privilege','barn_id':'barn','kind':'lesson_cover','grantee_user_id':'trainer','grantor_user_id':'manager','status':'pending'})
    await db.delegations.insert_one({'id':'delegation','barn_id':'barn','from_user_id':'manager','to_user_id':'trainer','status':'active'})
    await db.minor_contact_restrictions.insert_one({'id':'restriction','barn_id':'barn','student_profile_id':'student','guardian_user_id':'parent','status':'active','scope':'adult','adult_user_id':'trainer'})
    if action!='request_removal':await db.custodian_removal_requests.insert_one({'id':'removal','horse_id':'horse','barn_id':'barn','status':'pending_owner_approval','target_user_id':'trainer','target_role':'trainer','owner_user_id':'owner','initiated_by_user_id':'owner','history':[]})
    if action=='revoke' and name in {'access_ledger','access_lease'}:
        from core import horse_ledger_grants as hlg,leasee_grants as lg
        await db.horse_access_grants.insert_one({'id':'email-grant','barn_id':'barn','horse_id':'horse','grant_type':hlg.GRANT_TYPE if name=='access_ledger' else lg.GRANT_TYPE,'category':'provider','status':'pending','granted_by_user_id':'owner','grantee_user_id':None,'grantee_email':'unregistered@example.test','history':[]})
    user={'id':uid,'barn_id':'barn','role':role};wrapped=ReceiptLossDb(db)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(wrapped,user),raise_app_exceptions=False),base_url='http://test') as client:
        adapter='care_editor_'+name
        source=await client.get(prefix+'/editor-sources/'+adapter,params={'subject_id':subject});assert source.status_code==200,source.text
        path=prefix+'/editor-commands/'+adapter+'/'+action
        body={'request_id':'remaining-final-effect','context':{'subject_id':subject,'record_id':None,'source_version':SOURCE_VERSION},'base_version':source.json()['source_version'],'data':await _reviewed(client,prefix,name,action,subject,data)}
        response=await client.post(path,json=body)
        assert response.status_code==500,response.text
        domain_before_recovery=await contact_effects(db) if name in {'access_guardian','access_contact'} else None
        original_notices=await db.notifications.count_documents({})
        result=await client.get(path+'/remaining-final-effect');assert result.status_code==200,result.text
        assert result.json()['state']=='completed',result.text
        assert (await client.get(path+'/remaining-final-effect')).json()==result.json()
        if name in {'access_guardian','access_contact'}:
            assert (await client.post(path,json=body)).json()==result.json()
            unchanged=await contact_effects(db)==domain_before_recovery
            assert unchanged, 'Receipt recovery/replay must preserve exactly one committed authority effect'
            assert (await db.student_profiles.find_one({'id':'student'}))['guardian_safeguarding_version']==1
            assert not wrapped.armed
            if name=='access_contact':
                assert await db.minor_contact_restrictions.count_documents({})==1
                assert (await db.minor_contact_restrictions.find_one({'id':'restriction'}))['status']=='withdrawn'
        assert await db.notifications.count_documents({})==original_notices
 run_db(check)


@pytest.mark.requires_mongo
def test_access_report_without_recipients_has_final_canonical_proof(_require_mongo):
 async def check(db):
    await access_seed(db)
    await db.users.update_many({'role':{'$in':['admin','barn_manager']}},{'$set':{'role':'trainer'}})
    user={'id':'owner','barn_id':'barn','role':'horse_owner'}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(ReceiptLossDb(db),user),raise_app_exceptions=False),base_url='http://test') as client:
        adapter='care_editor_access_report'
        source=(await client.get('/editor-sources/'+adapter,params={'subject_id':'barn'})).json()['source_version']
        path='/editor-commands/'+adapter+'/create'
        response=await client.post(path,json={'request_id':'no-report-recipients','context':{'subject_id':'barn','record_id':None,'source_version':SOURCE_VERSION},'base_version':source,'data':{'details':'Synthetic report without current leads','about_user_id':'trainer','anonymous':True}})
        assert response.status_code==500,response.text
        assert (await client.get(path+'/no-report-recipients')).json()['state']=='completed'
        assert await db.notifications.count_documents({})==0
 run_db(check)


@pytest.mark.requires_mongo
def test_a_lead_restores_a_withheld_guardian_through_the_editor_command(_require_mongo):
    """C48: the restore through the access editor (access_report_close / restore),
    end to end, with its ids-only audit row."""
    from bson import ObjectId
    from uuid import UUID

    async def check(db):
        await access_seed(db)
        await db.safeguarding_reports.update_one({'id': 'report'}, {'$set': {
            'about_user_id': 'parent', 'student_profile_id': 'student', 'guardian_notice_exception': True,
            'status': 'closed', 'outcome': 'substantiated', 'close_note': 'Synthetic private closing note'}})
        from core.safeguarding import guardian_notice_exceptions
        assert 'parent' in await guardian_notice_exceptions(db, 'student')
        user = {'id': 'manager', 'barn_id': 'barn', 'role': 'barn_manager'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db, user)), base_url='http://test') as client:
            adapter = 'care_editor_access_report_close'
            source = await client.get('/editor-sources/' + adapter, params={'subject_id': 'report'})
            assert source.status_code == 200, source.text
            body = {'request_id': 'access-restore-command', 'context': {'subject_id': 'report', 'record_id': None, 'source_version': SOURCE_VERSION},
                    'base_version': source.json()['source_version'], 'data': {}}
            path = '/editor-commands/' + adapter + '/restore'
            response = await client.post(path, json=body)
            assert response.status_code == 200 and response.json()['state'] == 'completed', response.text
            assert 'Synthetic' not in str(response.json())
            query = {'action': 'safeguarding.guardian_restored', 'resource_id': 'report'}
            entry, = await db.audit_log.find(query).to_list(2)
            assert isinstance(entry['_id'], ObjectId) and str(UUID(entry['id'])) == entry['id']
            assert (entry['actor_user_id'], entry['barn_id'], entry['metadata']) == ('manager', 'barn', {})
            assert not any(private in str(entry) for private in ('Synthetic', 'parent', 'student'))
            assert (await client.get(path + '/' + body['request_id'])).json() == response.json()
            assert (await client.post(path, json=body)).json() == response.json()
            assert await db.audit_log.find(query).to_list(2) == [entry]
        row = await db.safeguarding_reports.find_one({'id': 'report'})
        assert row['guardian_restored_at'] == entry['ts'] and row['guardian_restored_by_user_id'] == 'manager'
        assert 'parent' not in await guardian_notice_exceptions(db, 'student')
    run_db(check)
