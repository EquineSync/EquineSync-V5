import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock
import pytest
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from core import finance_editor_commands as commands
from core.editor_commands import COLLECTION
from tests.test_trainer_billing_authority import scenario


def command(version, **data):
    return {'request_id':'catalog-price-0001','base_version':version,'context':{'subject_id':'barn','record_id':None,'source_version':'everyday-editor:v1'},'data':{'target_id':'item','payload':{'unit_amount':20},**data}}


def test_finance_command_rejects_changed_source_and_cross_role_without_claim(monkeypatch):
    async def run(c,db,actors,holder):
        await db.invoice_quick_items.insert_one({'id':'item','barn_id':'barn','description':'Board','unit_amount':10,'active':True})
        version=(await c.get('/api/editor-sources/finance_catalog',params={'subject_id':'barn'})).json()['source_version']
        await db.invoice_quick_items.update_one({'id':'item'},{'$set':{'unit_amount':11}})
        response=await c.post('/api/editor-commands/finance_catalog/update',json=command(version))
        assert response.status_code==409 and response.json()['detail']['code']=='editor_command_rejected'
        assert await db[COLLECTION].count_documents({})==0
        holder['actor']=actors['payer']
        assert (await c.get('/api/editor-sources/finance_catalog',params={'subject_id':'barn'})).status_code==403
        assert (await c.post('/api/editor-commands/finance_catalog/update',json=command(version))).status_code==403
    asyncio.run(scenario(run,monkeypatch))


def test_changed_between_preflight_and_domain_read_cannot_overwrite_current_price(monkeypatch):
    async def run(c,db,actors,holder):
        await db.invoice_quick_items.insert_one({'id':'item','barn_id':'barn','description':'Board','unit_amount':10,'active':True})
        version=(await c.get('/api/editor-sources/finance_catalog',params={'subject_id':'barn'})).json()['source_version']
        original=commands.source_records
        async def read_then_change(database,user,context):
            value=await original(database,user,context)
            await database.invoice_quick_items.update_one({'id':'item'},{'$set':{'unit_amount':11}})
            return value
        monkeypatch.setattr(commands,'source_records',read_then_change)
        response=await c.post('/api/editor-commands/finance_catalog/update',json=command(version))
        assert response.status_code==409
        assert (await db.invoice_quick_items.find_one({'id':'item'}))['unit_amount']==11
        # Post-claim failures are deliberately held, not effect-retried.
        assert (await db[COLLECTION].find_one({}))['state']=='pending'
    asyncio.run(scenario(run,monkeypatch))


def test_command_uses_exact_receipt_and_replay_has_no_second_price_change(monkeypatch):
    async def run(c,db,actors,holder):
        await db.invoice_quick_items.insert_one({'id':'item','barn_id':'barn','description':'Board','unit_amount':10,'active':True})
        version=(await c.get('/api/editor-sources/finance_catalog',params={'subject_id':'barn'})).json()['source_version']
        first=await c.post('/api/editor-commands/finance_catalog/update',json=command(version))
        assert first.status_code==200,first.text
        assert first.json()['request_id']=='catalog-price-0001' and first.json()['state']=='completed'
        saved=await db.invoice_quick_items.find_one({'id':'item'})
        again=await c.post('/api/editor-commands/finance_catalog/update',json=command(version))
        assert again.status_code==200 and await db.invoice_quick_items.find_one({'id':'item'})==saved
        different=await c.post('/api/editor-commands/finance_catalog/update',json=command(version,payload={'unit_amount':99}))
        assert different.status_code==409
    asyncio.run(scenario(run,monkeypatch))


def test_unsupported_dependency_arguments_fail_registration_instead_of_bypass():
    router=APIRouter()
    async def dependency():return 'sensitive injected authority'
    class Body(BaseModel):value:str
    @router.post('/test')
    async def endpoint(body:Body, grant=Depends(dependency)):return {'id':'id'}
    with pytest.raises(ValueError,match='Unsupported injected'):
        commands._register_action(router,None,lambda:None,'finance_catalog','test',router.routes[0])


def test_real_mongo_lesson_consumption_and_reopen_cannot_double_spend_or_bypass_financial_claim(monkeypatch):
    async def run(c,db,actors,holder):
        import httpx
        from fastapi import FastAPI
        from core.helpers import clean,new_id
        from routes.operations import build_router
        async def current():return actors['trainer']
        app=FastAPI();app.include_router(build_router(db=db,get_current_user=current,list_collection=None,clean=clean,new_id=new_id),prefix='/api')
        monkeypatch.setattr('routes.operations.audit.record',AsyncMock())
        lesson={'id':'lesson','barn_id':'barn','trainer_id':'trainer','rider_id':'rider','start_time':'2026-10-14T10:00:00Z','completed':False}
        await db.lessons.insert_one(deepcopy(lesson))
        await db.trainer_package_purchases.insert_one({'id':'purchase','barn_id':'barn','trainer_user_id':'trainer','rider_id':'rider','status':'active','lesson_credits_total':2,'lesson_credits_remaining':2,'activated_at':'2026-01-01'})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            responses=await asyncio.gather(*[client.post('/api/lessons/lesson/complete',json={}) for _ in range(2)])
            assert sorted(r.status_code for r in responses)==[200,409]
            assert (await db.trainer_package_purchases.find_one({'id':'purchase'}))['lesson_credits_remaining']==1
            responses=await asyncio.gather(*[client.post('/api/lessons/lesson/reopen',json={'reason':'Correct completion'}) for _ in range(2)])
            assert sorted(r.status_code for r in responses)==[200,409]
            assert (await db.trainer_package_purchases.find_one({'id':'purchase'}))['lesson_credits_remaining']==2
            await db.trainer_package_purchases.update_one({'id':'purchase'},{'$set':{'financial_effect':{'id':'pending-refund'}}})
            response=await client.post('/api/lessons/lesson/complete',json={})
            assert response.status_code==409
            assert (await db.trainer_package_purchases.find_one({'id':'purchase'}))['lesson_credits_remaining']==2
            assert (await db.lessons.find_one({'id':'lesson'}))['package_allocation_state']=='held'
    asyncio.run(scenario(run,monkeypatch))


def test_shared_program_adapter_mounts_one_source_endpoint(monkeypatch):
    from routes.billing import build_router
    from core.helpers import clean,new_id
    async def user():return {'id':'trainer','role':'trainer','barn_id':'barn'}
    router=build_router(db=None,get_current_user=user,list_collection=None,clean=clean,new_id=new_id)
    matching=[r for r in router.routes if r.path=='/editor-sources/trainer_financial_operations' and 'GET' in r.methods]
    assert len(matching)==1
