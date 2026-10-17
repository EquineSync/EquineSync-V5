"""Prospective AI assignment checks; real isolated Mongo, no provider requests."""
import asyncio
from copy import deepcopy
import uuid

import pytest

from core.permissions import can
from routes.backlog import build_router as build_backlog_router
from test_ai_workflow_coordinator import Harness, work_assignment_fixture


async def legacy_fixture(h, role="barn_manager"):
    await h.db.users.update_one({"id": h.user["id"]}, {"$set": {"role": role}})
    h.actor["role"] = role
    await h.db.users.insert_one({
        "id": "target", "barn_id": "barn-a", "role": "groom",
        "full_name": "Synthetic Target", "account_status": "active",
    })
    response = await h.http.post('/api/ai/draft-jobs', json={
        'source_type': 'voice_transcript', 'source_text': 'Synthetic repair work only',
        'idempotency_key': 'legacy_generation_1',
    })
    assert response.status_code == 201, response.text
    job = response.json()['job']
    body = {
        'expected_output_version': job['output_version'],
        'idempotency_key': 'legacy_save_1', 'lane': 'work_task_repair',
        'items': [{'name': 'Synthetic repair', 'title': 'Synthetic repair',
                   'review_status': 'reviewed', 'source_confidence': 0.9,
                   'assigned_user_id': 'target', 'assigned_role': 'groom'}],
    }
    return job, body


async def save(h, job, body):
    return await h.http.post(f"/api/ai/draft-jobs/{job['id']}/official-save", json=body)


async def no_official_effect(h, job):
    assert await h.db.ai_work_repair_tickets.count_documents({}) == 0
    assert await h.db.ai_draft_reviews.count_documents({}) == 0
    stored = await h.db.ai_draft_jobs.find_one({'id': job['id']})
    assert not stored.get('save_receipt') and not stored.get('official_records_written')


def test_barn_owner_is_a_scoped_directory_and_workflow_target_without_actor_expansion():
    async def run():
        async with Harness() as h:
            await work_assignment_fixture(h)
            await h.db.users.update_one({'id': 'staff-a'}, {'$set': {'role': 'barn_owner'}})
            await h.db.users.insert_one({'id': 'other-owner', 'barn_id': 'barn-b', 'role': 'barn_owner'})
            async def current(): return dict(h.actor)
            h.app.include_router(build_backlog_router(db=h.db, get_current_user=current, new_id=lambda: uuid.uuid4().hex), prefix='/api')
            directory = await h.http.get('/api/staff-portal/staff-directory')
            assert directory.status_code == 200, directory.text
            assert 'staff-a' in {row['id'] for row in directory.json()['items']}
            assert 'other-owner' not in {row['id'] for row in directory.json()['items']}
            unit = deepcopy(h.w['units'][0]); unit['fields']['assigned_role'] = 'barn_owner'
            reviewed = await h.review([unit])
            assert reviewed['command']['state'] == 'completed', reviewed
            assert h.w['units'][0]['assignment']['role'] == 'barn_owner'
            confirmed = await h.cmd('confirm', h.selection())
            assert confirmed['command']['state'] == 'completed', confirmed
            row = await h.db.ai_work_repair_tickets.find_one({})
            assert (row['assigned_user_id'], row['assigned_role']) == ('staff-a', 'barn_owner')
            # The target-only extension must not grant these actor capabilities.
            assert not can({'role': 'barn_owner'}, 'health:write')
            assert not can({'role': 'barn_owner'}, 'communication:write')
            h.actor['role'] = 'trainer'
            denied = await h.http.get('/api/staff-portal/staff-directory')
            assert denied.status_code == 403
    asyncio.run(run())


@pytest.mark.parametrize('actor_role', ['trainer', 'groom'])
def test_legacy_nonmanager_cannot_assign_but_can_explicitly_save_unassigned(actor_role):
    async def run():
        async with Harness() as h:
            job, body = await legacy_fixture(h, actor_role)
            response = await save(h, job, body)
            assert response.status_code == 403, response.text
            await no_official_effect(h, job)
            body['items'][0].update(assigned_user_id=None, assigned_role=None)
            response = await save(h, job, body)
            assert response.status_code == 200, response.text
            row = await h.db.ai_work_repair_tickets.find_one({})
            assert row['assigned_user_id'] is None and row['assigned_role'] is None
    asyncio.run(run())


@pytest.mark.parametrize('change', [
    {'barn_id': 'barn-b'}, {'disabled': True}, {'account_status': 'inactive'},
    {'deleted_at': '2026-10-17'}, {'active': False}, {'is_active': False},
    {'role': 'horse_owner'}, {'role': 'trainer'},
])
def test_legacy_invalid_or_stale_target_rolls_back_entire_selected_batch(change):
    async def run():
        async with Harness() as h:
            job, body = await legacy_fixture(h)
            await h.db.users.update_one({'id': 'target'}, {'$set': change})
            first = deepcopy(body['items'][0]); first.update(name='Unassigned first item', title='Unassigned first item', assigned_user_id=None, assigned_role=None)
            body['items'].insert(0, first)
            response = await save(h, job, body)
            assert response.status_code == 409, response.text
            await no_official_effect(h, job)
    asyncio.run(run())


@pytest.mark.parametrize('fields,status', [
    ({'assigned_user_id': 'missing-person', 'assigned_role': 'groom'}, 409),
    ({'assigned_user_id': None, 'assigned_role': 'super_admin'}, 422),
    ({'assigned_user_id': 'target', 'assigned_role': 'super_admin'}, 422),
])
def test_legacy_raw_identity_or_role_does_not_establish_assignment_authority(fields, status):
    async def run():
        async with Harness() as h:
            job, body = await legacy_fixture(h)
            body['items'][0].update(fields)
            response = await save(h, job, body)
            assert response.status_code == status, response.text
            await no_official_effect(h, job)
    asyncio.run(run())


def test_legacy_current_actor_permission_is_checked_inside_save_transaction():
    async def run():
        async with Harness() as h:
            job, body = await legacy_fixture(h)
            await h.db.users.update_one({'id': h.user['id']}, {'$set': {'role': 'trainer'}})
            # Auth snapshot remains the old manager; assignment must read current authority.
            assert h.actor['role'] == 'barn_manager'
            response = await save(h, job, body)
            assert response.status_code == 403, response.text
            await no_official_effect(h, job)
    asyncio.run(run())


def test_legacy_manager_can_assign_barn_owner_and_replay_is_read_only_after_target_changes():
    async def run():
        async with Harness() as h:
            job, body = await legacy_fixture(h)
            await h.db.users.update_one({'id': 'target'}, {'$set': {'role': 'barn_owner'}})
            body['items'][0]['assigned_role'] = 'barn_owner'
            first = await save(h, job, body)
            assert first.status_code == 200, first.text
            original = await h.db.ai_work_repair_tickets.find_one({})
            assert (original['assigned_user_id'], original['assigned_role']) == ('target', 'barn_owner')
            await h.db.users.update_one({'id': 'target'}, {'$set': {'disabled': True}})
            again = await save(h, job, body)
            assert again.status_code == 200 and again.json() == first.json()
            assert await h.db.ai_work_repair_tickets.count_documents({}) == 1
            assert await h.db.ai_work_repair_tickets.find_one({}) == original
            changed = deepcopy(body); changed['items'][0]['assigned_user_id'] = 'another'
            assert (await save(h, job, changed)).status_code == 409
    asyncio.run(run())
