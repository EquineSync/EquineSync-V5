"""Independent positive ownership/ledger checks; real loopback Mongo only."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from motor.motor_asyncio import AsyncIOMotorClient
from core import operations as ops
from routes.admin_billing_actions import _log_action


def mongo(check):
    async def run():
        client = AsyncIOMotorClient('mongodb://127.0.0.1:27017', serverSelectionTimeoutMS=3000)
        name = 'codex_pr420_owner_review_' + uuid4().hex
        try:
            await client.admin.command('ping')
            await check(client[name])
        finally:
            await client.drop_database(name)
            assert name not in await client.list_database_names()
            client.close()
    asyncio.run(run())


def test_same_stale_snapshot_admits_only_one_reconciler():
    async def check(raw):
        now = datetime.now(timezone.utc)
        op_id = 'stale-reconciler-race'
        await raw[ops.COLLECTION].insert_one({'_id': op_id, 'state': ops.STATE_RECONCILING,
            'attempt': 1, 'lease_version': 3, 'owner_token': 'expired',
            'reconcile_started_at': (now - timedelta(seconds=1000)).isoformat()})
        initial_read = set()
        both_read, a_done = asyncio.Event(), asyncio.Event()
        class Collection:
            async def find_one(self, *a, **kw):
                label = asyncio.current_task().get_name()
                result = await raw[ops.COLLECTION].find_one(*a, **kw)
                if label in ('claim-a', 'claim-b') and label not in initial_read:
                    initial_read.add(label)
                    if len(initial_read) == 2: both_read.set()
                    await asyncio.wait_for(both_read.wait(), 5)
                return result
            async def update_one(self, *a, **kw):
                if asyncio.current_task().get_name() == 'claim-b':
                    await asyncio.wait_for(a_done.wait(), 5)
                return await raw[ops.COLLECTION].update_one(*a, **kw)
        coll = Collection()
        class DB:
            def __getitem__(self, key): return coll if key == ops.COLLECTION else raw[key]
        async def claim(label, when):
            row = await ops.claim_reconcile(DB(), op_id, now=when)
            if label == 'a': a_done.set()
            return row
        a = asyncio.create_task(claim('a', now), name='claim-a')
        b = asyncio.create_task(claim('b', now + timedelta(milliseconds=1)), name='claim-b')
        rows = await asyncio.gather(a, b)
        assert sum(r is not None for r in rows) == 1
        durable = await raw[ops.COLLECTION].find_one({'_id': op_id})
        assert durable['lease_version'] == 4
        print('LEASE_CAS=' + json.dumps({'claimants_admitted': 1, 'lease_version': 4}))
    mongo(check)


def test_expired_owner_cannot_replace_success_or_audit_summary():
    async def check(db):
        now = datetime.now(timezone.utc)
        op_id = 'expired-owner-clobber'
        await db[ops.COLLECTION].insert_one({'_id': op_id, 'state': ops.STATE_UNCERTAIN,
                                           'attempt': 1, 'lease_version': 1})
        a = await ops.claim_reconcile(db, op_id, now=now)
        b = await ops.claim_reconcile(db, op_id, now=now + timedelta(seconds=901))
        assert a and b and a['owner_token'] != b['owner_token']
        assert not await ops.finish_reconcile(db, op_id, a['owner_token'], ops.STATE_NOT_EFFECTED)
        assert await ops.finish_reconcile(db, op_id, b['owner_token'], ops.STATE_SUCCEEDED, receipt={'owner': 'b'})
        assert not await ops.finish_reconcile(db, op_id, a['owner_token'], ops.STATE_NOT_EFFECTED)
        assert not await ops.set_reconcile_audit(db, op_id, a['owner_token'], {'audit_action_id': 'stale'})
        row = await db[ops.COLLECTION].find_one({'_id': op_id})
        assert row['state'] == ops.STATE_SUCCEEDED and row['receipt']['owner'] == 'b'
        assert row.get('reconcile_audit') is None
        print('STALE_OWNER=' + json.dumps({'terminal_state_preserved': True, 'stale_audit_write_refused': True}))
    mongo(check)


def test_concurrent_ledger_writers_share_one_durable_key():
    async def check(db):
        op = 'same-ledger-operation'
        def handle(n):
            return SimpleNamespace(operation_id=op, action_id='audit-' + str(n), note=lambda **kw: None)
        kwargs = dict(action='refund', user={'id': 'synthetic-reviewer', 'platform_role': 'super_admin'},
                      request=None, subscription_id='sub_review', metadata={'amount_cents': 1000})
        rows = await asyncio.gather(*(_log_action(db, **kwargs, audit_handle=handle(n)) for n in range(8)))
        assert await db.billing_actions.count_documents({'operation_id': op}) == 1
        assert len({r['id'] for r in rows}) == 1
        assert all('_id' not in r for r in rows)
        print('LEDGER_CONCURRENCY=' + json.dumps({'writers': 8, 'durable_rows': 1, 'json_safe_returns': True}))
    mongo(check)
