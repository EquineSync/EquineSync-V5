"""Supported turnout writers share canonical application; real isolated Mongo."""
import asyncio
from copy import deepcopy
import httpx
import pytest
from motor.motor_asyncio import AsyncIOMotorCollection
from core import community_help as ch, recovery_turnout as rt
from task_engine import TaskEngine, CompleteBody
from test_turnout_truth import run, fixture
from test_input_recovery import config

pytestmark = pytest.mark.requires_mongo


def test_unbound_different_commands_have_one_active_canonical_and_preserve_duplicate_attribution(_require_mongo, monkeypatch):
    original = AsyncIOMotorCollection.find_one
    async def check(db):
        user, task, _ = await fixture(db); engine = TaskEngine(db); await engine.ensure_indexes()
        entered, both = 0, asyncio.Event()
        async def synchronize_empty_reads(collection, query, *args, **kwargs):
            nonlocal entered
            value = await original(collection, query, *args, **kwargs)
            # Baseline reproducer: both unbound canonical reads observe empty.
            # The corrected transactional path does not use this unlocked read.
            if collection.name == 'task_completions' and query.get('voided') == {'$ne': True} and not kwargs.get('session') and value is None:
                entered += 1
                if entered == 2: both.set()
                await asyncio.wait_for(both.wait(), 5)
            return value
        monkeypatch.setattr(AsyncIOMotorCollection, 'find_one', synchronize_empty_reads)
        results = await asyncio.gather(*[engine.complete_task(task['id'], CompleteBody(client_completion_id=f'unbound-{index}', notes=f'actor note {index}'), user) for index in range(2)])
        active = await rt.active_receipts(db, task)
        assert len(active) == 1
        assert await db.task_completions.count_documents({'voided': True}) == 1
        assert await db.task_events.count_documents({'event_type': 'task.completed'}) == 1
        assert sum(bool(item.get('duplicate_note_appended')) for item in results) == 1
        assert 'Also marked done' in active[0]['notes']
        current = await db.tasks.find_one({'id': task['id']}, {'_id': 0})
        assert current['client_completion_id'] == active[0]['client_completion_id']
    run(check)


