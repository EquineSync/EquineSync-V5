"""Training's checks on a named person read barn membership, not only users.barn_id.

Someone works at a barn from their home barn or by a facility membership, and an ended membership doesn't count
(core/barn_members). Real app and MongoDB for the lesson paths; the staff checks are called directly, one rule for each.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import training_event_duties, training_event_logistics, training_program_work, training_programs
from routes import operations
from test_lesson_booking_requests import (BARN, _dates_now, ask, db, decide, extra, h, ok, opening)  # noqa: F401 (shared fixtures)
import test_lesson_booking_requests as br

GUEST = "guest_tr"


def membership(user_id=GUEST, barn_id=BARN, role="trainer", **fields):
    return {"id": f"m_{user_id}", "user_id": user_id, "barn_id": barn_id, "account_id": barn_id, "account_type": "facility",
            "membership_status": "active", "source": "invite", "role": role, **fields}


@pytest.fixture
def guest(db):
    db.users.insert_one({"id": GUEST, "email": f"{GUEST}@example.test", "full_name": "Guest Trainer", "role": "trainer", "barn_id": "barn_other",
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one(membership())
    return db


def publish(client, trainer=GUEST, rid="tm-open"):
    return client.post("/api/lesson-openings", headers=h("manager_br"), json={
        "request_id": rid, "trainer_user_id": trainer, "weekday": br.WEEKDAY, "start": "10:00", "duration_min": 45, "valid_from": br.TODAY.isoformat(),
        "audience": {"kind": "all_riders"}, "notice_hours": 24, "horizon_days": 14})


def end(db):
    db.account_memberships.update_one({"id": f"m_{GUEST}"}, {"$set": {"membership_status": "ended"}})


def offered(client):
    return ok(client.get("/api/my-lessons/find-a-time", headers=h()))["times"]


def test_a_trainer_here_by_membership_can_hold_an_opening_and_be_booked(client, guest):
    made = ok(publish(client))
    assert made["trainer_user_id"] == GUEST and made["trainer_name"] == "Guest Trainer"
    assert offered(client)
    req = ok(ask(client, made))
    assert ok(decide(client, req, user="manager_br", decision="approve"))["lesson_id"]


def test_an_ended_membership_ends_all_of_it(client, guest):
    made = ok(publish(client))
    ok(ask(client, made, rid="tm-held", day=br.DAY3))
    waiting = ok(client.get("/api/my-lessons/booking-requests", headers=h()))["requests"][0]
    end(guest)
    assert publish(client, rid="tm-open-2").status_code == 422
    assert offered(client) == []
    assert ask(client, made, rid="tm-after", rider="r_b", user="rider_b").status_code == 404
    start = f"{br.DAY3.isoformat()}T15:00:00+00:00"
    assert extra(client, start, trainer=GUEST, rid="tm-extra").status_code == 422
    refused = decide(client, waiting, user="manager_br", decision="approve")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "trainer_unavailable"


def test_a_trainer_of_another_barn_with_no_membership_is_refused(client, guest):
    guest.account_memberships.delete_many({})
    assert publish(client).status_code == 422


def test_a_membership_here_in_another_role_is_not_a_trainer_here(client, guest):
    guest.account_memberships.update_one({"id": f"m_{GUEST}"}, {"$set": {"role": "groom"}})
    assert publish(client).status_code == 422


def _direct(seed):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
        store = client["es_member_checks_" + uuid.uuid4().hex[:10]]
        try:
            return await seed(store)
        finally:
            await client.drop_database(store.name)
            client.close()
    return asyncio.run(go())


ACTOR = {"id": "manager", "barn_id": "b1", "role": "barn_manager"}
STAFF_CHECKS = [("duties", training_event_duties._staff_member), ("logistics", training_event_logistics._responsible),
                ("performer", training_program_work._performer)]
PEOPLE = [{"id": "home", "barn_id": "b1", "role": "groom"}, {"id": "visiting", "barn_id": "b2", "role": "rider"},
          {"id": "ended", "barn_id": "b2", "role": "rider"}, {"id": "elsewhere", "barn_id": "b2", "role": "groom"},
          {"id": "family", "barn_id": "b1", "role": "parent"}, {"id": "closed", "barn_id": "b1", "role": "groom", "account_status": "closed"}]
MEMBERSHIPS = [membership("visiting", "b1", "groom"), membership("ended", "b1", "groom", membership_status="ended")]


@pytest.mark.usefixtures("_require_mongo")
@pytest.mark.parametrize("name, check", STAFF_CHECKS, ids=[c[0] for c in STAFF_CHECKS])
@pytest.mark.parametrize("person, allowed", [("home", True), ("visiting", True), ("ended", False), ("elsewhere", False), ("family", False), ("closed", False)])
def test_a_named_staff_member_is_read_by_membership(name, check, person, allowed):
    async def seed(store):
        await store.users.insert_many([dict(p) for p in PEOPLE])
        await store.account_memberships.insert_many([dict(m) for m in MEMBERSHIPS])
        if allowed:
            assert await check(store, ACTOR, person) == person
        else:
            with pytest.raises(HTTPException) as refused:
                await check(store, ACTOR, person)
            assert refused.value.status_code == 422
    _direct(seed)


def test_a_lesson_can_t_be_assigned_to_a_trainer_who_isn_t_current(client, guest):
    guest.users.update_one({"id": "trainer_br"}, {"$set": {"role_status": "pending_review"}})
    assert publish(client, trainer="trainer_br").status_code == 422


@pytest.mark.usefixtures("_require_mongo")
@pytest.mark.parametrize("person, allowed", [("home_tr", True), ("guest", True), ("ended_guest", False), ("elsewhere_tr", False)])
def test_operations_reads_a_named_trainer_by_membership(person, allowed):
    async def seed(store):
        await store.users.insert_many([{"id": "home_tr", "barn_id": "b1", "role": "trainer", "full_name": "Home"}, {"id": "guest", "barn_id": "b2", "role": "trainer", "full_name": "Guest"},
                                       {"id": "ended_guest", "barn_id": "b2", "role": "trainer"}, {"id": "elsewhere_tr", "barn_id": "b2", "role": "trainer"}])
        await store.account_memberships.insert_many([membership("guest", "b1"), membership("ended_guest", "b1", membership_status="ended")])
        if allowed:
            assert (await operations._require_same_barn_trainer(store, ACTOR, person))["id"] == person
        else:
            with pytest.raises(HTTPException):
                await operations._require_same_barn_trainer(store, ACTOR, person)
    _direct(seed)


@pytest.mark.usefixtures("_require_mongo")
@pytest.mark.parametrize("person, allowed", [("home_tr", True), ("guest", True), ("ended_guest", False), ("elsewhere_tr", False)])
def test_a_programs_trainer_is_read_by_membership(person, allowed):
    async def seed(store):
        await store.users.insert_many([{"id": "home_tr", "barn_id": "b1", "role": "trainer"}, {"id": "guest", "barn_id": "b2", "role": "trainer"},
                                       {"id": "ended_guest", "barn_id": "b2", "role": "trainer"}, {"id": "elsewhere_tr", "barn_id": "b2", "role": "trainer"}])
        await store.account_memberships.insert_many([membership("guest", "b1"), membership("ended_guest", "b1", membership_status="ended")])
        assert await training_programs._trainer_current(store, ACTOR, person) is allowed
    _direct(seed)


@pytest.mark.usefixtures("_require_mongo")
def test_a_delegation_counts_only_from_a_trainer_here_now():
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    user = {"id": "delegate", "barn_id": "b1", "role": "groom", "delegated_capabilities": ["training:write"]}

    async def seed(store):
        await store.users.insert_many([{"id": "home_tr", "barn_id": "b1", "role": "trainer"}, {"id": "guest", "barn_id": "b2", "role": "trainer"},
                                       {"id": "ended_guest", "barn_id": "b2", "role": "trainer"}])
        await store.account_memberships.insert_many([membership("guest", "b1"), membership("ended_guest", "b1", membership_status="ended")])
        await store.delegations.insert_many([{"to_user_id": "delegate", "from_user_id": giver, "barn_id": "b1", "status": "active", "capabilities": ["training:write"],
                                              "starts_at": (now - timedelta(days=1)).isoformat(), "ends_at": (now + timedelta(days=1)).isoformat()}
                                             for giver in ("home_tr", "guest", "ended_guest")])
        assert await training_programs._delegated_trainers(store, user) == {"home_tr", "guest"}
    _direct(seed)
