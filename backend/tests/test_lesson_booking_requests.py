"""FF-15-R002: lesson requests in approval mode, extra-lesson requests and hard blackouts.

Real app and MongoDB. Dates are derived from today so the suite never goes stale.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from core import schedule_fences
from core.auth import create_token
from core.lesson_openings import COMMITMENTS

BARN = "barn_br"
ROLES = {"trainer_br": "trainer", "trainer_2": "trainer", "manager_br": "barn_manager", "rider_br": "rider", "rider_b": "rider",
         "minor_br": "rider", "guardian_br": "parent", "stranger_br": "parent"}
TODAY = datetime.now(timezone.utc).date()
DAY3 = TODAY + timedelta(days=3)
WEEKDAY = DAY3.weekday()


@pytest.fixture(autouse=True)
def _dates_now():
    """Dates are read when each test starts, not at import: a long run can cross midnight (UTC)."""
    global TODAY, DAY3, WEEKDAY
    TODAY = datetime.now(timezone.utc).date()
    DAY3 = TODAY + timedelta(days=3)
    WEEKDAY = DAY3.weekday()


def h(user="rider_br"):
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], BARN)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def code(response):
    return response.json()["detail"]["code"]


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "BR", "status": "active", "timezone": "UTC"})
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": f"Name {uid}", "role": role, "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active",
                            "minor_status": "minor_13_to_17" if uid == "minor_br" else "adult"})
    d.student_profiles.insert_many([{"id": "s_a", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_br"},
                                    {"id": "s_b", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_b"},
                                    {"id": "s_m", "barn_id": BARN, "minor_status": "minor_13_to_17", "linked_user_id": "minor_br"}])
    d.riders.insert_many([{"id": "r_a", "barn_id": BARN, "full_name": "Ada", "student_profile_id": "s_a", "minor_status": "adult"},
                          {"id": "r_b", "barn_id": BARN, "full_name": "Bea", "student_profile_id": "s_b", "minor_status": "adult"},
                          {"id": "r_m", "barn_id": BARN, "full_name": "Tia", "student_profile_id": "s_m", "minor_status": "minor_13_to_17"}])
    d.guardian_links.insert_one({"id": "gl", "barn_id": BARN, "guardian_user_id": "guardian_br", "student_profile_id": "s_m",
                                 "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
    return d


@pytest.fixture
def opening(client, db):
    return ok(client.post("/api/lesson-openings", headers=h("trainer_br"), json={
        "request_id": "br-open-1", "weekday": WEEKDAY, "start": "10:00", "duration_min": 45, "valid_from": TODAY.isoformat(),
        "audience": {"kind": "all_riders"}, "notice_hours": 24, "horizon_days": 14, "blackout_dates": [(DAY3 + timedelta(weeks=1)).isoformat()]}))


def ask(client, opening, day=None, rider="r_a", user="rider_br", rid="br-ask-1", **extra):
    return client.post("/api/my-lessons/booking-requests", headers=h(user), json={
        "request_id": rid, "kind": "opening", "opening_id": opening["id"], "date": (day or DAY3).isoformat(), "rider_id": rider, **extra})


def extra(client, start, rider="r_a", user="rider_br", rid="br-extra-1", trainer="trainer_br", minutes=30):
    return client.post("/api/my-lessons/booking-requests", headers=h(user), json={
        "request_id": rid, "kind": "extra", "trainer_user_id": trainer, "start_time": start, "duration_min": minutes, "rider_id": rider})


def decide(client, req, user="trainer_br", rid="br-dec-1", **body):
    return client.post(f"/api/lesson-booking-requests/{req['id']}/decision", headers=h(user),
                       json={"request_id": rid, "version": req["version"], **body})


def book(db, lid="l_booked", rider="r_a", trainer="trainer_br", start=None):
    db.lessons.insert_one({"id": lid, "barn_id": BARN, "rider_id": rider, "trainer_id": trainer, "duration_min": 45,
                           "start_time": start or f"{DAY3.isoformat()}T10:00:00+00:00"})


def forget_ada_age(db):
    db.student_profiles.update_one({"id": "s_a"}, {"$set": {"minor_status": "unknown"}})
    db.riders.update_one({"id": "r_a"}, {"$set": {"minor_status": "unknown"}})


def guards_tia(db, user):
    db.guardian_links.insert_one({"id": f"gl_{user}", "barn_id": BARN, "guardian_user_id": user, "student_profile_id": "s_m",
                                  "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})


def test_my_lessons_says_whether_this_person_may_ask(client, db, monkeypatch):
    def may_ask(user):
        return ok(client.get("/api/my-lessons", headers=h(user)))["lesson_requests_available"]
    assert may_ask("rider_br") is True and may_ask("guardian_br") is True
    assert may_ask("minor_br") is False                                 # a minor's own login: their guardian asks
    assert may_ask("stranger_br") is False                              # no rider to ask for
    forget_ada_age(db)
    assert may_ask("rider_br") is False                                 # an age not recorded: the server would refuse
    guards_tia(db, "rider_br")
    assert may_ask("rider_br") is True                                  # refused for themselves, but may ask for Tia
    monkeypatch.setenv("TRAINING_FEATURES", "")
    assert may_ask("guardian_br") is False                              # the environment does not offer it


def test_my_lessons_gives_the_barns_clock(client, db):
    def zone():
        return ok(client.get("/api/my-lessons", headers=h()))["barn_timezone"]
    assert zone() == "UTC"
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/Chicago"}})
    assert zone() == "America/Chicago"
    db.barns.update_one({"id": BARN}, {"$unset": {"timezone": ""}})
    assert zone() == "America/New_York"                                 # the default, which the screen names rather than hides


def test_a_start_stored_with_no_offset_reaches_a_family_as_the_barns_wall_clock(client, db):
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/Chicago"}})
    book(db, "l_naive", start=f"{DAY3.isoformat()}T17:00:00")
    book(db, "l_offset", start=f"{DAY3.isoformat()}T17:00:00+00:00")
    book(db, "l_unreadable", start="not a time")
    book(db, "l_date_only", start=DAY3.isoformat())
    shown = {row["id"]: row["start_time"] for row in ok(client.get("/api/my-lessons", headers=h()))["lessons"]}
    wall_clock = datetime.fromisoformat(f"{DAY3.isoformat()}T17:00:00").replace(tzinfo=ZoneInfo("America/Chicago")).isoformat()
    assert shown["l_naive"] == wall_clock
    assert shown["l_offset"] == f"{DAY3.isoformat()}T17:00:00+00:00" and shown["l_unreadable"] == "not a time"
    assert shown["l_date_only"] == DAY3.isoformat()                     # a date alone is not a time, so none is invented

    def prepared(lesson):
        return ok(client.get(f"/api/my-lessons/{lesson}/preparation", headers=h()))["preparation"]["facts"]["start_time"]
    assert prepared("l_naive") == wall_clock and prepared("l_date_only") is None    # the same answer as the schedule


def test_find_a_lesson_time_offers_only_the_riders_this_person_may_ask_for(client, db, opening):
    def offered(user):
        return {tuple(t["for_rider_ids"]) for t in ok(client.get("/api/my-lessons/find-a-time", headers=h(user)))["times"]}
    assert offered("rider_br") == {("r_a",)} and offered("guardian_br") == {("r_m",)}
    assert offered("minor_br") == set()                                 # nobody here may ask, so no open time is offered
    forget_ada_age(db)
    assert offered("rider_br") == set()
    guards_tia(db, "rider_br")
    assert offered("rider_br") == {("r_m",)}                            # Tia is offered; their own rider would only be refused


def test_a_rider_who_may_not_ask_still_sees_their_own_held_time(client, db, opening):
    db[COMMITMENTS].insert_one({"id": "c_m", "barn_id": BARN, "opening_id": opening["id"], "rider_id": "r_m",
                                "starts_on": TODAY.isoformat(), "ends_on": None, "status": "active"})
    times = ok(client.get("/api/my-lessons/find-a-time", headers=h("minor_br")))["times"]
    assert times and {t["standing_for_rider_id"] for t in times} == {"r_m"}


def test_a_family_asks_for_an_opening_date_and_nothing_is_booked(client, db, opening):
    req = ok(ask(client, opening))
    assert (req["status"], req["kind"], req["outside_limits"], req["start_time"]) == ("pending", "opening", False, f"{DAY3.isoformat()}T10:00:00+00:00")
    assert ok(ask(client, opening))["id"] == req["id"] and code(ask(client, opening, rider="r_b")) in ("request_id_reused",)
    assert db.lessons.count_documents({}) == 0 and "requested_by_user_id" not in req


def test_a_request_outside_notice_or_horizon_stays_a_request(client, db, opening):
    assert ok(ask(client, opening))["outside_limits"] is False
    assert ok(ask(client, opening, day=DAY3 + timedelta(weeks=3), rid="br-out-far"))["outside_limits"] is True  # past 14 days
    ok(client.patch(f"/api/lesson-openings/{opening['id']}", headers=h("trainer_br"),
                    json={"request_id": "br-notice", "version": opening["version"], "notice_hours": 24 * 5}))
    assert ok(ask(client, opening, rider="r_b", user="rider_b", rid="br-out-near"))["outside_limits"] is True  # inside 5 days' notice
    assert db.lessons.count_documents({}) == 0


def test_a_blackout_date_is_never_overridden_and_leaves_find(client, db, opening):
    blocked = DAY3 + timedelta(weeks=1)
    assert code(ask(client, opening, day=blocked)) == "blackout"
    assert blocked.isoformat() not in [t["date"] for t in ok(client.get("/api/my-lessons/find-a-time?days=21", headers=h()))["times"]]


@pytest.mark.parametrize("case", ["held", "busy", "past", "weekday"])
def test_a_time_that_is_not_open_is_refused(client, db, opening, case):
    day = DAY3
    if case == "held":
        ok(client.post(f"/api/lesson-openings/{opening['id']}/commitments", headers=h("trainer_br"),
                       json={"request_id": "br-commit", "rider_id": "r_b", "starts_on": TODAY.isoformat()}))
    if case == "busy":
        book(db, lid="l_busy", rider="r_b")
    if case == "past":  # an opening that ran before today, so only "that time has passed" can refuse
        ok(client.patch(f"/api/lesson-openings/{opening['id']}", headers=h("trainer_br"),
                        json={"request_id": "br-early", "version": opening["version"], "valid_from": (TODAY - timedelta(weeks=3)).isoformat()}))
        day = DAY3 - timedelta(weeks=1)
    if case == "weekday":
        day = DAY3 + timedelta(days=1)
    response = ask(client, opening, day=day)
    if case in ("held", "busy"):
        assert response.status_code == 409 and code(response) == "time_taken"
    else:
        assert response.status_code == 422


def test_one_pending_request_per_rider_and_time_and_withdrawing_frees_it(client, db, opening):
    first = ok(ask(client, opening))
    assert code(ask(client, opening, rid="br-ask-2")) == "already_requested"
    gone = ok(client.post(f"/api/my-lessons/booking-requests/{first['id']}/withdraw", headers=h(),
                          json={"request_id": "br-wd-1", "version": first["version"]}))
    assert gone["status"] == "withdrawn" and ok(ask(client, opening, rid="br-ask-3"))["status"] == "pending"


def test_an_extra_lesson_is_always_a_request(client, db):
    start = (datetime.now(timezone.utc) + timedelta(days=2)).replace(microsecond=0).isoformat()
    req = ok(extra(client, start))
    assert (req["kind"], req["status"], req["duration_min"]) == ("extra", "pending", 30)
    assert extra(client, start, rid="br-extra-2", trainer="manager_br").status_code == 422
    db.users.update_one({"id": "trainer_2"}, {"$set": {"account_status": "disabled"}})
    assert extra(client, start, rid="br-extra-4", trainer="trainer_2").status_code == 422
    assert extra(client, (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(), rid="br-extra-3").status_code == 422


@pytest.mark.parametrize("user,rider,status", [("minor_br", "r_m", 403), ("stranger_br", "r_a", 404), ("trainer_br", "r_a", 403),
                                               ("rider_b", "r_a", 404)])
def test_who_may_ask(client, db, opening, user, rider, status):
    assert ask(client, opening, rider=rider, user=user, rid="br-who").status_code == status


def test_a_guardian_asks_for_their_ward_and_sees_only_their_own_requests(client, db, opening):
    ok(ask(client, opening, rider="r_m", user="guardian_br", rid="br-g-1"))
    ok(ask(client, opening, rider="r_b", user="rider_b", rid="br-b-1", day=DAY3 + timedelta(weeks=0)))
    assert [r["rider_id"] for r in ok(client.get("/api/my-lessons/booking-requests", headers=h("guardian_br")))["requests"]] == ["r_m"]


def test_an_audience_outside_rider_cannot_see_the_opening_to_ask(client, db, opening):
    ok(client.patch(f"/api/lesson-openings/{opening['id']}", headers=h("trainer_br"),
                    json={"request_id": "br-aud", "version": opening["version"], "audience": {"kind": "riders", "rider_ids": ["r_b"]}}))
    assert ask(client, opening).status_code == 404


def test_the_trainer_approves_and_the_lesson_is_booked_with_it(client, db, opening):
    """FF-15-R010 3b: approving books the lesson (the request's rider, trainer, time and length) in one transaction
    with the request settling; a retry with the same request id answers with the same lesson."""
    req = ok(ask(client, opening))
    assert decide(client, req, decision="approve", lesson_id="l_any").status_code == 422  # no longer linked by id
    assert decide(client, req, decision="approve", lesson={"rider_id": "r_b"}).status_code == 422  # the request's own
    assert db.lessons.count_documents({}) == 0
    done = ok(decide(client, req, decision="approve", lesson={"focus": "Canter work"}))
    assert done["status"] == "approved" and done["lesson_id"]
    lesson = db.lessons.find_one({"id": done["lesson_id"]})
    assert (lesson["rider_id"], lesson["trainer_id"], lesson["duration_min"], lesson["focus"]) == ("r_a", "trainer_br", 45, "Canter work")
    assert lesson["start_time"] == req["start_time"] and lesson["barn_id"] == BARN
    again = ok(decide(client, req, decision="approve", lesson={"focus": "Canter work"}))
    assert again["lesson_id"] == done["lesson_id"] and db.lessons.count_documents({}) == 1
    assert code(decide(client, {**req, "version": done["version"]}, rid="br-dec-4", decision="decline", reason="x")) == "request_settled"


def test_management_approves_with_the_requested_trainer(client, db, opening):
    req = ok(ask(client, opening))
    done = ok(decide(client, req, user="manager_br", decision="approve", lesson={"notes": "Booked by the office"}))
    lesson = db.lessons.find_one({"id": done["lesson_id"]})
    assert (lesson["trainer_id"], lesson["trainer_name"], lesson["rider_id"]) == ("trainer_br", "Name trainer_br", "r_a")
    assert lesson["notes"] == "Booked by the office"


def test_an_approval_into_a_week_another_rider_now_holds_books_nothing(client, db, opening):
    """Traced 17 Nov (a live gap; lead ruled its own PR): a standing hold another rider took after the request was asked
    for wasn't read at approval, so the approval booked into a held week. It's read inside the booking's transaction."""
    req = ok(ask(client, opening))
    ok(client.post(f"/api/lesson-openings/{opening['id']}/commitments", headers=h("trainer_br"),
                   json={"request_id": "br-commit-b", "rider_id": "r_b", "starts_on": DAY3.isoformat()}))
    refused = decide(client, req, decision="approve", lesson={"focus": "Canter work"})
    assert refused.status_code == 409 and code(refused) == "time_taken", refused.text
    assert db.lessons.count_documents({}) == 0
    assert db.lesson_booking_requests.find_one({"id": req["id"]})["status"] == "pending"
    assert ok(decide(client, req, rid="br-dec-2", decision="decline", reason="That week is held."))["status"] == "declined"


def test_an_approval_into_the_riders_own_held_week_still_books(client, db, opening):
    """The rider's own hold, perhaps made by the trainer since the request, is no reason to refuse their lesson."""
    req = ok(ask(client, opening))
    ok(client.post(f"/api/lesson-openings/{opening['id']}/commitments", headers=h("trainer_br"),
                   json={"request_id": "br-commit-a", "rider_id": "r_a", "starts_on": DAY3.isoformat()}))
    done = ok(decide(client, req, decision="approve", lesson={"focus": "Canter work"}))
    assert done["status"] == "approved" and db.lessons.count_documents({}) == 1


def test_an_approval_sees_a_hold_however_many_later_commitments_the_opening_has(client, db, opening):
    """The holds read is capped, so it takes only commitments started by the date (as lesson_openings._holds requires)."""
    req = ok(ask(client, opening))
    db[COMMITMENTS].insert_many([
        {"id": f"c_later_{n}", "barn_id": BARN, "opening_id": opening["id"], "rider_id": "r_b", "version": 1, "status": "ended",
         "starts_on": (DAY3 + timedelta(weeks=10 + n)).isoformat(), "ends_on": (DAY3 + timedelta(weeks=10 + n)).isoformat(),
         "create_request_id": f"later-{n}"} for n in range(100)])
    db[COMMITMENTS].insert_one({"id": "c_now", "barn_id": BARN, "opening_id": opening["id"], "rider_id": "r_b", "version": 1,
                                "status": "active", "starts_on": DAY3.isoformat(),
                                "ends_on": (DAY3 + timedelta(weeks=520)).isoformat(), "create_request_id": "now"})
    refused = decide(client, req, decision="approve", lesson={"focus": "Canter work"})
    assert refused.status_code == 409 and code(refused) == "time_taken", refused.text
    assert db.lessons.count_documents({}) == 0


def test_an_approval_with_a_trainer_who_has_left_books_nothing(client, db, opening):
    req = ok(ask(client, opening))
    db.users.update_one({"id": "trainer_br"}, {"$set": {"account_status": "disabled"}})
    assert code(decide(client, req, user="manager_br", decision="approve")) == "trainer_unavailable"
    assert db.lessons.count_documents({}) == 0
    assert db.lesson_booking_requests.find_one({"id": req["id"]})["status"] == "pending"


def test_an_answered_or_withdrawn_request_books_no_lesson(client, db, opening):
    req = ok(ask(client, opening))
    ok(client.post(f"/api/my-lessons/booking-requests/{req['id']}/withdraw", headers=h(),
                   json={"request_id": "br-wd-1", "version": req["version"]}))
    assert code(decide(client, req, decision="approve")) == "request_changed"
    assert code(decide(client, {**req, "version": req["version"] + 1}, rid="br-dec-2", decision="approve")) == "request_settled"
    assert db.lessons.count_documents({}) == 0


def test_a_request_that_changes_during_the_booking_leaves_no_lesson(client, db, opening, monkeypatch):
    """The settle compares the request again inside the lesson's transaction; its refusal rolls the lesson back."""
    from core import lesson_booking_requests as lbr
    req = ok(ask(client, opening))
    db.lesson_booking_requests.update_one({"id": req["id"]}, {"$inc": {"version": 1}})  # changed after it was read
    monkeypatch.setattr(lbr, "_still_pending", lambda *args, **kwargs: None)  # as if read just before the change
    monkeypatch.setattr(lbr, "_request", _row_at(req, lbr._request))
    assert code(decide(client, req, decision="approve")) == "request_changed"
    assert db.lessons.count_documents({}) == 0


def _row_at(req, original):
    async def read(db, user, booking_request_id):
        row = await original(db, user, booking_request_id)
        return {**row, "version": req["version"]}  # the version this approval read
    return read


def test_an_approval_for_a_minor_needs_the_guardian_clearance(client, db, opening):
    """The guardian gate POST /lessons runs: no lesson until the guardian's lesson consent stands, and a stale
    guardian state token is refused; with the consent and no stale token the approval books."""
    from core.minor_safety import WORKFLOW_LESSON_READY, student_workflow_scope
    req = ok(ask(client, opening, rider="r_m", user="guardian_br", rid="br-ask-m"))
    refused = decide(client, req, decision="approve")
    assert refused.status_code == 409 and code(refused) == "STUDENT_WORKFLOW_BLOCKED", refused.text
    assert db.lessons.count_documents({}) == 0
    assert db.lesson_booking_requests.find_one({"id": req["id"]})["status"] == "pending"
    db.guardian_workflow_consents.insert_one({
        "id": "consent_m", "barn_id": BARN, "student_profile_id": "s_m", "guardian_user_id": "guardian_br",
        "workflow": WORKFLOW_LESSON_READY, "scope_reference": student_workflow_scope("s_m", WORKFLOW_LESSON_READY),
        "policy_version": "lesson-ready-v1", "status": "granted", "version": 1})
    stale = decide(client, req, rid="br-dec-m2", decision="approve", lesson={"guardian_state_token": "stale-token"})
    assert stale.status_code == 409 and db.lessons.count_documents({}) == 0, stale.text
    done = ok(decide(client, req, rid="br-dec-m3", decision="approve"))
    assert db.lessons.find_one({"id": done["lesson_id"]})["rider_id"] == "r_m"


def test_an_approval_against_an_active_safety_stop_books_nothing(client, db, opening):
    req = ok(ask(client, opening))
    db.safety_stops.insert_one({"id": "stop_br", "barn_id": BARN, "subject_type": "rider", "subject_id": "r_a",
                                "status": "active", "reason": "Fall"})
    refused = decide(client, req, decision="approve")
    assert refused.status_code == 409 and "Safety Stop" in refused.json()["detail"]
    assert db.lessons.count_documents({}) == 0
    assert db.lesson_booking_requests.find_one({"id": req["id"]})["status"] == "pending"


def test_two_approvals_at_once_book_one_lesson(client, db, opening):
    from concurrent.futures import ThreadPoolExecutor
    req = ok(ask(client, opening))
    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(lambda pair: decide(client, req, user=pair[0], rid=pair[1], decision="approve"),
                                [("trainer_br", "br-dec-t"), ("manager_br", "br-dec-m")]))
    assert sorted(r.status_code for r in answers) == [200, 409], [r.text for r in answers]
    assert db.lessons.count_documents({}) == 1
    approved = db.lesson_booking_requests.find_one({"id": req["id"]})
    assert approved["status"] == "approved" and db.lessons.find_one({"id": approved["lesson_id"]})


