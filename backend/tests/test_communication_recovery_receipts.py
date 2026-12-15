"""Isolated real-Mongo command races and receipt privacy; no external delivery."""
import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from copy import deepcopy

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import communication_commands as commands
from core import recovery_communications
from routes.owner_updates import build_router

ACTOR = {'id': 'reviewer', 'barn_id': 'communications-barn', 'role': 'barn_manager'}

@asynccontextmanager
async def database():
    url = os.environ.get('COMMUNICATIONS_TEST_MONGO_URL') or os.environ.get('INPUT_RECOVERY_TEST_MONGO_URL')
    if not url:
        pytest.skip('Set INPUT_RECOVERY_TEST_MONGO_URL to an isolated local Mongo replica set')
    from test_input_recovery import _require_local_test_mongo
    _require_local_test_mongo(url)
    client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=2000)
    name = 'communications_receipts_' + uuid.uuid4().hex
    db = client[name]
    await db.horses.insert_one({'id':'horse', 'barn_id':ACTOR['barn_id'], 'name':'Synthetic horse'})
    # The reviewer's own account: a publication is committed only while it still holds its role here (#1864, round D).
    await db.users.insert_one({**ACTOR, 'account_status':'active', 'role_status':'active'})
    try:
        yield db
    finally:
        await client.drop_database(name); client.close()

def api_for(db, actor=ACTOR):
    async def list_collection(name, query, **kwargs):
        return await db[name].find(query, {'_id':0}).to_list(100)
    def clean(doc):
        return {k:v for k,v in doc.items() if k != '_id'}
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=lambda: actor, list_collection=list_collection, clean=clean, new_id=lambda:uuid.uuid4().hex))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')

@pytest.fixture(autouse=True)
def no_audit_delivery(monkeypatch):
    async def noop(**kw): pass
    monkeypatch.setattr('routes.owner_updates.audit.record', noop)

def test_create_race_and_scoped_content_free_receipt():
    async def scenario():
        async with database() as db, api_for(db) as api:
            body={'horse_id':'horse','body':'Private synthetic update','request_id':'new-update-123'}
            rows=await asyncio.gather(*(api.post('/owner-updates',json=body) for _ in range(8)))
            assert all(r.status_code==200 for r in rows)
            assert len({r.json()['id'] for r in rows})==1
            assert await db.owner_updates.count_documents({})==1
            r=await api.get('/owner-updates/command-receipts/create/new-update-123')
            assert r.status_code==200 and r.json()['state']=='completed'
            assert r.headers['cache-control']=='no-store, private' and body['body'] not in r.text
            assert (await api.post('/owner-updates',json={**body,'body':'Changed input'})).status_code==409
            for actor in ({**ACTOR,'id':'other'}, {**ACTOR,'barn_id':'other'}, {**ACTOR,'role':'horse_owner'}):
                async with api_for(db,actor) as other:
                    assert (await other.get('/owner-updates/command-receipts/create/new-update-123')).status_code in {403,404}
    asyncio.run(scenario())

def test_edit_is_version_bound_duplicate_safe_and_receipt_survives_lost_reply():
    async def scenario():
        async with database() as db, api_for(db) as api:
            first=(await api.post('/owner-updates',json={'horse_id':'horse','body':'Original'})).json()
            body={'body':'New note','request_id':'edit-update-123','source_version':first['updated_at']}
            path=f"/owner-updates/{first['id']}"
            rows=await asyncio.gather(*(api.patch(path,json=body) for _ in range(8)))
            assert all(r.status_code==200 for r in rows), [r.text for r in rows]
            row=await db.owner_updates.find_one({'id':first['id']})
            assert row['body']=='New note' and len(row['recovery_receipts'])==1
            assert (await api.patch(path,json={**body,'request_id':'edit-stale-456','body':'Overwritten'})).status_code==409
            assert (await api.get('/owner-updates/command-receipts/edit/edit-update-123')).json()['state']=='completed'
            context={'adapter':'owner_update_edit','subject_id':'horse','record_id':first['id'],'source_version':first['updated_at']}
            await recovery_communications.authorize(db, ACTOR, context)
            with pytest.raises(HTTPException) as denied:
                await recovery_communications.authorize(db, {**ACTOR,'id':'different'},context)
            assert denied.value.status_code==409
    asyncio.run(scenario())

