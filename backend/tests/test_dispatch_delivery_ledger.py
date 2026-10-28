"""FF-29-R004 / FF-29-R011: a retried event never repeats a recipient, and each
channel's outcome is kept on its own (COMMS_FEATURES=dispatch_ledger).

Real Mongo, private database, beside the per-event claim (#651): the claim
stops two drains working one event at once; the ledger stops a drain that
sent and then failed (or lost its lease) from sending again.
"""
import asyncio
import os
import uuid
from datetime import datetime, timezone

import motor.motor_asyncio
import pytest

import notifications as N


@pytest.fixture(autouse=True)
def ledger_on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger")


def _scenario(callback, email_outcomes=("accepted",), raise_after_send=False):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        tag = uuid.uuid4().hex[:8]
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_ledger_{tag}"]
        await db.users.insert_one({"id": f"mgr_{tag}", "barn_id": f"barn_{tag}", "role": "barn_manager",
                                   "email": f"mgr_{tag}@example.test", "full_name": "Manager"})
        sent = []
        outcomes = list(email_outcomes)

        async def fake_email(_db, uid, event, _mailer, to_email=None):
            sent.append((uid, event["id"]))
            if raise_after_send and len(sent) == 1:
                raise RuntimeError("worker died after the provider took the email")
            return outcomes.pop(0) if outcomes else "accepted"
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
    return {"id": f"ev_{uuid.uuid4().hex[:8]}", "tenant_id": "default", "barn_id": f"barn_{tag}",
            "event_type": "task.skipped", "category": "medication",
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "payload_snapshot": {"title": "Evening bute", "priority": "critical"}, **extra}


async def _deliveries(db, event_id):
    return await db[N.DELIVERY_COLLECTION].find({"event_id": event_id}, {"_id": 0}).to_list(50)


def test_a_drain_that_died_after_sending_leaves_a_delivery_the_retry_never_repeats():
    async def check(db, tag, sent):
        ev = _event(tag, dispatch_attempts=1)
        await db.task_events.insert_one(dict(ev))
        # What a worker that died after the mailer took the email leaves behind:
        # its in-app row and an email delivery still "sending".
        user = f"mgr_{tag}"
        inbox_key = N._delivery_key(ev["id"], user, "inbox")
        await db.notifications.insert_one({"_id": inbox_key, "id": inbox_key, "user_id": user, "event_id": ev["id"]})
        await db[N.DELIVERY_COLLECTION].insert_one({"_id": N._delivery_key(ev["id"], user, "email"), "event_id": ev["id"],
                                                    "user_id": user, "channel": "email", "state": N.EMAIL_SENDING,
                                                    "attempt_token": "dead-worker", "attempts": 1})
        await N.drain_once(db)                      # the retry
        assert sent == []                           # never sent a second time
        assert await db.notifications.count_documents({"user_id": user}) == 1
        [delivery] = await _deliveries(db, ev["id"])
        assert delivery["state"] == N.EMAIL_UNKNOWN
        row = await db.task_events.find_one({"id": ev["id"]}, {"_id": 0})
        assert row["dispatched_at"] and row["channel_outcomes"] == {"email": {N.EMAIL_UNKNOWN: 1}}
        assert "email" not in row["dispatched_channels"]  # an unknown outcome is not claimed as sent
    _scenario(check)


def test_an_accepted_email_is_never_sent_again_and_the_inbox_row_is_stable():
    async def check(db, tag, sent):
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        note = await db.notifications.find_one({"user_id": f"mgr_{tag}"}, {"_id": 0})
        assert note["id"] == N._delivery_key(ev["id"], f"mgr_{tag}", "inbox")
        # The same event dispatched again (a replay) adds nothing on either channel.
        await db.task_events.update_one({"id": ev["id"]}, {"$unset": {"dispatched_at": "", "inbox_delivered_at": ""}})
        await N.drain_once(db)
        assert sent == [(f"mgr_{tag}", ev["id"])]
        assert await db.notifications.count_documents({"user_id": f"mgr_{tag}"}) == 1
        [delivery] = await _deliveries(db, ev["id"])
        assert delivery["state"] == N.EMAIL_ACCEPTED and delivery["attempts"] == 1
        row = await db.task_events.find_one({"id": ev["id"]}, {"_id": 0})
        assert row["channel_outcomes"] == {"email": {N.EMAIL_ACCEPTED: 1}}  # the replay reports the real outcome
    _scenario(check)


def test_a_failed_email_is_recorded_on_its_own_and_the_inbox_does_not_certify_it():
    async def check(db, tag, sent):
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        row = await db.task_events.find_one({"id": ev["id"]}, {"_id": 0})
        assert row["dispatched_channels"] == ["inbox"]
        assert row["channel_outcomes"] == {"email": {N.EMAIL_FAILED: 1}}
        [delivery] = await _deliveries(db, ev["id"])
        assert delivery["state"] == N.EMAIL_FAILED
    _scenario(check, email_outcomes=("failed",))