def test_an_approval_without_the_lesson_booking_is_refused():
    import asyncio
    from fastapi import HTTPException
    from core import lesson_booking_writer
    try:
        asyncio.run(lesson_booking_writer.book(None, {}, None, {}, None))
    except HTTPException as error:
        assert error.status_code == 503
    else:
        raise AssertionError("an approval must never book without the lesson checks")


# Lead ruling 3 Nov: an approval refuses a recorded trainer, rider or horse overlap, read inside its transaction by
# the participant check reschedule uses; "unknown" is a warning; POST /lessons only reports overlaps.

def _slot():
    return f"{DAY3.isoformat()}T10:00:00+00:00"


def test_a_second_approval_into_the_same_slot_is_refused_trainer_busy(client, db, opening):
    a = ok(ask(client, opening))
    b = ok(extra(client, _slot(), rider="r_b", user="rider_b", rid="br-extra-b", minutes=45))
    ok(decide(client, a, decision="approve"))
    refused = decide(client, b, rid="br-dec-b", decision="approve")
    assert code(refused) == "trainer_busy", refused.text
    assert refused.json()["detail"]["overlaps"] == [{"subject": "trainer", "state": "recorded_conflict", "with": ["lesson"]}]
    assert db.lessons.count_documents({}) == 1
    assert db.lesson_booking_requests.find_one({"id": b["id"]})["status"] == "pending"


