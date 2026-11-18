"""FF-15-R008 A2a: "Ask to move it" from My lessons (lead, 17 Nov 2026; behind TRAINING_FEATURES=lesson_series_scope).

A family asks to move one booked lesson to one of its trainer's published open times. The lesson stays booked until
the trainer approves. Approving moves the same lesson row (operations._move_lesson, as a staff move does), and the
request settles in the move's own transaction. Asking isn't a cancellation, so it's never a late cancel, whenever
it's made. Declining leaves the lesson as it was.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from core.auth import create_token

BARN = "barn_mv"
ROLES = {"trainer_mv": "trainer", "trainer_2": "trainer", "manager_mv": "barn_manager", "rider_mv": "rider", "rider_b": "rider",
         "minor_mv": "rider", "payer_mv": "parent"}
ON = "lessons,lesson_notices,client_cancel,lesson_series_scope"
TODAY = DAY3 = WEEKDAY = None


@pytest.fixture(autouse=True)
def _dates_now():
    """Dates are read when each test starts, not at import: a long run can cross midnight (UTC)."""
    global TODAY, DAY3, WEEKDAY
    TODAY = datetime.now(timezone.utc).date()
    DAY3 = TODAY + timedelta(days=3)
    WEEKDAY = DAY3.weekday()


def h(user="rider_mv"):
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], BARN)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def code(response):
    return response.json()["detail"]["code"]


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", ON)
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "MV", "status": "active", "timezone": "UTC"})
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": f"Name {uid}", "role": role, "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active",
                            "minor_status": "minor_13_to_17" if uid == "minor_mv" else "adult"})
    d.student_profiles.insert_many([{"id": "s_a", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_mv"},
                                    {"id": "s_b", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_b"}])
    d.riders.insert_many([{"id": "r_a", "barn_id": BARN, "full_name": "Ada", "student_profile_id": "s_a", "minor_status": "adult"},
                          {"id": "r_b", "barn_id": BARN, "full_name": "Bea", "student_profile_id": "s_b", "minor_status": "adult"}])
    return d


def open_time(client, trainer="trainer_mv", rid="mv-open-1", start="10:00", audience=None, **extra):
    return ok(client.post("/api/lesson-openings", headers=h(trainer), json={
        "request_id": rid, "weekday": WEEKDAY, "start": start, "duration_min": 45, "valid_from": TODAY.isoformat(),
        "audience": audience or {"kind": "all_riders"}, "notice_hours": 24, "horizon_days": 14, **extra}))


@pytest.fixture
def opening(client, db):
    return open_time(client)


def at(day, clock="10:00"):
    return f"{day.isoformat()}T{clock}:00+00:00"


def lesson(db, lid="l_mv", rider="r_a", trainer="trainer_mv", start=None, **extra):
    db.lessons.insert_one({"id": lid, "barn_id": BARN, "rider_id": rider, "trainer_id": trainer, "duration_min": 60,
                           "start_time": start or at(DAY3, "15:00"), "focus": "Canter work", "notes": "Bring gloves", **extra})
    return db.lessons.find_one({"id": lid}, {"_id": 0})


def ask_move(client, opening, lid="l_mv", day=None, rider="r_a", user="rider_mv", rid="mv-ask-1"):
    return client.post("/api/my-lessons/booking-requests", headers=h(user), json={
        "request_id": rid, "kind": "reschedule", "lesson_id": lid, "opening_id": opening["id"],
        "date": (day or DAY3).isoformat(), "rider_id": rider})


def decide(client, req, user="trainer_mv", rid="mv-dec-1", **body):
    return client.post(f"/api/lesson-booking-requests/{req['id']}/decision", headers=h(user),
                       json={"request_id": rid, "version": req["version"], **body})


def unchanged(db, before, lid="l_mv"):
    assert db.lessons.find_one({"id": lid}, {"_id": 0}) == before


@pytest.mark.parametrize("features", ["lessons,lesson_notices,client_cancel", "lessons,lesson_notices,lesson_series_scope"])
def test_moving_is_offered_only_with_lesson_series_scope_and_client_cancel(client, db, opening, monkeypatch, features):
    before = lesson(db)
    monkeypatch.setenv("TRAINING_FEATURES", features)
    assert "movable_rider_ids" not in ok(client.get("/api/my-lessons", headers=h()))
    assert client.get("/api/my-lessons/l_mv/replacements", headers=h()).status_code == 404
    refused = ask_move(client, opening)
    assert refused.status_code == 422 and db.lesson_booking_requests.count_documents({}) == 0
    unchanged(db, before)
    monkeypatch.setenv("TRAINING_FEATURES", ON)
    assert ok(client.get("/api/my-lessons", headers=h()))["movable_rider_ids"] == ["r_a"]


def test_replacements_are_the_lessons_own_trainers_open_times_for_its_rider(client, db, opening):
    lesson(db)
    open_time(client, trainer="trainer_2", rid="mv-open-2")  # another trainer's time is no replacement
    open_time(client, rid="mv-open-3", start="12:00", audience={"kind": "riders", "rider_ids": ["r_b"]})  # not for this rider
    got = ok(client.get("/api/my-lessons/l_mv/replacements", headers=h()))
    assert got["lesson_id"] == "l_mv"
    assert [(r["opening_id"], r["date"], r["start_time"], r["duration_min"]) for r in got["replacements"]] == [
        (opening["id"], DAY3.isoformat(), at(DAY3), 45), (opening["id"], (DAY3 + timedelta(weeks=1)).isoformat(), at(DAY3 + timedelta(weeks=1)), 45)]
    assert client.get("/api/my-lessons/l_mv/replacements", headers=h("rider_b")).status_code in (403, 404)  # not their rider


def test_a_riders_own_standing_time_is_not_offered_as_a_replacement(client, db, opening):
    lesson(db)
    ok(client.post(f"/api/lesson-openings/{opening['id']}/commitments", headers=h("trainer_mv"), json={
        "request_id": "mv-commit-1", "rider_id": "r_a", "starts_on": (DAY3 + timedelta(weeks=1)).isoformat()}))
    got = ok(client.get("/api/my-lessons/l_mv/replacements", headers=h()))
    assert [r["date"] for r in got["replacements"]] == [DAY3.isoformat()]  # the held week is already theirs


def test_a_move_names_the_lessons_own_rider_even_for_someone_who_acts_for_both(client, db, opening):
    db.riders.update_many({"id": {"$in": ["r_a", "r_b"]}}, {"$set": {"account_user_id": "payer_mv"}})
    before = lesson(db)
    refused = ask_move(client, opening, rider="r_b", user="payer_mv")
    assert refused.status_code == 422, refused.text
    unchanged(db, before)
    assert ok(ask_move(client, opening, user="payer_mv", rid="mv-ask-2"))["move_lesson_id"] == "l_mv"


def test_a_family_asks_to_move_a_lesson_and_it_stays_booked_even_under_24_hours(client, db, opening):
    """Lead Q3, 17 Nov: asking to move isn't a late cancel, whenever it's asked; the lesson stays until approved."""
    soon = (datetime.now(timezone.utc) + timedelta(hours=5)).replace(microsecond=0).isoformat()
    before = lesson(db, start=soon)
    req = ok(ask_move(client, opening))
    assert (req["status"], req["kind"], req["move_lesson_id"], req["lesson_start_time"], req["start_time"]) == (
        "pending", "reschedule", "l_mv", soon, at(DAY3))
    assert req["lesson_id"] is None  # an approved booking's link; a move names its lesson apart (one approved per lesson_id)
    unchanged(db, before)  # still booked: no cancel, no late mark, no actuals entry
    assert ok(ask_move(client, opening))["id"] == req["id"]  # a replay
    again = ask_move(client, opening, day=DAY3 + timedelta(weeks=1), rid="mv-ask-2")
    assert again.status_code == 409 and code(again) == "already_requested"  # one waiting move per lesson
    listed = ok(client.get("/api/my-lessons/booking-requests", headers=h()))["requests"]
    assert [(r["id"], r["move_lesson_id"], r["lesson_start_time"]) for r in listed] == [(req["id"], "l_mv", soon)]


def test_a_start_stored_with_no_offset_is_shown_on_the_barns_clock(client, db, opening):
    """The panel shows where the lesson moves from: a start with no offset is the barn's wall clock, so the request
    carries it with the barn's offset (as GET /my-lessons does), and keeps the stored text for the approval's check."""
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/Denver"}})
    naive = f"{(DAY3 + timedelta(days=1)).isoformat()}T15:00:00"
    lesson(db, start=naive)
    req = ok(ask_move(client, opening))
    assert req["lesson_start_time"] == naive
    assert req["moving_from"].startswith(naive) and req["moving_from"][len(naive):] in ("-07:00", "-06:00")


@pytest.mark.parametrize("case,status,expect", [
    ("cancelled", 409, "lesson_cancelled"),
    ("completed", 409, "lesson_completed"),
    ("started", 409, "lesson_started"),
    ("substituted", 409, "lesson_substituted"),
    ("unreadable", 409, "start_unknown"),
])
def test_a_lesson_that_cant_move_is_refused(client, db, opening, case, status, expect):
    extra = {"cancelled": {"cancelled": True, "status": "cancelled"}, "completed": {"completed": True},
             "started": {"start_time": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()},
             "substituted": {"substitute_rider_id": "r_b"}, "unreadable": {"start_time": DAY3.isoformat()}}[case]
    before = lesson(db, **extra)
    refused = ask_move(client, opening)
    assert refused.status_code == status and code(refused) == expect
    assert client.get("/api/my-lessons/l_mv/replacements", headers=h()).status_code == status
    unchanged(db, before)
    assert db.lesson_booking_requests.count_documents({}) == 0


def test_a_move_names_only_this_lessons_trainers_time_for_its_own_rider(client, db, opening):
    before = lesson(db)
    other = open_time(client, trainer="trainer_2", rid="mv-open-2")
    assert ask_move(client, other).status_code == 422  # another trainer's time
    assert ask_move(client, opening, rider="r_b").status_code in (403, 404, 422)  # not this lesson's rider
    assert ask_move(client, opening, day=DAY3 + timedelta(days=1)).status_code == 422  # the opening doesn't run then
    assert ask_move(client, opening, lid="l_none").status_code == 404
    unchanged(db, before)
    assert db.lesson_booking_requests.count_documents({}) == 0


def test_the_trainer_approves_and_the_same_lesson_moves_keeping_its_record(client, db, opening):
    before = lesson(db)
    req = ok(ask_move(client, opening))
    done = ok(decide(client, req, decision="approve"))
    assert done["status"] == "approved" and done["move_lesson_id"] == "l_mv" and done["lesson_id"] is None
    moved = db.lessons.find_one({"id": "l_mv"}, {"_id": 0})
    assert db.lessons.count_documents({}) == 1  # the same row, not a new booking
    assert (moved["start_time"], moved["duration_min"], moved["focus"], moved["notes"], moved["rider_id"]) == (
        at(DAY3), 45, "Canter work", "Bring gloves", "r_a")
    entry = moved["reschedule_history"][-1]
    assert (entry["from"], entry["to"], entry["by_user_id"]) == (before["start_time"], at(DAY3), "trainer_mv")
    assert not moved.get("cancelled") and moved.get("status") != "cancelled" and not moved.get("cancel_late")
    assert ok(decide(client, req, decision="approve"))["status"] == "approved"  # a replay answers as it stands
    assert db.lessons.find_one({"id": "l_mv"}, {"_id": 0}) == moved
    # A second move of the same lesson can be approved too: a move doesn't take the one-approved-request-per-lesson link.
    second = ok(ask_move(client, opening, day=DAY3 + timedelta(weeks=1), rid="mv-ask-2"))
    assert second["lesson_start_time"] == at(DAY3)
    assert ok(decide(client, second, rid="mv-dec-2", decision="approve"))["status"] == "approved"
    assert db.lessons.find_one({"id": "l_mv"})["start_time"] == at(DAY3 + timedelta(weeks=1))


def test_approving_a_move_takes_no_lesson_details_and_only_the_trainer_or_management(client, db, opening):
    before = lesson(db)
    req = ok(ask_move(client, opening))
    assert decide(client, req, decision="approve", lesson={"focus": "Jumping"}).status_code == 422
    assert decide(client, req, user="trainer_2", decision="approve").status_code == 403
    unchanged(db, before)
    assert ok(decide(client, req, user="manager_mv", rid="mv-dec-m", decision="approve"))["status"] == "approved"


def test_declining_a_move_leaves_the_lesson_as_it_was(client, db, opening):
    before = lesson(db)
    req = ok(ask_move(client, opening))
    assert ok(decide(client, req, decision="decline", reason="That time is for a clinic."))["status"] == "declined"
    unchanged(db, before)


@pytest.mark.parametrize("change,expect", [
    ("moved", "lesson_moved"), ("cancelled", "lesson_cancelled"), ("completed", "lesson_completed"),
    # Independent review, 17 Nov: the request's rider, trainer and an unsubstituted rider are checked again at approval.
    ("rider", "lesson_changed"), ("trainer", "lesson_changed"), ("substituted", "lesson_changed"),
])
def test_a_lesson_changed_since_the_request_is_not_moved(client, db, opening, change, expect):
    lesson(db)
    req = ok(ask_move(client, opening))
    sets = {"moved": {"start_time": at(DAY3, "16:00")}, "cancelled": {"cancelled": True, "status": "cancelled"},
            "completed": {"completed": True}, "rider": {"rider_id": "r_b"}, "trainer": {"trainer_id": "trainer_2"},
            "substituted": {"substitute_rider_id": "r_b"}}[change]
    db.lessons.update_one({"id": "l_mv"}, {"$set": sets})
    before = db.lessons.find_one({"id": "l_mv"}, {"_id": 0})
    refused = decide(client, req, user="manager_mv", decision="approve")  # management reaches any lesson in the barn
    assert refused.status_code == 409 and code(refused) == expect, refused.text
    unchanged(db, before)
    assert db.lesson_booking_requests.find_one({"id": req["id"]})["status"] == "pending"
    assert ok(decide(client, req, rid="mv-dec-2", decision="decline", reason="It changed."))["status"] == "declined"


@pytest.mark.parametrize("passed,expect", [("lesson", "lesson_started"), ("new_time", "time_taken")])
def test_no_move_is_approved_once_the_lesson_or_the_new_time_has_begun(client, db, opening, passed, expect):
    """Independent review, 17 Nov: a past time skips the staff move's conflict checks (it reads as a correction).
    A past time written onto the request is one the opening never offered on that date, so since the follow-up's
    open-time re-read it's refused as no longer open; a time that passes for real is the clock test's case."""
    lesson(db)
    req = ok(ask_move(client, opening))
    gone = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(microsecond=0).isoformat()
    if passed == "lesson":  # the lesson's own start, as the request saw it, is now past
        db.lessons.update_one({"id": "l_mv"}, {"$set": {"start_time": gone}})
        db.lesson_booking_requests.update_one({"id": req["id"]}, {"$set": {"lesson_start_time": gone}})
    else:
        db.lesson_booking_requests.update_one({"id": req["id"]}, {"$set": {"start_time": gone}})
    before = db.lessons.find_one({"id": "l_mv"}, {"_id": 0})
    refused = decide(client, req, decision="approve")
    assert refused.status_code == 409 and code(refused) == expect, refused.text
    unchanged(db, before)
    assert db.lesson_booking_requests.find_one({"id": req["id"]})["status"] == "pending"


def test_a_lesson_recorded_with_trainer_user_id_only_can_move(client, db, opening):
    """Independent review, 17 Nov: the staff scope reads trainer_id or trainer_user_id, and so does a move."""
    db.lessons.insert_one({"id": "l_tu", "barn_id": BARN, "rider_id": "r_a", "trainer_user_id": "trainer_mv", "duration_min": 60,
                           "start_time": at(DAY3, "15:00")})
    assert [r["date"] for r in ok(client.get("/api/my-lessons/l_tu/replacements", headers=h()))["replacements"]][:1] == [DAY3.isoformat()]
    req = ok(ask_move(client, opening, lid="l_tu"))
    assert ok(decide(client, req, decision="approve"))["status"] == "approved"
    assert db.lessons.find_one({"id": "l_tu"})["start_time"] == at(DAY3)


def test_a_move_request_names_no_horse(client, db, opening, monkeypatch):
    """Independent review, 17 Nov: a move keeps the lesson's own horse, so a horse on the request is refused, not stored."""
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",lesson_horse_choice")
    before = lesson(db)
    body = {"request_id": "mv-horse", "kind": "reschedule", "lesson_id": "l_mv", "opening_id": opening["id"],
            "date": DAY3.isoformat(), "rider_id": "r_a", "horse_id": "h_any"}
    assert client.post("/api/my-lessons/booking-requests", headers=h(), json=body).status_code == 422
    unchanged(db, before)
    assert db.lesson_booking_requests.count_documents({}) == 0


