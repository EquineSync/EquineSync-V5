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

from core import input_recovery, own_lessons, training_event_duties, training_event_logistics, training_program_work, training_programs
from core.auth import create_token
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


def not_current(db, user_id="trainer_br"):
    db.users.update_one({"id": user_id}, {"$set": {"role_status": "pending_review"}})


def book(client, trainer, user="manager_br"):
    return client.post("/api/lessons", headers=h(user), json={"rider_id": "r_a", "start_time": f"{br.DAY3.isoformat()}T10:00:00+00:00", "duration_min": 30, "trainer_id": trainer})


def test_an_opening_can_t_be_given_to_a_trainer_who_isn_t_current(client, guest):
    not_current(guest)
    assert publish(client, trainer="trainer_br").status_code == 422


def test_a_lesson_can_t_be_booked_with_a_trainer_who_isn_t_current(client, guest):
    not_current(guest)
    refused = book(client, "trainer_br")
    assert (refused.status_code, refused.json()["detail"]) == (422, "Unknown trainer")
    assert ok(book(client, GUEST))


def test_a_substitute_must_be_current_and_a_horse_swap_needs_no_trainer_check(client, guest):
    guest.horses.insert_one({"id": "h_swap", "barn_id": BARN, "name": "Swap", "status": "active"})
    lesson = ok(book(client, GUEST))
    substitute = lambda **body: client.post(f"/api/lessons/{lesson['id']}/substitute", headers=h("manager_br"), json={"reason": "Cover", **body})  # noqa: E731
    not_current(guest)
    refused = substitute(substitute_trainer_id="trainer_br")
    assert (refused.status_code, refused.json()["detail"]) == (422, "Unknown trainer")
    end(guest)  # the lesson's own trainer has left: an edit that names no trainer doesn't ask about them
    assert ok(substitute(substitute_horse_id="h_swap"))["substitute_horse_id"] == "h_swap"


def test_a_training_session_substitute_must_be_current(client, guest):
    guest.training.insert_one({"id": "t_sub", "barn_id": BARN, "horse_id": "h_x", "trainer_id": "trainer_2", "date": br.DAY3.isoformat(), "status": "scheduled"})
    substitute = lambda person: client.post("/api/training/t_sub/substitute", headers=h("manager_br"), json={"substitute_trainer_id": person, "reason": "Cover"})  # noqa: E731
    not_current(guest)
    refused = substitute("trainer_br")
    assert (refused.status_code, refused.json()["detail"]) == (422, "Unknown trainer")
    assert ok(substitute(GUEST))["substitute_trainer_id"] == GUEST


@pytest.mark.usefixtures("_require_mongo")
@pytest.mark.parametrize("person, allowed", [("home_tr", True), ("guest", True), ("ended_guest", False), ("elsewhere_tr", False), ("pending_tr", False)])
def test_operations_reads_a_named_trainer_by_membership(person, allowed):
    async def seed(store):
        await store.users.insert_many([{"id": "home_tr", "barn_id": "b1", "role": "trainer", "full_name": "Home"}, {"id": "guest", "barn_id": "b2", "role": "trainer", "full_name": "Guest"},
                                       {"id": "ended_guest", "barn_id": "b2", "role": "trainer"}, {"id": "elsewhere_tr", "barn_id": "b2", "role": "trainer"},
                                       {"id": "pending_tr", "barn_id": "b1", "role": "trainer", "role_status": "pending_review"}])
        await store.account_memberships.insert_many([membership("guest", "b1"), membership("ended_guest", "b1", membership_status="ended")])
        if allowed:
            assert (await operations._require_same_barn_trainer(store, ACTOR, person))["id"] == person
        else:
            with pytest.raises(HTTPException):
                await operations._require_same_barn_trainer(store, ACTOR, person)
    _direct(seed)