def test_request_changes_is_atomic_with_receipt_and_never_approves():
    async def scenario():
        async with database() as db, api_for(db) as api:
            doc={'id':'update','horse_id':'horse','barn_id':ACTOR['barn_id'],'body':'Sensitive note','sensitive':True,'kind':'wellness','visibility':'owner_facing','author_user_id':'author','status':'pending_review','updated_at':'version-1'}
            await db.owner_updates.insert_one(doc)
            body={'review_note':'Please clarify','request_id':'review-note-123','source_version':'version-1'}
            rows=await asyncio.gather(*(api.post('/owner-updates/update/request-changes',json=body) for _ in range(8)))
            assert all(r.status_code==200 for r in rows), [r.text for r in rows]
            row=await db.owner_updates.find_one({'id':'update'})
            assert row['status']=='draft' and row['review_note']=='Please clarify'
            assert not row.get('published_at') and len(row['recovery_receipts'])==1
            await recovery_communications.authorize(db, ACTOR, {'adapter':'owner_update_review','subject_id':'horse','record_id':'update','source_version':'version-1'})
            assert (await api.get('/owner-updates/command-receipts/review/review-note-123')).json()['state']=='completed'
    asyncio.run(scenario())

def test_message_claim_race_executes_compose_once_and_receipt_is_sender_scoped():
    async def scenario():
        async with database() as db:
            count=0
            async def compose(db,user,body,request,*,new_id):
                nonlocal count
                count+=1
                await asyncio.sleep(.02)
                row={**body,'id':new_id(),'from_user_id':user['id'],'barn_id':user['barn_id']}
                await db.messages.insert_one(deepcopy(row))
                return row
            body={'request_id':'message-intent-123','subject':'Private subject','body':'Private text','visibility':'staff_only'}
            rows=await asyncio.gather(*(commands.send_message_once(db,ACTOR,deepcopy(body),None,new_id=lambda:uuid.uuid4().hex,compose=compose) for _ in range(8)),return_exceptions=True)
            assert count==1 and await db.messages.count_documents({})==1
            assert sum(not isinstance(r,Exception) for r in rows)>=1
            receipt=await commands.message_receipt(db,ACTOR,body['request_id'])
            assert receipt['state']=='completed' and 'Private' not in str(receipt)
            with pytest.raises(HTTPException) as denied:
                await commands.message_receipt(db,{**ACTOR,'id':'other'},body['request_id'])
            assert denied.value.status_code==404
            with pytest.raises(HTTPException):
                await commands.send_message_once(db,ACTOR,{**body,'body':'Different'},None,new_id=lambda:'x',compose=compose)
            assert count==1
    asyncio.run(scenario())

def test_message_insert_before_claim_cleanup_failure_has_read_only_receipt():
    async def scenario():
        async with database() as db:
            async def compose(db,user,body,request,*,new_id):
                row={**body,'id':new_id(),'from_user_id':user['id'],'barn_id':user['barn_id']}
                await db.messages.insert_one(deepcopy(row))
                raise RuntimeError('Injected lost reply after insert')
            with pytest.raises(RuntimeError):
                await commands.send_message_once(db,ACTOR,{'request_id':'crash-send-123','body':'Private'},None,new_id=lambda:'sent',compose=compose)
            assert (await commands.message_receipt(db,ACTOR,'crash-send-123'))=={'state':'completed','result':{'id':'sent'}}
    asyncio.run(scenario())

