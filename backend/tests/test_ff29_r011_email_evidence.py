"""FF-29-R011 PR 1 (``email_delivery_evidence`` with ``dispatch_ledger``): an email's evidenced delivery is kept apart
from the email service accepting it, and no channel's success hides another's failure or a missing guardian route.

"Track independently in-app creation, email/provider acceptance, evidenced delivery and human read/ack. A successful
channel never erases another permanent failure or missing guardian route." (the lead, #1701 8128195844)

Signed raw HTTP into routes/notification_email_webhook.py, the dispatcher's own email step
(notifications._ledgered_email) with a stub mailer, and the barn's ledger read (GET /api/notifications/deliveries),
over a private real MongoDB database. No email service is called.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import time
import uuid

import httpx
import pytest
from fastapi import FastAPI

import notifications as N
from core import notification_email_evidence as evidence
from core.mongo import mongo_client_kwargs
from routes.notification_email_webhook import build_router as webhook_router

SECRET_BYTES = b"only-a-synthetic-notification-webhook-key"
SECRET = "whsec_" + base64.b64encode(SECRET_BYTES).decode()
HOOK = "/api/webhook/resend-notification-delivery"
BARN = "barn-r011"
MANAGER = {"id": "mgr-r011", "role": "barn_manager", "barn_id": BARN}
OWNER = {"id": "own-r011", "role": "horse_owner", "barn_id": BARN}
ADDRESS = "owner.r011@example.invalid"


def signed(payload, identifier="evt-1"):
    raw = json.dumps(payload).encode()
    stamp = str(int(time.time()))
    digest = base64.b64encode(hmac.new(SECRET_BYTES, identifier.encode() + b"." + stamp.encode() + b"." + raw,
                                       hashlib.sha256).digest()).decode()
    return raw, {"svix-id": identifier, "svix-timestamp": stamp, "svix-signature": "v1," + digest,
                 "content-type": "application/json"}


def event(kind="email.delivered", email_id="msg-1", to=(ADDRESS,), at="2026-12-27T19:00:00Z"):
    return {"type": kind, "created_at": at, "data": {"email_id": email_id, "to": list(to), "subject": "private"}}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger,email_delivery_evidence")
    monkeypatch.setenv("RESEND_NOTIFICATION_WEBHOOK_SECRET", SECRET)


@pytest.fixture
def world(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_ff29_r011_" + uuid.uuid4().hex]
            acting = {"user": MANAGER}
            try:
                await db.users.insert_many([{"id": OWNER["id"], "role": "horse_owner", "barn_id": BARN,
                                             "account_status": "active", "email": ADDRESS, "full_name": "Owner"},
                                            {"id": MANAGER["id"], "role": "barn_manager", "barn_id": BARN,
                                             "account_status": "active"}])
                await db.horses.insert_one({"id": "h1", "barn_id": BARN, "name": "Comet", "owner_id": OWNER["id"]})
                app = FastAPI()
                app.include_router(webhook_router(db), prefix="/api")
                app.include_router(N.build_router(db, lambda: acting["user"], include_sms_webhooks=False),
                                   prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    await scenario(db, api)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def send(db, event_id="ev-1", user_id=OWNER["id"], answer=None):
    """The dispatcher's email step for one ledger delivery, the mailer stubbed to answer ``answer``."""
    async def mailer(**kwargs):
        return answer if answer is not None else {"status": "sent", "id": "msg-1"}
    await db.task_events.update_one({"id": event_id}, {"$setOnInsert": {
        "id": event_id, "event_type": "task.completed", "category": "feed", "barn_id": BARN,
        "subject_horse_ids": ["h1"], "occurred_at": "2026-12-27T18:00:00+00:00", "recipient_count": 1,
        "dispatched_at": "2026-12-27T18:00:30+00:00", "dispatched_channels": ["in_app", "email"],
        "payload_snapshot": {"title": "Fed", "priority": "routine"}}}, upsert=True)
    return await N._ledgered_email(db, {"id": event_id, "event_type": "task.completed", "category": "feed",
                                        "payload_snapshot": {"title": "Fed"}},
                                   {"user_id": user_id, "address": ADDRESS, "kind": "recipient"}, {"send": mailer})


async def hook(api, payload, identifier="evt-1"):
    raw, headers = signed(payload, identifier)
    return await api.post(HOOK, content=raw, headers=headers)


