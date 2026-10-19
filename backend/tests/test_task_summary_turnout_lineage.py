"""Current task summary reuses turnout canonical classification; real Mongo/JWT."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4
import os
import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient
from core import auth, recovery_turnout as rt
import task_engine
from task_engine import TaskEngine, CompleteBody
from test_input_recovery import _require_local_test_mongo

pytestmark = pytest.mark.requires_mongo
NOW = datetime(2026, 10, 19, 21, tzinfo=timezone.utc)


def run(check):
    uri = os.environ['MONGO_URL']; _require_local_test_mongo(uri)
    async def main():
        client = AsyncIOMotorClient(uri, directConnection=True, serverSelectionTimeoutMS=3000)
        name = 'equinesync_ff37_lineage_test_' + uuid4().hex[:16]
        try: await check(client[name])
        finally: await client.drop_database(name); client.close()
    asyncio.run(main())


async def fixture(db, monkeypatch, *, role='groom'):
    monkeypatch.setattr(auth, 'db', db)
    monkeypatch.setattr(task_engine, 'now_utc', lambda: NOW)
    user = {'id': 'worker', 'role': role, 'barn_id': 'barn', 'home_barn_id': 'barn', 'email_verified': True}
    await db.users.insert_one(dict(user))
    await db.barns.insert_one({'id': 'barn', 'status': 'active'})
    await db.horses.insert_one({'id': 'horse', 'barn_id': 'barn', 'name': 'Synthetic horse', 'status': 'active'})
    task = {'id': 'turnout', 'tenant_id': 'default', 'barn_id': 'barn', 'title': 'Synthetic turnout', 'category': 'turnout_out', 'status': 'scheduled', 'linked_horse_ids': ['horse'], 'scheduled_at': '2026-10-19T18:00:00+00:00', 'payload': {'paddock': 'Synthetic pasture'}}
    await db.tasks.insert_one(deepcopy(task))
    engine = TaskEngine(db); await engine.ensure_indexes()
    app = FastAPI(); app.include_router(task_engine.build_router(db, auth.get_current_user), prefix='/api')
    headers = {'Authorization': 'Bearer ' + auth.create_token(user['id'], role, 'barn')}
    return user, task, engine, app, headers


async def record(engine, user, task, outcome='done', command='canonical'):
    return await engine.complete_task(task['id'], CompleteBody(client_completion_id=command, turnout_source_version=rt.source_version(task), outcome=outcome, completed_at='2026-10-19T19:00:00+00:00'), user)


@pytest.mark.parametrize('damage', ['multiple_active', 'pointer_mismatch', 'missing_event', 'source_changed', 'task_deleted'])
def test_summary_does_not_count_unresolved_turnout_receipts_as_confirmed_completions(_require_mongo, monkeypatch, damage):
    async def check(db):
        user, task, engine, app, headers = await fixture(db, monkeypatch)
        first = await record(engine, user, task)
        if damage == 'multiple_active':
            await db.task_completions.insert_one({'id': 'legacy-second', 'task_id': task['id'], 'tenant_id': 'default', 'barn_id': 'barn', 'client_completion_id': 'legacy-second', 'completed_at': '2026-10-19T19:05:00+00:00', 'completed_by_user_id': user['id'], 'outcome': 'done', 'voided': False})
        if damage == 'pointer_mismatch': await db.tasks.update_one({'id': task['id']}, {'$set': {'client_completion_id': 'different-command'}})
        if damage == 'missing_event': await db.task_events.delete_many({})
        if damage == 'source_changed': await db.tasks.update_one({'id': task['id']}, {'$set': {'payload.paddock': 'Changed pasture'}})
        if damage == 'task_deleted': await db.tasks.delete_one({'id': task['id']})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.get('/api/tasks/analytics/summary', headers=headers)
            assert response.status_code == 200, response.text
            summary = response.json()
            assert summary['completions'] == 0
            assert summary['source_integrity']['turnout_receipts_excluded'] == (2 if damage == 'multiple_active' else 1)
            assert summary['source_integrity']['turnout_tasks_needing_review'] == 1
            assert any(row['event_type'] == 'task.completed' for row in summary['by_event_category']) if damage != 'missing_event' else not summary['by_event_category']
    run(check)


@pytest.mark.parametrize('outcome', ['done', 'partial', 'issue', 'skipped', 'refused'])
def test_summary_keeps_current_canonical_outcome_semantics_without_inventing_duration(_require_mongo, monkeypatch, outcome):
    async def check(db):
        user, task, engine, app, headers = await fixture(db, monkeypatch)
        await record(engine, user, task, outcome)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            summary = (await client.get('/api/tasks/analytics/summary', headers=headers)).json()
            assert summary['completions'] == 1
            assert summary['source_integrity'] == {'turnout_receipts_excluded': 0, 'turnout_tasks_needing_review': 0}
            assert not any('duration' in key or 'hours' in key for key in summary)
    run(check)


def test_void_and_intentional_duplicate_do_not_become_additional_current_completions(_require_mongo, monkeypatch):
    async def check(db):
        user, task, engine, app, headers = await fixture(db, monkeypatch)
        await record(engine, user, task)
        duplicate = await engine.complete_task(task['id'], CompleteBody(client_completion_id='intentional-duplicate', notes='Distinct attributable submission'), user)
        assert duplicate['submission_receipt']['voided']
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            before = (await client.get('/api/tasks/analytics/summary', headers=headers)).json()
            assert before['completions'] == 1
            assert before['source_integrity']['turnout_receipts_excluded'] == 0
            assert any(row['event_type'] == 'task.duplicate_recorded' for row in before['by_event_category'])
            await engine.void_completion(task['id'], 'Wrong occurrence', user, client_void_id='stable-void')
            after = (await client.get('/api/tasks/analytics/summary', headers=headers)).json()
            assert after['completions'] == 0
            assert after['source_integrity']['turnout_receipts_excluded'] == 0
            assert any(row['event_type'] == 'task.voided' for row in after['by_event_category'])
    run(check)


def test_legacy_exact_canonical_remains_counted_without_new_gear_or_duration_claims(_require_mongo, monkeypatch):
    async def check(db):
        _, task, _, app, headers = await fixture(db, monkeypatch)
        await db.tasks.update_one({'id': task['id']}, {'$set': {'status': 'completed', 'client_completion_id': 'legacy-canonical'}})
        await db.task_completions.insert_one({'id': 'legacy-receipt', 'task_id': task['id'], 'tenant_id': 'default', 'barn_id': 'barn', 'client_completion_id': 'legacy-canonical', 'completed_at': '2026-10-19T19:00:00+00:00', 'outcome': 'done', 'voided': False})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            summary = (await client.get('/api/tasks/analytics/summary', headers=headers)).json()
            assert summary['completions'] == 1
            assert summary['source_integrity']['turnout_tasks_needing_review'] == 0
    run(check)


def test_nonturnout_receipts_and_other_facility_window_behavior_are_preserved(_require_mongo, monkeypatch):
    async def check(db):
        user, task, engine, app, headers = await fixture(db, monkeypatch)
        await record(engine, user, task)
        await db.tasks.insert_one({'id': 'generic', 'tenant_id': 'default', 'barn_id': 'barn', 'category': 'feed', 'status': 'completed'})
        for identity, barn, at, target in [('generic-one','barn','2026-10-19T19:00:00+00:00','generic'),('generic-two','barn','2026-10-19T19:05:00+00:00','generic'),('outside-facility','other','2026-10-19T19:05:00+00:00','turnout'),('old-generic','barn','2026-09-01T19:00:00+00:00','generic')]:
            await db.task_completions.insert_one({'id':identity,'tenant_id':'default','barn_id':barn,'task_id':target,'client_completion_id':identity,'completed_at':at,'outcome':'done','voided':False})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            summary = (await client.get('/api/tasks/analytics/summary', headers=headers)).json()
            assert summary['completions'] == 3
            assert summary['source_integrity']['turnout_tasks_needing_review'] == 0
    run(check)


@pytest.mark.parametrize('role', ['horse_owner', 'rider', 'parent_guardian', 'service_provider'])
def test_normal_jwt_summary_rechecks_current_role_and_rejects_nonstaff(_require_mongo, monkeypatch, role):
    async def check(db):
        user, _, _, app, headers = await fixture(db, monkeypatch)
        # Token says groom; the authoritative current user document decides.
        await db.users.update_one({'id': user['id']}, {'$set': {'role': role}})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            assert (await client.get('/api/tasks/analytics/summary')).status_code == 401
            assert (await client.get('/api/tasks/analytics/summary', headers=headers)).status_code == 403
    run(check)


def test_normal_jwt_active_facility_membership_uses_current_role_and_scope(_require_mongo, monkeypatch):
    async def check(db):
        user, task, engine, app, headers = await fixture(db, monkeypatch)
        await record(engine, user, task)
        await db.barns.insert_one({'id':'other','status':'active'})
        await db.account_memberships.insert_one({'id':'other-membership','user_id':user['id'],'barn_id':'other','account_id':'other','account_type':'facility','membership_status':'active','role':'horse_owner'})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            assert (await client.get('/api/tasks/analytics/summary', headers={**headers,'X-Active-Barn':'other'})).status_code == 403
            assert (await client.get('/api/tasks/analytics/summary', headers={**headers,'X-Active-Barn':'unknown'})).status_code == 403
            await db.account_memberships.update_one({'id':'other-membership'},{'$set':{'role':'groom'}})
            other = await client.get('/api/tasks/analytics/summary', headers={**headers,'X-Active-Barn':'other'})
            assert other.status_code == 200 and other.json()['completions'] == 0
            await db.users.update_one({'id':user['id']},{'$set':{'account_status':'suspended'}})
            assert (await client.get('/api/tasks/analytics/summary', headers=headers)).status_code == 401
    run(check)
