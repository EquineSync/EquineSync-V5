"""Real Mongo preference CAS and receipt recovery; provider calls are forbidden."""
from test_private_attachments_custody import scenario
from core.editor_commands import identity
import notifications
from privileged_session_support import proven_verdict  # P01-D: fabricated platform users carry the verdict

def envelope(adapter,data,source,request='request-00000001'):
    return {'request_id':request,'base_version':source,'context':{'subject_id':'barn','source_version':'everyday-editor:v1'},'data':data}


def test_preferences_cas_preserves_sms_and_lost_receipt_proves_domain_marker():
    async def run(c,db,actor):
        c._transport.app.include_router(notifications.build_router(db,lambda:actor,include_sms_webhooks=False),prefix='/api')
        await db.notification_preferences.insert_one({'user_id':'author','sms_enabled':True,'sms_phone_number':'private-phone','email_enabled':True})
        adapter='notification_preferences';source=(await c.get('/api/editor-sources/'+adapter,params={'subject_id':'barn'})).json()['source_version']
        data={'inbox_enabled':True,'email_enabled':False,'push_enabled':False,'digest_enabled':True,'inbox_rules':{},'email_rules':{}}
        result=await c.post('/api/editor-commands/'+adapter+'/save',json=envelope(adapter,data,source));assert result.status_code==200,result.text
        assert result.json()['state']=='completed';saved=await db.notification_preferences.find_one({'user_id':'author'});assert saved['sms_enabled'] and saved['sms_phone_number']=='private-phone'
        key=identity(actor,adapter,'save','request-00000001')
        await db.registered_editor_command_receipts.update_one(key,{'$set':{'state':'pending'},'$unset':{'result':''}})
        await db.notification_editor_effects.delete_many({})
        assert (await c.get('/api/editor-commands/'+adapter+'/save/request-00000001')).json()['state']=='completed'
        changed=await c.post('/api/editor-commands/'+adapter+'/save',json=envelope(adapter,data,source,'request-00000002'))
        assert changed.status_code==409 and changed.json()['detail']['code']=='editor_command_rejected'
        actor['id']='other';assert (await c.get('/api/editor-commands/'+adapter+'/save/request-00000001')).status_code==404
    scenario(run)


def test_a_barn_owner_saves_the_barn_clock():
    async def run(c,db,actor):
        c._transport.app.include_router(notifications.build_router(db,lambda:actor,include_sms_webhooks=False),prefix='/api')
        await db.barns.insert_one({'id':'barn','name':'Barn','timezone':'America/New_York'})
        actor['role']='barn_owner'
        adapter='notification_barn_clock';source=(await c.get('/api/editor-sources/'+adapter,params={'subject_id':'barn'})).json()['source_version']
        data={'timezone':'America/Denver','quiet_hours_enabled':False,'quiet_hours_start':'21:00','quiet_hours_end':'06:30'}
        result=await c.post('/api/editor-commands/'+adapter+'/save',json=envelope(adapter,data,source));assert result.status_code==200,result.text
        assert (await db.barns.find_one({'id':'barn'}))['timezone']=='America/Denver'
    scenario(run)


def test_quiet_hours_only_changes_clock_and_role_revocation_blocks_receipt():
    async def run(c,db,actor):
        c._transport.app.include_router(notifications.build_router(db,lambda:actor,include_sms_webhooks=False),prefix='/api')
        await db.barns.insert_one({'id':'barn','name':'Barn','stripe_account_id':'acct_private','timezone':'America/Chicago'})
        adapter='notification_barn_clock';source=(await c.get('/api/editor-sources/'+adapter,params={'subject_id':'barn'})).json()['source_version']
        data={'timezone':'America/Denver','quiet_hours_enabled':True,'quiet_hours_start':'21:00','quiet_hours_end':'06:30'}
        result=await c.post('/api/editor-commands/'+adapter+'/save',json=envelope(adapter,data,source));assert result.status_code==200,result.text
        barn=await db.barns.find_one({'id':'barn'});assert barn['stripe_account_id']=='acct_private' and barn['name']=='Barn'
        actor['role']='horse_owner';assert (await c.get('/api/editor-commands/'+adapter+'/save/request-00000001')).status_code==403
    scenario(run)