def test_voided_original_command_never_reacknowledges_as_active_work(_require_mongo):
    async def check(db):
        _, _, app = await fixture(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            body = {'client_completion_id': 'original-before-void', 'outcome': 'done'}
            assert (await client.post('/api/tasks/turnout/complete', json=body)).status_code == 200
            assert (await client.post('/api/tasks/turnout/void', json={'reason': 'Recorded on wrong occurrence'})).status_code == 200
            retry = await client.post('/api/tasks/turnout/complete', json=body)
            assert retry.status_code == 409
            assert await db.task_completions.count_documents({'voided': {'$ne': True}}) == 0
            assert await db.task_events.count_documents({'event_type': 'task.voided'}) == 1
    run(check)


def test_unbound_turnout_keeps_real_media_evidence_and_same_id_retry_does_not_duplicate_it(_require_mongo):
    async def check(db):
        _, task, app = await fixture(db)
        body = {'client_completion_id': 'with-evidence', 'media_ids': ['media-one'], 'payload_actual': {'media_ids': ['media-two', 'media-one']}, 'notes': 'Actual work note'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            first = await client.post('/api/tasks/turnout/complete', json=body)
            assert first.status_code == 200
            assert (await client.post('/api/tasks/turnout/complete', json=body)).json()['deduped']
            assert await db.task_evidence.count_documents({}) == 2
            assert {item['media_id'] async for item in db.task_evidence.find({})} == {'media-one', 'media-two'}
            current = await db.tasks.find_one({'id': task['id']}, {'_id': 0})
            assert await rt.confirmed(db, current, await rt.active_receipts(db, current))
    run(check)


def test_turnout_community_approval_effect_failure_aborts_entire_official_application(_require_mongo, monkeypatch):
    from routes.community_help import build_router
    from pymongo.errors import OperationFailure
    original = AsyncIOMotorCollection.insert_one
    async def check(db):
        user, _, app = await fixture(db); user['role'] = 'barn_manager'
        async def actor(): return user
        app.include_router(build_router(db=db, get_current_user=actor), prefix='/api')
        await db[ch.REPORTS_COLLECTION].insert_one({'id': 'member-report', 'barn_id': 'barn', 'task_id': 'turnout', 'task_category': 'turnout_out', 'task_title': 'Night turnout', 'linked_horse_ids': ['horse'], 'status': ch.REPORT_PENDING, 'reported_by_user_id': 'member', 'reported_by_name': 'Member', 'reported_by_role': 'horse_owner', 'reported_at': '2026-10-19T18:30:00Z', 'outcome': 'done', 'payload_actual': {}, 'notes': 'Moved as instructed'})
        async def fail_notice(collection, *args, **kwargs):
            if collection.name == 'notifications': raise OperationFailure('synthetic inbox boundary failure')
            return await original(collection, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, 'insert_one', fail_notice)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url='http://test') as client:
            result = await client.post('/api/community-help/reports/member-report/approve', json={'note': 'Reviewed'})
            assert result.status_code >= 500
        assert await db.task_completions.count_documents({}) == 0
        assert await db.task_events.count_documents({}) == 0
        assert (await db.tasks.find_one({'id': 'turnout'}))['status'] == 'scheduled'
        assert (await db[ch.REPORTS_COLLECTION].find_one({'id': 'member-report'}))['status'] == ch.REPORT_PENDING
    run(check)


async def community_app(db):
    from routes.community_help import build_router
    user, task, app = await fixture(db); user['role'] = 'barn_manager'
    async def actor(): return user
    app.include_router(build_router(db=db, get_current_user=actor), prefix='/api')
    report = {'id': 'member-report', 'barn_id': 'barn', 'task_id': 'turnout', 'task_category': 'turnout_out', 'task_title': 'Night turnout', 'linked_horse_ids': ['horse'], 'status': ch.REPORT_PENDING, 'reported_by_user_id': 'member', 'reported_by_name': 'Member', 'reported_by_role': 'horse_owner', 'reported_at': '2026-10-19T18:30:00Z', 'outcome': 'done', 'payload_actual': {}, 'notes': 'Moved as instructed'}
    await db[ch.REPORTS_COLLECTION].insert_one(deepcopy(report))
    return user, task, app, report


def test_source_bound_and_unbound_writers_cannot_create_the_reproduced_mixed_race(_require_mongo, monkeypatch):
    original = AsyncIOMotorCollection.insert_one
    async def check(db):
        user, task, app = await fixture(db)
        entered, release = asyncio.Event(), asyncio.Event()
        async def pause_bound(collection, document, *args, **kwargs):
            result = await original(collection, document, *args, **kwargs)
            if collection.name == 'task_completions' and document.get('client_completion_id') == 'bound-writer':
                entered.set(); await release.wait()
            return result
        monkeypatch.setattr(AsyncIOMotorCollection, 'insert_one', pause_bound)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            first = asyncio.create_task(client.post('/api/tasks/turnout/complete', json={'client_completion_id': 'bound-writer', 'turnout_source_version': rt.source_version(task)}))
            await asyncio.wait_for(entered.wait(), 10)
            second = asyncio.create_task(client.post('/api/tasks/turnout/complete', json={'client_completion_id': 'legacy-writer', 'notes': 'Must remain attribution, not another move'}))
            try:
                await asyncio.sleep(.1); assert not second.done()
                assert await db.task_completions.count_documents({}) == 0
            finally: release.set()
            one, two = await asyncio.wait_for(asyncio.gather(first, second), 20)
            assert one.status_code == two.status_code == 200
            assert two.json()['duplicate_note_appended']
            assert await db.task_completions.count_documents({'voided': {'$ne': True}}) == 1
            assert await db.task_events.count_documents({'event_type': 'task.completed'}) == 1
            receipt = await client.get('/api/tasks/turnout/completion-receipts/legacy-writer')
            assert receipt.status_code == 200 and receipt.json()['state'] == 'duplicate_recorded'
            assert receipt.json()['completion']['voided']
            again = await client.post('/api/tasks/turnout/complete', json={'client_completion_id': 'legacy-writer', 'notes': 'Must remain attribution, not another move'})
            assert again.status_code == 200 and again.json()['deduped']
            assert await db.task_events.count_documents({'event_type': 'task.duplicate_recorded'}) == 1
    run(check)


def test_bulk_and_direct_turnout_commands_share_canonicalization(_require_mongo):
    async def check(db):
        _, _, app = await fixture(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            bulk, direct = await asyncio.gather(client.post('/api/tasks/bulk-complete', json={'items': [{'task_id': 'turnout', 'client_completion_id': 'bulk-original'}]}), client.post('/api/tasks/turnout/skip', json={'client_completion_id': 'direct-skip', 'reason': 'Actual exception'}))
            assert bulk.status_code == direct.status_code == 200
            assert bulk.json()['results'][0]['ok']
            assert await db.task_completions.count_documents({'voided': {'$ne': True}}) == 1
            assert await db.task_events.count_documents({'event_type': {'$in': ['task.completed', 'task.skipped']}}) == 1
    run(check)


def test_turnout_approval_exact_retries_are_atomic_and_actor_note_bound(_require_mongo):
    async def check(db):
        user, _, app, _ = await community_app(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            path = '/api/community-help/reports/member-report/approve'
            first = await client.post(path, json={'note': 'Reviewed exact note'})
            assert first.status_code == 200, first.text
            again = await client.post(path, json={'note': 'Reviewed exact note'})
            assert again.status_code == 200, again.text
            assert (await client.post(path, json={'note': 'Different note'})).status_code == 409
            user['id'] = 'another-reviewer'
            assert (await client.post(path, json={'note': 'Reviewed exact note'})).status_code == 409
            assert await db.task_completions.count_documents({}) == 1
            assert await db.task_events.count_documents({}) == await db.notifications.count_documents({}) == await db.audit_log.count_documents({}) == 1
            report = await db[ch.REPORTS_COLLECTION].find_one({})
            assert report['status'] == ch.REPORT_APPROVED and report['reviewed_by_user_id'] == 'worker'
            assert report['superseded_by_staff_completion'] is False
    run(check)


@pytest.mark.parametrize('barrier', ['self', 'recused', 'appeal', 'role', 'client_prefix'])
def test_community_approval_authority_is_not_accepted_from_completion_payload(_require_mongo, barrier):
    async def check(db):
        user, _, app, report = await community_app(db)
        if barrier == 'self': user['id'] = 'member'
        if barrier == 'role': user['role'] = 'groom'
        if barrier == 'recused': await db[ch.REPORTS_COLLECTION].update_one({'id': report['id']}, {'$set': {'recused_reviewer_ids': [user['id']]}})
        if barrier == 'appeal': await db[ch.REPORTS_COLLECTION].update_one({'id': report['id']}, {'$set': {'appeal': {'previous_reviewer_user_id': user['id']}}})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            result = await client.post('/api/tasks/turnout/complete', json={'client_completion_id': 'community-help:member-report', 'payload_actual': {'community_help': {'approved_by_user_id': user['id']}}}) if barrier == 'client_prefix' else await client.post('/api/community-help/reports/member-report/approve', json={})
            assert result.status_code in {403, 409}, result.text
            assert await db.task_completions.count_documents({}) == await db.task_events.count_documents({}) == 0
    run(check)


def test_staff_and_community_approval_race_leaves_one_canonical_and_one_report_outcome(_require_mongo):
    async def check(db):
        _, _, app, _ = await community_app(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            approval, staff = await asyncio.gather(client.post('/api/community-help/reports/member-report/approve', json={'note': 'Reviewed'}), client.post('/api/tasks/turnout/complete', json={'client_completion_id': 'staff-competing'}))
            assert staff.status_code == 200
            assert approval.status_code in {200, 409}, approval.text
            assert await db.task_completions.count_documents({'voided': {'$ne': True}}) == 1
            assert await db.task_events.count_documents({'event_type': 'task.completed'}) == 1
            report = await db[ch.REPORTS_COLLECTION].find_one({})
            assert report['status'] in {ch.REPORT_APPROVED, ch.REPORT_SUPERSEDED}
            assert await db.notifications.count_documents({}) == await db.audit_log.count_documents({}) == 1
    run(check)


def test_turnout_void_serializes_with_new_work_and_exact_retry_does_not_void_the_new_record(_require_mongo, monkeypatch):
    original = AsyncIOMotorCollection.update_one
    async def check(db):
        _, _, app = await fixture(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            first = await client.post('/api/tasks/turnout/complete', json={'client_completion_id': 'before-void'})
            completion_id = first.json()['completion']['id']
            entered, release = asyncio.Event(), asyncio.Event()
            async def pause_void(collection, query, update, *args, **kwargs):
                result = await original(collection, query, update, *args, **kwargs)
                if collection.name == 'task_completions' and update.get('$set', {}).get('voided') and kwargs.get('session'):
                    entered.set(); await release.wait()
                return result
            monkeypatch.setattr(AsyncIOMotorCollection, 'update_one', pause_void)
            void_body = {'reason': 'Wrong occurrence', 'client_void_id': 'original-void', 'expected_completion_id': completion_id}
            void = asyncio.create_task(client.post('/api/tasks/turnout/void', json=void_body))
            await asyncio.wait_for(entered.wait(), 10)
            next_record = asyncio.create_task(client.post('/api/tasks/turnout/complete', json={'client_completion_id': 'after-void'}))
            try: await asyncio.sleep(.05); assert not next_record.done()
            finally: release.set()
            void_result, next_result = await asyncio.wait_for(asyncio.gather(void, next_record), 20)
            assert void_result.status_code == next_result.status_code == 200
            retry = await client.post('/api/tasks/turnout/void', json=void_body)
            assert retry.status_code == 200 and retry.json()['deduped']
            active = await db.task_completions.find_one({'voided': {'$ne': True}})
            assert active['client_completion_id'] == 'after-void'
            assert await db.task_events.count_documents({'event_type': 'task.voided'}) == await db.turnout_void_receipts.count_documents({}) == 1
    run(check)


async def private_evidence(db, user, task_id, names=('care.pdf',)):
    import base64, hashlib, json, os
    from uuid import uuid4
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from core import input_recovery, recovery_attachments as files, recovery_care_editors
    opened = await input_recovery.RecoveryStore(db).open(user, {'adapter': 'care_editor_task_evidence', 'subject_id': task_id, 'source_version': recovery_care_editors.SOURCE_VERSION, 'record_id': None})
    key = base64.b64decode(opened['key_b64']); refs = []
    for name in names:
        identity, raw = uuid4().hex, b'synthetic care record bytes'
        def cipher(part, value):
            nonce = os.urandom(12)
            return {'nonce_b64': base64.b64encode(nonce).decode(), 'ciphertext_b64': base64.b64encode(AESGCM(key).encrypt(nonce, value, files.aad(opened['draft_id'], identity, part))).decode()}
        metadata = {'name': name, 'type': 'application/pdf', 'size': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(), 'chunks': 1}
        await files.put_manifest(db, user, opened['draft_id'], identity, cipher('manifest', json.dumps(metadata).encode()))
        await files.put_chunk(db, user, opened['draft_id'], identity, 0, cipher('0', raw))
        await files.finish(db, user, opened['draft_id'], identity)
        refs.append(await files.prepare_reference(db, user, opened['draft_id'], identity, 'task_evidence', task_id))
    return refs, opened


def test_multiple_private_evidence_files_share_one_atomic_grant_and_remain_readable(_require_mongo):
    from core import recovery_attachments as files
    async def check(db):
        user, _, app = await fixture(db); refs, _ = await private_evidence(db, user, 'turnout', ('care.pdf', 'gear.pdf'))
        body = {'client_completion_id': 'private-evidence', 'evidence_attachments': refs}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            result = await client.post('/api/tasks/turnout/complete', json=body)
            assert result.status_code == 200, result.text
            assert (await client.post('/api/tasks/turnout/complete', json=body)).json()['deduped']
        assert await db.task_evidence.count_documents({}) == 2
        for ref in refs:
            metadata, raw = await files.read_task_file(db, user, ref['private_draft_id'], ref['private_attachment_id'], 'turnout')
            assert raw == b'synthetic care record bytes' and metadata['type'] == 'application/pdf'
            stored = await db[files.COLLECTION].find_one({'attachment_id': ref['private_attachment_id']})
            assert len([dep for dep in stored['dependencies'] if dep.get('state') == 'accepted']) == 1
    run(check)


@pytest.mark.parametrize('change', ['draft_revoked', 'file_changed', 'task_changed', 'actor_revoked'])
def test_evidence_and_current_actor_source_changes_hold_before_official_application(_require_mongo, monkeypatch, change):
    from core import turnout_recording, recovery_attachments as files
    original = turnout_recording.transaction
    async def check(db):
        user, _, app = await fixture(db); refs, opened = await private_evidence(db, user, 'turnout')
        async def changed_before_apply(db_arg, barn, callback):
            if change == 'draft_revoked': await db.private_input_recovery.update_one({'draft_id': opened['draft_id']}, {'$set': {'state': 'discarded'}})
            if change == 'file_changed': await db[files.COLLECTION].update_one({'draft_id': opened['draft_id']}, {'$set': {'state': 'discarded'}})
            if change == 'task_changed': await db.tasks.update_one({'id': 'turnout'}, {'$set': {'payload.paddock': 'Different plan'}})
            if change == 'actor_revoked': user['role'] = 'horse_owner'
            return await original(db_arg, barn, callback)
        monkeypatch.setattr(turnout_recording, 'transaction', changed_before_apply)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            result = await client.post('/api/tasks/turnout/complete', json={'client_completion_id': 'evidence-held', 'evidence_attachments': refs})
            assert result.status_code in {403, 409}, result.text
        assert await db.task_completions.count_documents({}) == await db.task_evidence.count_documents({}) == await db.task_events.count_documents({}) == 0
    run(check)


def test_lost_void_reply_is_discovered_read_only_and_exact_retry_keeps_original_effects(_require_mongo, monkeypatch):
    from core import turnout_recording
    from fastapi import HTTPException
    original = turnout_recording.transaction
    async def check(db):
        user, _, app = await fixture(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            completed = await client.post('/api/tasks/turnout/complete', json={'client_completion_id': 'before-lost-void'})
            target = completed.json()['completion']['id']
            async def lose_reply(*args, **kwargs): await original(*args, **kwargs); raise HTTPException(503, {'code': 'turnout_record_unknown'})
            monkeypatch.setattr(turnout_recording, 'transaction', lose_reply)
            body = {'client_void_id': 'stable-lost-void', 'expected_completion_id': target, 'reason': 'Wrong occurrence'}
            assert (await client.post('/api/tasks/turnout/void', json=body)).status_code == 503
            proof = await client.get('/api/tasks/turnout/void-receipts/stable-lost-void')
            assert proof.status_code == 200 and proof.json()['state'] == 'recorded'
            monkeypatch.setattr(turnout_recording, 'transaction', original)
            repeated = await client.post('/api/tasks/turnout/void', json=body)
            assert repeated.status_code == 200 and repeated.json()['deduped']
            assert await db.turnout_void_receipts.count_documents({}) == await db.task_events.count_documents({'event_type': 'task.voided'}) == 1
            user['id'] = 'different-worker'
            assert (await client.get('/api/tasks/turnout/void-receipts/stable-lost-void')).status_code == 404
    run(check)


@pytest.mark.parametrize('handler_failure', [False, True])
def test_existing_unbound_analytics_handler_has_one_post_commit_invocation_receipt(_require_mongo, handler_failure):
    async def check(db):
        user, task, _ = await fixture(db); calls = []
        async def track(*args):
            assert await db.task_events.count_documents({'event_type': 'task.completed'}) == 1
            assert await db.task_completions.count_documents({'voided': {'$ne': True}}) == 1
            calls.append(args)
            if handler_failure: raise RuntimeError('Provider response unknown')
        engine = TaskEngine(db, track)
        body = CompleteBody(client_completion_id='one-existing-analytics')
        results = await asyncio.gather(*[engine.complete_task(task['id'], body, user) for _ in range(3)])
        assert len(results) == 3 and len(calls) == 1
        effect = await db.turnout_completion_effects.find_one({})
        assert effect['state'] == ('uncertain' if handler_failure else 'handler_returned')
        assert calls[0][0] == 'task.done' and calls[0][2] == user['id']
        await engine.complete_task(task['id'], body, user)
        assert len(calls) == 1
    run(check)


def test_member_report_submission_and_staff_completion_serialize_without_late_pending_state(_require_mongo):
    from routes.community_help import ReportIn
    from core.turnout_recording import submit_member_report
    async def check(db):
        worker, task, app = await fixture(db)
        member = {'id': 'member', 'role': 'horse_owner', 'barn_id': 'barn', 'full_name': 'Member'}
        await db[ch.SETTINGS_COLLECTION].insert_one({'barn_id': 'barn', 'scope': 'facility', 'enabled': True})
        await db[ch.MEMBERS_COLLECTION].insert_one({'barn_id': 'barn', 'user_id': member['id'], 'opted_in': True})
        scope = await ch.resolve_member_scope(db, 'barn', member)
        async def report():
            try: return await submit_member_report(db, deepcopy(task), ReportIn(client_report_id='member-original'), member, scope)
            except Exception as error: return error
        result, completed = await asyncio.gather(report(), TaskEngine(db).complete_task('turnout', CompleteBody(client_completion_id='staff-at-report'), worker), return_exceptions=True)
        current = await db.tasks.find_one({'id': 'turnout'})
        pending = await db[ch.REPORTS_COLLECTION].count_documents({'status': ch.REPORT_PENDING})
        if isinstance(completed, Exception):
            assert completed.status_code == 409  # a new pending report requires source review
            assert result['report']['status'] == ch.REPORT_PENDING
            assert current['status'] == 'scheduled' and pending == 1
            assert await db.task_completions.count_documents({}) == 0
        else:
            assert completed['completion']['outcome'] == 'done'
            assert current['status'] == 'completed' and current.get('community_review_state') != 'pending' and pending == 0
            assert await db.task_completions.count_documents({'voided': {'$ne': True}}) == 1
    run(check)


@pytest.mark.parametrize('revoke', ['membership', 'program'])
def test_member_grant_is_rechecked_at_transaction_snapshot(_require_mongo, monkeypatch, revoke):
    from routes.community_help import ReportIn
    from core import turnout_recording
    from fastapi import HTTPException
    original = turnout_recording.transaction
    async def check(db):
        _, task, _ = await fixture(db)
        member = {'id': 'member', 'role': 'horse_owner', 'barn_id': 'barn'}
        await db[ch.SETTINGS_COLLECTION].insert_one({'barn_id': 'barn', 'scope': 'facility', 'enabled': True})
        await db[ch.MEMBERS_COLLECTION].insert_one({'barn_id': 'barn', 'user_id': member['id'], 'opted_in': True})
        scope = await ch.resolve_member_scope(db, 'barn', member)
        async def revoked(db_arg, barn, callback):
            if revoke == 'membership': await db[ch.MEMBERS_COLLECTION].update_one({'user_id': 'member'}, {'$set': {'opted_in': False}})
            else: await db[ch.SETTINGS_COLLECTION].update_one({'scope': 'facility'}, {'$set': {'enabled': False}})
            return await original(db_arg, barn, callback)
        monkeypatch.setattr(turnout_recording, 'transaction', revoked)
        with pytest.raises(HTTPException) as failure:
            await turnout_recording.submit_member_report(db, task, ReportIn(client_report_id='revoked-member'), member, scope)
        assert failure.value.status_code == 403
        assert await db[ch.REPORTS_COLLECTION].count_documents({}) == await db.notifications.count_documents({}) == 0
    run(check)


def test_concurrent_read_side_supersession_repairs_once_and_refuses_ambiguous_receipts(_require_mongo):
    async def check(db):
        worker, task, _ = await fixture(db)
        result = await TaskEngine(db).complete_task('turnout', CompleteBody(client_completion_id='earlier-staff-work'), worker)
        report = {'id': 'late-pending', 'barn_id': 'barn', 'task_id': 'turnout', 'task_title': 'Night turnout', 'linked_horse_ids': ['horse'], 'reported_by_user_id': 'member', 'status': ch.REPORT_PENDING, 'outcome': 'done'}
        await db[ch.REPORTS_COLLECTION].insert_one(deepcopy(report))
        repaired = await asyncio.gather(*[ch.supersede_pending_reports(db, task={**task, 'status': 'completed'}, completion=result['completion'], actor=worker) for _ in range(3)])
        assert sum(len(item) for item in repaired) == 1
        assert await db.notifications.count_documents({}) == await db.audit_log.count_documents({}) == 1
        await db[ch.REPORTS_COLLECTION].insert_one({**report, 'id': 'ambiguous-pending'})
        await db.task_completions.insert_one({**result['completion'], 'id': 'extra-active', 'client_completion_id': 'extra-active'})
        assert await ch.supersede_pending_reports(db, task={**task, 'status': 'completed'}, completion=result['completion'], actor=worker) == []
        assert (await db[ch.REPORTS_COLLECTION].find_one({'id': 'ambiguous-pending'}))['status'] == ch.REPORT_PENDING
        assert await db.notifications.count_documents({}) == 1
    run(check)


@pytest.mark.parametrize('operation', ['approve', 'report'])
def test_registered_turnout_community_receipt_commits_with_domain_despite_lost_reply(_require_mongo, monkeypatch, operation):
    from core import care_editor_commands, recovery_care_editors, turnout_recording
    from fastapi import HTTPException
    original = turnout_recording.transaction
    async def check(db):
        user, task, app, report = await community_app(db)
        if operation == 'approve':
            adapter, subject, data = 'care_editor_community_review', 'barn', {'record_id': report['id'], 'note': 'Exact reviewed note'}
        else:
            await db[ch.REPORTS_COLLECTION].delete_many({})
            user.update(id='member', role='horse_owner', full_name='Member')
            await db[ch.SETTINGS_COLLECTION].insert_one({'barn_id': 'barn', 'scope': 'facility', 'enabled': True})
            await db[ch.MEMBERS_COLLECTION].insert_one({'barn_id': 'barn', 'user_id': 'member', 'opted_in': True})
            adapter, subject, data = 'care_editor_community_task', task['id'], {'client_report_id': 'registered-member-report', 'notes': 'Actual work'}
        context = {'subject_id': subject, 'record_id': None, 'source_version': recovery_care_editors.SOURCE_VERSION}
        version = await care_editor_commands.source_version(db, user, {'adapter': adapter, **context})
        async def lose_reply(*args, **kwargs):
            await original(*args, **kwargs)
            raise HTTPException(503, {'code': 'turnout_record_unknown'})
        monkeypatch.setattr(turnout_recording, 'transaction', lose_reply)
        path = f'/api/community-help/editor-commands/{adapter}/{operation}'
        body = {'request_id': 'registered-turnout-original', 'context': context, 'base_version': version, 'data': data}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            result = await client.post(path, json=body)
            assert result.status_code == 503, result.text
            receipt = await client.get(path + '/registered-turnout-original')
            assert receipt.status_code == 200 and receipt.json()['state'] == 'completed', receipt.text
            assert receipt.json()['result']['status'] == (ch.REPORT_APPROVED if operation == 'approve' else ch.REPORT_PENDING)
            counts = {name: await db[name].count_documents({}) for name in ('task_completions', 'task_events', 'notifications', 'audit_log')}
            retry = await client.post(path, json=body)
            assert retry.status_code == 200 and retry.json()['state'] == 'completed'
            assert counts == {name: await db[name].count_documents({}) for name in counts}
    run(check)


def test_prior_occurrence_lookup_is_exact_and_current_access_fenced(_require_mongo):
    async def check(db):
        user, _, app = await fixture(db)
        await db.tasks.insert_one({'id': 'unrelated', 'tenant_id': 'default', 'barn_id': 'barn', 'category': 'turnout_out', 'status': 'scheduled', 'scheduled_at': '2026-10-18T18:00:00Z', 'linked_horse_ids': ['horse']})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            rows = (await client.get('/api/tasks', params={'task_id': 'unrelated'})).json()['items']
            assert [row['id'] for row in rows] == ['unrelated']
            assert len(rows[0]['turnout_source_version']) == 64
            await db.horses.update_one({'id': 'horse'}, {'$set': {'removed_custodian_user_ids': [user['id']]}})
            assert (await client.get('/api/tasks', params={'task_id': 'unrelated'})).json()['items'] == []
    run(check)


def test_duplicate_void_history_or_revoked_actor_cannot_confirm_an_operation(_require_mongo):
    async def check(db):
        user, _, app = await fixture(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            completed = await client.post('/api/tasks/turnout/complete', json={'client_completion_id': 'original-void-proof'})
            body = {'client_void_id': 'void-proof', 'expected_completion_id': completed.json()['completion']['id'], 'reason': 'Wrong task'}
            assert (await client.post('/api/tasks/turnout/void', json=body)).status_code == 200
            history = await db.task_events.find_one({'event_type': 'task.voided'}, {'_id': 0})
            await db.task_events.insert_one(deepcopy(history))
            checked = await client.get('/api/tasks/turnout/void-receipts/void-proof')
            assert checked.json()['state'] == 'held'
            assert (await client.post('/api/tasks/turnout/void', json=body)).status_code == 409
            user['disabled'] = True
            assert (await client.get('/api/tasks/turnout/void-receipts/void-proof')).status_code == 403
    run(check)
