"""Reviewer-only real local Mongo probes; no provider calls."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from motor.motor_asyncio import AsyncIOMotorClient
from core import operations as ops


def mongo(check):
    async def run():
        c=AsyncIOMotorClient('mongodb://127.0.0.1:27017',serverSelectionTimeoutMS=3000)
        name='codex_pr420_lease_review_'+uuid4().hex
        try:
            await c.admin.command('ping')
            await check(c[name])
        finally:
            await c.drop_database(name)
            assert name not in await c.list_database_names()
            c.close()
    asyncio.run(run())


def test_two_reconcilers_can_claim_the_same_stale_reconciling_owner():
    async def check(raw):
        now=datetime.now(timezone.utc)
        op_id='stale-reconciler-race'
        await raw[ops.COLLECTION].insert_one({'_id':op_id,'state':ops.STATE_RECONCILING,
            'attempt':1,'reconcile_started_at':(now-timedelta(seconds=1000)).isoformat()})
        initial_read=set();both_read=asyncio.Event();a_done=asyncio.Event()
        class Collection:
            async def find_one(self,*a,**kw):
                label=asyncio.current_task().get_name()
                result=await raw[ops.COLLECTION].find_one(*a,**kw)
                if label in ('claim-a','claim-b') and label not in initial_read:
                    initial_read.add(label)
                    if len(initial_read)==2:both_read.set()
                    await asyncio.wait_for(both_read.wait(),5)
                return result
            async def update_one(self,*a,**kw):
                if asyncio.current_task().get_name()=='claim-b':
                    await asyncio.wait_for(a_done.wait(),5)
                return await raw[ops.COLLECTION].update_one(*a,**kw)
            def __getattr__(self,k):return getattr(raw[ops.COLLECTION],k)
        coll=Collection()
        class DB:
            def __getitem__(self,name):return coll if name==ops.COLLECTION else raw[name]
        async def claim(label,t):
            row=await ops.claim_reconcile(DB(),op_id,now=t)
            if label=='a':a_done.set()
            return {'caller':label,'claimed':row is not None,'owner_time':(row or {}).get('reconcile_started_at')}
        a=asyncio.create_task(claim('a',now),name='claim-a')
        b=asyncio.create_task(claim('b',now+timedelta(milliseconds=1)),name='claim-b')
        claims=await asyncio.gather(a,b)
        print('STALE_CLAIM_RACE='+json.dumps(claims))
        assert all(r['claimed'] for r in claims)
    mongo(check)


def test_expired_reconciler_overwrites_new_owner_terminal_state():
    async def check(db):
        now=datetime.now(timezone.utc);op_id='expired-owner-clobber'
        await db[ops.COLLECTION].insert_one({'_id':op_id,'state':ops.STATE_UNCERTAIN,'attempt':1})
        a=await ops.claim_reconcile(db,op_id,now=now)
        b=await ops.claim_reconcile(db,op_id,now=now+timedelta(seconds=901))
        assert a and b
        # B has obtained ownership and completed; the slow A then resumes.
        assert await ops.finish_reconcile(db,op_id,ops.STATE_SUCCEEDED,receipt={'ok':True,'owner':'b'})
        assert await ops.finish_reconcile(db,op_id,ops.STATE_NOT_EFFECTED)
        row=await db[ops.COLLECTION].find_one({'_id':op_id})
        print('EXPIRED_OWNER_CLOBBER='+json.dumps({'state':row['state'],'receipt':row['receipt'],
            'new_owner_time':b['reconcile_started_at']}))
        assert row['state']==ops.STATE_NOT_EFFECTED and row['receipt']['owner']=='b'
    mongo(check)