def test_a_rider_already_in_a_lesson_at_that_time_is_refused_rider_busy(client, db, opening):
    req = ok(ask(client, opening))
    db.lessons.insert_one({"id": "l_other_trainer", "barn_id": BARN, "rider_id": "r_a", "trainer_id": "trainer_2",
                           "start_time": _slot(), "duration_min": 30})
    assert code(decide(client, req, decision="approve")) == "rider_busy"
    assert db.lessons.count_documents({}) == 1


def test_a_horse_already_in_a_lesson_at_that_time_is_refused_horse_busy(client, db, opening):
    req = ok(ask(client, opening))
    db.horses.insert_one({"id": "h_br", "barn_id": BARN, "name": "Comet", "status": "active"})
    db.lessons.insert_one({"id": "l_horse", "barn_id": BARN, "rider_id": "r_b", "trainer_id": "trainer_2", "horse_id": "h_br",
                           "start_time": f"{DAY3.isoformat()}T10:30:00+00:00", "duration_min": 60})
    assert code(decide(client, req, decision="approve", lesson={"horse_id": "h_br"})) == "horse_busy"
    assert db.lessons.count_documents({}) == 1


def test_a_cancelled_lesson_at_that_time_does_not_block(client, db, opening):
    req = ok(ask(client, opening))
    db.lessons.insert_one({"id": "l_cancelled", "barn_id": BARN, "rider_id": "r_b", "trainer_id": "trainer_br",
                           "start_time": _slot(), "duration_min": 45, "cancelled": True, "status": "cancelled"})
    assert ok(decide(client, req, decision="approve"))["status"] == "approved"


