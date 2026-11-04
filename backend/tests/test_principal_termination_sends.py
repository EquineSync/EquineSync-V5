"""FF-04-R009: effective termination stops access-dependent sends.

An ended (deleted/disabled), suspended, pending or rejected principal is not
current: it is not a notification recipient, a held email is not released to
it, and account deletion ends its membership mirror at once. History keeps
its attribution. Motor-level tests use the configured MONGO_URL like the
quiet-hours dispatcher test.
"""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import motor.motor_asyncio
import pytest

from core.account_memberships import (
    MEMBERSHIP_COLLECTION,
    MEMBERSHIP_STATUS_ACTIVE,
    MEMBERSHIP_STATUS_ENDED,
    MEMBERSHIP_STATUS_PENDING_REVIEW,
    MEMBERSHIP_STATUS_REJECTED,
    MEMBERSHIP_STATUS_SUSPENDED,
    compatibility_membership_from_user,
    membership_status_for_user,
    principal_is_current,
)

STATUS_CASES = [
    ({}, MEMBERSHIP_STATUS_ACTIVE, True),
    ({"account_status": "active", "role_status": "active"}, MEMBERSHIP_STATUS_ACTIVE, True),
    ({"account_status": "deleted"}, MEMBERSHIP_STATUS_ENDED, False),
    ({"account_status": " Deleted "}, MEMBERSHIP_STATUS_ENDED, False),
    ({"account_status": "disabled"}, MEMBERSHIP_STATUS_ENDED, False),
    ({"status": "disabled"}, MEMBERSHIP_STATUS_ENDED, False),
    ({"status": "deleted"}, MEMBERSHIP_STATUS_ENDED, False),
    ({"disabled": True}, MEMBERSHIP_STATUS_ENDED, False),
    ({"disabled": True, "account_status": "suspended"}, MEMBERSHIP_STATUS_ENDED, False),
    ({"account_status": "deleted", "role_status": "pending_review"}, MEMBERSHIP_STATUS_ENDED, False),
    ({"account_status": "suspended"}, MEMBERSHIP_STATUS_SUSPENDED, False),
    ({"status": "suspended"}, MEMBERSHIP_STATUS_SUSPENDED, False),
    ({"role_status": "pending_review"}, MEMBERSHIP_STATUS_PENDING_REVIEW, False),
    ({"role_status": "rejected"}, MEMBERSHIP_STATUS_REJECTED, False),
    ({"disabled": False, "status": "active"}, MEMBERSHIP_STATUS_ACTIVE, True),
    ({"account_status": True}, MEMBERSHIP_STATUS_ACTIVE, True),
]


@pytest.mark.parametrize("fields,status,current", STATUS_CASES,
                         ids=[repr(case[0]) for case in STATUS_CASES])
def test_one_status_rule_for_membership_and_current_principal(fields, status, current):
    user = {"id": "u1", "role": "barn_manager", "barn_id": "b1", **fields}
    assert membership_status_for_user(user) == status
    assert principal_is_current(user) is current
    assert compatibility_membership_from_user(user, generated_at="t")["membership_status"] == status


def test_a_principal_without_an_id_is_never_current():
    assert principal_is_current({}) is False
    assert principal_is_current(None) is False
    assert principal_is_current({"id": "", "account_status": "active"}) is False


def _db():
    client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
    return client, client[os.environ.get("DB_NAME", "equinesync_test")]


TERMINATED = {"deleted": {"account_status": "deleted"}, "disabled": {"disabled": True},
              "suspended": {"account_status": "suspended"}, "pending": {"role_status": "pending_review"},
              "rejected": {"role_status": "rejected"}}


