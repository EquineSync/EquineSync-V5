"""Supported arena writers contend on actual isolated loopback Mongo transactions.

Synthetic dependency-injected actors only; no providers, sends, payments or AI.
"""
import asyncio
from copy import deepcopy
import os
from urllib.parse import urlparse
from uuid import uuid4

from fastapi import FastAPI, HTTPException
import httpx
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import OperationFailure
import pytest

from core import arena_admission as arena
from routes.backlog import build_router as backlog_router
from routes.operations import build_router as operations_router


def scenario(check, monkeypatch):
    url = os.environ['MONGO_URL']
    parsed = urlparse(url)
    if parsed.scheme != 'mongodb' or parsed.hostname not in {'localhost', '127.0.0.1'} or parsed.username or parsed.password:
        raise RuntimeError('Only isolated loopback Mongo is permitted')
    async def run():
        mongo = AsyncIOMotorClient(url)
        db = mongo['es_arena_atomic_' + uuid4().hex]
        actor = {'id': 'manager', 'barn_id': 'barn', 'role': 'barn_manager', 'full_name': 'Synthetic Manager'}
        async def current(): return dict(actor)
        async def audit(**kwargs): return None
        monkeypatch.setattr('routes.operations.audit.record', audit)
        app = FastAPI()
        app.include_router(backlog_router(db=db, get_current_user=current, new_id=lambda: uuid4().hex), prefix='/api')
        app.include_router(operations_router(db=db, get_current_user=current, list_collection=None,
            clean=lambda row: {k: v for k, v in row.items() if k != '_id'}, new_id=lambda: uuid4().hex), prefix='/api')
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://synthetic') as client:
                await check(client, db, actor)
        finally:
            await mongo.drop_database(db.name)
            mongo.close()
    asyncio.run(run())


def data(**changes):
    return {'arena_name': 'Indoor', 'title': 'Synthetic shared lesson', 'date': '2026-11-02',
        'start_time': '10:00', 'end_time': '11:00', 'status': 'reserved',
        'booking_mode': 'shared_arena', 'capacity_count': 2, 'capacity_limit': 4, **changes}


async def seed(db, identity, **changes):
    row = {'_id': identity, 'id': identity, 'barn_id': 'barn', 'data': data(**changes),
           'created_at': '2026-10-19T01:00:00Z', 'updated_at': '2026-10-19T01:00:00Z'}
    await db.arena_schedule_blocks.insert_one(row)
    return {k: v for k, v in row.items() if k != '_id'}


def simultaneous_start(monkeypatch):
    """Synchronize entry, never the transaction's authoritative inventory reads."""
    original = arena.transaction
    ready = asyncio.Event()
    entered = 0
    async def start(db, barn, callback):
        nonlocal entered
        entered += 1
        if entered == 2: ready.set()
        await asyncio.wait_for(ready.wait(), 10)
        return await original(db, barn, callback)
    monkeypatch.setattr(arena, 'transaction', start)


def test_two_last_space_creates_commit_at_most_capacity(monkeypatch, _require_mongo):
    async def run(c, db, actor):
        await seed(db, 'existing')
        simultaneous_start(monkeypatch)
        result = await asyncio.gather(*[c.post('/api/feature-modules/arena-schedule/records', json={'data': data(title=str(i))}) for i in range(2)])
        assert sorted(r.status_code for r in result) == [200, 409], [r.text for r in result]
        rows = await db.arena_schedule_blocks.find({}).to_list(None)
        assert len(rows) == 2 and sum(r['data']['capacity_count'] for r in rows) == 4
    scenario(run, monkeypatch)


def test_competing_create_and_edit_share_admission_and_edit_excludes_self(monkeypatch, _require_mongo):
    async def run(c, db, actor):
        await seed(db, 'editing', capacity_count=1)
        simultaneous_start(monkeypatch)
        results = await asyncio.gather(
            c.patch('/api/feature-modules/arena-schedule/records/editing', json={'data': {'capacity_count': 3}}),
            c.post('/api/feature-modules/arena-schedule/records', json={'data': data(capacity_count=2)}))
        assert sorted(r.status_code for r in results) == [200, 409], [r.text for r in results]
        rows = await db.arena_schedule_blocks.find({}).to_list(None)
        assert sum(r['data']['capacity_count'] for r in rows) <= 4
    scenario(run, monkeypatch)


def request_row(identity):
    return {'_id': identity, 'id': identity, 'barn_id': 'barn', 'status': 'pending', 'type': 'arena_use',
        'arena_name': 'Indoor', 'requested_date': '2026-11-02', 'requested_time': '10:00', 'rental_duration': '1_hour'}


