import httpx
import pytest
from fastapi import FastAPI,Depends,HTTPException
from core.quick_add_commands import install,COLLECTION
from test_onboarding_recovery_commands import run_db,actor

@pytest.mark.requires_mongo
def test_original_dependencies_and_validation_precede_claim_no_replay(_require_mongo):
    async def check(db):
        from pydantic import BaseModel
        class NewOwner(BaseModel):
            full_name:str
        user=actor();allowed=[False];calls=[]
        async def auth():return user
        async def active():
            if not allowed[0]:raise HTTPException(403,'inactive')
        app=FastAPI()
        @app.post('/owners',dependencies=[Depends(active)])
        async def create(body:NewOwner,user=Depends(auth)):
            calls.append(body.full_name);await db.owners.insert_one({'id':'created','full_name':body.full_name,'barn_id':user['barn_id']})
            return {'id':'created','full_name':body.full_name}
        install(app,db=db,get_current_user=auth)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
            headers={'X-Editor-Request-ID':'quick-reference'}
            assert (await c.post('/owners',json={'full_name':'Private Name'},headers=headers)).status_code==403
            assert await db[COLLECTION].count_documents({})==0
            allowed[0]=True
            assert (await c.post('/owners',json={},headers=headers)).status_code==422
            assert await db[COLLECTION].count_documents({})==0
            r=await c.post('/owners',json={'full_name':'Private Name'},headers=headers)
            assert r.status_code==200,r.text
            receipt=await c.get('/quick-add-receipts/quick_add_owner/quick-reference')
            assert receipt.json()['state']=='completed' and receipt.json()['result']=={'id':'created'}
            assert 'Private Name' not in str(await db[COLLECTION].find_one({}))
            assert (await c.post('/owners',json={'full_name':'Private Name'},headers=headers)).json()=={'id':'created'}
            assert len(calls)==1 and await db.owners.count_documents({})==1
            assert (await c.post('/owners',json={'full_name':'Different'},headers=headers)).status_code==409
            user['barn_id']='other';assert (await c.get('/quick-add-receipts/quick_add_owner/quick-reference')).status_code==404
    run_db(check)

@pytest.mark.requires_mongo
def test_post_write_error_keeps_original_held_without_reexecution(_require_mongo):
    async def check(db):
        user=actor();calls=[]
        async def auth():return user
        app=FastAPI()
        @app.post('/owners')
        async def create(user=Depends(auth)):
            calls.append(1);await db.owners.insert_one({'id':'once'});raise HTTPException(409,'failure after insert')
        install(app,db=db,get_current_user=auth)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
            for _ in range(2):assert (await c.post('/owners',json={},headers={'X-Editor-Request-ID':'held-request'})).status_code==409
            assert len(calls)==1
            assert (await c.get('/quick-add-receipts/quick_add_owner/held-request')).json()['state']=='pending'
    run_db(check)

@pytest.mark.requires_mongo
def test_atomic_record_marker_recovers_lost_receipt_without_a_second_create(_require_mongo):
    async def check(db):
        from core.quick_add_commands import insert_record
        user=actor();calls=[]
        async def auth():return user
        app=FastAPI()
        @app.post('/owners')
        async def create(user=Depends(auth)):
            calls.append(1)
            await insert_record(db,'owners',{'id':'once','barn_id':user['barn_id'],'full_name':'Private name'})
            raise HTTPException(503,'Simulated connection loss after the only record insert')
        install(app,db=db,get_current_user=auth)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
            assert (await c.post('/owners',json={},headers={'X-Editor-Request-ID':'lost-ack-request'})).status_code==503
            r=await c.get('/quick-add-receipts/quick_add_owner/lost-ack-request')
            assert r.json()['state']=='completed' and r.json()['result']=={'id':'once'}
            assert 'Private name' not in r.text
            assert (await c.post('/owners',json={},headers={'X-Editor-Request-ID':'lost-ack-request'})).json()=={'id':'once'}
            assert len(calls)==1
    run_db(check)