async def ledger(api):
    r = await api.get("/api/notifications/deliveries")
    assert r.status_code == 200, r.text
    return {e["id"]: e for e in r.json()["events"]}


def row_key(event_id="ev-1", user_id=OWNER["id"]):
    return N._delivery_key(event_id, user_id, "email")


def test_an_accepted_email_keeps_its_message_id_and_address_digest_never_the_address(on, world):
    async def scenario(db, api):
        assert await send(db) == "accepted"
        row = await db[N.DELIVERY_COLLECTION].find_one({"_id": row_key()})
        assert row["state"] == "accepted" and row.get("provider_message_id") == "msg-1"
        assert row.get("recipient_digest") == hashlib.sha256(ADDRESS.casefold().encode()).hexdigest()
        assert ADDRESS not in json.dumps(row, default=str)
        mapped = await db[evidence.MESSAGES].find_one({"_id": "msg-1"}) or {}
        assert mapped.get("delivery_key") == row_key() and ADDRESS not in json.dumps(mapped, default=str)
    world(scenario)


def test_a_signed_delivery_event_records_delivered_and_acceptance_stays_as_it_was(on, world):
    async def scenario(db, api):
        await send(db)
        r = await hook(api, event())
        assert r.status_code == 200 and r.json()["status"] == "recorded", r.text
        row = await db[N.DELIVERY_COLLECTION].find_one({"_id": row_key()})
        assert row["state"] == "accepted" and row["evidence_delivered_at"] == "2026-12-27T19:00:00+00:00"
        email = (await ledger(api))["ev-1"]["email"]
        assert email["states"] == {"accepted": 1}
        assert email["evidence"] == {"delivered": 1, "bounced": 0, "conflicting": 0, "none": 0}
    world(scenario)


def test_an_in_app_read_beside_an_email_with_no_evidence_never_reads_as_delivered(on, world):
    async def scenario(db, api):
        await send(db)
        await db.notifications.insert_one({"id": "n1", "event_id": "ev-1", "user_id": OWNER["id"],
                                           "read_at": "2026-12-27T18:05:00+00:00"})
        item = (await ledger(api))["ev-1"]
        assert (item["in_app"]["created"], item["in_app"]["read"]) == (1, 1)
        assert item["email"]["states"] == {"accepted": 1}
        assert item["email"]["evidence"] == {"delivered": 0, "bounced": 0, "conflicting": 0, "none": 1}
    world(scenario)


def test_a_bounce_stays_a_bounce_after_the_events_in_app_notice_is_read(on, world):
    async def scenario(db, api):
        await send(db)
        assert (await hook(api, event("email.bounced"))).json()["status"] == "recorded"
        await db.notifications.insert_one({"id": "n1", "event_id": "ev-1", "user_id": OWNER["id"],
                                           "read_at": "2026-12-27T19:30:00+00:00"})
        assert (await hook(api, event("email.delivered", at="2026-12-27T19:31:00Z"), "evt-2")).json()["status"] \
            == "recorded"
        item = (await ledger(api))["ev-1"]
        assert item["in_app"]["read"] == 1
        # A later delivery event never erases the bounce: the row reads conflicting, not delivered.
        assert item["email"]["evidence"] == {"delivered": 0, "bounced": 0, "conflicting": 1, "none": 0}
    world(scenario)


def test_a_notice_no_guardian_could_receive_stays_its_own_line_beside_a_delivered_email(on, world):
    async def scenario(db, api):
        await send(db)
        await hook(api, event())
        await db[N.DELIVERY_COLLECTION].insert_one({
            "_id": "ev-1:kid-1:inbox", "event_id": "ev-1", "user_id": "kid-1", "channel": "inbox", "state": "held",
            "reason": "held_guardian_undeliverable", "created_at": "2026-12-27T18:00:00+00:00"})
        item = (await ledger(api))["ev-1"]
        assert item["in_app"]["held"] == 1
        assert item["email"]["evidence"]["delivered"] == 1 and item["email"]["states"] == {"accepted": 1}
    world(scenario)