def test_two_approvals_for_one_slot_at_once_book_one_lesson(client, db, opening):
    """Different requests, different riders: only the trainer's fence makes the two transactions conflict, so
    the second sees the first lesson and is refused."""
    from concurrent.futures import ThreadPoolExecutor
    a = ok(ask(client, opening))
    b = ok(extra(client, _slot(), rider="r_b", user="rider_b", rid="br-extra-b", minutes=45))
    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(lambda pair: decide(client, pair[0], user=pair[1], rid=pair[2], decision="approve"),
                                [(a, "trainer_br", "br-dec-a"), (b, "manager_br", "br-dec-b")]))
    assert sorted(r.status_code for r in answers) == [200, 409], [r.text for r in answers]
    assert [code(r) for r in answers if r.status_code == 409] == ["trainer_busy"]
    assert db.lessons.count_documents({}) == 1


def test_an_approval_waits_on_the_trainers_fence_and_sees_the_lesson_booked_meanwhile(client, db, opening):
    """Deterministic: another booking for the trainer holds the trainer's fence uncommitted; the approval's insert
    conflicts on it, retries after that booking commits, sees its lesson and is refused. Only the trainer's fence
    is shared: the other lesson has another rider and no horse."""
    import threading
    import time
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    req = ok(ask(client, opening))
    fence = schedule_fences._key({"barn_id": BARN}, "trainers", "trainer_br")
    for name in ("lessons", "safety_stops", "lesson_subject_fences"):
        if name not in db.list_collection_names():
            db.create_collection(name)
    db.lesson_subject_fences.update_one({"_id": fence}, {"$setOnInsert": {"revision": 0}}, upsert=True)
    result = {}
    with db.client.start_session() as session:
        session.start_transaction(read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"))
        db.lesson_subject_fences.update_one({"_id": fence}, {"$inc": {"revision": 1}}, session=session)
        db.lessons.insert_one({"id": "l_meanwhile", "barn_id": BARN, "rider_id": "r_b", "trainer_id": "trainer_br",
                               "start_time": _slot(), "duration_min": 45}, session=session)
        worker = threading.Thread(target=lambda: result.update(answer=decide(client, req, decision="approve")))
        worker.start()
        time.sleep(1.5)
        assert worker.is_alive()  # waiting on the trainer's fence, not booking past the uncommitted lesson
        session.commit_transaction()
    worker.join(30)
    assert code(result["answer"]) == "trainer_busy", result["answer"].text
    assert db.lessons.count_documents({}) == 1


def test_an_unreadable_trainer_day_warns_and_still_books(client, db, opening):
    """A training session has a day but no time: the trainer's availability is unknown, which never refuses."""
    req = ok(ask(client, opening))
    db.training.insert_one({"id": "t_day", "barn_id": BARN, "trainer_id": "trainer_br", "horse_id": "h_none",
                            "date": DAY3.isoformat()})
    done = ok(decide(client, req, decision="approve"))
    assert done["status"] == "approved" and done["overlaps"] == [{"subject": "trainer", "state": "unknown"}]


def test_a_trainers_own_booking_reports_its_overlap_and_books(client, db, opening):
    db.lessons.insert_one({"id": "l_first", "barn_id": BARN, "rider_id": "r_b", "trainer_id": "trainer_br",
                           "start_time": _slot(), "duration_min": 45})
    made = ok(client.post("/api/lessons", headers=h("trainer_br"),
                          json={"rider_id": "r_a", "start_time": _slot(), "duration_min": 45}))
    assert made["overlaps"] == [{"subject": "trainer", "state": "recorded_conflict", "with": ["lesson"]}]
    assert db.lessons.count_documents({}) == 2


def test_a_lesson_with_no_trainer_reports_no_trainer_warning(client, db, opening):
    made = ok(client.post("/api/lessons", headers=h("manager_br"),
                          json={"rider_id": "r_a", "start_time": _slot(), "duration_min": 45}))
    assert not made.get("trainer_id") and made["overlaps"] == []


def test_a_guardian_without_granted_consent_reads_no_lessons_on_either_endpoint(client, db):
    """FF-15-R010: a family's GET /lessons uses /my-lessons' riders, so a guardian link that still reads "active" but
    whose consent was withdrawn shows the minor's lessons on neither."""
    db.lessons.insert_one({"id": "l_minor", "barn_id": BARN, "rider_id": "r_m", "trainer_id": "trainer_br",
                           "start_time": _slot(), "duration_min": 45, "notes": "PRIVATE-NOTE"})
    before = ok(client.get("/api/lessons", headers=h("guardian_br")))
    assert [row["id"] for row in before] == ["l_minor"] and "notes" not in before[0]
    assert ok(client.get("/api/my-lessons", headers=h("guardian_br")))["lessons"] == before
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"consent_status": "revoked"}})  # status stays "active"
    assert ok(client.get("/api/lessons", headers=h("guardian_br"))) == []
    assert ok(client.get("/api/my-lessons", headers=h("guardian_br")))["lessons"] == []


