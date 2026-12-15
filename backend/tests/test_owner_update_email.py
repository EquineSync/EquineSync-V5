"""FF-29-R009 (founder answer QR-029): a routine published owner update is
emailed one by one only to readers who chose "each update", never before
they chose it, never to anyone who cannot read the update in the app, and
"off" or "daily" chosen before dispatch sends no individual email.

Real Mongo, private database, in process, behind
COMMS_FEATURES=owner_update_email with dispatch_ledger.
"""
import asyncio
import os
import uuid
from datetime import datetime, timezone

import httpx
import motor.motor_asyncio
import pytest
from fastapi import FastAPI

import notifications as N
from core import owner_update_email as oue

ON = "dispatch_ledger,owner_update_email"

async def _as_reviewed(api, update_id, verb):
    """FF-11-R005: publish or approve exactly as the publication preview showed it."""
    import uuid as _uuid
    shown = await api.get(f"/api/owner-updates/{update_id}/publication-preview")
    assert shown.status_code == 200, shown.text
    shown = shown.json()
    return await api.post(f"/api/owner-updates/{update_id}/{verb}", json={
        "request_id": _uuid.uuid4().hex, "reviewed_version": shown["reviewed_version"], "body": shown["body"],
        "audience_user_ids": shown["audience_user_ids"]})