def test_a_replayed_event_records_nothing_again(on, world):
    async def scenario(db, api):
        await send(db)
        assert (await hook(api, event())).json()["status"] == "recorded"
        assert (await hook(api, event(at="2026-12-28T01:00:00Z"))).json()["status"] == "replayed"
        # Another event saying the same thing, later, under its own id, never moves the first one's time.
        assert (await hook(api, event(at="2026-12-28T02:00:00Z"), "evt-2")).json()["status"] == "not_recorded"
        row = await db[N.DELIVERY_COLLECTION].find_one({"_id": row_key()})
        assert row["evidence_delivered_at"] == "2026-12-27T19:00:00+00:00"
    world(scenario)


@pytest.mark.parametrize("payload,status", [
    (event(email_id="msg-other"), "unmatched"),
    (event(to=("someone.else@example.invalid",)), "recipient_mismatch"),
    (event(to=(ADDRESS, "second@example.invalid")), "recipient_mismatch"),
], ids=["another-message", "another-address", "two-recipients"])
def test_an_event_that_does_not_match_the_row_exactly_records_no_evidence(on, world, payload, status):
    async def scenario(db, api):
        await send(db)
        assert (await hook(api, payload)).json()["status"] == status
        row = await db[N.DELIVERY_COLLECTION].find_one({"_id": row_key()})
        assert "evidence_delivered_at" not in row and "evidence_bounced_at" not in row
    world(scenario)


def test_an_email_the_service_did_not_accept_never_gets_evidence(on, world):
    async def scenario(db, api):
        assert await send(db, answer={"status": "error", "id": "msg-1"}) == "failed"
        assert await db[evidence.MESSAGES].count_documents({}) == 0
        assert (await hook(api, event())).json()["status"] == "unmatched"
        email = (await ledger(api))["ev-1"]["email"]
        assert email["states"] == {"failed": 1}
        assert email["evidence"] == {"delivered": 0, "bounced": 0, "conflicting": 0, "none": 0}   # only accepted counts
    world(scenario)


def test_one_message_id_for_two_rows_is_held_and_never_recorded(on, world):
    async def scenario(db, api):
        await send(db, "ev-1")
        await send(db, "ev-2")   # the stub answers the same message id again
        assert (await db[evidence.MESSAGES].find_one({"_id": "msg-1"}) or {}).get("correlation_held") is True
        assert (await hook(api, event())).json()["status"] == "unmatched"
        for event_id in ("ev-1", "ev-2"):
            row = await db[N.DELIVERY_COLLECTION].find_one({"_id": row_key(event_id)})
            assert "evidence_delivered_at" not in row
    world(scenario)


@pytest.mark.parametrize("case", ["bad-signature", "missing-secret", "bad-secret"])
def test_a_webhook_that_cannot_be_verified_writes_nothing(on, world, monkeypatch, case):
    async def scenario(db, api):
        await send(db)
        raw, headers = signed(event())
        expected = 400
        if case == "bad-signature":
            headers["svix-signature"] = "v1,wrong"
        if case == "missing-secret":
            monkeypatch.delenv("RESEND_NOTIFICATION_WEBHOOK_SECRET")
            expected = 503
        if case == "bad-secret":
            monkeypatch.setenv("RESEND_NOTIFICATION_WEBHOOK_SECRET", "whsec_!")
            expected = 503
        r = await api.post(HOOK, content=raw, headers=headers)
        assert r.status_code == expected, r.text
        assert await db[evidence.EVENTS].count_documents({}) == 0
        row = await db[N.DELIVERY_COLLECTION].find_one({"_id": row_key()})
        assert "evidence_delivered_at" not in row
    world(scenario)


@pytest.mark.parametrize("features", ["", "dispatch_ledger", "email_delivery_evidence"])
def test_switched_off_the_webhook_is_not_there_and_nothing_changes(world, monkeypatch, features):
    monkeypatch.setenv("COMMS_FEATURES", features)
    monkeypatch.setenv("RESEND_NOTIFICATION_WEBHOOK_SECRET", SECRET)

    async def scenario(db, api):
        if features == "dispatch_ledger":
            assert await send(db) == "accepted"
            row = await db[N.DELIVERY_COLLECTION].find_one({"_id": row_key()})
            assert "provider_message_id" not in row and "recipient_digest" not in row
            assert "evidence" not in (await ledger(api))["ev-1"]["email"]
        assert (await hook(api, event())).status_code == 404
        assert await db[evidence.EVENTS].count_documents({}) == 0
        assert await db[evidence.MESSAGES].count_documents({}) == 0
    world(scenario)