def test_declining_needs_a_reason_and_only_the_trainer_or_management_answer(client, db, opening):
    req = ok(ask(client, opening))
    assert decide(client, req, decision="decline").status_code == 422
    assert decide(client, req, user="trainer_2", decision="decline", reason="busy").status_code == 403
    assert decide(client, req, user="rider_br", decision="decline", reason="busy").status_code == 403
    done = ok(decide(client, req, user="manager_br", decision="decline", reason="Away that week"))
    assert (done["status"], done["decision_reason"]) == ("declined", "Away that week")
    assert code(decide(client, req, user="manager_br", rid="br-dec-x", decision="decline", reason="again")) == "request_changed"


def test_staff_list_their_requests_by_status(client, db, opening):
    ok(ask(client, opening))
    start = (datetime.now(timezone.utc) + timedelta(days=2)).replace(microsecond=0).isoformat()
    ok(extra(client, start, trainer="trainer_2"))
    assert [r["trainer_user_id"] for r in ok(client.get("/api/lesson-booking-requests", headers=h("trainer_br")))["requests"]] == ["trainer_br"]
    assert len(ok(client.get("/api/lesson-booking-requests", headers=h("manager_br")))["requests"]) == 2
    assert ok(client.get("/api/lesson-booking-requests?status=approved", headers=h("manager_br")))["requests"] == []
    assert client.get("/api/lesson-booking-requests?status=nope", headers=h("manager_br")).status_code == 422
    assert client.get("/api/lesson-booking-requests", headers=h("rider_br")).status_code == 403