def test_create_and_owner_request_approval_cannot_bypass_each_other(monkeypatch, _require_mongo):
    async def run(c, db, actor):
        await db.service_requests.insert_one(request_row('request'))
        simultaneous_start(monkeypatch)
        results = await asyncio.gather(
            c.post('/api/service-requests/request/approve'),
            c.post('/api/feature-modules/arena-schedule/records', json={'data': data(booking_mode='exclusive')}))
        assert sorted(r.status_code for r in results) == [200, 409], [r.text for r in results]
        assert await db.arena_schedule_blocks.count_documents({}) == 1
        row = await db.service_requests.find_one({'id': 'request'})
        if row['status'] == 'approved': assert row['arena_projection']['state'] == 'complete'
        else: assert row['status'] == 'pending' and 'arena_projection' not in row
    scenario(run, monkeypatch)


def test_two_request_approvals_keep_loser_pending_without_a_reservation(monkeypatch, _require_mongo):
    async def run(c, db, actor):
        await db.service_requests.insert_many([request_row('one'), request_row('two')])
        simultaneous_start(monkeypatch)
        results = await asyncio.gather(*[c.post('/api/service-requests/' + identity + '/approve') for identity in ['one', 'two']])
        assert sorted(r.status_code for r in results) == [200, 409], [r.text for r in results]
        assert await db.arena_schedule_blocks.count_documents({}) == 1
        rows = await db.service_requests.find({}).to_list(None)
        assert sorted(row['status'] for row in rows) == ['approved', 'pending']
        assert next(row for row in rows if row['status'] == 'approved')['arena_projection']['state'] == 'complete'
    scenario(run, monkeypatch)


def test_legacy_pending_projection_repair_shares_admission_with_create(monkeypatch, _require_mongo):
    from core.service_editor_commands import arena_reservation_data, repair_arena_projection
    async def run(c, db, actor):
        row = request_row('legacy')
        row['status'] = 'approved'
        row['arena_projection'] = {'state': 'pending', 'block': {'_id': 'stable-legacy',
            'id': 'stable-legacy', 'barn_id': 'barn', 'data': arena_reservation_data(row)}}
        await db.service_requests.insert_one(row)
        simultaneous_start(monkeypatch)
        repair, create = await asyncio.gather(repair_arena_projection(db, actor, row),
            c.post('/api/feature-modules/arena-schedule/records', json={'data': data(booking_mode='exclusive')}))
        assert (repair, create.status_code) in {('approved', 409), ('reservation_review_required', 200)}
        assert await db.arena_schedule_blocks.count_documents({}) == 1
    scenario(run, monkeypatch)


def test_archive_releases_only_selected_booking_then_replacement_can_fit(monkeypatch, _require_mongo):
    async def run(c, db, actor):
        await seed(db, 'release', capacity_count=4)
        before = await c.post('/api/feature-modules/arena-schedule/records', json={'data': data()})
        assert before.status_code == 409
        assert (await c.delete('/api/feature-modules/arena-schedule/records/release')).status_code == 200
        assert (await c.post('/api/feature-modules/arena-schedule/records', json={'data': data()})).status_code == 200
        assert await db.arena_schedule_blocks.count_documents({'archived_at': {'$exists': False}}) == 1
        assert await db.arena_schedule_blocks.count_documents({}) == 2
    scenario(run, monkeypatch)


def test_concurrent_archive_and_create_preserve_capacity_and_archived_history(monkeypatch, _require_mongo):
    async def run(c, db, actor):
        await seed(db, 'release', capacity_count=4)
        simultaneous_start(monkeypatch)
        archived, created = await asyncio.gather(c.delete('/api/feature-modules/arena-schedule/records/release'),
            c.post('/api/feature-modules/arena-schedule/records', json={'data': data()}))
        assert archived.status_code == 200 and created.status_code in {200, 409}
        assert (await db.arena_schedule_blocks.find_one({'id': 'release'}))['archived_at']
        active = await db.arena_schedule_blocks.find({'archived_at': {'$exists': False}}).to_list(None)
        assert sum(row['data']['capacity_count'] for row in active) <= 4
    scenario(run, monkeypatch)