def test_notification_candidates_are_only_current_staff_and_owners():
    import notifications as N

    async def run():
        client, db = _db()
        tag = uuid.uuid4().hex[:8]
        barn = f"barn_r009_{tag}"
        users = [{"id": f"active_{tag}", "role": "barn_manager", "barn_id": barn, "account_status": "active"},
                 {"id": f"legacy_{tag}", "role": "admin", "barn_id": barn}]
        users += [{"id": f"staff_{name}_{tag}", "role": "admin", "barn_id": barn, **fields} for name, fields in TERMINATED.items()]
        users += [{"id": f"owner_{name}_{tag}", "role": "horse_owner", "barn_id": barn, **fields} for name, fields in TERMINATED.items()]
        users.append({"id": f"owner_active_{tag}", "role": "horse_owner", "barn_id": barn})
        horses = [{"id": f"h_{u['id']}", "barn_id": barn, "owner_id": u["id"]} for u in users if u["role"] == "horse_owner"]
        try:
            await db.users.insert_many([dict(u) for u in users])
            await db.horses.insert_many([dict(h) for h in horses])
            got = await N._candidate_recipients(db, {"barn_id": barn, "category": "medication",
                                                     "subject_horse_ids": [h["id"] for h in horses]})
            assert sorted(got) == sorted([f"active_{tag}", f"legacy_{tag}", f"owner_active_{tag}"])
        finally:
            await db.users.delete_many({"barn_id": barn})
            await db.horses.delete_many({"barn_id": barn})
            client.close()

    asyncio.run(run())


@pytest.mark.parametrize("termination", sorted(TERMINATED))
def test_held_email_is_not_released_to_a_principal_terminated_during_the_hold(termination):
    import notifications as N

    async def run():
        # Its own database: the in-process app's notification dispatcher drains the
        # shared one every few seconds and claimed this event between the two
        # passes (CI, 1 Nov 00:00:21Z), so the second pass found it claimed.
        client, shared = _db()
        tag = uuid.uuid4().hex[:8]
        db = client[f"{shared.name}_r009h_{tag}"]
        barn = f"barn_r009h_{tag}"
        kept, ended = f"kept_{tag}", f"ended_{tag}"
        tz = ZoneInfo("America/Chicago")
        now_local = datetime.now(timezone.utc).astimezone(tz)
        start = (now_local - timedelta(hours=1)).strftime("%H:%M")
        end = (now_local + timedelta(hours=1)).strftime("%H:%M")
        emails = []

        async def fake_email(_db, uid, _event, _mailer, to_email=None):
            if _event.get("id") == ev_id:  # the swap is process-wide: count only this test's event
                emails.append(uid)
        real = N._deliver_email
        N._deliver_email = fake_email
        try:
            await db.barn.insert_one({"id": barn, "timezone": "America/Chicago", "quiet_hours_enabled": True,
                                      "quiet_hours_start": start, "quiet_hours_end": end})
            for uid in (kept, ended):
                await db.users.insert_one({"id": uid, "barn_id": barn, "role": "barn_manager",
                                           "email": f"{uid}@example.test", "full_name": uid})
            ev_id = f"ev_{tag}"
            await db.task_events.insert_one({"id": ev_id, "tenant_id": "default", "barn_id": barn,
                "event_type": "task.skipped", "category": "medication",
                "occurred_at": datetime.now(timezone.utc).isoformat(),
                "payload_snapshot": {"title": "Evening bute", "priority": "standard"}})
            await N.drain_once(db)
            held = await db.task_events.find_one({"id": ev_id}, {"_id": 0})
            assert held.get("hold_until") and held.get("dispatched_at") is None and emails == []
            # Both were current when the inbox went out: that history stays.
            assert await db.notifications.count_documents({"event_id": ev_id}) == 2
            # The termination takes effect while the email is held.
            await db.users.update_one({"id": ended}, {"$set": TERMINATED[termination]})
            await db.task_events.update_one({"id": ev_id}, {"$set": {
                "hold_until": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}})
            await db.barn.update_one({"id": barn}, {"$set": {
                "quiet_hours_start": (now_local + timedelta(hours=2)).strftime("%H:%M"),
                "quiet_hours_end": (now_local + timedelta(hours=3)).strftime("%H:%M")}})
            await N.drain_once(db)
            released = await db.task_events.find_one({"id": ev_id}, {"_id": 0})
            assert released.get("dispatched_at") and "email" in released.get("dispatched_channels", [])
            assert emails == [kept]
            assert await db.notifications.count_documents({"event_id": ev_id, "user_id": ended}) == 1
        finally:
            N._deliver_email = real
            await db.barn.delete_one({"id": barn})
            await db.users.delete_many({"barn_id": barn})
            await db.task_events.delete_many({"barn_id": barn})
            await db.notifications.delete_many({"user_id": {"$in": [kept, ended]}})
            await client.drop_database(db.name)
            client.close()

    asyncio.run(run())