def test_bad_blackout_dates_are_refused_and_the_switch_hides_requests(client, db, monkeypatch, opening):
    bad = client.patch(f"/api/lesson-openings/{opening['id']}", headers=h("trainer_br"),
                       json={"request_id": "br-bo", "version": opening["version"], "blackout_dates": ["soon"]})
    assert bad.status_code == 422
    monkeypatch.delenv("TRAINING_FEATURES")
    assert ask(client, opening).status_code == 404 and client.get("/api/lesson-booking-requests", headers=h("manager_br")).status_code == 404


def test_a_minors_own_login_reads_no_requests(client, db, opening):
    req = ok(ask(client, opening, rider="r_m", user="guardian_br", rid="br-g-2", note="GUARDIAN NOTE"))
    ok(decide(client, req, decision="decline", reason="TRAINER REASON"))
    mine = client.get("/api/my-lessons/booking-requests", headers=h("minor_br"))
    assert ok(mine)["requests"] == [] and "TRAINER REASON" not in mine.text and "GUARDIAN NOTE" not in mine.text


def test_an_opening_of_a_departed_trainer_takes_no_requests(client, db, opening):
    db.users.update_one({"id": "trainer_br"}, {"$set": {"account_status": "disabled"}})
    assert ask(client, opening).status_code == 404


