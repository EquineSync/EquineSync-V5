"""Real-Mongo turnout outcome/recovery proofs; no providers or external APIs."""
import asyncio
import base64
import json
import os
from copy import deepcopy
from uuid import uuid4
import httpx
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient
from core import input_recovery, recovery_turnout
from routes.input_recovery import build_router as recovery_router
from task_engine import build_router as task_router
from test_input_recovery import config, encrypted, _require_local_test_mongo

pytestmark = pytest.mark.requires_mongo


def run(check):
    uri = os.environ['MONGO_URL']; _require_local_test_mongo(uri)
    async def main():
        connection = AsyncIOMotorClient(uri, directConnection=True, serverSelectionTimeoutMS=3000)
        name = 'equinesync_turnout_audit_20261019_' + uuid4().hex[:16]
        try: await check(connection[name])
        finally: await connection.drop_database(name); connection.close()
    asyncio.run(main())


async def fixture(db):
    user = {'id': 'worker', 'role': 'groom', 'barn_id': 'barn', 'home_barn_id': 'barn'}
    await db.barns.insert_one({'id': 'barn', 'status': 'active'})
    await db.horses.insert_one({'id': 'horse', 'barn_id': 'barn', 'name': 'Synthetic horse', 'status': 'active'})
    task = {'id': 'turnout', 'tenant_id': 'default', 'barn_id': 'barn', 'title': 'Night turnout', 'category': 'turnout_out',
            'status': 'scheduled', 'linked_horse_ids': ['horse'], 'scheduled_at': '2026-10-19T18:00:00+00:00', 'payload': {'paddock': 'Pasture A', 'gear': ['Assigned blanket']}}
    await db.tasks.insert_one(dict(task))
    app = FastAPI()
    async def actor(): return user
    app.include_router(recovery_router(db=db, get_current_user=actor), prefix='/api')
    app.include_router(task_router(db=db, get_current_user=actor), prefix='/api')
    return user, task, app


def descriptor(task):
    return {'adapter': 'engine_turnout', 'subject_id': task['id'], 'record_id': recovery_turnout.source_version(task), 'source_version': recovery_turnout.SOURCE_VERSION}