def test_an_open_time_for_another_of_their_riders_is_not_a_replacement(client, db, opening):
    """A family member who acts for two riders sees both riders' times in Find a lesson time; a move offers only this
    lesson's rider's."""
    db.riders.update_many({"id": {"$in": ["r_a", "r_b"]}}, {"$set": {"account_user_id": "payer_mv"}})
    lesson(db)
    only_b = open_time(client, rid="mv-open-b", start="12:00", audience={"kind": "riders", "rider_ids": ["r_b"]})
    got = ok(client.get("/api/my-lessons/l_mv/replacements", headers=h("payer_mv")))
    assert got["replacements"] and only_b["id"] not in {r["opening_id"] for r in got["replacements"]}
    assert only_b["id"] in {t["opening_id"] for t in ok(client.get("/api/my-lessons/find-a-time", headers=h("payer_mv")))["times"]}


def test_a_settle_that_fails_rolls_the_move_back(client, db, opening, monkeypatch):
    """Lead, 17 Nov: the request settles in the move's own transaction, so a failed settle leaves the lesson unmoved."""
    from core import lesson_booking_requests as lbr
    before = lesson(db)
    req = ok(ask_move(client, opening))

    async def refuse(*args, **kwargs):
        raise HTTPException(409, {"code": "request_changed", "message": "This request changed. Review it again."})
    monkeypatch.setattr(lbr, "_settle", refuse)
    refused = decide(client, req, decision="approve")
    assert refused.status_code == 409 and code(refused) == "request_changed"
    unchanged(db, before)
    assert db.lesson_booking_requests.find_one({"id": req["id"]})["status"] == "pending"