def test_an_archived_opening_takes_no_requests(client, db, opening):
    ok(client.patch(f"/api/lesson-openings/{opening['id']}", headers=h("trainer_br"),
                    json={"request_id": "br-arch", "version": opening["version"], "status": "archived"}))
    assert ask(client, opening).status_code == 404


def test_an_extra_request_respects_the_trainers_blackouts_and_reaches_a_year_at_most(client, db, opening):
    blocked = (DAY3 + timedelta(weeks=1)).isoformat()
    assert code(extra(client, f"{blocked}T15:00:00+00:00")) == "blackout"
    far = (datetime.now(timezone.utc) + timedelta(days=400)).isoformat()
    for n, start in enumerate([far, "9999-12-31T23:00:00-05:00", DAY3.isoformat(), 12]):
        assert extra(client, start, rid=f"br-x-{n}").status_code == 422
    assert ask(client, opening, day=DAY3 + timedelta(weeks=58), rid="br-far-1").status_code == 422  # a running date, over a year out
    assert ask(client, opening, day=DAY3 + timedelta(weeks=50), rid="br-far-2").status_code == 200  # under a year: a request


def test_withdrawing_is_only_for_the_family_that_asked(client, db, opening):
    req = ok(ask(client, opening))
    for n, user in enumerate(("rider_b", "stranger_br", "trainer_br")):
        assert client.post(f"/api/my-lessons/booking-requests/{req['id']}/withdraw", headers=h(user),
                           json={"request_id": f"br-wd-x{n}", "version": req["version"]}).status_code in (403, 404)


def test_a_blackout_is_the_trainers_date_for_every_opening(client, db, opening):
    blocked = DAY3 + timedelta(weeks=1)  # blacked out on the fixture opening
    other = ok(client.post("/api/lesson-openings", headers=h("trainer_br"), json={
        "request_id": "br-open-2", "weekday": WEEKDAY, "start": "15:00", "duration_min": 45, "valid_from": TODAY.isoformat(),
        "audience": {"kind": "all_riders"}, "notice_hours": 24, "horizon_days": 21}))
    assert code(ask(client, other, day=blocked, rid="br-other-1")) == "blackout"
    found = ok(client.get("/api/my-lessons/find-a-time?days=21", headers=h()))["times"]
    assert blocked.isoformat() not in [t["date"] for t in found if t["opening_id"] == other["id"]]
    assert DAY3.isoformat() in [t["date"] for t in found if t["opening_id"] == other["id"]]



