"""FF-15-R002: lesson requests in approval mode, extra-lesson requests and hard blackouts.

Real app and MongoDB. Dates are derived from today so the suite never goes stale.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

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


def test_the_trainer_approves_by_linking_the_lesson_they_booked(client, db, opening):
    req = ok(ask(client, opening))
    assert decide(client, req, decision="approve").status_code == 422  # book it first
    book(db, lid="l_wrong_time", start=f"{DAY3.isoformat()}T11:00:00+00:00")
    assert code(decide(client, req, decision="approve", lesson_id="l_wrong_time")) == "lesson_mismatch"
    book(db, lid="l_other_rider", rider="r_b")
    assert code(decide(client, req, rid="br-dec-2", decision="approve", lesson_id="l_other_rider")) == "lesson_mismatch"
    book(db, lid="l_ok")
    done = ok(decide(client, req, rid="br-dec-3", decision="approve", lesson_id="l_ok"))
    assert (done["status"], done["lesson_id"]) == ("approved", "l_ok")
    assert code(decide(client, {**req, "version": done["version"]}, rid="br-dec-4", decision="decline", reason="x")) == "request_settled"


def test_one_lesson_answers_one_request(client, db, opening):
    a = ok(ask(client, opening))
    start = f"{DAY3.isoformat()}T10:00:00+00:00"
    b = ok(extra(client, start, minutes=45))
    book(db, lid="l_ok")
    ok(decide(client, a, decision="approve", lesson_id="l_ok"))
    assert code(decide(client, b, rid="br-dec-b", decision="approve", lesson_id="l_ok")) == "lesson_already_linked"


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


@pytest.mark.parametrize("lesson", [{"trainer_id": "trainer_2"}, {"cancelled": True}, {"status": "cancelled"},
                                    {"deleted_at": "2026-10-01"}, {"duration_min": 60}])
def test_an_approval_needs_the_lesson_that_truly_answers_it(client, db, opening, lesson):
    req = ok(ask(client, opening))
    db.lessons.insert_one({"id": "l_x", "barn_id": BARN, "rider_id": "r_a", "trainer_id": "trainer_br", "duration_min": 45,
                           "start_time": f"{DAY3.isoformat()}T10:00:00+00:00", **lesson})
    assert code(decide(client, req, decision="approve", lesson_id="l_x")) == "lesson_mismatch"


def test_a_racing_second_approval_of_one_lesson_is_refused_by_the_index(client, db, opening, monkeypatch):
    from core import lesson_booking_requests as lbr
    db.lesson_booking_requests.drop_indexes()  # a reused local test database keeps indexes; prove this code makes them
    a = ok(ask(client, opening))
    b = ok(extra(client, f"{DAY3.isoformat()}T10:00:00+00:00", minutes=45))
    book(db, lid="l_ok")
    ok(decide(client, a, decision="approve", lesson_id="l_ok"))

    # The plain "already linked" look misses the winner, as a race would; the index still refuses.
    async def miss(*args, **kwargs):
        return None
    monkeypatch.setattr(lbr, "_linked", miss, raising=False)
    assert code(decide(client, b, rid="br-dec-r", decision="approve", lesson_id="l_ok")) == "lesson_already_linked"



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