def test_with_moves_switched_off_a_waiting_move_is_declined_not_approved(client, db, opening, monkeypatch):
    before = lesson(db)
    req = ok(ask_move(client, opening))
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,lesson_notices,client_cancel")
    refused = decide(client, req, decision="approve")
    assert refused.status_code == 409 and code(refused) == "moves_unavailable"
    unchanged(db, before)
    assert ok(decide(client, req, rid="mv-dec-2", decision="decline", reason="Not now."))["status"] == "declined"


def test_one_approved_request_per_booked_lesson_still_holds_and_an_old_index_is_replaced(client, db, opening):
    """The index keeps one approved request per booked lesson; approved moves, which book nothing, don't meet it.
    It has a new name, so code from before A2a, still running during a deploy or after a rollback, creates its own old
    index without meeting this one (independent review, 17 Nov); the old one, which moves would meet, is dropped."""
    from pymongo.errors import DuplicateKeyError
    old = {"name": "lesson_booking_requests_one_lesson", "partialFilterExpression": {"status": "approved"}}

    def plant_old():  # what code from before A2a creates
        if old["name"] not in db.lesson_booking_requests.index_information():
            db.lesson_booking_requests.create_index([("barn_id", 1), ("lesson_id", 1)], unique=True, **old)
    plant_old()
    lesson(db)
    ok(ask_move(client, opening))  # runs _indexes
    info = db.lesson_booking_requests.index_information()
    assert old["name"] not in info
    index = info["lesson_booking_requests_one_booked_lesson"]
    assert index["unique"] and index["partialFilterExpression"] == {"status": "approved", "lesson_id": {"$type": "string"}}
    plant_old()  # an old process creates it again mid-deploy: it raises nothing, and the next request drops it again
    assert client.get("/api/my-lessons/booking-requests", headers=h()).status_code == 200
    ok(ask_move(client, opening))  # a replay, which also runs _indexes
    assert old["name"] not in db.lesson_booking_requests.index_information()
    db.lesson_booking_requests.insert_one({"id": "x1", "barn_id": BARN, "status": "approved", "lesson_id": "l_booked", "create_request_id": "x1"})
    with pytest.raises(DuplicateKeyError):
        db.lesson_booking_requests.insert_one({"id": "x2", "barn_id": BARN, "status": "approved", "lesson_id": "l_booked", "create_request_id": "x2"})
    db.lesson_booking_requests.insert_many([{"id": f"m{i}", "barn_id": BARN, "status": "approved", "kind": "reschedule",
                                             "create_request_id": f"m{i}"} for i in (1, 2)])