@pytest.mark.usefixtures("_require_mongo")
@pytest.mark.parametrize("person, allowed", [("home_tr", True), ("guest", True), ("ended_guest", False), ("elsewhere_tr", False), ("pending_tr", False)])
def test_a_programs_trainer_is_read_by_membership(person, allowed):
    async def seed(store):
        await store.users.insert_many([{"id": "home_tr", "barn_id": "b1", "role": "trainer"}, {"id": "guest", "barn_id": "b2", "role": "trainer"},
                                       {"id": "ended_guest", "barn_id": "b2", "role": "trainer"}, {"id": "elsewhere_tr", "barn_id": "b2", "role": "trainer"},
                                       {"id": "pending_tr", "barn_id": "b1", "role": "trainer", "role_status": "pending_review"}])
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
                                       {"id": "ended_guest", "barn_id": "b2", "role": "trainer"}, {"id": "pending_tr", "barn_id": "b1", "role": "trainer", "role_status": "pending_review"}])
        await store.account_memberships.insert_many([membership("guest", "b1"), membership("ended_guest", "b1", membership_status="ended")])
        await store.delegations.insert_many([{"to_user_id": "delegate", "from_user_id": giver, "barn_id": "b1", "status": "active", "capabilities": ["training:write"],
                                              "starts_at": (now - timedelta(days=1)).isoformat(), "ends_at": (now + timedelta(days=1)).isoformat()}
                                             for giver in ("home_tr", "guest", "ended_guest", "pending_tr")])
        assert await training_programs._delegated_trainers(store, user) == {"home_tr", "guest"}
    _direct(seed)


PLANS = "/api/feature-modules/training-plans/records"


@pytest.fixture
def plans(guest):
    guest.horses.insert_one({"id": "h_plan", "barn_id": BARN, "name": "Plan Horse", "status": "active"})
    return guest


def plan(client, trainer=GUEST, headers=None):
    return client.post(PLANS, headers=headers or h("manager_br"), json={"data": {"horse_id": "h_plan", "trainer_user_id": trainer, "title": "Plan", "goal": "Steady"}})


def edit(client, record, **data):
    return client.patch(f"{PLANS}/{record['id']}", headers=h("manager_br"), json={"data": data})


def as_guest():
    return {"Authorization": f"Bearer {create_token(GUEST, 'trainer', 'barn_other')}", "Content-Type": "application/json", "X-Active-Barn": BARN}


def test_a_trainer_here_by_membership_holds_a_training_plan(client, plans):
    assert ok(plan(client))["data"]["trainer_name"] == "Guest Trainer"
    assert ok(plan(client, headers=as_guest()))["data"]["trainer_user_id"] == GUEST


def test_a_training_plan_can_t_newly_name_someone_who_isn_t_here_now(client, plans):
    made = ok(plan(client, trainer="trainer_br"))
    end(plans)
    not_current(plans, "trainer_br")
    assert plan(client).status_code == 422
    assert plan(client, trainer="trainer_br").status_code == 422
    assert edit(client, made, trainer_user_id=GUEST).status_code == 422


def test_a_plan_stays_editable_after_its_trainer_leaves_and_keeps_their_recorded_name(client, plans):
    made = ok(plan(client))
    end(plans)
    data = ok(edit(client, made, goal="Softer", trainer_name="Someone Else"))["data"]
    assert (data["goal"], data["trainer_user_id"], data["trainer_name"]) == ("Softer", GUEST, "Guest Trainer")


def test_a_plan_under_a_trainer_who_left_can_t_move_to_another_horse(client, plans):
    plans.horses.insert_one({"id": "h_other", "barn_id": BARN, "name": "Other Horse", "status": "active"})
    made = ok(plan(client))
    end(plans)
    assert edit(client, made, horse_id="h_other").status_code == 422
    assert ok(edit(client, made, horse_id="h_plan", goal="Same horse"))["data"]["goal"] == "Same horse"


def test_a_plan_with_no_recorded_name_doesn_t_store_an_id_as_the_name(client, plans):
    made = ok(plan(client))
    plans.training_plans.update_one({"id": made["id"]}, {"$unset": {"data.trainer_name": ""}})
    end(plans)
    assert "trainer_name" not in ok(edit(client, made, goal="Softer", trainer_name="Someone Else"))["data"]


def test_the_trainer_list_for_a_plan_is_who_the_plan_accepts(client, plans):
    listed = lambda: {p["id"]: p for p in ok(client.get("/api/trainer/directory", headers=h("manager_br")))["items"]}  # noqa: E731
    assert listed()[GUEST] == {"id": GUEST, "full_name": "Guest Trainer", "email": f"{GUEST}@example.test", "role": "trainer"}
    end(plans)
    not_current(plans, "trainer_br")
    assert GUEST not in listed() and "trainer_br" not in listed()


@pytest.mark.usefixtures("_require_mongo")
@pytest.mark.parametrize("person, allowed", [("home_tr", True), ("guest", True), ("left_home_tr", True), ("ended_guest", False), ("elsewhere_tr", False),
                                             ({"$ne": ""}, False), (["home_tr"], False)], ids=str)