def test_guardian_block_is_not_sent_and_has_rejected_receipt(monkeypatch):
    async def scenario():
        from core import provider_messaging as messaging
        async with database() as db:
            async def gate(**kw): return {'decision':'deny','student_profile_ids':['minor'],'reason_code':'guardian_missing'}
            async def metadata(**kw): return {}
            async def notice(*a,**kw): return {'title':'Guardian required'}
            monkeypatch.setattr(messaging,'message_minor_communication_gate',gate)
            monkeypatch.setattr(messaging,'audit_safe_minor_communication_metadata',lambda gate:{})
            monkeypatch.setattr(messaging.block_notice,'notify_sender',notice)
            with pytest.raises(HTTPException) as denied:
                await commands.send_message_once(db,ACTOR,{'request_id':'guard-block-123','body':'Private'},None,new_id=lambda:'no-send',compose=messaging.compose_message)
            assert denied.value.status_code==403
            assert await db.messages.count_documents({})==0
            assert (await commands.message_receipt(db,ACTOR,'guard-block-123'))['state']=='rejected'
    asyncio.run(scenario())

def test_review_approval_and_request_changes_cannot_both_commit():
    async def scenario():
        async with database() as db, api_for(db) as api:
            await db.owner_updates.insert_one({'id':'update','horse_id':'horse','barn_id':ACTOR['barn_id'],'body':'Sensitive','kind':'wellness','visibility':'owner_facing','sensitive':True,'author_user_id':'author','status':'pending_review','updated_at':'v1'})
            responses = await asyncio.gather(api.post('/owner-updates/update/approve',json={'request_id':'race-approve-123','reviewed_version':'v1','body':'Sensitive','audience_user_ids':[]}), api.post('/owner-updates/update/request-changes',json={'review_note':'Changes','source_version':'v1','request_id':'race-review-123'}))
            assert sorted(r.status_code for r in responses)==[200,409]
            row=await db.owner_updates.find_one({'id':'update'})
            if row['status']=='published':
                assert not row.get('review_note') and not row.get('recovery_receipts')
            else:
                assert row['status']=='draft' and row['review_note']=='Changes' and not row.get('published_at')
    asyncio.run(scenario())

def test_disabled_author_cannot_read_or_claim_communications_receipts():
    for actor in ({**ACTOR,'disabled':True},{**ACTOR,'status':'deleted'},{**ACTOR,'account_status':'suspended'}):
        with pytest.raises(HTTPException) as denied:
            commands.request_key(actor,'disabled-test-123','message')
        assert denied.value.status_code==403

def test_moved_horse_prevents_owner_update_replay_and_new_edit():
    async def scenario():
        async with database() as db, api_for(db) as api:
            row=(await api.post('/owner-updates',json={'horse_id':'horse','body':'Private note'})).json()
            edit={'body':'Edited','request_id':'move-check-123','source_version':row['updated_at']}
            path='/owner-updates/'+row['id']
            assert (await api.patch(path,json=edit)).status_code==200
            await db.horses.update_one({'id':'horse'},{'$set':{'barn_id':'other'}})
            assert (await api.patch(path,json=edit)).status_code==404
            assert (await api.get('/owner-updates/command-receipts/edit/move-check-123')).status_code==404
            assert (await api.get(path)).status_code==404
    asyncio.run(scenario())


def test_completed_claim_without_message_record_stays_unconfirmed():
    async def scenario():
        async with database() as db:
            body={'body':'Unavailable message'}
            request_id='missing-message-123'
            key=commands.request_key(ACTOR,request_id,'message')
            await db.message_send_commands.insert_one({'_id':key,'actor_id':ACTOR['id'],'barn_id':ACTOR['barn_id'],'state':'completed','resource_id':'missing','fingerprint':commands.fingerprint(body)})
            receipt=await commands.message_receipt(db,ACTOR,request_id)
            assert receipt['state']=='pending' and 'result' not in receipt
            async def no_replay(*args,**kwargs):
                raise AssertionError('An unconfirmed prior send must never replay')
            with pytest.raises(HTTPException) as held:
                await commands.send_message_once(db,ACTOR,{**body,'request_id':request_id},None,new_id=lambda:'no-new-message',compose=no_replay)
            assert held.value.status_code==409
            assert held.value.detail['code']=='command_pending'
            assert await db.messages.count_documents({})==0
    asyncio.run(scenario())