def test_code_from_before_a2a_can_still_build_its_index_after_two_moves_in_a_barn(client, db, opening):
    """CodeRabbit, 17 Nov: approved moves once had no lesson_id, so two of them met as nulls in the old index, which
    code from before A2a (a rollback, or a process mid-deploy) creates on every request. Each approved move now holds a
    lesson_id of its own that names no lesson; the API shows none."""
    lesson(db)
    lesson(db, lid="l_mv2", start=at(DAY3, "17:00"))
    for lid, rid in (("l_mv", "a"), ("l_mv2", "b")):
        req = ok(ask_move(client, opening, lid=lid, day=DAY3 if lid == "l_mv" else DAY3 + timedelta(weeks=1), rid=f"mv-ask-{rid}"))
        done = ok(decide(client, req, rid=f"mv-dec-{rid}", decision="approve"))
        assert done["lesson_id"] is None and done["move_lesson_id"] == lid
    stored = [r["lesson_id"] for r in db.lesson_booking_requests.find({"status": "approved"})]
    assert len(set(stored)) == 2 and not any(db.lessons.find_one({"id": value}) for value in stored)
    if "lesson_booking_requests_one_lesson" in db.lesson_booking_requests.index_information():
        db.lesson_booking_requests.drop_index("lesson_booking_requests_one_lesson")
    db.lesson_booking_requests.create_index([("barn_id", 1), ("lesson_id", 1)], unique=True, name="lesson_booking_requests_one_lesson",
                                            partialFilterExpression={"status": "approved"})  # what old code builds: no error


