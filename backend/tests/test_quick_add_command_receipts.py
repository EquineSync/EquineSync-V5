import httpx
import pytest
from fastapi import APIRouter,FastAPI,Depends,HTTPException
from core import quick_add_commands as quick_add
from core.quick_add_commands import install,COLLECTION,QuickAddRoute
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
        app=FastAPI();router=APIRouter(route_class=QuickAddRoute)
        @router.post('/owners',dependencies=[Depends(active)])
        async def create(body:NewOwner,user=Depends(auth)):
            calls.append(body.full_name);await db.owners.insert_one({'id':'created','full_name':body.full_name,'barn_id':user['barn_id']})
            return {'id':'created','full_name':body.full_name}
        app.include_router(router);install(app,db=db,get_current_user=auth,expected={'/owners'})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
            headers={'X-Editor-Request-ID':'quick-reference'}
            r=await c.post('/owners',json={'full_name':'Private Name'},headers=headers)
            # Refused before the claim: FastAPI's standard body plus the marker.
            assert r.status_code==403 and r.json()=={'detail':'inactive','code':'quick_add_rejected'}
            assert await db[COLLECTION].count_documents({})==0
            allowed[0]=True
            r=await c.post('/owners',json={},headers=headers)
            assert r.status_code==422 and r.json()['detail'][0]['loc']==['body','full_name'] and r.json()['code']=='quick_add_rejected'
            assert await db[COLLECTION].count_documents({})==0
            r=await c.post('/owners',json={'full_name':'Private Name'},headers=headers)
            assert r.status_code==200,r.text
            receipt=await c.get('/quick-add-receipts/quick_add_owner/quick-reference')
            assert receipt.json()['state']=='completed' and receipt.json()['result']=={'id':'created'}
            assert 'Private Name' not in str(await db[COLLECTION].find_one({}))
            assert (await c.post('/owners',json={'full_name':'Private Name'},headers=headers)).json()=={'id':'created'}
            assert len(calls)==1 and await db.owners.count_documents({})==1
            r=await c.post('/owners',json={'full_name':'Different'},headers=headers)
            assert r.status_code==409 and 'code' not in r.json()
            user['barn_id']='other';assert (await c.get('/quick-add-receipts/quick_add_owner/quick-reference')).status_code==404
    run_db(check)

@pytest.mark.requires_mongo
def test_post_write_error_keeps_original_held_without_reexecution(_require_mongo):
    async def check(db):
        user=actor();calls=[]
        async def auth():return user
        app=FastAPI();router=APIRouter(route_class=QuickAddRoute)
        @router.post('/owners')
        async def create(user=Depends(auth)):
            calls.append(1);await db.owners.insert_one({'id':'once'});raise HTTPException(409,'failure after insert')
        app.include_router(router);install(app,db=db,get_current_user=auth,expected={'/owners'})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
            for _ in range(2):
                r=await c.post('/owners',json={},headers={'X-Editor-Request-ID':'held-request'})
                # After the claim the attempt stays held: no rejection marker.
                assert r.status_code==409 and 'code' not in r.json()
            assert len(calls)==1
            assert (await c.get('/quick-add-receipts/quick_add_owner/held-request')).json()['state']=='pending'
    run_db(check)

@pytest.mark.requires_mongo
def test_atomic_record_marker_recovers_lost_receipt_without_a_second_create(_require_mongo):
    async def check(db):
        from core.quick_add_commands import insert_record
        user=actor();calls=[]
        async def auth():return user
        app=FastAPI();router=APIRouter(route_class=QuickAddRoute)
        @router.post('/owners')
        async def create(user=Depends(auth)):
            calls.append(1)
            await insert_record(db,'owners',{'id':'once','barn_id':user['barn_id'],'full_name':'Private name'})
            raise HTTPException(503,'Simulated connection loss after the only record insert')
        app.include_router(router);install(app,db=db,get_current_user=auth,expected={'/owners'})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
            r=await c.post('/owners',json={},headers={'X-Editor-Request-ID':'lost-ack-request'})
            assert r.status_code==503 and 'code' not in r.json()
            r=await c.get('/quick-add-receipts/quick_add_owner/lost-ack-request')
            assert r.json()['state']=='completed' and r.json()['result']=={'id':'once'}
            assert 'Private name' not in r.text
            assert (await c.post('/owners',json={},headers={'X-Editor-Request-ID':'lost-ack-request'})).json()=={'id':'once'}
            assert len(calls)==1
    run_db(check)