def test_a_plan_draft_newly_naming_a_trainer_here_or_one_who_left_saves(person, allowed):
    """Add forms PR 3: the trainer is asked only of a save that newly names them (here a first save); opening never
    asks."""
    async def seed(store):
        await store.users.insert_many([{"id": "home_tr", "barn_id": "b1", "role": "trainer"}, {"id": "guest", "barn_id": "b2", "role": "trainer"},
                                       {"id": "left_home_tr", "barn_id": "b1", "role": "trainer", "role_status": "pending_review"},
                                       {"id": "ended_guest", "barn_id": "b2", "role": "trainer"}, {"id": "elsewhere_tr", "barn_id": "b2", "role": "trainer"}])
        await store.account_memberships.insert_many([membership("guest", "b1"), membership("ended_guest", "b1", membership_status="ended")])
        row = {"barn_id": "b1", "adapter": "quick_add_training_plans"}
        payload = {"form": {"trainer_user_id": person}}
        await input_recovery.validate_subject_fields(store, ACTOR, row, payload)
        if allowed:
            await input_recovery.refuse_a_new_name(store, ACTOR, row, {}, payload)
        else:
            with pytest.raises(HTTPException) as refused:
                await input_recovery.refuse_a_new_name(store, ACTOR, row, {}, payload)
            assert refused.value.status_code == 404
    _direct(seed)


def test_a_guest_whose_membership_ended_is_not_told_of_a_lesson(client, guest, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,lesson_notices")
    lesson = ok(book(client, GUEST))
    end(guest)
    ok(client.post(f"/api/lessons/{lesson['id']}/cancel", headers=h("manager_br"), json={"reason": "Rain", "request_id": "tm-told-1"}))
    told = {n["user_id"] for n in guest.notifications.find({"event_id": lesson["id"], "event_type": "lesson.cancelled"})}
    assert "rider_br" in told and GUEST not in told


def test_a_guest_who_is_here_is_told_of_a_lesson(client, guest, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,lesson_notices")
    lesson = ok(book(client, GUEST))
    ok(client.post(f"/api/lessons/{lesson['id']}/cancel", headers=h("manager_br"), json={"reason": "Rain", "request_id": "tm-told-2"}))
    assert GUEST in {n["user_id"] for n in guest.notifications.find({"event_id": lesson["id"], "event_type": "lesson.cancelled"})}


def test_a_riders_profile_names_a_trainer_here_by_membership_until_it_ends(client, guest, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "practice")
    guest.riders.update_one({"id": "r_a"}, {"$set": {"trainer_id": GUEST}})
    trainer = lambda: ok(client.get("/api/riders/r_a/profile", headers=h("manager_br")))["trainer"]  # noqa: E731
    assert trainer() == {"name": "Guest Trainer"}
    end(guest)
    assert trainer() is None


@pytest.mark.usefixtures("_require_mongo")
@pytest.mark.parametrize("person, allowed", [("home_tr", True), ("guest", True), ("ended_guest", False), ("elsewhere_tr", False), ("pending_tr", False), ("closed_tr", False), ("home_groom", False), ("minor_tr", False)])
def test_a_familys_allowance_counts_only_from_a_trainer_here_now(person, allowed):
    adult = {"date_of_birth": "1980-01-01", "minor_status": "adult"}

    async def seed(store):
        await store.users.insert_many([{"id": "home_tr", "barn_id": "b1", "role": "trainer", **adult}, {"id": "guest", "barn_id": "b2", "role": "trainer", **adult},
                                       {"id": "ended_guest", "barn_id": "b2", "role": "trainer", **adult}, {"id": "elsewhere_tr", "barn_id": "b2", "role": "trainer", **adult},
                                       {"id": "pending_tr", "barn_id": "b1", "role": "trainer", "role_status": "pending_review", **adult},
                                       {"id": "closed_tr", "barn_id": "b1", "role": "trainer", "account_status": "closed", **adult},
                                       {"id": "home_groom", "barn_id": "b1", "role": "groom", **adult},
                                       {"id": "minor_tr", "barn_id": "b1", "role": "trainer", "minor_status": "minor_13_to_17"}])
        await store.account_memberships.insert_many([membership("guest", "b1"), membership("ended_guest", "b1", membership_status="ended")])
        assert await own_lessons._trainer_current(store, ACTOR, person) is allowed
    _direct(seed)
