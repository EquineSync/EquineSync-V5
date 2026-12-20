"""FF-46-R003 service-specific openings and interest queues, FF-46-R004
accountable offers (core/service_openings.py, routes/service_openings.py),
behind PROVIDER_FEATURES=service_openings. Real app, normal JWT, test DB."""
import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import service_openings as so
from core.auth import create_token

BARN, OTHER = "so-barn", "so-barn-2"
MANAGER, TRAINER, GROOM, OWNER, OTHER_MANAGER = "so-manager", "so-trainer", "so-groom", "so-owner", "so-other-manager"


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "service_openings")


def headers(uid, role, barn=BARN):
    return {"Authorization": "Bearer " + create_token(uid, role, barn), "X-Active-Barn": barn}


MGR = lambda: headers(MANAGER, "barn_manager")  # noqa: E731


def seed(db):
    db.barns.insert_many([{"id": BARN, "name": "Openings Barn", "status": "active"},
                          {"id": OTHER, "name": "Other Barn", "status": "active"}])
    for uid, role, barn in ((MANAGER, "barn_manager", BARN), (TRAINER, "trainer", BARN), (GROOM, "groom", BARN),
                            (OWNER, "horse_owner", BARN), (OTHER_MANAGER, "barn_manager", OTHER)):
        db.users.insert_one({"id": uid, "barn_id": barn, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active"})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": barn, "barn_id": barn,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.horses.insert_many([{"id": "so-h1", "barn_id": BARN, "name": "Bella"},
                           {"id": "so-h-far", "barn_id": OTHER, "name": "Far"}])
    db.riders.insert_many([{"id": "so-r-adult", "barn_id": BARN, "minor_status": "adult"},
                           {"id": "so-r-minor", "barn_id": BARN, "minor_status": "minor_13_to_17"},
                           {"id": "so-r-unknown", "barn_id": BARN},
                           {"id": "so-r-age15", "barn_id": BARN, "age": 15},
                           {"id": "so-r-far", "barn_id": OTHER, "minor_status": "adult"}])
    return db


def opening(client, h=None, **over):
    body = {"service": "board", "label": "Stall row B", "capacity": 1, **over}
    return client.post("/api/service-openings", headers=h or MGR(), json=body)


def interest(client, oid, h=None, **over):
    body = {"contact_name": "Synthetic Client", "priority": "normal", **over}
    return client.post(f"/api/service-openings/{oid}/interests", headers=h or MGR(), json=body)


def offer(client, oid, iid, h=None, **body):
    return client.post(f"/api/service-openings/{oid}/interests/{iid}/offer", headers=h or MGR(), json=body)


def answer(client, oid, iid, accepted=True):
    return client.post(f"/api/service-openings/{oid}/interests/{iid}/answer", headers=MGR(), json={"accepted": accepted})


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert opening(client).status_code == 404
    assert client.post("/api/service-openings", headers=MGR(), json={"bad": 1}).status_code == 404
    assert client.get("/api/service-openings", headers=MGR()).status_code == 404


def test_the_capabilities_read_answers_everyone_and_follows_the_switch(client, isolated_app_database, monkeypatch):
    seed(isolated_app_database)
    for names, on in (("", False), ("temporary_requests", False), ("temporary_requests,service_openings", True)):
        monkeypatch.setenv("PROVIDER_FEATURES", names)
        for who, role in ((MANAGER, "barn_manager"), (TRAINER, "trainer"), (OWNER, "horse_owner")):
            r = client.get("/api/service-openings/capabilities", headers=headers(who, role))
            assert (r.status_code, r.json()) == (200, {"available": on}), (names, role)


@pytest.mark.parametrize("who,role,service,status", [
    (MANAGER, "barn_manager", "board", 201), (MANAGER, "barn_manager", "rehab", 201),
    (TRAINER, "trainer", "training", 201), (TRAINER, "trainer", "lesson", 201),
    (TRAINER, "trainer", "board", 403), (GROOM, "groom", "training", 403), (OWNER, "horse_owner", "lesson", 403),
])
def test_who_manages_follows_action_grants(client, isolated_app_database, enabled, who, role, service, status):
    seed(isolated_app_database)
    assert opening(client, headers(who, role), service=service).status_code == status


def test_each_service_keeps_its_own_queue_and_others_cannot_see_it(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    board = opening(client).json()["id"]
    lesson = opening(client, service="lesson", capacity=3).json()["id"]
    interest(client, board, contact_name="Board client")
    interest(client, lesson, contact_name="Lesson client")
    assert [i["contact_name"] for i in client.get(f"/api/service-openings/{board}", headers=MGR()).json()["queue"]] == [
        "Board client"]
    trainer = headers(TRAINER, "trainer")
    assert [o["id"] for o in client.get("/api/service-openings", headers=trainer).json()["items"]] == [lesson]
    assert client.get(f"/api/service-openings/{board}", headers=trainer).status_code == 403
    far = headers(OTHER_MANAGER, "barn_manager", OTHER)
    assert client.get(f"/api/service-openings/{board}", headers=far).status_code == 404


@pytest.mark.parametrize("over,status", [
    ({"horse_id": "so-h-far"}, 404), ({"rider_id": "so-r-far"}, 404), ({"user_id": OTHER_MANAGER}, 404),
    ({"desired_start": "2030-06-01", "desired_end": "2030-05-01"}, 422), ({"priority": "urgent"}, 422),
    ({"contact_name": "   "}, 422), ({"desired_start": "9999-01-01"}, 422),
])
def test_an_interest_links_only_to_records_in_this_barn(client, isolated_app_database, enabled, over, status):
    db = seed(isolated_app_database)
    oid = opening(client).json()["id"]
    assert interest(client, oid, **over).status_code == status
    assert db.service_opening_interests.count_documents({}) == 0


def test_an_interest_keeps_its_canonical_links_and_needs_without_claiming_suitability(
        client, isolated_app_database, enabled):
    seed(isolated_app_database)
    oid = opening(client).json()["id"]
    r = interest(client, oid, horse_id="so-h1", rider_id="so-r-adult", user_id=OWNER, needs="Needs a quiet stall",
                 desired_start="2030-05-01", desired_end="2030-08-01")
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["horse_id"], body["rider_id"], body["user_id"]) == ("so-h1", "so-r-adult", OWNER)
    assert body["needs"] == "Needs a quiet stall" and body["state"] == "waiting"
    assert "suitab" not in repr(body).lower()


def test_offers_follow_the_queue_unless_an_exception_is_recorded(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    oid = opening(client, capacity=2).json()["id"]
    first = interest(client, oid, contact_name="First").json()["id"]
    urgent = interest(client, oid, contact_name="Urgent", priority="high").json()["id"]
    later = interest(client, oid, contact_name="Later").json()["id"]
    queue = client.get(f"/api/service-openings/{oid}", headers=MGR()).json()["queue"]
    assert [i["id"] for i in queue] == [urgent, first, later]
    assert offer(client, oid, later).status_code == 422  # not next, no reason
    r = offer(client, oid, later, exception_reason="Already boards a sibling here")
    assert r.status_code == 200 and r.json()["offer"]["exception_reason"] == "Already boards a sibling here"
    r = offer(client, oid, urgent)
    assert r.status_code == 200 and r.json()["offer"]["exception_reason"] is None


def test_capacity_is_never_double_allocated_and_freed_places_return(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    oid = opening(client).json()["id"]
    a = interest(client, oid, contact_name="A").json()["id"]
    b = interest(client, oid, contact_name="B").json()["id"]
    assert offer(client, oid, a, deadline=(datetime.now(timezone.utc) + timedelta(days=3)).isoformat()).status_code == 200
    assert offer(client, oid, b).status_code == 409  # the only place is offered
    assert answer(client, oid, a, accepted=False).json()["state"] == "declined"
    assert offer(client, oid, b).status_code == 200
    view = client.get(f"/api/service-openings/{oid}", headers=MGR()).json()
    assert view["places_held"] == 1 and view["places_free"] == 0
    # A passed deadline frees the place without anyone acting.
    db.service_opening_interests.update_one({"id": b}, {"$set": {"offer.deadline": "2026-01-01T00:00:00+00:00"}})
    view = client.get(f"/api/service-openings/{oid}", headers=MGR()).json()
    assert view["places_free"] == 1 and [i["state"] for i in view["others"] if i["id"] == b] == ["expired"]
    assert answer(client, oid, b).status_code == 409  # an expired offer cannot be accepted


def test_concurrent_offers_for_the_last_place_have_one_winner(isolated_app_database):
    db = seed(isolated_app_database)
    manager = db.users.find_one({"id": MANAGER}, {"_id": 0})
    db.service_openings.insert_one({"id": "so-race", "barn_id": BARN, "service": "board", "label": "Race",
                                    "capacity": 1, "status": "open", "offer_fence": 0, "created_at": "2026-10-26"})
    db.service_opening_interests.insert_many([
        {"id": f"so-race-{i}", "opening_id": "so-race", "barn_id": BARN, "contact_name": f"C{i}",
         "priority": "normal", "status": "waiting", "offer": None, "created_at": f"2026-10-26T00:00:0{i}+00:00",
         "history": []} for i in range(3)])

    async def race():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        adb = motor[os.environ["DB_NAME"]]
        try:
            return await asyncio.gather(*[so.make_offer(adb, manager, "so-race", f"so-race-{i}", deadline=None,
                                                        exception_reason="race test") for i in range(3)],
                                        return_exceptions=True)
        finally:
            motor.close()

    results = asyncio.run(race())
    assert sum(not isinstance(r, BaseException) for r in results) == 1, results
    assert db.service_opening_interests.count_documents({"status": "offered"}) == 1


ADULT, GUARDIAN = ["agreement", "payer"], ["agreement", "guardian", "payer"]


@pytest.mark.parametrize("links,steps", [
    ({}, GUARDIAN),                                            # no rider linked: fails closed
    ({"rider_id": "so-r-adult"}, ADULT),
    ({"rider_id": "so-r-minor"}, GUARDIAN), ({"rider_id": "so-r-unknown"}, GUARDIAN),
    ({"rider_id": "so-r-age15"}, GUARDIAN),
    ({"rider_id": "so-r-stale-age"}, GUARDIAN),                # a birthdate beats a stale typed age
    ({"rider_id": "so-r-adult", "user_id": "so-minor-user"}, GUARDIAN),  # a minor linked as the person
    ({"rider_id": "so-r-adult", "user_id": "so-owner"}, GUARDIAN),       # the person's age is not recorded
])
def test_acceptance_moves_to_the_steps_that_remain(client, isolated_app_database, enabled, links, steps):
    db = seed(isolated_app_database)
    db.riders.insert_one({"id": "so-r-stale-age", "barn_id": BARN, "age": 18,
                          "birthdate": (datetime.now(timezone.utc) - timedelta(days=16 * 365)).date().isoformat()})
    db.users.insert_one({"id": "so-minor-user", "barn_id": BARN, "role": "rider", "minor_status": "minor_13_to_17"})
    oid = opening(client).json()["id"]
    iid = interest(client, oid, **links).json()["id"]
    offer(client, oid, iid)
    r = answer(client, oid, iid)
    assert r.status_code == 200 and r.json()["state"] == "accepted_pending_steps"
    assert r.json()["acceptance"]["pending_steps"] == steps
    # An accepted place still counts against capacity.
    assert client.get(f"/api/service-openings/{oid}", headers=MGR()).json()["places_free"] == 0


def test_withdrawing_an_offer_returns_the_interest_to_the_queue(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    oid = opening(client).json()["id"]
    iid = interest(client, oid).json()["id"]
    offer(client, oid, iid)
    r = client.post(f"/api/service-openings/{oid}/interests/{iid}/withdraw-offer", headers=MGR(),
                    json={"reason": "Stall flooded"})
    assert r.status_code == 200 and r.json()["state"] == "waiting" and r.json()["offer"] is None
    assert client.post(f"/api/service-openings/{oid}/interests/{iid}/withdraw-offer", headers=MGR()).status_code == 409


@pytest.mark.parametrize("offset_us", [
    pytest.param(-1, id="just-before"),
    pytest.param(0, id="at-deadline"),
    pytest.param(1, id="just-after"),
])
def test_withdraw_offer_uses_server_deadline(client, isolated_app_database, enabled, monkeypatch, offset_us):
    seed(isolated_app_database)
    deadline = datetime(2030, 6, 12, 12, tzinfo=timezone.utc)
    now = deadline - timedelta(minutes=1)
    monkeypatch.setattr(so, "_now", lambda: now)
    oid = opening(client).json()["id"]
    iid = interest(client, oid).json()["id"]
    offered = offer(client, oid, iid, deadline=deadline.isoformat())
    assert offered.status_code == 200
    original = offered.json()

    now = deadline + timedelta(microseconds=offset_us)
    url = f"/api/service-openings/{oid}"
    response = client.post(f"{url}/interests/{iid}/withdraw-offer", headers=MGR())
    expected_status = 200 if offset_us < 0 else 409
    assert response.status_code == expected_status, response.text

    readback = client.get(url, headers=MGR())
    assert readback.status_code == 200
    opening_state = readback.json()
    assert (opening_state["places_held"], opening_state["places_free"]) == (0, 1)
    if offset_us < 0:
        assert [row["id"] for row in opening_state["queue"]] == [iid]
        withdrawn = opening_state["queue"][0]
        assert withdrawn["state"] == "waiting" and withdrawn["offer"] is None
        assert withdrawn["history"][:-1] == original["history"]
        assert withdrawn["history"][-1]["event"] == "offer_withdrawn"
    else:
        assert opening_state["queue"] == []
        assert [row["id"] for row in opening_state["others"]] == [iid]
        expired = opening_state["others"][0]
        assert expired["state"] == "expired"
        assert expired["offer"] == original["offer"]
        assert expired["history"] == original["history"]


def test_a_closed_opening_takes_no_interests_or_offers(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    oid = opening(client).json()["id"]
    iid = interest(client, oid).json()["id"]
    assert client.post(f"/api/service-openings/{oid}/close", headers=MGR()).json()["status"] == "closed"
    assert interest(client, oid).status_code == 409
    assert offer(client, oid, iid).status_code == 409


def test_a_trainer_cannot_act_on_a_board_opening(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    oid = opening(client).json()["id"]
    iid = interest(client, oid).json()["id"]
    trainer = headers(TRAINER, "trainer")
    assert interest(client, oid, h=trainer).status_code == 403
    assert offer(client, oid, iid, h=trainer).status_code == 403


def test_an_offer_that_lapses_while_being_accepted_cannot_also_be_given_away(isolated_app_database, monkeypatch):
    """Accept reads a live offer, the deadline passes, a new offer is made:
    the two cannot both commit on the one place."""
    db = seed(isolated_app_database)
    manager = db.users.find_one({"id": MANAGER}, {"_id": 0})
    db.service_openings.insert_one({"id": "so-lapse", "barn_id": BARN, "service": "board", "label": "Lapse",
                                    "capacity": 1, "status": "open", "offer_fence": 0, "created_at": "2026-10-26"})
    deadline = datetime.now(timezone.utc) + timedelta(seconds=2)
    db.service_opening_interests.insert_many([
        {"id": "so-a", "opening_id": "so-lapse", "barn_id": BARN, "contact_name": "A", "priority": "normal",
         "status": "offered", "offer": {"offered_at": "2026-10-26T00:00:00+00:00", "deadline": deadline.isoformat()},
         "created_at": "2026-10-26T00:00:00+00:00", "history": []},
        {"id": "so-b", "opening_id": "so-lapse", "barn_id": BARN, "contact_name": "B", "priority": "normal",
         "status": "waiting", "offer": None, "created_at": "2026-10-26T00:00:01+00:00", "history": []}])

    async def race():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        adb = motor[os.environ["DB_NAME"]]
        original = so._required_steps

        async def slow_steps(*args, **kwargs):
            await asyncio.sleep(3)  # the deadline passes during the accept
            return await original(*args, **kwargs)

        monkeypatch.setattr(so, "_required_steps", slow_steps)
        try:
            accept = asyncio.create_task(so.record_answer(adb, manager, "so-lapse", "so-a", accepted=True, note=None))
            await asyncio.sleep(2.5)
            offered = so.make_offer(adb, manager, "so-lapse", "so-b", deadline=None, exception_reason=None)
            return await asyncio.gather(accept, offered, return_exceptions=True)
        finally:
            motor.close()

    asyncio.run(race())
    live = [x for x in db.service_opening_interests.find({"opening_id": "so-lapse"})
            if so.interest_state(x) in ("offered", "accepted_pending_steps")]
    assert len(live) <= 1, [(x["id"], x["status"]) for x in live]


def test_a_closed_opening_accepts_no_offer(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    oid = opening(client).json()["id"]
    iid = interest(client, oid).json()["id"]
    offer(client, oid, iid)
    client.post(f"/api/service-openings/{oid}/close", headers=MGR())
    assert answer(client, oid, iid).status_code == 409


def test_a_trainer_cannot_answer_withdraw_or_close_a_board_opening(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    oid = opening(client).json()["id"]
    iid = interest(client, oid).json()["id"]
    offer(client, oid, iid)
    trainer = headers(TRAINER, "trainer")
    assert client.post(f"/api/service-openings/{oid}/interests/{iid}/answer", headers=trainer,
                       json={"accepted": True}).status_code == 403
    assert client.post(f"/api/service-openings/{oid}/interests/{iid}/withdraw-offer", headers=trainer).status_code == 403
    assert client.post(f"/api/service-openings/{oid}/close", headers=trainer).status_code == 403


def test_a_live_offer_says_how_long_it_has_left_on_the_servers_clock(client, isolated_app_database, enabled, monkeypatch):
    """A screen counts a live offer down from this, not from its own clock: a device set ahead would otherwise read an
    offer the server holds as live as lapsed, and hide the controls to answer it."""
    seed(isolated_app_database)
    deadline = datetime(2030, 6, 12, 12, tzinfo=timezone.utc)
    now = deadline - timedelta(seconds=90)
    monkeypatch.setattr(so, "_now", lambda: now)
    oid = opening(client, capacity=4).json()["id"]
    # One waiting interest at a time: with the clock held still, the queue's first-come order can't tell them apart.
    timed = interest(client, oid).json()["id"]
    assert offer(client, oid, timed, deadline=deadline.isoformat()).json()["offer_seconds_left"] == 90
    open_ended = interest(client, oid).json()["id"]
    assert offer(client, oid, open_ended).json()["offer_seconds_left"] is None
    lapsing = interest(client, oid).json()["id"]
    assert offer(client, oid, lapsing, deadline=(now + timedelta(seconds=30)).isoformat()).status_code == 200
    days_away = interest(client, oid).json()["id"]   # more than a day: every second counts, not only the day's
    assert offer(client, oid, days_away, deadline=(deadline + timedelta(days=2)).isoformat()).json()["offer_seconds_left"] \
        == 2 * 86400 + 90

    now = now + timedelta(seconds=60)
    rows = {row["id"]: row for row in client.get(f"/api/service-openings/{oid}", headers=MGR()).json()["others"]}
    assert (rows[timed]["state"], rows[timed]["offer_seconds_left"]) == ("offered", 30)
    assert (rows[open_ended]["state"], rows[open_ended]["offer_seconds_left"]) == ("offered", None)
    assert (rows[lapsing]["state"], rows[lapsing]["offer_seconds_left"]) == ("expired", None)
    assert (rows[days_away]["state"], rows[days_away]["offer_seconds_left"]) == ("offered", 2 * 86400 + 30)
