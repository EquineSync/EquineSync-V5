"""Notices reach every owner the horse names, and nobody else (founder C91).

The barn's care notices, the daily digest and the weekly recap, for each field a horse can name an owner in. What must
not reach someone is tested beside what must: a trainer or rider, another horse, another barn, a closed account.

Real app and MongoDB.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import motor.motor_asyncio
import pytest

import notifications as N
from core.auth import create_token

BARN, OTHER = "barn_notice", "barn_notice_other"
FIELDS = ("owner_id", "primary_owner_id", "owner_user_id", "secondary_owner_ids", "owner_user_ids")
LIST_FIELDS = ("secondary_owner_ids", "owner_user_ids")
PERSON_ROLE = {"member": "horse_owner", "shut": "horse_owner", "paused": "horse_owner", "coach": "trainer",
               "lodger": "rider", "first": "horse_owner"}


def named(field, uid):
    return {field: [uid] if field in LIST_FIELDS else uid}


def horse(hid, field, uid, **extra):
    """A horse with another recorded owner, naming ``uid`` only in ``field``."""
    first = {} if field == "owner_id" else {"owner_id": "first"}
    return {"id": hid, "barn_id": BARN, "name": hid.title(), "status": "active", **first, **named(field, uid), **extra}


def person(uid, role, barn=BARN, **extra):
    return {"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role, "barn_id": barn,
            "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult", **extra}


@pytest.fixture
def db(isolated_app_database):
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "Notices", "status": "active"}, {"id": OTHER, "name": "Away", "status": "active"}])
    d.users.insert_many([person(uid, role) for uid, role in PERSON_ROLE.items() if uid not in ("shut", "paused")])
    d.users.insert_many([person("shut", "horse_owner", account_status="closed"),
                         person("paused", "horse_owner", role_status="suspended"),
                         person("elsewhere", "horse_owner", OTHER), person("guest", "horse_owner", OTHER)])
    d.account_memberships.insert_one({"id": "m_guest", "user_id": "guest", "barn_id": BARN, "account_id": BARN,
                                      "account_type": "facility", "role": "horse_owner", "membership_status": "active"})
    return d


def candidates(subject, category="medication"):
    async def go():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await N._candidate_recipients(client[os.environ["DB_NAME"]], {
                "barn_id": BARN, "category": category, "subject_horse_ids": [subject]})
        finally:
            client.close()
    return asyncio.run(go())


def bearer(uid):
    return {"Authorization": f"Bearer {create_token(uid, PERSON_ROLE[uid], BARN)}"}


def event(hid, hours_ago=2, title="Spring shots"):
    when = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()
    return {"id": f"ev_{hid}", "barn_id": BARN, "subject_horse_ids": [hid], "category": "vet", "event_type": "task.completed",
            "occurred_at": when, "payload_snapshot": {"title": title}}


def digest_horses(client, uid):
    body = client.post("/api/notifications/digest/preview", headers=bearer(uid)).json()
    return [] if body.get("empty") else [s["horse_id"] for s in body["payload"]["sections"]]


def recap_horses(client, uid):
    body = client.post("/api/notifications/weekly-recap/preview", headers=bearer(uid)).json()
    return [] if body.get("empty") else [s["horse_id"] for s in body["payload"]["sections"]]


@pytest.mark.parametrize("field", FIELDS)
def test_a_care_notice_reaches_the_owner_named_in_each_field(db, field):
    db.horses.insert_one(horse("h_each", field, "member"))
    assert set(candidates("h_each")) == ({"member"} if field == "owner_id" else {"member", "first"})


def test_a_care_notice_reaches_a_co_owner_placed_here_by_a_second_barn_membership(db):
    db.horses.insert_one(horse("h_guest", "secondary_owner_ids", "guest"))
    assert "guest" in candidates("h_guest")


def test_a_care_notice_never_reaches_anyone_the_horse_does_not_name_owner(db):
    db.horses.insert_one(horse("h_shut", "secondary_owner_ids", "member", trainer_id="coach", trainer_user_id="coach",
                               rider_id="lodger"))
    got = candidates("h_shut")
    assert "member" in got and not {"coach", "lodger", "shut", "paused"} & set(got)


def test_a_care_notice_never_reaches_a_named_owner_who_is_no_current_member_here(db):
    db.horses.insert_one(horse("h_gone", "secondary_owner_ids", "elsewhere", owner_user_ids=["shut", "paused"]))
    assert not {"elsewhere", "shut", "paused"} & set(candidates("h_gone"))


def test_an_uncurated_category_reaches_no_owner(db):
    db.horses.insert_one(horse("h_quiet", "secondary_owner_ids", "member"))
    assert "member" not in candidates("h_quiet", category="stall_clean")


@pytest.mark.parametrize("field", FIELDS)
def test_the_digest_and_recap_reach_the_owner_named_in_each_field(client, db, field):
    db.horses.insert_one(horse("h_digest", field, "member"))
    db.task_events.insert_one(event("h_digest"))
    assert digest_horses(client, "member") == ["h_digest"]
    assert recap_horses(client, "member") == ["h_digest"]


def test_the_digest_and_recap_carry_only_the_horses_a_person_owns(client, db):
    db.horses.insert_many([horse("h_mine", "secondary_owner_ids", "member"),
                           horse("h_theirs", "owner_id", "first"),
                           horse("h_coached", "owner_id", "first", trainer_id="coach", trainer_user_id="coach", rider_id="lodger")])
    db.task_events.insert_many([event("h_mine"), event("h_theirs"), event("h_coached")])
    assert digest_horses(client, "member") == ["h_mine"] and recap_horses(client, "member") == ["h_mine"]
    for bystander in ("coach", "lodger"):
        assert digest_horses(client, bystander) == [] and recap_horses(client, bystander) == []