def test_a_trainer_record_without_status_fields_is_still_current(client, db, opening):
    """Found on staging: a user record that stores no account_status/status/disabled is active."""
    db.users.update_one({"id": "trainer_br"}, {"$unset": {"account_status": "", "status": "", "disabled": ""}})
    assert ok(ask(client, opening))["status"] == "pending"
    start = (datetime.now(timezone.utc) + timedelta(days=2)).replace(microsecond=0).isoformat()
    assert ok(extra(client, start, rid="br-extra-nf"))["status"] == "pending"
    assert DAY3.isoformat() in [t["date"] for t in ok(client.get("/api/my-lessons/find-a-time?days=21", headers=h()))["times"]]


def test_estimate_display_requires_switch_and_assigned_trainer_preview(client, opening, monkeypatch):
    from core import lesson_allowance

    async def preview(db, user, request, *, reads):
        return {"status": "available", "remaining_quarters": 8, "required_quarters": 4}

    monkeypatch.setattr(lesson_allowance, "booking_preview", preview)
    ok(ask(client, opening))
    path = "/api/lesson-booking-requests"
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,allowance_counting")
    previous = ok(client.get(path, headers=h("trainer_br")))
    assert previous["requests"][0]["allowance_preview"]["status"] == "available"
    assert "show_allowance_estimates" not in previous
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,allowance_counting,lesson_extras")
    assert ok(client.get(path, headers=h("trainer_br"))) == {**previous, "show_allowance_estimates": True}
    for user in ("manager_br", "trainer_2"):
        other = ok(client.get(path, headers=h(user)))
        assert "show_allowance_estimates" not in other
        assert all("allowance_preview" not in row for row in other["requests"])
    family = ok(client.get("/api/my-lessons/booking-requests", headers=h()))
    assert "show_allowance_estimates" not in family
    assert "allowance_preview" not in family["requests"][0]


@pytest.mark.parametrize("state", ["available", "exhausted", "unavailable", None])
def test_unsaved_individual_lesson_returns_only_its_estimated_status(client, db, monkeypatch, state):
    from unittest.mock import AsyncMock
    from core import lesson_allowance

    monkeypatch.setenv("TRAINING_FEATURES", "lessons,allowance_counting,lesson_extras")
    projected = {"status": state, "remaining_quarters": 8, "booked_quarters": 4} if state else None
    preview = AsyncMock(return_value=projected)
    monkeypatch.setattr(lesson_allowance, "booking_preview", preview)
    draft = {"rider_id": "r_a", "start_time": f"{DAY3.isoformat()}T12:00:00Z", "duration_min": 45}
    path = "/api/lessons/allowance-preview"
    expected = {"allowance_preview": {"status": state} if state else None}
    for user, choice, assigned in [("trainer_br", {}, "trainer_br"), ("manager_br", {"trainer_id": "trainer_2"}, "trainer_2")]:
        preview.reset_mock()
        reply = client.post(path, headers=h(user), json={**draft, **choice})
        assert ok(reply) == expected
        assert "no-store" in reply.headers["cache-control"]
        preview.assert_awaited_once()
        _, actor, candidate = preview.await_args.args
        assert (actor["id"], candidate) == (user, {
            "trainer_user_id": assigned, "rider_id": "r_a", "student_profile_id": None,
            "start_time": draft["start_time"],
        })
        assert preview.await_args.kwargs == {"reads": {}}
    assert db.lessons.count_documents({}) == 0
    assert db.lesson_booking_requests.count_documents({}) == 0


def test_draft_estimate_requires_assignment_scheduling_authority_and_reach(client, db, monkeypatch):
    from unittest.mock import AsyncMock
    from fastapi import HTTPException
    from core import lesson_allowance, lesson_reach

    preview = AsyncMock()
    monkeypatch.setattr(lesson_allowance, "booking_preview", preview)
    draft = {"rider_id": "r_a", "start_time": f"{DAY3.isoformat()}T12:00:00Z"}
    def read(user, **changes):
        return client.post("/api/lessons/allowance-preview", headers=h(user), json={**draft, **changes})

    monkeypatch.setenv("TRAINING_FEATURES", "lessons,allowance_counting")
    assert read("trainer_br").status_code == 404
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,allowance_counting,lesson_extras")
    assert ok(read("manager_br")) == {"allowance_preview": None}
    assert read("trainer_br", trainer_id="trainer_2").status_code == 403
    assert read("manager_br", trainer_id="missing").status_code == 422
    assert read("trainer_br", rider_id="outside").status_code == 404
    assert read("trainer_br", student_profile_id="s_b").status_code == 403
    assert read("trainer_br", start_time="not a date").status_code == 422
    assert read("rider_br").status_code == 403
    db.horses.insert_one({"id": "h_preview", "name": "Preview", "barn_id": BARN})
    reach = AsyncMock(side_effect=HTTPException(403, "Insufficient permissions"))
    monkeypatch.setattr(lesson_reach, "require", reach)
    assert read("manager_br", trainer_id="trainer_2", horse_id="h_preview").status_code == 403
    reach.assert_awaited_once()
    assert reach.await_args.args[-1] == {"horse_id": "h_preview"}
    preview.assert_not_awaited()
    assert db.lessons.count_documents({}) == 0
