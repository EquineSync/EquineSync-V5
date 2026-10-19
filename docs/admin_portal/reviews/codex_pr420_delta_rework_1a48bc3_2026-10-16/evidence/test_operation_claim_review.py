"""Reviewer fault probes for logical-operation ownership. No provider calls."""
import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

from motor.motor_asyncio import AsyncIOMotorClient
from core import operations as ops


def args(op_id):
    return dict(operation_id=op_id, action='review.local_mutation', user={'id': 'synthetic-reviewer'},
                resource_type='synthetic', resource_id='target', params={'amount': 100},
                reconcile_path='/review/reconcile/' + op_id)


async def seeded(db, op_id):
    a = args(op_id)
    row = dict(_id=op_id, action=a['action'], actor_user_id=a['user']['id'],
               resource_type=a['resource_type'], resource_id=a['resource_id'], params=a['params'],
               fingerprint=ops.fingerprint(a['action'], a['user']['id'], a['resource_id'], a['params']),
               state=ops.STATE_FAILED, attempt=1, context={})
    await db[ops.COLLECTION].insert_one(row)
    return row


def real_mongo(check):
    async def run():
        c = AsyncIOMotorClient('mongodb://127.0.0.1:27017', serverSelectionTimeoutMS=3000)
        name = 'codex_pr420_claim_review_' + uuid4().hex
        try:
            await c.admin.command('ping')
            await check(c[name])
        finally:
            await c.drop_database(name)
            assert name not in await c.list_database_names()
            c.close()
    asyncio.run(run())


def test_two_retries_both_enter_one_logical_operation():
    async def check(raw):
        op_id = 'claim-race-001'
        await seeded(raw, op_id)
        read_count = 0
        gate = asyncio.Event()
        entered = []

        class Collection:
            async def find_one(self, *a, **kw):
                nonlocal read_count
                row = await raw[ops.COLLECTION].find_one(*a, **kw)
                read_count += 1
                if read_count <= 2:
                    if read_count == 2:
                        gate.set()
                    await asyncio.wait_for(gate.wait(), timeout=5)
                return row

            def __getattr__(self, k):
                return getattr(raw[ops.COLLECTION], k)

        col = Collection()

        class DB:
            def __getitem__(self, name):
                return col if name == ops.COLLECTION else raw[name]

        async def attempt(label):
            async with ops.operation(DB(), **args(op_id)) as op:
                entered.append({'caller': label, 'attempt': op.attempt, 'replay': op.replay})
                op.effect_started()
                await raw['synthetic_effects'].insert_one({'operation_id': op_id, 'caller': label})
                op.set_receipt({'ok': True})

        await asyncio.gather(attempt('a'), attempt('b'))
        effects = await raw['synthetic_effects'].count_documents({'operation_id': op_id})
        print('CONCURRENT_RETRY=' + json.dumps({'entered': entered, 'synthetic_effects': effects}))
        assert len(entered) == 2 and effects == 2
        assert {x['attempt'] for x in entered} == {2}
    real_mongo(check)


def test_retry_enters_even_when_intent_claim_write_fails():
    async def check(raw):
        op_id = 'claim-failure-001'
        await seeded(raw, op_id)
        entered = []

        class Collection:
            async def update_one(self, q, update, *a, **kw):
                if update.get('$set', {}).get('state') == ops.STATE_INTENT:
                    raise TimeoutError('synthetic failure before claim persistence')
                return await raw[ops.COLLECTION].update_one(q, update, *a, **kw)

            def __getattr__(self, k):
                return getattr(raw[ops.COLLECTION], k)

        col = Collection()

        class DB:
            def __getitem__(self, name):
                return col if name == ops.COLLECTION else raw[name]

        async with ops.operation(DB(), **args(op_id)) as op:
            row = await raw[ops.COLLECTION].find_one({'_id': op_id})
            entered.append(row['state'])
            op.set_receipt({'ok': True})
        print('FAILED_CLAIM=' + json.dumps({'state_when_body_entered': entered}))
        assert entered == [ops.STATE_FAILED]
    real_mongo(check)


def test_operation_uses_unpersisted_reconciliation_context():
    async def check(raw):
        op_id = 'context-failure-001'

        class Collection:
            async def update_one(self, q, update, *a, **kw):
                if 'context' in update.get('$set', {}):
                    raise TimeoutError('synthetic failure before context persistence')
                return await raw[ops.COLLECTION].update_one(q, update, *a, **kw)

            def __getattr__(self, k):
                return getattr(raw[ops.COLLECTION], k)

        col = Collection()

        class DB:
            def __getitem__(self, name):
                return col if name == ops.COLLECTION else raw[name]

        async with ops.operation(DB(), **args(op_id)) as op:
            await op.set_context(stripe_customer_id='cus_synthetic')
            op.effect_started()
            row = await raw[ops.COLLECTION].find_one({'_id': op_id})
            assert row['context'] == {}
            print('UNPERSISTED_CONTEXT=' + json.dumps({'effect_started': bool(op.effect_started_at),
                                                       'durable_context': row['context']}))
            op.set_receipt({'ok': True})
    real_mongo(check)