@pytest.mark.requires_mongo
def test_rejection_marker_only_for_a_guarded_attempt_that_never_claimed(_require_mongo):
    async def check(db):
        from pydantic import BaseModel
        class Record(BaseModel):
            name:str
        user=actor();calls=[]
        async def auth():return user
        async def signed_in():raise HTTPException(401,'Not authenticated',headers={'WWW-Authenticate':'Bearer'})
        app=FastAPI();router=APIRouter(route_class=QuickAddRoute)
        @router.post('/riders',dependencies=[Depends(signed_in)])
        async def create_rider(user=Depends(auth)):return {'id':'never'}
        @router.post('/feature-modules/{module_key}/records')
        async def create_record(module_key:str,body:Record,user=Depends(auth)):
            calls.append(module_key);raise HTTPException(400,'refused after the handler started')
        app.include_router(router);install(app,db=db,get_current_user=auth,expected={'/riders','/feature-modules/{module_key}/records'})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
            r=await c.post('/riders',json={},headers={'X-Editor-Request-ID':'rider-reference'})
            assert r.status_code==401 and r.json()=={'detail':'Not authenticated','code':'quick_add_rejected'}
            assert r.headers['WWW-Authenticate']=='Bearer'
            # Without the Quick Add header the standard response is untouched.
            r=await c.post('/riders',json={})
            assert r.status_code==401 and r.json()=={'detail':'Not authenticated'}
            # The guard's own refusal of a malformed reference precedes the claim.
            from core import input_recovery
            module=sorted(input_recovery.QUICK_MODULES)[0]
            r=await c.post(f'/feature-modules/{module}/records',json={'name':'x'},headers={'X-Editor-Request-ID':'bad ref!'})
            assert r.status_code==422 and r.json()=={'detail':'Invalid action reference.','code':'quick_add_rejected'} and calls==[]
            # A module with no Quick Add adapter runs its handler unguarded, so
            # refusals raised once the handler started are never marked; a body
            # refusal before the handler still is.
            r=await c.post('/feature-modules/not-a-quick-module/records',json={'name':'x'},headers={'X-Editor-Request-ID':'module-reference'})
            assert r.status_code==400 and r.json()=={'detail':'refused after the handler started'} and calls==['not-a-quick-module']
            r=await c.post('/feature-modules/not-a-quick-module/records',json={},headers={'X-Editor-Request-ID':'module-reference'})
            assert r.status_code==422 and r.json()['code']=='quick_add_rejected' and len(calls)==1
            assert await db[COLLECTION].count_documents({})==0
    run_db(check)


def test_install_fails_closed_when_an_expected_route_is_not_guarded(monkeypatch):
    # A plain APIRoute declares /owners with no receipt guard: startup must stop.
    monkeypatch.setattr(quick_add,'DECLARED',set())
    router=APIRouter()
    @router.post('/owners')
    async def create():return {'id':'unguarded'}
    app=FastAPI();app.include_router(router)
    with pytest.raises(RuntimeError,match='/owners'):install(app,db=None,get_current_user=lambda:None,expected={'/owners'})
    # The production default expects every registry path.
    monkeypatch.setattr(quick_add,'DECLARED',set(quick_add.GUARDED_PATHS)-{'/horses'})
    with pytest.raises(RuntimeError,match='/horses'):install(FastAPI(),db=None,get_current_user=lambda:None)


def test_wrapped_routes_equal_the_registry(client,monkeypatch):
    # The expected set comes from the registry, never from app.routes.
    # DECLARED==GUARDED_PATHS: exactly the registry paths were built guarded.
    # Then each registry path is posted to the served app, and a recorder in
    # place of CURRENT_REQUEST shows that the served route ran the guard.
    from core import input_recovery
    assert quick_add.GUARDED_PATHS==set(quick_add.DIRECT)|{quick_add.FEATURE_RECORDS}
    assert quick_add.DECLARED==quick_add.GUARDED_PATHS
    class Recorder:
        paths=set()
        def set(self,request):self.paths.add(request.url.path)
        def reset(self,token):pass
        def get(self):return None
    recorder=Recorder();monkeypatch.setattr(quick_add,'CURRENT_REQUEST',recorder)
    module=sorted(input_recovery.QUICK_MODULES)[0]
    expected={'/api'+path.replace('{module_key}',module) for path in quick_add.GUARDED_PATHS}
    for path in sorted(expected):
        r=client.post(path,json={},headers={'X-Editor-Request-ID':'served-guard-proof'})
        assert r.status_code in (401,403),(path,r.status_code,r.text)
    assert recorder.paths==expected


def test_guarded_endpoint_refuses_to_run_outside_its_route():
    # The guard never falls back to an unguarded write.
    import asyncio
    async def create():return {'id':'x'}
    guarded=quick_add._endpoint_guard(create,'/owners')
    with pytest.raises(RuntimeError,match='outside its QuickAddRoute'):asyncio.run(guarded())
