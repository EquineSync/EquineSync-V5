"""The digest and recap reach every adult a horse's record names as owner, whatever their account role (founder, 4 Nov
2026), and nobody newly reaches a minor, or a rider's login or working student with no age on record. Another role with no
age counts as an adult (founder C26). Selected by the person, not the horse.

Real Mongo, private database.
"""
from datetime import datetime, timedelta, timezone

import pytest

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
        person("student", "working_student"),                     # often a minor, so no age means held
        person("grown", "working_student", minor_status="adult"),  # an adult on record is an adult
        person("gone", "trainer", minor_status="adult", account_status="closed"),
        person("paused", "trainer", minor_status="adult", role_status="suspended"),
        person("optout", "trainer", minor_status="adult"),
        person("noemail", "trainer", minor_status="adult"),       # turned all email off, and the digest is email
        person("ownernoemail", "horse_owner", minor_status="adult"),
    ])
    pairs = [("h_coach", "coach", "owner_id"), ("h_mgr", "manager", "primary_owner_id"), ("h_co", "co", "secondary_owner_ids"),
             ("h_teen", "teen", "owner_id"), ("h_child", "child", "owner_user_ids"), ("h_none", "norecord", "owner_id"),
             ("h_gone", "gone", "owner_id"), ("h_paused", "paused", "owner_id"), ("h_out", "optout", "owner_id"),
             ("h_student", "student", "owner_id"), ("h_grown", "grown", "owner_id"), ("h_noemail", "noemail", "owner_id"),
             ("h_ownernoemail", "ownernoemail", "owner_id")]
    await db.horses.insert_many([horse(h, u, f) for h, u, f in pairs])
    await db.horses.update_one({"id": "h_coach"}, {"$set": {"trainer_id": "onlycoach"}})
    await db.task_events.insert_many([event(h) for h, _u, _f in pairs])
    await db.notification_preferences.insert_one({"user_id": "optout", "digest_enabled": False})
    await db.notification_preferences.insert_many([{"user_id": "noemail", "email_enabled": False},
                                                   {"user_id": "ownernoemail", "email_enabled": False}])


REACHED = {"coach@example.test", "manager@example.test", "co@example.test", "grown@example.test"}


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


def test_a_membership_reader_who_owns_on_a_record_gets_the_care_sections_once(monkeypatch):
    # Someone in the updates-only group who is also an adult owner gets the full digest, and only one.
    monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger,owner_update_email")

    async def check(db, mailer, mails):
        await seed(db)
        await db.account_memberships.insert_one({"id": "m_coach", "user_id": "coach", "barn_id": "barn_d", "account_id": "barn_d",
                                                 "account_type": "facility", "role": "horse_owner", "membership_status": "active"})
        await D.run_daily_digest_pass(db, mailer)
        to_coach = [m for m in mails if m["to"] == "coach@example.test"]
        assert len(to_coach) == 1 and "H_Coach" in to_coach[0]["text"]
    _scenario(check)


def test_a_failure_in_this_selection_costs_nobody_else_their_digest(monkeypatch):
    async def broken(*_a, **_k):
        raise RuntimeError("the age read failed")
    monkeypatch.setattr("core.leasee_grants.known_minor", broken)

    async def check(db, mailer, mails):
        await seed(db)
        await db.horses.insert_one({"id": "h_own1", "barn_id": "barn-a", "name": "Own", "owner_id": "own1"})
        await db.task_events.insert_one({**event("h_own1"), "id": "ev_own1", "barn_id": "barn-a"})
        await D.run_daily_digest_pass(db, mailer)
        assert {m["to"] for m in mails} == {"own1@example.com"}   # fails closed: unconfirmed people stay out
    _scenario(check)


@pytest.mark.parametrize("role,age,chosen", [
    ("trainer", {"minor_status": ""}, True), ("trainer", {"minor_status": None}, True),   # no age: an adult's account (C26)
    ("trainer", {"minor_status": "unknown"}, False),                                      # an explicit unknown fails closed
    ("working_student", {"minor_status": ""}, False), ("working_student", {"minor_status": None}, False),
    ("working_student", {"minor_status": "unknown"}, False), ("working_student", {"minor_status": " "}, False),
    ("working_student", {"birthdate": " "}, False),
    ("rider", {"minor_status": ""}, False), ("rider", {"minor_status": "unknown"}, False),
])
def test_a_blank_or_unknown_age_is_read_the_same_way_as_no_age(role, age, chosen):
    async def check(db, mailer, mails):
        await db.users.insert_one(person("someone", role, **age))
        await db.horses.insert_one(horse("h_someone", "someone"))
        assert ("someone" in {p["id"] for p in await D._record_owners(db, set())}) is chosen
    _scenario(check)


def test_selection_itself_keeps_out_minors_and_riders_with_no_age():
    # Asserted on the selection, not the mail: the send path holds these people too, and would hide a gap here.
    async def check(db, mailer, mails):
        await seed(db)
        chosen = {p["id"] for p in await D._record_owners(db, set())}
        assert chosen == {"coach", "manager", "co", "optout", "noemail", "ownernoemail", "grown"}   # preferences are the send's to honour
        assert {p["id"] for p in await D._record_owners(db, {"coach"})} == {"manager", "co", "optout", "noemail", "ownernoemail", "grown"}
    _scenario(check)