@pytest.mark.parametrize("passes,expect", [("new_time", "time_passed"), ("lesson", "lesson_started")])
def test_a_time_that_passes_while_the_move_is_written_refuses_it(client, db, opening, monkeypatch, passes, expect):
    """CodeRabbit, 17 Nov: the clock is read again inside the move's transaction, after its last await (the lookup of
    the lesson's own start on the barn's clock), so a start that passes before then, even during that lookup, leaves
    the lesson unmoved: the new time, or the lesson's own (here 09:00, before the 10:00 time it moves to, so the clock
    can stand between them). The clock moves on during the lookup itself, so a read taken before it would miss it."""
    from core import lesson_move_requests as moves
    before = lesson(db, start=at(DAY3, "09:00"))
    req = ok(ask_move(client, opening))
    real_now, real_begins = moves._now, moves._lesson_begins
    late = {"at": None}
    inside = real_now() + timedelta(days=10) if passes == "new_time" else datetime.fromisoformat(at(DAY3, "09:01"))

    async def lookup_then_time_passes(db_, row):
        begins = await real_begins(db_, row)
        late["at"] = inside  # the clock moves on while the lookup runs
        return begins
    monkeypatch.setattr(moves, "_lesson_begins", lookup_then_time_passes)
    monkeypatch.setattr(moves, "_now", lambda: late["at"] or real_now())
    refused = decide(client, req, decision="approve")
    assert refused.status_code == 409 and code(refused) == expect, refused.text
    unchanged(db, before)
    assert db.lesson_booking_requests.find_one({"id": req["id"]})["status"] == "pending"