def test_a_held_recipient_is_recorded_per_channel(monkeypatch):
    async def check(db, tag, sent):
        from core import minor_communication

        async def resolve(db, *, channel, recipient_user_ids, source, template=None, actor_user=None, request=None):
            return {"deliveries": [], "held": [{"user_id": f"mgr_{tag}", "reason": "held_guardian_undeliverable"}],
                    "policy": {"held": 1}}
        monkeypatch.setattr(minor_communication, "resolve_delivery_recipients", resolve)
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        assert sent == []
        [delivery] = await _deliveries(db, ev["id"])
        assert delivery["state"] == N.EMAIL_HELD and delivery["reason"] == "held_guardian_undeliverable"
        row = await db.task_events.find_one({"id": ev["id"]}, {"_id": 0})
        assert row["channel_outcomes"] == {"email": {N.EMAIL_HELD: 1}}
    _scenario(check)


def test_concurrent_drains_with_the_ledger_still_send_each_event_once():
    async def check(db, tag, sent):
        events = [_event(tag) for _ in range(3)]
        await db.task_events.insert_many([dict(e) for e in events])
        await asyncio.gather(N.drain_once(db), N.drain_once(db), N.drain_once(db))
        assert sorted(sent) == sorted((f"mgr_{tag}", e["id"]) for e in events)
        assert await db.notifications.count_documents({"user_id": f"mgr_{tag}"}) == 3
    _scenario(check)


def test_with_the_switch_off_nothing_changes(monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES")

    async def check(db, tag, sent):
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        note = await db.notifications.find_one({"user_id": f"mgr_{tag}"}, {"_id": 0})
        assert not note["id"].startswith("ntf_")
        assert await db[N.DELIVERY_COLLECTION].count_documents({}) == 0
        assert "channel_outcomes" not in await db.task_events.find_one({"id": ev["id"]}, {"_id": 0})
    _scenario(check)


def _custom(callback, fake):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        tag = uuid.uuid4().hex[:8]
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_ledger_{tag}"]
        await db.users.insert_one({"id": f"mgr_{tag}", "barn_id": f"barn_{tag}", "role": "barn_manager",
                                   "email": f"mgr_{tag}@example.test", "full_name": "Manager"})
        sent = []
        real = N._deliver_email
        N._deliver_email = lambda *a, **k: fake(db, sent, *a, **k)
        try:
            await callback(db, tag, sent)
        finally:
            N._deliver_email = real
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


def test_an_error_before_anything_reached_the_mailer_is_a_failure_the_retry_sends_once():
    calls = {"n": 0}

    async def fake(db, sent, _db, uid, event, _mailer, to_email=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("database blip before the mailer was called")
        sent.append((uid, event["id"]))
        return N.EMAIL_ACCEPTED

    async def check(db, tag, sent):
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        [delivery] = await _deliveries(db, ev["id"])
        assert delivery["state"] == N.EMAIL_FAILED and sent == []
        await N.drain_once(db)
        assert sent == [(f"mgr_{tag}", ev["id"])]
        [delivery] = await _deliveries(db, ev["id"])
        assert delivery["state"] == N.EMAIL_ACCEPTED and delivery["attempts"] == 2
        assert await db.notifications.count_documents({"user_id": f"mgr_{tag}"}) == 1
    _custom(check, fake)


def test_an_attempt_that_outlived_its_lease_still_records_what_really_happened():
    async def fake(db, sent, _db, uid, event, _mailer, to_email=None):
        # Meanwhile another drain took the event and marked this delivery unknown.
        await db[N.DELIVERY_COLLECTION].update_one({"_id": N._delivery_key(event["id"], uid, "email")},
                                                   {"$set": {"state": N.EMAIL_UNKNOWN}})
        sent.append((uid, event["id"]))
        return N.EMAIL_ACCEPTED

    async def check(db, tag, sent):
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        [delivery] = await _deliveries(db, ev["id"])
        assert delivery["state"] == N.EMAIL_ACCEPTED
    _custom(check, fake)


def test_a_mailer_outcome_that_is_not_a_known_value_is_recorded_as_failed():
    async def fake(db, sent, _db, uid, event, _mailer, to_email=None):
        sent.append((uid, event["id"]))
        return None

    async def check(db, tag, sent):
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        [delivery] = await _deliveries(db, ev["id"])
        assert delivery["state"] == N.EMAIL_FAILED
        row = await db.task_events.find_one({"id": ev["id"]}, {"_id": 0})
        assert row["dispatched_at"] and row["channel_outcomes"] == {"email": {N.EMAIL_FAILED: 1}}
    _custom(check, fake)


def test_a_released_quiet_hours_hold_sends_the_email_once_under_the_ledger():
    async def check(db, tag, sent):
        from datetime import timedelta
        ev = _event(tag, inbox_delivered_at=datetime.now(timezone.utc).isoformat(), dispatched_channels=["inbox"],
                    held_channels=["email"], hold_until=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat())
        await db.task_events.insert_one(dict(ev))
        await asyncio.gather(N.drain_once(db), N.drain_once(db))
        assert sent == [(f"mgr_{tag}", ev["id"])]
        assert await db.notifications.count_documents({"user_id": f"mgr_{tag}"}) == 0
        [delivery] = await _deliveries(db, ev["id"])
        assert delivery["state"] == N.EMAIL_ACCEPTED
    _scenario(check)


def test_the_inbox_row_is_keyed_by_its_stable_id():
    async def check(db, tag, sent):
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        key = N._delivery_key(ev["id"], f"mgr_{tag}", "inbox")
        row = await db.notifications.find_one({"_id": key})
        assert row and row["id"] == key
    _scenario(check)