def test_account_deletion_ends_the_membership_mirror_at_once():
    from core.account_lifecycle import anonymize_and_deactivate_user

    async def run():
        client, db = _db()
        tag = uuid.uuid4().hex[:8]
        barn = f"barn_r009d_{tag}"
        uid = f"leaving_{tag}"
        user = {"id": uid, "barn_id": barn, "role": "groom", "email": f"{uid}@example.test",
                "full_name": "Leaving Groom", "account_status": "active"}
        other = f"staying_{tag}"
        try:
            await db.users.insert_one(dict(user))
            mirror = compatibility_membership_from_user(user, generated_at="before")
            # A second barn's invite-sourced row ends too; someone else's does not.
            invited = {"id": f"am_invite_{tag}", "user_id": uid, "barn_id": f"{barn}_2", "source": "invite",
                       "role": "groom", "membership_status": "active", "updated_at": "before"}
            unrelated = {"id": f"am_other_{tag}", "user_id": other, "barn_id": barn, "source": "users_mirror",
                         "role": "groom", "membership_status": "active", "updated_at": "before"}
            await db[MEMBERSHIP_COLLECTION].insert_many([dict(mirror), dict(invited), dict(unrelated)])
            await db.notifications.insert_one({"id": f"n_{tag}", "user_id": uid, "event_id": "earlier"})
            result = await anonymize_and_deactivate_user(db, user, performed_by={"id": "support"}, reason="request")
            rows = {row["id"]: row for row in await db[MEMBERSHIP_COLLECTION].find(
                {"user_id": {"$in": [uid, other]}}, {"_id": 0}).to_list(10)}
            row = rows[mirror["id"]]
            assert row["membership_status"] == MEMBERSHIP_STATUS_ENDED
            assert row["barn_id"] == barn and row["role"] == "groom"
            assert row["updated_at"] == result["deleted_at"]
            assert rows[invited["id"]]["membership_status"] == MEMBERSHIP_STATUS_ENDED
            assert rows[invited["id"]]["barn_id"] == f"{barn}_2"
            assert rows[unrelated["id"]]["membership_status"] == "active"
            assert rows[unrelated["id"]]["updated_at"] == "before"
            # Attribution remains: the earlier delivery record is untouched.
            assert await db.notifications.count_documents({"user_id": uid, "event_id": "earlier"}) == 1
        finally:
            await db.users.delete_one({"id": uid})
            await db[MEMBERSHIP_COLLECTION].delete_many({"user_id": {"$in": [uid, other]}})
            await db.notifications.delete_many({"user_id": uid})
            client.close()

    asyncio.run(run())


# ------------------------------------------------- guardian copies and stand-ins

def _minor_fixture(monkeypatch):
    from test_minor_delivery_recipient_rules import _capture, _seed
    from test_minor_messaging_rules import _db
    _capture(monkeypatch)
    return _seed(_db())


def _guardian_resolve(db, ids):
    from core import minor_communication as mc
    result = asyncio.run(mc.resolve_delivery_recipients(
        db, channel="email", recipient_user_ids=ids, source={"kind": "message", "id": "m-r009"}))
    return [(d["user_id"], d["as"]) for d in result["deliveries"]], {h["user_id"]: h["reason"] for h in result["held"]}