# --- Screen-truth follow-up (lead's reviewer, 17 Nov): what the screens need to say true things -----------------------

def test_a_move_request_says_how_long_the_lesson_is_now(client, db, opening):
    """The new time takes the opening's length, so both screens can say when that changes it (60 → 45 here)."""
    lesson(db)
    req = ok(ask_move(client, opening))
    assert (req["duration_min"], req["lesson_duration_min"]) == (45, 60)
    assert ok(client.get("/api/lesson-booking-requests", headers=h("trainer_mv")))["requests"][0]["lesson_duration_min"] == 60


def test_my_lessons_shows_a_waiting_move_on_its_lesson_and_only_while_it_waits(client, db, opening, monkeypatch):
    lesson(db)
    lesson(db, lid="l_other", start=at(DAY3, "17:00"))
    req = ok(ask_move(client, opening))
    rows = {r["id"]: r for r in ok(client.get("/api/my-lessons", headers=h()))["lessons"]}
    assert rows["l_mv"]["move_waiting"] == {"request_id": req["id"], "start_time": at(DAY3), "trainer_name": req["trainer_name"]}
    assert rows["l_other"]["move_waiting"] is None
    ok(decide(client, req, decision="decline", reason="Not that week."))
    assert {r["id"]: r for r in ok(client.get("/api/my-lessons", headers=h()))["lessons"]}["l_mv"]["move_waiting"] is None
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,lesson_notices,client_cancel")
    assert all("move_waiting" not in r for r in ok(client.get("/api/my-lessons", headers=h()))["lessons"])


@pytest.mark.parametrize("change,state", [(None, "scheduled"), ({"cancelled": True, "status": "cancelled"}, "cancelled"),
                                          ({"completed": True}, "completed"), ({"start_time": "MOVED"}, "moved"),
                                          # CodeRabbit, 17 Nov: approval refuses these as lesson_changed, so the lists say so
                                          ({"rider_id": "r_b"}, "changed"), ({"trainer_id": "trainer_2"}, "changed"),
                                          ({"substitute_rider_id": "r_b"}, "changed")])
def test_a_waiting_move_says_whether_its_lesson_is_still_as_asked(client, db, opening, change, state):
    """A waiting move's lesson can be cancelled, completed or moved by staff; both lists say so, so neither screen says
    "it stays booked" of a lesson that doesn't, nor offers an approval that would be refused."""
    lesson(db)
    req = ok(ask_move(client, opening))
    if change:
        db.lessons.update_one({"id": "l_mv"}, {"$set": {k: (at(DAY3, "16:00") if v == "MOVED" else v) for k, v in change.items()}})
    family = ok(client.get("/api/my-lessons/booking-requests", headers=h()))["requests"][0]
    staff = ok(client.get("/api/lesson-booking-requests", headers=h("trainer_mv")))["requests"][0]
    assert family["lesson_state"] == staff["lesson_state"] == state


def test_the_lists_give_the_lessons_length_now_not_when_asked(client, db, opening):
    """CodeRabbit, 17 Nov: a staff reschedule can change the length while a move waits; the screens say "it's N now"."""
    lesson(db)
    ok(ask_move(client, opening))
    db.lessons.update_one({"id": "l_mv"}, {"$set": {"duration_min": 30}})
    assert ok(client.get("/api/lesson-booking-requests", headers=h("trainer_mv")))["requests"][0]["lesson_duration_min"] == 30
    # With no length on the lesson now, none is given: the length when asked isn't passed off as today's (CodeRabbit).
    db.lessons.update_one({"id": "l_mv"}, {"$unset": {"duration_min": ""}})
    assert ok(client.get("/api/lesson-booking-requests", headers=h("trainer_mv")))["requests"][0]["lesson_duration_min"] is None
    # Nor for a lesson that's gone (soft-deleted), even with its length still on it (CodeRabbit, follow-up).
    db.lessons.update_one({"id": "l_mv"}, {"$set": {"duration_min": 30, "deleted_at": "2026-11-17T00:00:00+00:00"}})
    gone = ok(client.get("/api/lesson-booking-requests", headers=h("trainer_mv")))["requests"][0]
    assert (gone["lesson_state"], gone["lesson_duration_min"]) == ("gone", None)


