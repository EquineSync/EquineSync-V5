"""The digest and recap reach every adult a horse's record names as owner, whatever their account role (founder, 4 Nov
2026), and nobody newly reaches a minor or anyone whose age isn't known. Selected by the person, not the horse.

Real Mongo, private database.
"""
from datetime import datetime, timedelta, timezone

import owner_digest as D
from test_digest_log_rows import _scenario


def person(uid, role, **extra):
    return {"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role, "barn_id": "barn_d",
            "email_verified": True, "account_status": "active", "role_status": "active", **extra}


def horse(hid, uid, field="owner_id"):
    return {"id": hid, "barn_id": "barn_d", "name": hid.title(), field: [uid] if field.endswith("_ids") else uid}


def event(hid):
    return {"id": f"ev_{hid}", "barn_id": "barn_d", "subject_horse_ids": [hid], "category": "vet", "event_type": "task.completed",
            "occurred_at": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(), "payload_snapshot": {"title": "Shots"}}


async def seed(db):
    await db.users.insert_many([
        person("coach", "trainer", minor_status="adult"),         # an adult owner holding another role
        person("manager", "barn_manager"),                        # no age on record: an adult's legacy account
        person("co", "groom", minor_status="adult"),              # named only in a list field
        person("onlycoach", "trainer", minor_status="adult"),     # owns nothing
        person("teen", "rider", minor_status="minor_13_to_17"),
        person("child", "rider", minor_status="under_13"),
        person("norecord", "rider"),                              # a rider's login with no age: unknown, not adult
        person("gone", "trainer", minor_status="adult", account_status="closed"),
        person("paused", "trainer", minor_status="adult", role_status="suspended"),
        person("optout", "trainer", minor_status="adult"),
    ])
    pairs = [("h_coach", "coach", "owner_id"), ("h_mgr", "manager", "primary_owner_id"), ("h_co", "co", "secondary_owner_ids"),
             ("h_teen", "teen", "owner_id"), ("h_child", "child", "owner_user_ids"), ("h_none", "norecord", "owner_id"),
             ("h_gone", "gone", "owner_id"), ("h_paused", "paused", "owner_id"), ("h_out", "optout", "owner_id")]
    await db.horses.insert_many([horse(h, u, f) for h, u, f in pairs])
    await db.horses.update_one({"id": "h_coach"}, {"$set": {"trainer_id": "onlycoach"}})
    await db.task_events.insert_many([event(h) for h, _u, _f in pairs])
    await db.notification_preferences.insert_one({"user_id": "optout", "digest_enabled": False})


REACHED = {"coach@example.test", "manager@example.test", "co@example.test"}


def test_the_daily_pass_reaches_adult_owners_of_any_role_and_nobody_else():
    async def check(db, mailer, mails):
        await seed(db)
        await D.run_daily_digest_pass(db, mailer)
        assert {m["to"] for m in mails} == REACHED
    _scenario(check)


def test_the_weekly_recap_reaches_the_same_people():
    async def check(db, mailer, mails):
        await seed(db)
        await D.run_weekly_recap_pass(db, mailer)
        assert {m["to"] for m in mails} == REACHED
    _scenario(check)


def test_an_owner_found_on_a_record_gets_the_care_sections_not_updates_only():
    async def check(db, mailer, mails):
        await seed(db)
        await D.run_daily_digest_pass(db, mailer)
        body = next(m for m in mails if m["to"] == "coach@example.test")
        assert "H_Coach" in body["text"] or "H_coach" in body["text"]
    _scenario(check)


def test_selection_itself_keeps_out_minors_and_unknown_age():
    # Asserted on the selection, not the mail: the send path holds these people too, and would hide a gap here.
    async def check(db, mailer, mails):
        await seed(db)
        chosen = {p["id"] for p in await D._record_owners(db, set())}
        assert chosen == {"coach", "manager", "co", "optout"}   # the preference is the send's to honour
        assert {p["id"] for p in await D._record_owners(db, {"coach"})} == {"manager", "co", "optout"}
    _scenario(check)
