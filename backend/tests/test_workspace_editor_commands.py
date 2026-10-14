import asyncio
import httpx
import pytest
from test_onboarding_recovery_commands import run_db, setup_app, actor
from core.invitation_operations import reserve
from fastapi import HTTPException

async def source(client, adapter, subject):
    r=await client.get('/editor-sources/'+adapter,params={'subject_id':subject})
    assert r.status_code==200,r.text
    return r.json()['source_version']

def command(adapter,subject,data,version,request='workspace-request'):
    return {'request_id':request,'base_version':version,'context':{'subject_id':subject,'record_id':None,'source_version':'everyday-editor:v1'},'data':data}

@pytest.mark.requires_mongo
def test_trainer_invite_receipt_repeats_no_email_and_denies_staff(_require_mongo):
    async def check(db):
        user={**actor(),'role':'trainer'}; mail=[]
        async def send(**data):mail.append(data);return {'status':'queued'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db,user,mailer=send)),base_url='http://test') as c:
            v=await source(c,'workspace_invite',user['barn_id'])
            body=command('workspace_invite',user['barn_id'],{'email':'synthetic@example.com','full_name':'Synthetic','role':'horse_owner','message':'private note'},v)
            first=await c.post('/editor-commands/workspace_invite/create',json=body)
            assert first.status_code==200,first.text
            assert first.json()['result']['mail_status']=='queued'
            assert 'private note' not in first.text and 'token' not in first.text
            second=await c.post('/editor-commands/workspace_invite/create',json=body)
            assert second.json()==first.json() and len(mail)==1
            body['request_id']='forbidden-staff';body['data']['role']='groom';body['base_version']=await source(c,'workspace_invite',user['barn_id'])
            rejected=await c.post('/editor-commands/workspace_invite/create',json=body)
            assert rejected.status_code==403 and len(mail)==1
    run_db(check)

@pytest.mark.requires_mongo
def test_invitation_destination_reservation_is_atomic_and_unknown_is_held(_require_mongo):
    async def check(db):
        results=await asyncio.gather(reserve(db,'barn','test@example.invalid','first'),reserve(db,'barn','test@example.invalid','second'),return_exceptions=True)
        assert sum(r is None for r in results)==1
        assert sum(isinstance(r,HTTPException) for r in results)==1
        slot=await db.invitation_destination_claims.find_one({})
        with pytest.raises(HTTPException):await reserve(db,'barn','test@example.invalid','third')
        await db.invites.insert_one({'id':slot['invitation_id'],'barn_id':'barn','status':'revoked'})
        await reserve(db,'barn','test@example.invalid','fourth')
        assert (await db.invitation_destination_claims.find_one({}))['invitation_id']=='fourth'
    run_db(check)

@pytest.mark.requires_mongo
def test_module_action_uses_current_source_and_refuses_foreign_record(_require_mongo):
    async def check(db):
        user=actor()
        await db.equipment_items.insert_one({'id':'owned','barn_id':user['barn_id'],'data':{'name':'Saddle','category':'tack','condition':'good'}})
        await db.equipment_items.insert_one({'id':'foreign','barn_id':'other','data':{'name':'Other saddle'}})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db,user)),base_url='http://test') as c:
            v=await source(c,'workspace_module','equipment')
            b=command('workspace_module','equipment',{'target_id':'owned','data':{'condition':'repair'}},v)
            r=await c.post('/editor-commands/workspace_module/update',json=b)
            assert r.status_code==200,r.text
            assert (await db.equipment_items.find_one({'id':'owned'}))['data']['condition']=='repair'
            assert (await c.post('/editor-commands/workspace_module/update',json=b)).json()==r.json()
            b['request_id']='stale-update';b['data']['data']['condition']='retired'
            r=await c.post('/editor-commands/workspace_module/update',json=b)
            assert r.status_code==409 and r.json()['detail']['code']=='editor_command_rejected'
            b['base_version']=await source(c,'workspace_module','equipment');b['data']['target_id']='foreign';b['request_id']='foreign-record'
            assert (await c.post('/editor-commands/workspace_module/update',json=b)).status_code==404
            assert (await db.equipment_items.find_one({'id':'foreign'}))['data']=={'name':'Other saddle'}
    run_db(check)