def test_cross_arena_move_rechecks_current_destination_and_preserves_source_on_failure(monkeypatch, _require_mongo):
    async def run(c, db, actor):
        original = await seed(db, 'moving', arena_name='Outdoor', capacity_count=3)
        await seed(db, 'indoor', capacity_count=2)
        result = await c.patch('/api/feature-modules/arena-schedule/records/moving', json={'data': {'arena_name': 'Indoor'}})
        assert result.status_code == 409
        row = await db.arena_schedule_blocks.find_one({'id': 'moving'}, {'_id': 0})
        assert row == original
    scenario(run, monkeypatch)


def test_stale_edit_is_rejected_inside_transaction(monkeypatch, _require_mongo):
    async def run(c, db, actor):
        original = await seed(db, 'editing')
        await db.arena_schedule_blocks.update_one({'id': 'editing'}, {'$set': {'data.title': 'Changed'}})
        with pytest.raises(HTTPException) as error:
            await arena.update(db, original, {'data': data(title='Overwrite')})
        assert error.value.status_code == 409
        assert (await db.arena_schedule_blocks.find_one({'id': 'editing'}))['data']['title'] == 'Changed'
    scenario(run, monkeypatch)


def test_failure_after_tentative_insert_aborts_request_and_reservation(monkeypatch, _require_mongo):
    async def run(c, db, actor):
        await db.service_requests.insert_one(request_row('request'))
        cls = type(db.arena_schedule_blocks)
        original = cls.insert_one
        async def fail(collection, document, **kwargs):
            value = await original(collection, document, **kwargs)
            if collection.name == arena.BLOCKS: raise HTTPException(503, 'Synthetic abort after tentative insert')
            return value
        monkeypatch.setattr(cls, 'insert_one', fail)
        result = await c.post('/api/service-requests/request/approve')
        assert result.status_code == 503
        assert await db.arena_schedule_blocks.count_documents({}) == 0
        assert (await db.service_requests.find_one({'id': 'request'})) == request_row('request')
    scenario(run, monkeypatch)


def test_transaction_unavailable_has_no_sequential_fallback(monkeypatch, _require_mongo):
    async def run(c, db, actor):
        original = type(db.client).start_session
        async def unavailable(*args, **kwargs): raise OperationFailure('Synthetic transaction unavailable')
        monkeypatch.setattr(type(db.client), 'start_session', unavailable)
        result = await c.post('/api/feature-modules/arena-schedule/records', json={'data': data()})
        assert result.status_code == 503 and result.json()['detail']['code'] == 'arena_admission_unavailable'
        monkeypatch.setattr(type(db.client), 'start_session', original)
        assert await db.arena_schedule_blocks.count_documents({}) == 0
    scenario(run, monkeypatch)


def test_cross_facility_inventory_does_not_consume_another_facility_capacity(monkeypatch, _require_mongo):
    async def run(c, db, actor):
        await seed(db, 'other', capacity_count=4)
        await db.arena_schedule_blocks.update_one({'id': 'other'}, {'$set': {'barn_id': 'other-facility'}})
        result = await c.post('/api/feature-modules/arena-schedule/records', json={'data': data(capacity_count=4)})
        assert result.status_code == 200
        assert await db.arena_schedule_blocks.count_documents({'barn_id': 'barn'}) == 1
        assert await db.arena_schedule_blocks.count_documents({'barn_id': 'other-facility'}) == 1
    scenario(run, monkeypatch)


def test_inventory_over_review_bound_is_not_silently_truncated(monkeypatch, _require_mongo):
    async def run(c, db, actor):
        await db.arena_schedule_blocks.insert_many([{'id': str(i), 'barn_id': 'barn',
            'data': data(capacity_count=0)} for i in range(10001)])
        result = await c.post('/api/feature-modules/arena-schedule/records', json={'data': data()})
        assert result.status_code == 409 and 'bounded review' in result.text
        assert await db.arena_schedule_blocks.count_documents({}) == 10001
    scenario(run, monkeypatch)


@pytest.mark.parametrize('legacy_barn', ['missing', None])
def test_primary_admission_counts_legacy_occupancy_before_identity_backfill(monkeypatch, _require_mongo, legacy_barn):
    async def run(c, db, actor):
        actor['barn_id'] = 'primary'
        await seed(db, 'legacy', capacity_count=4)
        if legacy_barn == 'missing':
            await db.arena_schedule_blocks.update_one({'id': 'legacy'}, {'$unset': {'barn_id': ''}})
        else:
            await db.arena_schedule_blocks.update_one({'id': 'legacy'}, {'$set': {'barn_id': None}})
        result = await c.post('/api/feature-modules/arena-schedule/records', json={'data': data()})
        assert result.status_code == 409
        assert await db.arena_schedule_blocks.count_documents({}) == 1
    scenario(run, monkeypatch)