def _after_the_checks(monkeypatch, write):
    """Run `write` once, after approval's checks and before the move's transaction (lesson_leases.check_lesson is
    called between them), as if another request committed in that gap."""
    from core import lesson_leases
    real, done = lesson_leases.check_lesson, {"once": False}

    async def check_then_write(*args, **kwargs):
        if not done["once"]:
            done["once"] = True
            write()
        return await real(*args, **kwargs)
    monkeypatch.setattr(lesson_leases, "check_lesson", check_then_write)


def test_a_hold_made_after_the_checks_still_refuses_the_move(client, db, opening, monkeypatch):
    """CodeRabbit, 17 Nov: the opening's holders are read again inside the move's transaction."""
    before = lesson(db)
    req = ok(ask_move(client, opening))
    _after_the_checks(monkeypatch, lambda: db.lesson_standing_commitments.insert_one({
        "id": "lsc_late", "barn_id": BARN, "opening_id": opening["id"], "rider_id": "r_b", "version": 1, "status": "active",
        "starts_on": DAY3.isoformat(), "ends_on": None}))
    refused = decide(client, req, decision="approve")
    assert refused.status_code == 409 and code(refused) == "time_taken", refused.text
    unchanged(db, before)
    assert db.lesson_booking_requests.find_one({"id": req["id"]})["status"] == "pending"


def test_a_hold_is_seen_however_many_later_commitments_the_opening_has(client, db, opening):
    """CodeRabbit, 17 Nov: the holds read is capped at 100 rows, so it reads only commitments that have started by the
    date; a hundred later ones (here, for the coming years) can't crowd out the one that holds it."""
    before = lesson(db)
    req = ok(ask_move(client, opening))
    db.lesson_standing_commitments.insert_many([
        {"id": f"lsc_later_{n}", "barn_id": BARN, "opening_id": opening["id"], "rider_id": "r_b", "version": 1, "status": "ended",
         "starts_on": (DAY3 + timedelta(weeks=10 + n)).isoformat(), "ends_on": (DAY3 + timedelta(weeks=10 + n)).isoformat(),
         "create_request_id": f"later-{n}"} for n in range(100)])
    # Read in ends_on order (the commitments index), so the holder ends after all hundred later ones.
    db.lesson_standing_commitments.insert_one({"id": "lsc_now", "barn_id": BARN, "opening_id": opening["id"], "rider_id": "r_b",
                                               "version": 1, "status": "active", "starts_on": DAY3.isoformat(),
                                               "ends_on": (DAY3 + timedelta(weeks=520)).isoformat(), "create_request_id": "now"})
    refused = decide(client, req, decision="approve")
    assert refused.status_code == 409 and code(refused) == "time_taken", refused.text
    unchanged(db, before)


def test_a_safety_stop_made_after_the_checks_still_refuses_the_move(client, db, opening, monkeypatch):
    """CodeRabbit, 17 Nov: active safety stops are read again inside the move's transaction."""
    before = lesson(db)
    req = ok(ask_move(client, opening))
    _after_the_checks(monkeypatch, lambda: db.safety_stops.insert_one(
        {"id": "ss_late", "barn_id": BARN, "subject_id": "r_a", "status": "active", "reason": "x"}))
    refused = decide(client, req, decision="approve")
    assert refused.status_code == 409 and "Safety Stop" in refused.text, refused.text
    unchanged(db, before)
    assert db.lesson_booking_requests.find_one({"id": req["id"]})["status"] == "pending"


def test_cancelling_a_lesson_closes_its_waiting_move(client, db, opening):
    """The family's cancel withdraws the move they asked for, with words saying why; approval would refuse it anyway."""
    lesson(db)
    req = ok(ask_move(client, opening))
    ok(client.post("/api/my-lessons/l_mv/cancel", headers=h(), json={"request_id": "mv-cancel-1"}))
    closed = db.lesson_booking_requests.find_one({"id": req["id"]})
    assert (closed["status"], closed["decision_reason"]) == ("withdrawn", "The lesson was cancelled.")
    assert closed["version"] == req["version"] + 1
    assert ok(client.get("/api/lesson-booking-requests", headers=h("trainer_mv")))["requests"] == []  # nothing left to answer


