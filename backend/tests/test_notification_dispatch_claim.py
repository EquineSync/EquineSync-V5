"""Two drains at once deliver an event once (the background loop, the manual
/notifications/drain, or a second worker). Real Mongo, private database."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import motor.motor_asyncio

import notifications as N


def _scenario(callback):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        tag = uuid.uuid4().hex[:8]
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_claim_{tag}"]
        await db.users.insert_one({"id": f"mgr_{tag}", "barn_id": f"barn_{tag}", "role": "barn_manager",
                                   "email": f"mgr_{tag}@example.test", "full_name": "Manager"})
        sent = []

        async def fake_email(_db, uid, event, _mailer, to_email=None):
            await asyncio.sleep(0.05)  # a slow provider widens the race
            sent.append((uid, event["id"]))
        real = N._deliver_email
        N._deliver_email = fake_email
        try:
            await callback(db, tag, sent)
        finally:
            N._deliver_email = real
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


def _event(tag, **extra):
    return {"id": f"ev_{uuid.uuid4().hex[:8]}", "tenant_id": "default", "barn_id": f"barn_{tag}", "event_type": "task.skipped",
            "category": "medication", "occurred_at": datetime.now(timezone.utc).isoformat(),
            "payload_snapshot": {"title": "Evening bute", "priority": "critical"}, **extra}


def test_concurrent_drains_send_each_event_once():
    async def check(db, tag, sent):
        events = [_event(tag) for _ in range(3)]
        await db.task_events.insert_many([dict(e) for e in events])
        counts = await asyncio.gather(N.drain_once(db), N.drain_once(db), N.drain_once(db))
        assert sum(counts) == 3
        assert sorted(sent) == sorted((f"mgr_{tag}", e["id"]) for e in events)
        assert await db.notifications.count_documents({"user_id": f"mgr_{tag}"}) == 3
        for e in events:
            row = await db.task_events.find_one({"id": e["id"]}, {"_id": 0})
            assert row["dispatched_at"] and "dispatch_claim" not in row
    _scenario(check)


def test_a_released_hold_is_sent_once_by_concurrent_drains():
    async def check(db, tag, sent):
        ev = _event(tag, inbox_delivered_at=datetime.now(timezone.utc).isoformat(), dispatched_channels=["inbox"],
                    held_channels=["email"], hold_until=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat())
        await db.task_events.insert_one(dict(ev))
        await asyncio.gather(N.drain_once(db), N.drain_once(db))
        assert sent == [(f"mgr_{tag}", ev["id"])]
        assert await db.notifications.count_documents({"user_id": f"mgr_{tag}"}) == 0  # inbox went before the hold
    _scenario(check)


def test_an_expired_claim_is_taken_over_and_a_live_one_is_not():
    async def check(db, tag, sent):
        live = _event(tag, dispatch_claim={"token": "other", "until": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()})
        stale = _event(tag, dispatch_claim={"token": "dead", "until": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()})
        await db.task_events.insert_many([dict(live), dict(stale)])
        assert await N.drain_once(db) == 1
        assert sent == [(f"mgr_{tag}", stale["id"])]
        assert (await db.task_events.find_one({"id": live["id"]})).get("dispatched_at") is None
    _scenario(check)