def _scenario(callback):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        tag = uuid.uuid4().hex[:8]
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_oue_{tag}"]
        barn = "barn-a"
        people = {
            "mgr": {"role": "barn_manager"}, "own1": {"role": "horse_owner"}, "lease1": {"role": "horse_owner"},
            "own2": {"role": "horse_owner"}, "groom": {"role": "groom"}, "admin2": {"role": "admin"},
        }
        for uid, extra in people.items():
            await db.users.insert_one({"id": uid, "barn_id": barn, "email": f"{uid}@example.com", "full_name": uid.title(), **extra})
        await db.horses.insert_many([
            {"id": "h1", "barn_id": barn, "name": "Halo", "owner_id": "own1", "lessee_user_ids": ["lease1"]},
            {"id": "h2", "barn_id": barn, "name": "Mercury", "owner_id": "own2"},
        ])
        # FF-07-R004: a listed lessee holds an active lease; the audience reads the lease.
        await db.horse_access_grants.insert_one({"id": "lease-h1", "horse_id": "h1", "barn_id": barn, "grant_type": "lessee",
                                                 "grantee_user_id": "lease1", "status": "active", "ends_at": None})
        sent = []

        async def fake_email(_db, uid, event, _mailer, to_email=None):
            sent.append((uid, event["payload_snapshot"].get("owner_update_id")))
            return "accepted"
        real = N._deliver_email
        N._deliver_email = fake_email
        acting = {"user": None}

        async def list_collection(coll, query=None, sort_field=None, limit=500):
            return await db[coll].find(query or {}, {"_id": 0}).sort(sort_field or "created_at", -1).to_list(limit)
        from routes.owner_updates import build_router as build_updates
        from routes.horse_ledger import build_router as build_ledger
        app = FastAPI()
        app.include_router(build_ledger(db=db, get_current_user=lambda: acting["user"]), prefix="/api")
        app.include_router(build_updates(db=db, get_current_user=lambda: acting["user"], list_collection=list_collection,
                                         clean=lambda d: {k: v for k, v in d.items() if k != "_id"},
                                         new_id=lambda: uuid.uuid4().hex), prefix="/api")
        app.include_router(N.build_router(db, lambda: acting["user"], include_sms_webhooks=False), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                def as_(uid):
                    acting["user"] = {"id": uid, "barn_id": barn, **people[uid]}
                    return api
                await callback(db, as_, sent)
        finally:
            N._deliver_email = real
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


async def _publish(as_, horse="h1", **extra):
    api = as_("mgr")
    made = await api.post("/api/owner-updates", json={"horse_id": horse, "body": "Halo had a good session.", **extra})
    assert made.status_code in (200, 201), made.text
    uid = made.json()["id"]
    r = await _as_reviewed(api, uid, "publish")
    assert r.status_code == 200, r.text
    return uid


async def _choose(as_, who, cadence):
    r = await as_(who).put("/api/notifications/owner-update-email", json={"cadence": cadence})
    assert r.status_code == 200, r.text
    return r.json()


def test_only_readers_who_chose_each_update_get_an_email(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        await _choose(as_, "own2", "each")          # owns another horse: not a reader of this update
        update = await _publish(as_)
        event = await db.task_events.find_one({"id": oue.event_id(update)}, {"_id": 0})
        assert event["recipient_user_ids"] == ["lease1", "own1"]
        await N.drain_once(db)
        assert sent == [("own1", update)]           # lease1 is on the default, daily
        await N.drain_once(db)
        assert sent == [("own1", update)]
    _scenario(check)


def test_switching_to_each_never_replays_earlier_updates(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        earlier = await _publish(as_)
        await _choose(as_, "own1", "each")
        await N.drain_once(db)
        assert sent == []
        later = await _publish(as_)
        await N.drain_once(db)
        assert sent == [("own1", later)] and earlier != later
    _scenario(check)


def test_choosing_off_or_daily_before_dispatch_stops_the_individual_email(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        await _choose(as_, "lease1", "each")
        await _publish(as_)
        await _choose(as_, "own1", "off")
        await _choose(as_, "lease1", "daily")
        await N.drain_once(db)
        assert sent == []
    _scenario(check)


def test_drafts_internal_notes_and_unreadable_updates_email_no_one(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        made = await as_("mgr").post("/api/owner-updates", json={"horse_id": "h1", "body": "Draft only."})
        await _publish(as_, visibility="internal")
        assert await db.task_events.count_documents({"event_type": oue.EVENT_TYPE}) == 0
        assert made.status_code in (200, 201)
        await db.users.update_one({"id": "own1"}, {"$set": {"account_status": "suspended"}})
        update = await _publish(as_)
        event = await db.task_events.find_one({"id": oue.event_id(update)}, {"_id": 0})
        assert event["recipient_user_ids"] == ["lease1"]
        await N.drain_once(db)
        assert sent == []
    _scenario(check)


def test_a_repeated_emit_adds_no_second_event_or_email(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        update = await _publish(as_)
        doc = await db.owner_updates.find_one({"id": update}, {"_id": 0})
        await oue.emit_care_update(db, doc, "mgr")
        assert await db.task_events.count_documents({"event_type": oue.EVENT_TYPE}) == 1
        await N.drain_once(db)
        assert sent == [("own1", update)]
    _scenario(check)


def test_the_choice_records_when_it_changed_and_rejects_anything_else(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        first = (await as_("own1").get("/api/notifications/owner-update-email")).json()
        assert first == {"cadence": "daily", "changed_at": None, "options": ["daily", "each", "off"],
                         "daily_digest_available": True}
        chosen = await _choose(as_, "own1", "each")
        assert chosen["cadence"] == "each" and chosen["changed_at"]
        again = await _choose(as_, "own1", "each")
        assert again["changed_at"] == chosen["changed_at"]   # an unchanged choice keeps its moment
        assert (await as_("own1").put("/api/notifications/owner-update-email", json={"cadence": "weekly"})).status_code == 422
    _scenario(check)


def test_switched_off_nothing_is_emitted_and_the_choice_is_absent(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger")

    async def check(db, as_, sent):
        assert (await as_("own1").get("/api/notifications/owner-update-email")).status_code == 404
        assert (await as_("own1").put("/api/notifications/owner-update-email", json={"cadence": "each"})).status_code == 404
        await db.notification_preferences.insert_one({"user_id": "own1", "owner_update_email": "each"})
        await _publish(as_)
        assert await db.task_events.count_documents({"event_type": oue.EVENT_TYPE}) == 0
        await N.drain_once(db)
        assert sent == []
    _scenario(check)


def test_an_event_already_queued_sends_nothing_once_switched_off(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        await _publish(as_)
        monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger")
        await N.drain_once(db)
        assert sent == []
    _scenario(check)


def test_care_events_keep_their_own_email_rules(monkeypatch):
    """A routine owner-update choice never changes other event emails."""
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "off")
        ev = {"id": f"ev_{uuid.uuid4().hex[:8]}", "tenant_id": "default", "barn_id": "barn-a",
              "event_type": "task.skipped", "category": "medication", "subject_horse_ids": ["h1"],
              "occurred_at": datetime.now(timezone.utc).isoformat(),
              "payload_snapshot": {"title": "Evening bute", "priority": "critical"}}
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        assert ("own1", None) in sent
    _scenario(check)


def test_an_update_approved_after_review_is_emailed_too(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        api = as_("mgr")
        made = (await api.post("/api/owner-updates", json={"horse_id": "h1", "body": "Reviewed note."})).json()
        assert (await api.post(f"/api/owner-updates/{made['id']}/submit")).status_code == 200
        approved = await _as_reviewed(as_("admin2"), made['id'], "approve")  # a different approver
        assert approved.status_code == 200, approved.text
        await N.drain_once(db)
        assert sent == [("own1", made["id"])]
    _scenario(check)


def test_only_horse_owners_of_this_barn_named_on_the_horse_are_readers(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await db.users.insert_one({"id": "far1", "barn_id": "barn-b", "role": "horse_owner", "email": "far1@example.com"})
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["groom", "far1"]}})
        update = await _publish(as_)
        event = await db.task_events.find_one({"id": oue.event_id(update)}, {"_id": 0})
        assert event["recipient_user_ids"] == ["lease1", "own1"]
    _scenario(check)


def test_without_the_dispatch_ledger_the_feature_stays_off(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "owner_update_email")

    async def check(db, as_, sent):
        assert (await as_("own1").get("/api/notifications/owner-update-email")).status_code == 404
        await _publish(as_)
        assert await db.task_events.count_documents({"event_type": oue.EVENT_TYPE}) == 0
    _scenario(check)


def test_an_account_ended_after_publishing_gets_no_email(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        await _publish(as_)
        await db.users.update_one({"id": "own1"}, {"$set": {"account_status": "deleted"}})
        await N.drain_once(db)
        assert sent == []
    _scenario(check)



# Review findings (28 Oct): the audience is recomputed when the email goes
# out, readers by membership count, only routine kinds are governed, every
# publish path emits, and the minor rules apply in full.

def test_an_update_archived_before_its_email_goes_out_reaches_no_one(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        update = await _publish(as_)
        await db.owner_updates.update_one({"id": update}, {"$set": {"status": "archived", "archived_at": "2026-10-28T01:00:00+00:00"}})
        await N.drain_once(db)
        assert sent == []
    _scenario(check)


def test_an_owner_no_longer_on_the_horse_gets_no_email(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        await _choose(as_, "lease1", "each")
        update = await _publish(as_)
        await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "own2"}})
        await N.drain_once(db)
        assert sent == [("lease1", update)]
    _scenario(check)


def test_an_owner_of_this_barn_by_membership_or_a_legacy_primary_owner_is_a_reader(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await db.users.insert_one({"id": "multi1", "barn_id": "barn-z", "role": "trainer", "email": "multi1@example.com"})
        await db.account_memberships.insert_many([
            {"id": "m-multi1", "user_id": "multi1", "barn_id": "barn-a", "role": "horse_owner",
             "membership_status": "active", "account_type": "facility"},
            # A home-barn mirror row never makes someone a reader of another barn.
            {"id": "m-mirror", "user_id": "mirror1", "barn_id": "barn-a", "role": "horse_owner",
             "membership_status": "active", "account_type": "facility", "source": "users_mirror"}])
        await db.users.insert_one({"id": "mirror1", "barn_id": "barn-z", "role": "horse_owner", "email": "mirror1@example.com"})
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["multi1", "mirror1"]}})
        update = await _publish(as_)
        readers = (await db.task_events.find_one({"id": oue.event_id(update)}))["recipient_user_ids"]
        assert "multi1" in readers and "mirror1" not in readers
        legacy = {"id": "u-1", "horse_id": "hp", "barn_id": "primary", "status": "published", "visibility": "owner_facing", "kind": "routine",
                  "audience_user_ids": ["old1"]}   # FF-11-R005, FF11-1: published to them
        await db.users.insert_one({"id": "old1", "role": "horse_owner", "email": "old1@example.com"})   # no barn_id
        await db.horses.insert_one({"id": "hp", "barn_id": "primary", "name": "Old", "owner_id": "old1"})
        assert await oue.care_update_audience(db, legacy) == ["old1"]
    _scenario(check)


@pytest.mark.parametrize("extra", [{"kind": "incident"}, {"kind": "billing"}], ids=["incident", "billing"])
def test_incident_and_billing_updates_are_not_governed_by_the_routine_choice(monkeypatch, extra):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        await _publish(as_, **extra)
        assert await db.task_events.count_documents({"event_type": oue.EVENT_TYPE}) == 0
    _scenario(check)


def test_a_sensitive_update_approved_after_review_is_not_treated_as_routine():
    assert oue.is_routine({"kind": "routine"}) and not oue.is_routine({"kind": "routine", "sensitive": True})


def test_a_care_plan_change_that_tells_the_owner_is_emailed_too(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        await db.horse_care_profiles.insert_one({"id": "hcp_1", "horse_id": "h1", "barn_id": "barn-a", "feeding": {"grain_feed_type": "Senior"}})
        change = {"sections": {"feeding": {"grain_feed_type": "Senior low-starch"}}, "reason": "Vet advised"}
        shown = (await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes/owner-preview", json=change)).json()
        r = await as_("mgr").post("/api/horse-ledger/h1/care-plan-changes", json={   # FF-11-R005: as the preview showed
            **change, "notify_owner": True, "owner_copy": shown["body"], "owner_reviewed_version": shown["reviewed_version"],
            "owner_audience_user_ids": shown["audience_user_ids"]})
        assert r.status_code == 200, r.text
        await N.drain_once(db)
        assert sent == [("own1", r.json()["owner_update_id"])]
    _scenario(check)


def test_the_email_uses_its_own_template_so_the_minor_rules_apply_in_full(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        from core import minor_communication
        seen = []
        real = minor_communication.resolve_delivery_recipients

        async def spy(*args, **kwargs):
            seen.append(kwargs.get("template"))
            return await real(*args, **kwargs)
        monkeypatch.setattr(minor_communication, "resolve_delivery_recipients", spy)
        await _choose(as_, "own1", "each")
        update = await _publish(as_)
        await N.drain_once(db)
        assert seen == ["owner_update_notice"] == [oue.EMAIL_TEMPLATE]
        assert oue.EMAIL_TEMPLATE not in minor_communication.NOTICE_TEMPLATE_ALLOWLIST
        event = await db.task_events.find_one({"id": oue.event_id(update)})
        assert event["tenant_id"] == oue.TENANT          # kept off the staff horse timeline
    _scenario(check)


def test_a_choice_without_its_moment_never_replays():
    assert not oue.wants_each_email({"owner_update_email": "each"}, {"occurred_at": "2026-10-28T00:00:00+00:00"})
    assert oue.wants_each_email({"owner_update_email": "each", "owner_update_email_changed_at": "2026-10-27T23:00:00Z"},
                                {"occurred_at": "2026-10-28T00:00:00+00:00"})


def test_an_owner_who_chose_daily_before_the_update_gets_no_individual_email(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, as_, sent):
        await _choose(as_, "own1", "each")
        await _choose(as_, "own1", "daily")          # an explicit, earlier choice of daily
        await _publish(as_)
        await N.drain_once(db)
        assert sent == []
    _scenario(check)