def test_a_failure_closing_the_move_never_fails_the_cancel_and_a_retry_closes_it(client, db, opening, monkeypatch):
    """Independent review, 17 Nov: the cancel is live and already done by then, so a failure closing the move is logged,
    not a 500 that skips the trainer's notice; a retry of the same cancel closes it."""
    from core import lesson_move_requests as moves
    lesson(db)
    req = ok(ask_move(client, opening))
    real = moves.close_waiting

    async def broken(*args, **kwargs):
        raise RuntimeError("database unavailable")
    monkeypatch.setattr(moves, "close_waiting", broken)
    done = ok(client.post("/api/my-lessons/l_mv/cancel", headers=h(), json={"request_id": "mv-cancel-1"}))
    assert done["status"] == "cancelled"
    assert db.lesson_booking_requests.find_one({"id": req["id"]})["status"] == "pending"
    monkeypatch.setattr(moves, "close_waiting", real)
    ok(client.post("/api/my-lessons/l_mv/cancel", headers=h(), json={"request_id": "mv-cancel-1"}))  # the same request again
    assert db.lesson_booking_requests.find_one({"id": req["id"]})["status"] == "withdrawn"


@pytest.mark.parametrize("subject", ["r_a", "h_mv"])
def test_approval_refuses_a_move_when_the_rider_or_horse_has_a_safety_stop(client, db, opening, subject):
    """Traced 17 Nov: the booking path checks safety stops and the staff move did not; a family's move now does."""
    db.horses.insert_one({"id": "h_mv", "barn_id": BARN, "name": "Hal", "status": "active"})
    before = lesson(db, horse_id="h_mv")
    req = ok(ask_move(client, opening))
    db.safety_stops.insert_one({"id": "ss_mv", "barn_id": BARN, "subject_id": subject, "status": "active", "reason": "x"})
    refused = decide(client, req, decision="approve")
    assert refused.status_code == 409 and "Safety Stop" in refused.text and "x" not in refused.json()["detail"].split()
    unchanged(db, before)
    assert db.lesson_booking_requests.find_one({"id": req["id"]})["status"] == "pending"


@pytest.mark.parametrize("record,flag", [("horse", {"safety_stop_active": True}), ("rider", {"suitability_status": "blocked"})])
def test_approval_refuses_a_move_when_the_rider_or_horse_record_carries_a_stop(client, db, opening, record, flag):
    """The booking path's check also reads the rider's and horse's own stop and suitability flags; a move's does too."""
    db.horses.insert_one({"id": "h_mv", "barn_id": BARN, "name": "Hal", "status": "active"})
    before = lesson(db, horse_id="h_mv")
    req = ok(ask_move(client, opening))
    (db.horses if record == "horse" else db.riders).update_one({"id": "h_mv" if record == "horse" else "r_a"}, {"$set": flag})
    refused = decide(client, req, decision="approve")
    assert refused.status_code == 409 and "Safety Stop" in refused.text, refused.text
    unchanged(db, before)


def test_approval_refuses_a_move_into_a_week_another_rider_now_holds(client, db, opening):
    """Traced 17 Nov: a standing hold made after the ask wasn't read at approval."""
    before = lesson(db)
    req = ok(ask_move(client, opening))
    ok(client.post(f"/api/lesson-openings/{opening['id']}/commitments", headers=h("trainer_mv"), json={
        "request_id": "mv-commit-b", "rider_id": "r_b", "starts_on": DAY3.isoformat()}))
    refused = decide(client, req, decision="approve")
    assert refused.status_code == 409 and code(refused) == "time_taken", refused.text
    unchanged(db, before)


def test_a_staff_move_is_unchanged_by_the_request_hook(client, db):
    """Lead, 17 Nov: with no hook passed, POST /lessons/{id}/reschedule moves as before and touches no request."""
    before = lesson(db)
    moved = ok(client.post("/api/lessons/l_mv/reschedule", headers=h("trainer_mv"),
                           json={"start_time": at(DAY3, "17:00"), "reason": "Arena free later"}))
    assert moved["start_time"] == at(DAY3, "17:00") and moved["id"] == "l_mv"
    row = db.lessons.find_one({"id": "l_mv"}, {"_id": 0})
    assert [(e["from"], e["to"], e["reason"]) for e in row["reschedule_history"]] == [(before["start_time"], at(DAY3, "17:00"), "Arena free later")]
    assert db.lesson_training_events.count_documents({"record_id": "l_mv", "event_type": "lesson.rescheduled"}) == 1
    assert db.lesson_booking_requests.count_documents({}) == 0
