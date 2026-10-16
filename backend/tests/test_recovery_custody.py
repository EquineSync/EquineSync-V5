"""Author-only export/restore and conservative reconnect receipts; no purge."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import os
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import input_recovery as recovery
from routes.input_recovery import build_router
from test_input_recovery import config, client, open_draft, encrypted, put, _require_local_test_mongo


def prepared():
    c, db, actor = client()
    opened = open_draft(c, 'support_ticket')
    assert put(c, opened, encrypted(opened, {'form': {'subject': 'PRIVATE CANARY', 'message': 'unfinished input'}})).status_code == 200
    path = '/api/recovery-drafts/' + opened['draft_id']
    return c, db, actor, opened, path


def test_export_is_explicit_current_author_only_no_keys_or_official_effects():
    c, db, actor, opened, path = prepared()
    before = deepcopy(db.private_input_recovery.rows)
    result = c.get(path + '/export')
    assert result.status_code == 200 and result.headers['cache-control'] == 'no-store, private'
    assert result.json()['input']['form']['subject'] == 'PRIVATE CANARY'
    assert result.json()['official_action'] is False
    assert not any(k in result.text for k in ('key_b64', 'wrapped_key', 'ciphertext_b64'))
    assert db.private_input_recovery.rows == before
    actor.update(id='founder', platform_role='super_admin')
    assert c.get(path + '/export').status_code == 404
    actor.update(id='manager', barn_id='other')
    assert c.get(path + '/export').status_code == 404
    actor.update(barn_id='barn', account_status='deleted')
    assert c.get(path + '/export').status_code == 403


def test_discard_receipt_names_exact_snapshot_and_restore_keeps_ciphertext_and_key():
    c, db, actor, opened, path = prepared()
    before = deepcopy(db.private_input_recovery.rows[0])
    receipt = c.delete(path, params={'expected_revision': 1}).json()
    assert receipt['binding']['user_id'] == 'manager' and receipt['snapshot_revision'] == 1
    assert receipt['write_id'] == before['last_write']['write_id'] and 'key_b64' not in receipt
    assert c.get(path + '/export').status_code == 200
    assert c.post(path + '/restore', json={'expected_revision': 1}).status_code == 409
    restored = c.post(path + '/restore', json={'expected_revision': 2})
    assert restored.status_code == 200 and restored.json()['revision'] == 3
    assert c.post(path + '/restore', json={'expected_revision': 2}).json() == restored.json()
    after = db.private_input_recovery.rows[0]
    assert after['snapshot'] == before['snapshot'] and after['wrapped_key'] == before['wrapped_key']
    assert c.get(path).json()['key_b64'] == opened['key_b64']
    assert put(c, opened, encrypted(opened, {'form': {'subject': 'reviewed continuation'}}, revision=3, write_id='after-restore')).status_code == 200


def test_expired_discard_is_retained_but_no_restore_or_export():
    c, db, actor, opened, path = prepared()
    assert c.delete(path, params={'expected_revision': 1}).status_code == 200
    db.private_input_recovery.rows[0]['discarded_at'] = (datetime.now(timezone.utc)-timedelta(days=31)).isoformat()
    before = deepcopy(db.private_input_recovery.rows)
    assert c.post(path + '/restore', json={'expected_revision': 2}).status_code == 409
    assert c.get(path + '/export').status_code == 409
    assert db.private_input_recovery.rows == before


def test_pending_submission_cannot_be_discarded_to_bypass_receipt_reconciliation():
    c, db, actor, opened, path = prepared()
    assert put(c, opened, encrypted(opened, {'form': {'subject': 'held'}, 'pendingCreate': {'request_id': 'unknown'}}, revision=1, write_id='pending')).status_code == 200
    assert c.delete(path, params={'expected_revision': 2}).status_code == 409
    assert c.get(path + '/export').json()['input']['pendingCreate']['request_id'] == 'unknown'
    assert not any(k in db for k in ('support_tickets', 'messages'))


def test_real_mongo_catalogue_paging_scope_restore_collision_and_receipt_filter():
    uri = os.environ.get('INPUT_RECOVERY_TEST_MONGO_URL')
    if not uri: pytest.skip('Set INPUT_RECOVERY_TEST_MONGO_URL to an isolated loopback Mongo')
    _require_local_test_mongo(uri)
    async def check():
        mongo = AsyncIOMotorClient(uri, directConnection=True)
        db = mongo['es_recovery_custody_' + uuid4().hex]
        actor = {'id': 'self', 'barn_id': 'barn', 'role': 'barn_manager'}
        app = FastAPI();app.include_router(build_router(db=db,get_current_user=lambda:actor),prefix='/api')
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
                opened = (await c.post('/api/recovery-drafts/open',json={'adapter':'support_ticket'})).json()
                data=encrypted(opened,{'form':{'subject':'sensitive'}})
                assert (await c.put('/api/recovery-drafts/'+opened['draft_id'],json=data)).status_code == 200
                row=await db.private_input_recovery.find_one({'draft_id':opened['draft_id']})
                # Scoped scan demonstrates real pagination and excludes empty/completed snapshots.
                for i in range(55):
                    copy={**row,'_id':str(uuid4()),'scope_key':'other-'+str(i)};copy['draft_id']=copy['_id'];await db.private_input_recovery.insert_one(copy)
                unrelated={**row,'_id':str(uuid4()),'scope_key':'foreign','user_id':'another'};unrelated['draft_id']=unrelated['_id'];await db.private_input_recovery.insert_one(unrelated)
                first=(await c.get('/api/recovery-drafts/catalogue')).json()
                second=(await c.get('/api/recovery-drafts/catalogue',params={'after':first['next_after']})).json()
                assert len(first['items'])==50 and len(second['items'])==6 and second['next_after'] is None
                assert 'sensitive' not in str(first) and 'wrapped_key' not in str(first)
                assert all('record_id' in item for item in first['items'])
                await db.private_input_recovery.update_one({'draft_id':opened['draft_id']},{'$set':{'record_id':'exact-editor-record'}})
                refreshed=(await c.get('/api/recovery-drafts/catalogue')).json()
                detail=next((x for x in refreshed['items'] if x['draft_id']==opened['draft_id']),None)
                if detail is None:
                    more=(await c.get('/api/recovery-drafts/catalogue',params={'after':refreshed['next_after']})).json()
                    detail=next(x for x in more['items'] if x['draft_id']==opened['draft_id'])
                assert detail['record_id']=='exact-editor-record'
                await db.private_input_recovery.update_one({'draft_id':opened['draft_id']},{'$set':{'record_id':None}})
                path='/api/recovery-drafts/'+opened['draft_id']
                receipt=(await c.delete(path,params={'expected_revision':1})).json()
                dispositions=await c.post('/api/recovery-drafts/dispositions',json={'draft_ids':[opened['draft_id'],unrelated['draft_id'],str(uuid4())]})
                assert dispositions.json()['receipts']==[receipt]
                assert dispositions.headers['cache-control']=='no-store, private'
                await c.post('/api/recovery-drafts/open',json={'adapter':'support_ticket'})
                collision=await c.post(path+'/restore',json={'expected_revision':2})
                assert collision.status_code==409 and collision.json()['detail']['code']=='recovery_active_copy_exists'
                old=await db.private_input_recovery.find_one({'draft_id':opened['draft_id']})
                assert old['state']=='discarded' and old['snapshot']==row['snapshot']
                actor['id']='another'
                assert (await c.post('/api/recovery-drafts/dispositions',json={'draft_ids':[opened['draft_id']]})).json()['receipts']==[]
                assert (await c.post('/api/recovery-drafts/dispositions',json={'draft_ids':[str(uuid4())]*101})).status_code==422
        finally:
            await mongo.drop_database(db.name);mongo.close()
    asyncio.run(check())


def test_active_restored_draft_has_no_expiry_presentation():
    from core.recovery_custody import restore_until
    stamp = datetime.now(timezone.utc).isoformat()
    assert restore_until({'state': 'discarded', 'discarded_at': stamp}) is not None
    assert restore_until({'state': 'active', 'discarded_at': stamp}) is None