@pytest.mark.parametrize('outcome', ['done', 'partial', 'issue', 'skipped', 'refused'])
def test_canonical_outcome_and_actual_notes_are_returned_without_turning_exceptions_into_done(_require_mongo, outcome):
    async def check(db):
        user, task, app = await fixture(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            body = {'client_completion_id': 'stable-turnout-command', 'turnout_source_version': recovery_turnout.source_version(task), 'outcome': outcome,
                'payload_actual': {'horse_results': [{'horse_id': 'horse', 'moved': outcome == 'done', 'gear_outcome': 'substitute'}]},
                'notes': 'Determination: permitted operational choice\nAction taken: kept inside\nReason: assigned blanket missing'}
            response = await client.post('/api/tasks/turnout/complete', json=body)
            assert response.status_code == 200, response.text
            rows = (await client.get('/api/tasks', params={'category': 'turnout_out'})).json()['items']
            assert len(rows) == 1 and rows[0]['execution']['outcome'] == outcome
            assert rows[0]['execution']['notes'] == body['notes']
            assert rows[0]['turnout_source_version'] == recovery_turnout.source_version(task)
            again = await client.post('/api/tasks/turnout/complete', json=body)
            assert again.status_code == 200 and again.json()['deduped'] is True
            assert await db.task_completions.count_documents({}) == 1
            original = await db.tasks.find_one({'id': 'turnout'})
            assert original['payload'] == task['payload'] and original['linked_horse_ids'] == ['horse']
            receipt = await client.get('/api/tasks/turnout/completion-receipts/stable-turnout-command')
            assert receipt.status_code == 200 and receipt.json()['state'] == 'recorded'
            user['id'] = 'different-worker'
            assert (await client.get('/api/tasks/turnout/completion-receipts/stable-turnout-command')).status_code == 404
    run(check)


@pytest.mark.parametrize('change', ['role', 'barn', 'horse_removed', 'horse_moved', 'plan_changed', 'facility_disabled', 'task_deleted'])
def test_encrypted_invalid_raw_input_survives_and_current_rights_are_rechecked(_require_mongo, change):
    async def check(db):
        user, task, app = await fixture(db)
        context = descriptor(task)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.post('/api/recovery-drafts/open', json=context)
            assert response.status_code == 200, response.text
            opened = response.json()
            raw = {'form': {'mode': 'exception', 'results': {'horse': {'moved': False, 'gear': 'unfinished choice'}}, 'determination': '', 'action': 'unfinished action', 'reason': '', 'note': 'private incomplete care input'}, 'submission': None}
            saved = await client.put('/api/recovery-drafts/' + opened['draft_id'], json=encrypted(opened, raw))
            assert saved.status_code == 200, saved.text
            reopened = (await client.post('/api/recovery-drafts/open', json=context)).json()
            snap = reopened['snapshot']
            plain = AESGCM(base64.b64decode(reopened['key_b64'])).decrypt(base64.b64decode(snap['nonce_b64']), base64.b64decode(snap['ciphertext_b64']), input_recovery.canonical({**reopened['binding'], 'revision': snap['revision']}))
            assert json.loads(plain) == raw
            stored = await db.private_input_recovery.find_one({})
            assert 'private incomplete care input' not in str(stored)
            assert await db.task_completions.count_documents({}) == 0
            if change == 'role': user['role'] = 'horse_owner'
            if change == 'barn': user['barn_id'] = 'other'
            if change == 'horse_removed': await db.horses.update_one({'id': 'horse'}, {'$set': {'removed_custodian_user_ids': ['worker']}})
            if change == 'horse_moved': await db.horses.update_one({'id': 'horse'}, {'$set': {'barn_id': 'other'}})
            if change == 'plan_changed': await db.tasks.update_one({'id': 'turnout'}, {'$set': {'payload.paddock': 'Pasture B'}})
            if change == 'facility_disabled': await db.barns.update_one({'id': 'barn'}, {'$set': {'status': 'disabled'}})
            if change == 'task_deleted': await db.tasks.delete_one({'id': 'turnout'})
            denied = await client.post('/api/recovery-drafts/open', json=context)
            assert denied.status_code in {403, 404, 409}, denied.text
            assert await db.private_input_recovery.count_documents({}) == 1
            assert await db.task_completions.count_documents({}) == 0
    run(check)


def test_stale_instruction_hash_cannot_complete_or_skip_and_unknown_history_has_no_invented_done(_require_mongo):
    async def check(db):
        _, task, app = await fixture(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            old = recovery_turnout.source_version(task)
            await db.tasks.update_one({'id': 'turnout'}, {'$set': {'payload.paddock': 'Pasture B'}})
            for action in ('complete', 'skip'):
                result = await client.post('/api/tasks/turnout/' + action, json={'client_completion_id': 'stale-' + action, 'turnout_source_version': old})
                assert result.status_code == 409, result.text
            assert await db.task_completions.count_documents({}) == 0
            await db.tasks.update_one({'id': 'turnout'}, {'$set': {'status': 'completed'}})
            response = await client.get('/api/tasks', params={'category': 'turnout_out'})
            assert response.status_code == 200 and response.json()['items'][0]['execution'] is None
    run(check)


def test_wrong_horse_task_receipt_and_pending_discard_do_not_expose_or_replay_work(_require_mongo):
    async def check(db):
        user, task, app = await fixture(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            opened = (await client.post('/api/recovery-drafts/open', json=descriptor(task))).json()
            body = {'client_completion_id': 'preserved-command', 'reason': 'blanket missing', 'notes': 'actual action', 'turnout_source_version': recovery_turnout.source_version(task)}
            payload = {'form': {'mode': 'exception', 'results': {}, 'determination': 'not completed', 'action': 'kept inside', 'reason': 'blanket missing', 'note': ''}, 'submission': {'kind': 'skip', 'state': 'unknown', 'body': body}}
            response = await client.put('/api/recovery-drafts/' + opened['draft_id'], json=encrypted(opened, payload))
            assert response.status_code == 200, response.text
            # Preservation has no domain effect, including after a later open.
            assert (await client.post('/api/recovery-drafts/open', json=descriptor(task))).status_code == 200
            assert await db.task_completions.count_documents({}) == 0
            discarded = await client.delete('/api/recovery-drafts/' + opened['draft_id'], params={'expected_revision': 1})
            assert discarded.status_code == 409, discarded.text
            assert (await client.get('/api/tasks/unknown/completion-receipts/preserved-command')).status_code == 404
            await db.horses.update_one({'id': 'horse'}, {'$set': {'removed_custodian_user_ids': [user['id']]}})
            assert (await client.get('/api/tasks', params={'category': 'turnout_out'})).json()['items'] == []
    run(check)

@pytest.mark.parametrize('shape', ['multiple_active', 'pointer_mismatch', 'voided_only'])
def test_ambiguous_or_voided_receipts_never_become_a_canonical_done_view(_require_mongo, shape):
    async def check(db):
        _, task, app = await fixture(db)
        await db.tasks.update_one({'id': 'turnout'}, {'$set': {'status': 'completed', 'client_completion_id': 'pointer-one'}})
        base = {'task_id': 'turnout', 'tenant_id': 'default', 'barn_id': 'barn', 'outcome': 'done', 'client_completion_id': 'pointer-one', 'voided': False}
        if shape == 'multiple_active':
            await db.task_completions.insert_many([{**base, 'id': 'one'}, {**base, 'id': 'two', 'client_completion_id': 'pointer-two'}])
        elif shape == 'pointer_mismatch':
            await db.task_completions.insert_one({**base, 'id': 'one', 'client_completion_id': 'not-the-pointer'})
        else:
            await db.task_completions.insert_one({**base, 'id': 'one', 'voided': True})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            rows = (await client.get('/api/tasks', params={'category': 'turnout_out'})).json()['items']
            assert rows[0]['execution'] is None
        assert await db.tasks.count_documents({'id': 'turnout', 'status': 'completed'}) == 1
    run(check)

@pytest.mark.parametrize('change', ['payload', 'cancelled'])
def test_source_change_between_receipt_insert_and_task_update_holds_without_recording_a_move(_require_mongo, monkeypatch, change):
    from motor.motor_asyncio import AsyncIOMotorCollection
    original_insert = AsyncIOMotorCollection.insert_one
    async def check(db):
        _, task, app = await fixture(db)
        async def interrupted_insert(collection, *args, **kwargs):
            result = await original_insert(collection, *args, **kwargs)
            if collection.name == 'task_completions':
                update = {'payload.paddock': 'Pasture B'} if change == 'payload' else {'status': 'cancelled'}
                await db.tasks.update_one({'id': 'turnout'}, {'$set': update})
            return result
        monkeypatch.setattr(AsyncIOMotorCollection, 'insert_one', interrupted_insert)
        body = {'client_completion_id': 'interrupted-command', 'turnout_source_version': recovery_turnout.source_version(task), 'outcome': 'done'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.post('/api/tasks/turnout/complete', json=body)
            assert response.status_code == 409, response.text
            assert (await db.tasks.find_one({'id': 'turnout'}))['status'] != 'completed'
            receipt = await db.task_completions.find_one({'client_completion_id': 'interrupted-command'})
            assert receipt is None  # the entire source-bound transaction aborted
            assert await db.task_events.count_documents({}) == 0
            # Retrying the exact held command cannot later be labeled applied.
            assert (await client.post('/api/tasks/turnout/complete', json=body)).status_code == 409
            checked = await client.get('/api/tasks/turnout/completion-receipts/interrupted-command')
            assert checked.status_code == 404
    run(check)


def test_uncommitted_receipt_is_invisible_and_competing_writes_never_acknowledge_before_application(_require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection
    original_insert = AsyncIOMotorCollection.insert_one
    async def check(db):
        _, task, app = await fixture(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            body = {'client_completion_id': 'uncommitted-command', 'turnout_source_version': recovery_turnout.source_version(task), 'outcome': 'done', 'notes': 'Original actual work'}
            entered, release = asyncio.Event(), asyncio.Event()
            paused = False
            async def paused_insert(collection, *args, **kwargs):
                nonlocal paused
                result = await original_insert(collection, *args, **kwargs)
                if not paused and collection.name == 'task_completions' and args[0].get('client_completion_id') == 'uncommitted-command':
                    paused = True; entered.set(); await release.wait()
                return result
            monkeypatch.setattr(AsyncIOMotorCollection, 'insert_one', paused_insert)
            first = asyncio.create_task(client.post('/api/tasks/turnout/complete', json=body))
            await asyncio.wait_for(entered.wait(), 5)
            same = competing = None
            try:
                receipt = await client.get('/api/tasks/turnout/completion-receipts/uncommitted-command')
                assert receipt.status_code == 404, receipt.text
                same = asyncio.create_task(client.post('/api/tasks/turnout/complete', json=body))
                competing = asyncio.create_task(client.post('/api/tasks/turnout/complete', json={**body, 'client_completion_id': 'competing-command', 'notes': 'Must not append before application'}))
                await asyncio.sleep(.05)
                assert not same.done() and not competing.done()
                assert await db.task_completions.count_documents({}) == 0
                await db.tasks.update_one({'id': 'turnout'}, {'$set': {'payload.paddock': 'Pasture B'}})
            finally:
                release.set()
            results = await asyncio.wait_for(asyncio.gather(first, same, competing), 10)
            assert [row.status_code for row in results] == [409, 409, 409]
            assert (await client.get('/api/tasks/turnout/completion-receipts/uncommitted-command')).status_code == 404
            assert await db.task_completions.count_documents({}) == 0
            assert await db.task_events.count_documents({}) == 0
            assert (await db.tasks.find_one({'id': 'turnout'}))['status'] == 'scheduled'
    run(check)


@pytest.mark.parametrize('same_id', [True, False])
def test_concurrent_bound_writers_commit_one_receipt_task_and_history_event(_require_mongo, same_id):
    async def check(db):
        _, task, app = await fixture(db)
        body = {'client_completion_id': 'concurrent-one', 'turnout_source_version': recovery_turnout.source_version(task), 'completed_at': '2026-10-19T19:01:00Z', 'outcome': 'done', 'notes': 'Original actual work'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            results = await asyncio.gather(*[client.post('/api/tasks/turnout/complete', json={**body, 'client_completion_id': body['client_completion_id'] if same_id else f'concurrent-{index}'}) for index in range(4)])
            assert sorted(row.status_code for row in results) == ([200] * 4 if same_id else [200, 409, 409, 409]), [row.text for row in results]
            assert sum(row.status_code == 200 and not row.json()['deduped'] for row in results) == 1
            assert await db.task_completions.count_documents({}) == 1
            assert await db.task_events.count_documents({}) == 1
            receipt = await db.task_completions.find_one({})
            current = await db.tasks.find_one({'id': 'turnout'})
            assert current['client_completion_id'] == receipt['client_completion_id']
            assert await recovery_turnout.confirmed(db, current, await recovery_turnout.active_receipts(db, current))
            assert receipt['notes'] == 'Original actual work'  # no appended competing note
    run(check)


def test_unknown_commit_response_discovers_exact_atomic_receipt_without_losing_history(_require_mongo, monkeypatch):
    from core import turnout_recording
    from fastapi import HTTPException
    original = turnout_recording.transaction
    async def check(db):
        _, task, app = await fixture(db)
        async def lose_reply(*args, **kwargs):
            await original(*args, **kwargs)
            raise HTTPException(503, {'code': 'turnout_record_unknown'})
        monkeypatch.setattr(turnout_recording, 'transaction', lose_reply)
        body = {'client_completion_id': 'lost-commit-reply', 'turnout_source_version': recovery_turnout.source_version(task), 'outcome': 'done'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.post('/api/tasks/turnout/complete', json=body)
            assert response.status_code == 503
            receipt = await client.get('/api/tasks/turnout/completion-receipts/lost-commit-reply')
            assert receipt.status_code == 200 and receipt.json()['state'] == 'recorded'
            monkeypatch.setattr(turnout_recording, 'transaction', original)
            retry = await client.post('/api/tasks/turnout/complete', json=body)
            assert retry.status_code == 200 and retry.json()['deduped']
            assert await db.task_completions.count_documents({}) == await db.task_events.count_documents({}) == 1
    run(check)


def test_transaction_unavailable_holds_without_sequential_fallback(_require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    from pymongo.errors import OperationFailure
    async def unavailable(*args, **kwargs): raise OperationFailure('transactions unavailable')
    async def check(db):
        _, task, app = await fixture(db)
        monkeypatch.setattr(AsyncIOMotorClient, 'start_session', unavailable)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            result = await client.post('/api/tasks/turnout/complete', json={'client_completion_id': 'no-fallback', 'turnout_source_version': recovery_turnout.source_version(task)})
            assert result.status_code == 503 and result.json()['detail']['code'] == 'turnout_record_unknown'
            assert await db.task_completions.count_documents({}) == await db.task_events.count_documents({}) == 0
            assert (await db.tasks.find_one({'id': 'turnout'}))['status'] == 'scheduled'
    run(check)


@pytest.mark.parametrize('outcome', ['done', 'skipped'])
def test_pending_community_report_supersession_is_atomic_attributable_and_idempotent(_require_mongo, outcome):
    from core import community_help as ch
    async def check(db):
        user, task, app = await fixture(db)
        await db.tasks.update_one({'id': 'turnout'}, {'$set': {'community_review_state': 'pending', 'community_report_id': 'care-report'}})
        await db[ch.REPORTS_COLLECTION].insert_one({'id': 'care-report', 'barn_id': 'barn', 'task_id': 'turnout', 'task_title': 'Night turnout', 'status': ch.REPORT_PENDING, 'reported_by_user_id': 'helper', 'linked_horse_ids': ['horse'], 'outcome': 'done'})
        body = {'client_completion_id': 'staff-after-report', 'turnout_source_version': recovery_turnout.source_version(task), 'outcome': outcome}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            result = await client.post('/api/tasks/turnout/complete', json=body)
            assert result.status_code == 200, result.text
            assert (await client.post('/api/tasks/turnout/complete', json=body)).json()['deduped']
        report = await db[ch.REPORTS_COLLECTION].find_one({'id': 'care-report'})
        assert report['status'] == ch.REPORT_SUPERSEDED and report['superseded_by_user_id'] == user['id']
        assert 'credit' not in report and 'reviewed_by_user_id' not in report
        assert await db.notifications.count_documents({}) == await db.audit_log.count_documents({}) == await db.task_events.count_documents({}) == 1
        notice = await db.notifications.find_one({})
        assert notice['user_id'] == 'helper' and outcome in notice['summary']
        event = await db.task_events.find_one({})
        assert event['payload_snapshot']['community_reports_superseded'] == ['care-report']
        current = await db.tasks.find_one({'id': 'turnout'})
        assert 'community_review_state' not in current and 'community_report_id' not in current
    run(check)


@pytest.mark.parametrize('damage', ['event_deleted', 'event_pointer', 'event_outcome', 'source_changed'])
def test_bound_receipt_requires_exact_committed_task_receipt_event_triple(_require_mongo, damage):
    async def check(db):
        _, task, app = await fixture(db)
        body = {'client_completion_id': 'bound-triple', 'turnout_source_version': recovery_turnout.source_version(task), 'outcome': 'done'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            assert (await client.post('/api/tasks/turnout/complete', json=body)).status_code == 200
            if damage == 'event_deleted': await db.task_events.delete_many({})
            if damage == 'event_pointer': await db.task_completions.update_many({}, {'$set': {'turnout_event_id': 'not-the-event'}})
            if damage == 'event_outcome': await db.task_events.update_many({}, {'$set': {'payload_snapshot.outcome': 'skipped'}})
            if damage == 'source_changed': await db.tasks.update_one({'id': 'turnout'}, {'$set': {'payload.paddock': 'Pasture B'}})
            checked = await client.get('/api/tasks/turnout/completion-receipts/bound-triple')
            assert checked.status_code == 200 and checked.json()['state'] == 'held'
            rows = (await client.get('/api/tasks', params={'category': 'turnout_out'})).json()['items']
            assert rows[0]['execution'] is None
            assert (await client.post('/api/tasks/turnout/complete', json=body)).status_code == 409
            assert await db.task_completions.count_documents({}) == 1
    run(check)


@pytest.mark.parametrize('route', ['complete', 'skip'])
def test_a_turnout_event_keeps_when_its_note_was_typed(_require_mongo, route):
    """Owner transparency T4: an offline turnout note is dated by the device, on completion and on skip alike."""
    async def check(db):
        _, task, app = await fixture(db)
        typed = '2026-10-19T17:55:00+00:00'
        body = {'client_completion_id': f'typed-offline-{route}', 'turnout_source_version': recovery_turnout.source_version(task),
                'notes': 'Rugged and out', 'completed_at': typed}
        body.update({'outcome': 'done', 'payload_actual': {'horse_results': [{'horse_id': 'horse', 'moved': True, 'gear_outcome': 'as_instructed'}]}}
                    if route == 'complete' else {'refused': False, 'reason': 'Paddock flooded'})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.post(f'/api/tasks/turnout/{route}', json=body)
            assert response.status_code == 200, response.text
        event = await db.task_events.find_one({'task_id': 'turnout'})
        assert event['payload_snapshot']['completed_at'] == typed and event['payload_snapshot']['notes'] == 'Rugged and out'
    run(check)