@pytest.mark.parametrize("termination", sorted(TERMINATED))
def test_a_terminated_guardian_is_not_copied_and_the_teen_is_held(monkeypatch, termination):
    db = _minor_fixture(monkeypatch)
    delivered, held = _guardian_resolve(db, ["teen-1"])
    assert delivered == [("aunt-1", "guardian_copy"), ("teen-1", "recipient")] and held == {}
    next(u for u in db.users.rows if u["id"] == "aunt-1").update(TERMINATED[termination])
    delivered, held = _guardian_resolve(db, ["teen-1"])
    assert delivered == [] and held == {"teen-1": "held_guardian_undeliverable"}


def test_a_terminated_guardian_no_longer_stands_in_for_a_young_child(monkeypatch):
    db = _minor_fixture(monkeypatch)
    assert _guardian_resolve(db, ["kid-1"])[0] == [("mom-1", "guardian_in_place"), ("dad-1", "guardian_in_place")]
    next(u for u in db.users.rows if u["id"] == "dad-1").update(TERMINATED["deleted"])
    delivered, held = _guardian_resolve(db, ["kid-1"])
    assert delivered == [("mom-1", "guardian_in_place")]
    assert held == {"kid-1": "held_minor_rule"}


# ---------------------------------------------------- sign-in after termination

@pytest.mark.parametrize("fields", [{"account_status": "deleted"}, {"account_status": "disabled"},
                                    {"disabled": True}, {"account_status": "suspended"}],
                         ids=["deleted", "disabled-status", "disabled-flag", "suspended"])
def test_an_unexpired_token_ends_with_the_account(client, isolated_app_database, fields):
    from core.auth import create_token
    db = isolated_app_database
    db.users.insert_one({"id": "r009-owner", "email": "r009@example.test", "full_name": "Owner", "role": "horse_owner",
                         "barn_id": "barn-r009", "email_verified": True, "account_status": "active", "role_status": "active"})
    headers = {"Authorization": "Bearer " + create_token("r009-owner", "horse_owner", "barn-r009")}
    assert client.get("/api/messages", headers=headers).status_code == 200
    db.users.update_one({"id": "r009-owner"}, {"$set": fields})
    ended = client.get("/api/messages", headers=headers)
    assert ended.status_code == 401 and ended.json()["detail"] == "Session unavailable"


# ------------------------------------------------------- recurring owner digests

class _DigestRows:
    def __init__(self, rows):
        self.rows = rows

    def find(self, query, projection=None):
        rows = [dict(r) for r in self.rows if all(r.get(k) == v for k, v in query.items())]

        class _Cursor:
            async def to_list(self, length):
                return rows[:length]
        return _Cursor()

    async def find_one(self, query, projection=None):
        return None


@pytest.mark.parametrize("weekly", [False, True], ids=["daily", "weekly"])
def test_recurring_digests_reach_only_current_owners(monkeypatch, weekly):
    import owner_digest as od
    owners = [{"id": "owner-current", "role": "horse_owner"},
              {"id": "owner-legacy", "role": "horse_owner", "account_status": "active"}]
    owners += [{"id": "owner-" + name, "role": "horse_owner", **fields} for name, fields in TERMINATED.items()]
    db = type("DigestDB", (), {"users": _DigestRows(owners), "horses": _DigestRows([]), "notification_preferences": _DigestRows([])})()
    sent = []

    async def not_yet(*args, **kwargs):
        return False

    async def send(_db, _mailer, owner_id, **kwargs):
        sent.append(owner_id)
        return {"sent": True}
    if weekly:
        monkeypatch.setattr(od, "already_sent_this_week", not_yet)
        monkeypatch.setattr(od, "send_weekly_recap_to_owner", send)
        result = asyncio.run(od.run_weekly_recap_pass(db, None))
    else:
        monkeypatch.setattr(od, "already_sent_today", not_yet)
        monkeypatch.setattr(od, "send_digest_to_owner", send)
        result = asyncio.run(od.run_daily_digest_pass(db, None))
    assert sent == ["owner-current", "owner-legacy"] and result["sent"] == 2