def test_sms_proof_needs_fresh_confirmation_and_off_switch_before_claim(monkeypatch):
    monkeypatch.setattr(notifications,'_sms_send_enabled',lambda:False)
    async def run(c,db,actor):
        c._transport.app.include_router(notifications.build_router(db,lambda:actor,include_sms_webhooks=False),prefix='/api')
        adapter='notification_sms_proof';actor['platform_role']='super_admin';actor['_privileged_session']=proven_verdict()
        body=envelope(adapter,{'phone_number':'+18165550100','fresh_confirmed':False},'new')
        result=await c.post('/api/editor-commands/'+adapter+'/send',json=body);assert result.status_code==422,result.text
        body['data']['fresh_confirmed']=True
        result=await c.post('/api/editor-commands/'+adapter+'/send',json=body);assert result.status_code==409,result.text
        assert await db.registered_editor_command_receipts.count_documents({})==0
        assert await db.sms_delivery_events.count_documents({})==0
        actor.pop('platform_role');actor.pop('_privileged_session',None);assert (await c.post('/api/editor-commands/'+adapter+'/send',json=body)).status_code==403
    scenario(run)


def test_service_create_lost_receipt_and_decision_cas_have_single_effect(monkeypatch):
    from routes import operations
    from unittest.mock import AsyncMock
    from uuid import uuid4
    async def run(c,db,actor):
        async def listing(collection,query,sort_field=None):return await db[collection].find(query,{'_id':0}).to_list(1000)
        router=operations.build_router(db=db,get_current_user=lambda:actor,list_collection=listing,clean=lambda row:{k:v for k,v in row.items() if k!='_id'},new_id=lambda:str(uuid4()))
        c._transport.app.include_router(router,prefix='/api');monkeypatch.setattr(operations.audit,'record',AsyncMock())
        await db.horses.insert_one({'id':'horse','barn_id':'barn','name':'Valencia','owner_id':'author'})
        actor.update(role='horse_owner',full_name='Owner')
        adapter='service_request_editor';source=(await c.get('/api/editor-sources/'+adapter,params={'subject_id':'barn'})).json()['source_version']
        data={'horse_id':'horse','type':'arena_use','details':'Keep this input','arena_name':'Indoor','requested_date':'2026-10-30','requested_time':'09:00','rental_duration':'1_hour'}
        result=await c.post('/api/editor-commands/'+adapter+'/create',json=envelope(adapter,data,source));assert result.status_code==200,result.text
        srid=result.json()['result']['id'];key=identity(actor,adapter,'create','request-00000001')
        await db.registered_editor_command_receipts.update_one(key,{'$set':{'state':'pending'},'$unset':{'result':''}})
        assert (await c.get('/api/editor-commands/'+adapter+'/create/request-00000001')).json()['state']=='completed'
        assert await db.service_requests.count_documents({})==1
        actor.update(id='manager',role='barn_manager',full_name='Manager')
        adapter='service_decision_notice';source=(await c.get('/api/editor-sources/'+adapter,params={'subject_id':'barn'})).json()['source_version']
        result=await c.post('/api/editor-commands/'+adapter+'/approve',json=envelope(adapter,{'target_id':srid,'reason':''},source));assert result.status_code==200,result.text
        assert await db.arena_schedule_blocks.count_documents({'data.source_request_id':srid})==1
        key=identity(actor,adapter,'approve','request-00000001');await db.registered_editor_command_receipts.update_one(key,{'$set':{'state':'pending'},'$unset':{'result':''}})
        assert (await c.get('/api/editor-commands/'+adapter+'/approve/request-00000001')).json()['state']=='completed'
        refused=await c.post('/api/editor-commands/'+adapter+'/decline',json=envelope(adapter,{'target_id':srid,'reason':'late'},source,'request-00000002'))
        assert refused.status_code==409 and refused.json()['detail']['code']=='editor_command_rejected'
        assert await db.arena_schedule_blocks.count_documents({'data.source_request_id':srid})==1
    scenario(run)

def test_arena_approval_outage_rolls_back_request_and_reservation(monkeypatch):
    from routes import operations
    from unittest.mock import AsyncMock
    from fastapi import HTTPException
    from uuid import uuid4
    async def run(c,db,actor):
        router=operations.build_router(db=db,get_current_user=lambda:actor,list_collection=None,clean=lambda row:{k:v for k,v in row.items() if k!='_id'},new_id=lambda:str(uuid4()))
        c._transport.app.include_router(router,prefix='/api');monkeypatch.setattr(operations.audit,'record',AsyncMock())
        await db.service_requests.insert_one({'id':'request','barn_id':'barn','status':'pending','type':'arena_use','arena_name':'Indoor','requested_date':'2026-10-30','requested_time':'09:00','rental_duration':'1_hour'})
        adapter='service_decision_notice';source=(await c.get('/api/editor-sources/'+adapter,params={'subject_id':'barn'})).json()['source_version']
        cls=type(db.arena_schedule_blocks);original=cls.insert_one
        async def crash(collection,*args,**kwargs):
            if collection.name=='arena_schedule_blocks':raise HTTPException(503,'Injected projection outage')
            return await original(collection,*args,**kwargs)
        monkeypatch.setattr(cls,'insert_one',crash)
        result=await c.post('/api/editor-commands/'+adapter+'/approve',json=envelope(adapter,{'target_id':'request'},source));assert result.status_code==503,result.text
        row=await db.service_requests.find_one({'id':'request'})
        assert row['status']=='pending' and 'arena_projection' not in row and 'recovery_decision' not in row
        monkeypatch.setattr(cls,'insert_one',original)
        receipt=await c.get('/api/editor-commands/'+adapter+'/approve/request-00000001');assert receipt.status_code==200,receipt.text
        # A receipt read never retries an uncertain action. This injected
        # transaction aborted; its claimed command remains honestly pending.
        assert receipt.json()['state']=='pending'
        assert await db.arena_schedule_blocks.count_documents({})==0
        assert (await c.get('/api/editor-commands/'+adapter+'/approve/request-00000001')).json()['state']=='pending'
    scenario(run)


def test_arena_repair_returns_conflict_for_review_without_inventing_reservation(monkeypatch):
    from core.service_editor_commands import arena_reservation_data,repair_arena_projection
    async def run(c,db,actor):
        row={'id':'request','barn_id':'barn','status':'approved','type':'arena_use','arena_name':'Indoor','requested_date':'2026-10-30','requested_time':'09:00','rental_duration':'1_hour','recovery_decision':{'request_id':'approval','actor_id':'author'}}
        data=arena_reservation_data(row);row['arena_projection']={'state':'pending','block':{'_id':'stable','id':'stable','barn_id':'barn','data':data}}
        await db.service_requests.insert_one(row)
        await db.arena_schedule_blocks.insert_one({'id':'other','barn_id':'barn','data':{**data,'source_request_id':'other'}})
        assert await repair_arena_projection(db,actor,row)=='reservation_review_required'
        saved=await db.service_requests.find_one({'id':'request'});assert saved['status']=='pending'
        assert await db.arena_schedule_blocks.count_documents({})==1
    scenario(run)


def test_current_source_review_is_scoped_and_excludes_unrelated_credentials(monkeypatch):
    from routes import operations
    async def run(c,db,actor):
        c._transport.app.include_router(notifications.build_router(db,lambda:actor,include_sms_webhooks=False),prefix='/api')
        c._transport.app.include_router(operations.build_router(db=db,get_current_user=lambda:actor,list_collection=None,clean=lambda row:row,new_id=lambda:'review'),prefix='/api')
        await db.notification_preferences.insert_many([{'user_id':'author','email_enabled':False,'sms_phone_number':'secret-phone','sms_consent':'secret-consent'},{'user_id':'other','email_enabled':True}])
        await db.barns.insert_one({'id':'barn','timezone':'America/Chicago','stripe_account_id':'secret-stripe'})
        for adapter in ['notification_preferences','notification_barn_clock']:
            result=await c.get('/api/editor-sources/'+adapter,params={'subject_id':'barn','review':True})
            assert result.status_code==200 and result.json()['review'],result.text
            assert 'secret-' not in result.text
            assert result.headers['cache-control']=='no-store'
        actor['platform_role']='super_admin';actor['_privileged_session']=proven_verdict()
        result=await c.get('/api/editor-sources/notification_sms_proof',params={'subject_id':'barn','review':True})
        assert result.json()['review'][0]['values']=={'fresh_confirmation_required':True}
        actor.pop('platform_role');actor.pop('_privileged_session',None);actor['role']='horse_owner'
        await db.service_requests.insert_many([{'id':'mine','barn_id':'barn','requested_by':'author','status':'pending','details':'my current input','recovery_request_id':'internal-marker'},{'id':'another','barn_id':'barn','requested_by':'other','details':'other-private-text'},{'id':'outside','barn_id':'other','requested_by':'author','details':'other-barn-text'}])
        result=await c.get('/api/editor-sources/service_request_editor',params={'subject_id':'barn','review':True})
        assert [r['values']['id'] for r in result.json()['review']]==['mine']
        assert 'other-private-text' not in result.text and 'other-barn-text' not in result.text and 'internal-marker' not in result.text
        assert (await c.get('/api/editor-sources/notification_barn_clock',params={'subject_id':'barn','review':True})).status_code==403
    scenario(run)
