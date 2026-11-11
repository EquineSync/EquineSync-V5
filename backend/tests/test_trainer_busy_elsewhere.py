"""A trainer teaching at another barn is busy here, and nothing here says where (FF-15-R001's precondition, lead 4 Nov).

Lessons, availability and fences are scoped to one barn, so a guest trainer's lesson at their home barn couldn't be seen,
and the same instant could be offered and approved here. Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import test_lesson_booking_requests as br
from core import schedule_fences
from test_lesson_booking_requests import ask, code, db, decide, h, ok  # noqa: F401 (shared fixtures)
from test_training_member_checks import GUEST, guest, offered, publish  # noqa: F401 (shared fixtures)

OTHER = "barn_other"
SECRET = "Secret Rider At The Other Barn"


def at_ten(day=None):
    return f"{(day or br.DAY3).isoformat()}T10:00:00+00:00"


def elsewhere(database, *, lesson_id="l_elsewhere", barn=OTHER, start=None, trainer=GUEST, **fields):
    database.lessons.insert_one({"id": lesson_id, "barn_id": barn, "trainer_id": trainer, "rider_id": "r_elsewhere", "rider_name": SECRET,
                                 "start_time": start or at_ten(), "duration_min": 45, "status": "scheduled", **fields})


def times(client):
    return [t["date"] for t in offered(client)]


def test_a_time_the_trainer_teaches_elsewhere_isn_t_offered(client, guest):
    ok(publish(client))
    assert br.DAY3.isoformat() in times(client), "the control: with no lesson elsewhere it is offered"
    elsewhere(guest)
    assert br.DAY3.isoformat() not in times(client)


@pytest.mark.parametrize("fields", [
    {"cancelled": True}, {"status": "cancelled"}, {"deleted_at": "2026-01-01T00:00:00+00:00"}, {"substitute_trainer_id": "someone_else"},
    {"trainer": "another_trainer"}, {"start": None},
], ids=["cancelled", "status-cancelled", "deleted", "substituted-away", "another-trainer", "another-time"])
def test_what_doesn_t_keep_them_busy_elsewhere_still_leaves_it_offered(client, guest, fields):
    ok(publish(client))
    elsewhere(guest, **{**fields, "start": at_ten() if "start" not in fields else f"{br.DAY3.isoformat()}T15:00:00+00:00"})
    assert br.DAY3.isoformat() in times(client)


def test_a_substitute_teaching_elsewhere_is_busy(client, guest):
    ok(publish(client))
    elsewhere(guest, trainer="someone_else", substitute_trainer_id=GUEST)
    assert br.DAY3.isoformat() not in times(client)


def test_a_lesson_elsewhere_ending_as_this_one_starts_is_no_clash(client, guest):
    ok(publish(client))
    elsewhere(guest, start=f"{br.DAY3.isoformat()}T09:15:00+00:00")
    assert br.DAY3.isoformat() in times(client)


@pytest.mark.parametrize("minutes", [45, None, 0], ids=["its-own-length", "no-length", "zero-length"])
def test_a_lesson_elsewhere_running_into_this_one_is_a_clash(client, guest, minutes):
    ok(publish(client))
    elsewhere(guest, start=f"{br.DAY3.isoformat()}T09:30:00+00:00", duration_min=minutes)  # a bad length reads as 60 minutes
    assert br.DAY3.isoformat() not in times(client)


def test_a_read_that_exactly_fills_its_bound_is_complete(client, guest, monkeypatch):
    from core import trainer_elsewhere
    monkeypatch.setattr(trainer_elsewhere, "ROW_LIMIT", 1)
    ok(publish(client))
    elsewhere(guest, start=f"{br.DAY3.isoformat()}T15:00:00+00:00")
    assert br.DAY3.isoformat() in times(client)


def test_a_wall_clock_time_elsewhere_is_read_on_that_barn_s_clock(client, guest):
    guest.barns.insert_one({"id": OTHER, "name": "Other", "status": "active", "timezone": "Pacific/Honolulu"})
    ok(publish(client))
    elsewhere(guest, start=f"{br.DAY3.isoformat()}T00:00:00")  # midnight in Honolulu is 10:00 UTC, when the opening runs
    assert br.DAY3.isoformat() not in times(client)


def test_a_start_that_can_t_be_read_elsewhere_blocks_its_day(client, guest):
    ok(publish(client))
    elsewhere(guest, start=f"{br.DAY3.isoformat()}Tnot-a-time")
    assert br.DAY3.isoformat() not in times(client)


def test_a_request_is_refused_as_any_taken_time_is(client, guest):
    opening = ok(publish(client))
    elsewhere(guest)
    refused = ask(client, opening)
    assert refused.status_code == 409 and code(refused) == "time_taken"


def test_the_refusal_is_the_same_wherever_the_clash_is(client, guest):
    opening = ok(publish(client))
    elsewhere(guest)
    there = ask(client, opening)
    guest.lessons.delete_many({})
    guest.lessons.insert_one({"id": "l_here", "barn_id": br.BARN, "trainer_id": GUEST, "rider_id": "r_b", "start_time": at_ten(), "duration_min": 45})
    here = ask(client, opening)
    assert (there.status_code, there.json()) == (here.status_code, here.json())


def test_an_approval_can_t_book_over_a_lesson_that_arrived_elsewhere(client, guest):
    opening = ok(publish(client))
    request = ok(ask(client, opening))
    elsewhere(guest)
    refused = decide(client, request, user="manager_br", decision="approve")
    assert refused.status_code == 409 and code(refused) == "trainer_busy"
    assert guest.lessons.count_documents({"barn_id": br.BARN}) == 0


def test_nothing_about_the_other_barn_shows_in_any_answer(client, guest):
    opening = ok(publish(client))
    request = ok(ask(client, opening))
    elsewhere(guest)
    answers = [client.get("/api/my-lessons/find-a-time", headers=h()), ask(client, opening, rid="br-ask-2"),
               decide(client, request, user="manager_br", decision="approve")]
    for answer in answers:
        assert not any(word in answer.text for word in (OTHER, SECRET, "r_elsewhere", "l_elsewhere"))


def test_a_failed_read_elsewhere_leaves_only_the_trainer_unknown(client, guest, monkeypatch):
    from core import trainer_elsewhere
    opening = ok(publish(client))
    request = ok(ask(client, opening))

    async def down(*args, **kwargs):
        raise RuntimeError("no read today")

    monkeypatch.setattr(trainer_elsewhere, "read", down)
    done = ok(decide(client, request, user="manager_br", decision="approve"))
    assert done["overlaps"] == [{"subject": "trainer", "state": "unknown"}], "the rider was read here and stays clear"


def test_a_lesson_at_this_barn_is_still_read_once(client, guest):
    ok(publish(client))
    guest.lessons.insert_one({"id": "l_here", "barn_id": br.BARN, "trainer_id": GUEST, "rider_id": "r_b", "start_time": at_ten(), "duration_min": 45})
    assert br.DAY3.isoformat() not in times(client)


def test_a_booked_lesson_warns_a_manager_that_the_trainer_is_busy_and_names_nothing(client, guest):
    elsewhere(guest)
    made = ok(client.post("/api/lessons", headers=h("manager_br"), json={"rider_id": "r_a", "trainer_id": GUEST, "start_time": at_ten(), "duration_min": 45}))
    assert made["overlaps"] == [{"subject": "trainer", "state": "recorded_conflict", "with": ["lesson"]}]
    assert OTHER not in str(made) and SECRET not in str(made)


def test_a_reschedule_is_refused_the_same_way_wherever_the_clash_is(client, guest):
    start = f"{(br.DAY3 + timedelta(days=1)).isoformat()}T10:00:00+00:00"
    guest.lessons.insert_one({"id": "l_move", "barn_id": br.BARN, "trainer_id": GUEST, "rider_id": "r_a", "start_time": start, "duration_min": 45, "status": "scheduled"})
    elsewhere(guest)
    there = client.post("/api/lessons/l_move/reschedule", headers=h("manager_br"), json={"start_time": at_ten(), "reason": "Move"})
    guest.lessons.delete_many({"id": "l_elsewhere"})
    guest.lessons.insert_one({"id": "l_here", "barn_id": br.BARN, "trainer_id": GUEST, "rider_id": "r_b", "start_time": at_ten(), "duration_min": 45})
    here = client.post("/api/lessons/l_move/reschedule", headers=h("manager_br"), json={"start_time": at_ten(), "reason": "Move"})
    assert there.status_code == here.status_code == 409
    assert there.json()["detail"].keys() == here.json()["detail"].keys(), "the shape can't say which barn it was"


def standing(database, *, barn=OTHER, trainer=GUEST, day=None, start="10:00", starts_on=None, ends_on=None, zone="UTC", **opening):
    day = day or br.DAY3
    database.barns.update_one({"id": barn}, {"$setOnInsert": {"name": "Other", "status": "active", "timezone": zone}}, upsert=True)
    database.lesson_openings.insert_one({"id": "o_there", "barn_id": barn, "trainer_user_id": trainer, "status": "active", "weekday": day.weekday(),
                                         "start": start, "duration_min": 45, "valid_from": (br.TODAY - timedelta(days=30)).isoformat(), **opening})
    database.lesson_standing_commitments.insert_one({"id": "c_there", "barn_id": barn, "opening_id": "o_there", "rider_id": "r_elsewhere", "status": "active",
                                                     "starts_on": starts_on or (br.TODAY - timedelta(days=7)).isoformat(), "ends_on": ends_on})


def test_a_standing_hold_at_another_barn_isn_t_offered_here(client, guest):
    ok(publish(client))
    standing(guest)
    assert br.DAY3.isoformat() not in times(client)


@pytest.mark.parametrize("kwargs", [{"ends_on": "PAST"}, {"starts_on": "FUTURE"}, {"start": "15:00"}], ids=["ended", "not-begun", "another-time"])
def test_a_standing_hold_that_doesn_t_reach_this_time_leaves_it_offered(client, guest, kwargs):
    values = {"PAST": (br.TODAY - timedelta(days=1)).isoformat(), "FUTURE": (br.DAY3 + timedelta(days=60)).isoformat()}
    ok(publish(client))
    standing(guest, **{key: values.get(value, value) for key, value in kwargs.items()})
    assert br.DAY3.isoformat() in times(client)


@pytest.mark.parametrize("opening", [{"status": "archived"}, {"valid_to": "PAST"}, {"valid_from": "FUTURE"}],
                         ids=["archived", "opening-ended", "opening-not-begun"])
def test_a_hold_on_an_opening_that_doesn_t_run_then_leaves_it_offered(client, guest, opening):
    values = {"PAST": (br.TODAY - timedelta(days=1)).isoformat(), "FUTURE": (br.DAY3 + timedelta(days=60)).isoformat()}
    ok(publish(client))
    standing(guest, **{key: values.get(value, value) for key, value in opening.items()})
    assert br.DAY3.isoformat() in times(client)


def test_a_standing_hold_elsewhere_is_read_on_that_barn_s_clock(client, guest):
    from zoneinfo import ZoneInfo
    ok(publish(client))
    local = datetime.fromisoformat(at_ten()).astimezone(ZoneInfo("America/New_York"))  # 10:00 UTC on the opening's day, in New York
    standing(guest, zone="America/New_York", day=local.date(), start=local.strftime("%H:%M"))
    assert br.DAY3.isoformat() not in times(client)


def test_a_standing_hold_at_another_barn_refuses_a_request_and_an_approval(client, guest):
    opening = ok(publish(client))
    request = ok(ask(client, opening))
    standing(guest)
    assert code(ask(client, opening, rid="br-ask-2")) == "time_taken"
    assert code(decide(client, request, user="manager_br", decision="approve")) == "trainer_busy"


def commit(client, opening, rider="r_a", rid="commit-1"):
    return client.post(f"/api/lesson-openings/{opening['id']}/commitments", headers=h("manager_br"), json={
        "request_id": rid, "rider_id": rider, "starts_on": br.DAY3.isoformat()})


def test_a_trainer_can_t_be_held_every_week_at_two_barns(client, guest):
    opening = ok(publish(client))
    standing(guest)
    refused = commit(client, opening)
    assert refused.status_code == 409 and code(refused) == "opening_taken"
    assert OTHER not in refused.text


@pytest.mark.parametrize("weeks", [3, 40], ids=["soon", "months-later"])
def test_a_later_standing_hold_elsewhere_stops_a_new_one_too(client, guest, weeks):
    opening = ok(publish(client))
    standing(guest, starts_on=(br.DAY3 + timedelta(weeks=weeks)).isoformat())
    assert commit(client, opening).status_code == 409


def test_a_hold_elsewhere_after_this_opening_ends_doesn_t_stop_it(client, guest):
    opening = ok(client.post("/api/lesson-openings", headers=h("manager_br"), json={
        "request_id": "tm-open-short", "trainer_user_id": GUEST, "weekday": br.WEEKDAY, "start": "10:00", "duration_min": 45,
        "valid_from": br.TODAY.isoformat(), "valid_to": (br.DAY3 + timedelta(weeks=2)).isoformat(), "audience": {"kind": "all_riders"},
        "notice_hours": 24, "horizon_days": 14}))
    standing(guest, starts_on=(br.DAY3 + timedelta(weeks=5)).isoformat())
    ok(commit(client, opening))


def test_a_hold_here_waits_for_a_booking_going_through_at_another_barn(client, guest):
    """A booking at the other barn holds the trainer's fence uncommitted. The hold here conflicts on it, retries after it
    commits, and goes ahead (a single lesson doesn't stop a hold), so the two did meet on the fence."""
    import threading
    import time
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    opening = ok(publish(client))
    fence = schedule_fences._key({"barn_id": OTHER}, "trainers", GUEST)
    for name in ("lesson_subject_fences", "lesson_standing_commitments"):
        if name not in guest.list_collection_names():
            guest.create_collection(name)
    guest.lesson_subject_fences.update_one({"_id": fence}, {"$setOnInsert": {"revision": 0}}, upsert=True)
    result = {}
    with guest.client.start_session() as session:
        session.start_transaction(read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"))
        guest.lesson_subject_fences.update_one({"_id": fence}, {"$inc": {"revision": 1}}, session=session)
        worker = threading.Thread(target=lambda: result.update(answer=commit(client, opening)))
        worker.start()
        time.sleep(1.5)
        assert worker.is_alive(), "waiting on the trainer's fence"
        session.commit_transaction()
    worker.join(30)
    assert result["answer"].status_code == 200, result["answer"].text


def test_a_hold_here_on_another_opening_isn_t_read_as_elsewhere(client, guest):
    """Two openings here for one trainer at one time can both be held, as on main: that's this barn's own schedule."""
    first, second = ok(publish(client)), ok(publish(client, rid="tm-open-twin"))
    ok(commit(client, first))
    ok(commit(client, second, rider="r_b", rid="commit-2"))


def test_this_barn_s_lessons_never_fill_the_bound(client, guest, monkeypatch):
    from core import trainer_elsewhere
    monkeypatch.setattr(trainer_elsewhere, "ROW_LIMIT", 1)
    ok(publish(client))
    for number in (1, 2):
        guest.lessons.insert_one({"id": f"l_here_{number}", "barn_id": br.BARN, "trainer_id": GUEST, "rider_id": "r_b",
                                  "start_time": f"{br.DAY3.isoformat()}T1{number + 4}:00:00+00:00", "duration_min": 45})
    assert br.DAY3.isoformat() in times(client), "a trainer busy here at other hours still has this time"


def change(client, opening, rid="change-1", **fields):
    return client.patch(f"/api/lesson-openings/{opening['id']}", headers=h("manager_br"),
                        json={"request_id": rid, "version": opening["version"], **fields})


def short_opening(client, weeks=2):
    return ok(client.post("/api/lesson-openings", headers=h("manager_br"), json={
        "request_id": f"tm-open-{weeks}", "trainer_user_id": GUEST, "weekday": br.WEEKDAY, "start": "10:00", "duration_min": 45,
        "valid_from": br.TODAY.isoformat(), "valid_to": (br.DAY3 + timedelta(weeks=weeks)).isoformat(), "audience": {"kind": "all_riders"},
        "notice_hours": 24, "horizon_days": 14}))


@pytest.mark.parametrize("valid_to", [None, "LATER"], ids=["no-end", "later-end"])
def test_lengthening_a_held_opening_meets_a_hold_elsewhere(client, guest, valid_to):
    opening = short_opening(client)
    ok(commit(client, opening))
    standing(guest, starts_on=(br.DAY3 + timedelta(weeks=5)).isoformat())
    held = ok(client.get("/api/lesson-openings", headers=h("manager_br")))["openings"][0]
    refused = change(client, held, valid_to=(br.DAY3 + timedelta(weeks=20)).isoformat() if valid_to else None)
    assert refused.status_code == 409 and code(refused) == "opening_taken"


def test_lengthening_a_held_opening_waits_for_a_booking_going_through_at_another_barn(client, guest):
    import threading
    import time
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    opening = short_opening(client)
    ok(commit(client, opening))
    held = ok(client.get("/api/lesson-openings", headers=h("manager_br")))["openings"][0]
    fence = schedule_fences._key({"barn_id": OTHER}, "trainers", GUEST)
    guest.lesson_subject_fences.update_one({"_id": fence}, {"$setOnInsert": {"revision": 0}}, upsert=True)
    result = {}
    with guest.client.start_session() as session:
        session.start_transaction(read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"))
        guest.lesson_subject_fences.update_one({"_id": fence}, {"$inc": {"revision": 1}}, session=session)
        worker = threading.Thread(target=lambda: result.update(answer=change(client, held, valid_to=None)))
        worker.start()
        time.sleep(1.5)
        assert worker.is_alive(), "waiting on the trainer's fence"
        session.commit_transaction()
    worker.join(30)
    assert result["answer"].status_code == 200, result["answer"].text


def test_lengthening_an_opening_nobody_holds_needs_no_check(client, guest):
    opening = short_opening(client)
    standing(guest, starts_on=(br.DAY3 + timedelta(weeks=5)).isoformat())
    ok(change(client, opening, valid_to=None))


def test_a_single_lesson_elsewhere_doesn_t_stop_a_standing_hold(client, guest):
    opening = ok(publish(client))
    elsewhere(guest)
    ok(commit(client, opening))


def test_a_barn_they_no_longer_work_at_doesn_t_keep_them_busy(client, guest):
    ok(publish(client))
    guest.users.update_one({"id": GUEST}, {"$set": {"barn_id": br.BARN}})
    guest.account_memberships.delete_many({"user_id": GUEST})
    elsewhere(guest, barn="barn_they_left")
    standing(guest, barn="barn_they_left", start="10:00")
    assert br.DAY3.isoformat() in times(client)


def test_a_barn_they_work_at_by_membership_keeps_them_busy(client, guest):
    from test_training_member_checks import membership
    ok(publish(client))
    guest.account_memberships.insert_one({**membership(barn_id="barn_third"), "id": "m_third"})
    elsewhere(guest, barn="barn_third")
    assert br.DAY3.isoformat() not in times(client)


@pytest.mark.parametrize("fields", [{"completed": True}, {"status": "completed"}], ids=["flag", "status"])
def test_a_lesson_finished_early_elsewhere_frees_the_time(client, guest, fields):
    ok(publish(client))
    elsewhere(guest, **fields)
    assert br.DAY3.isoformat() in times(client)


def test_a_lesson_naming_the_trainer_the_old_way_counts(client, guest):
    ok(publish(client))
    elsewhere(guest, trainer=None, trainer_user_id=GUEST)
    assert br.DAY3.isoformat() not in times(client)


def test_a_time_stored_on_the_far_side_of_the_date_line_is_read(client, guest):
    opening = ok(publish(client))
    elsewhere(guest, start=f"{(br.DAY3 + timedelta(days=1)).isoformat()}T00:00:00+14:00")  # 10:00 UTC on the day of the opening
    assert code(ask(client, opening)) == "time_taken"


def test_one_trainer_s_full_read_doesn_t_hide_another_trainer_s_times(client, guest, monkeypatch):
    from core import trainer_elsewhere
    from test_training_member_checks import membership
    ok(publish(client))
    guest.users.insert_one({"id": "busy_tr", "email": "busy@example.test", "full_name": "Busy", "role": "trainer", "barn_id": OTHER,
                            "email_verified": True, "account_status": "active", "role_status": "active"})
    guest.account_memberships.insert_one({**membership(user_id="busy_tr"), "id": "m_busy"})
    ok(publish(client, trainer="busy_tr", rid="tm-open-2"))
    monkeypatch.setattr(trainer_elsewhere, "ROW_LIMIT", 1)
    for number in (1, 2):
        elsewhere(guest, lesson_id=f"l_b{number}", trainer="busy_tr", start=f"{br.DAY3.isoformat()}T1{number + 4}:00:00+00:00")
    trainers = [t["opening_id"] for t in offered(client)]
    assert len(set(trainers)) == 1, "only the trainer whose read filled up loses their times"


def test_a_booking_at_the_edge_of_the_calendar_is_unknown_not_a_500(client, guest):
    made = client.post("/api/lessons", headers=h("manager_br"), json={"rider_id": "r_a", "trainer_id": GUEST, "start_time": "9999-12-30T12:00:00+00:00", "duration_min": 45})
    assert made.status_code != 500, made.text


def test_two_barns_share_one_fence_for_a_trainer():
    a, b = {"barn_id": "barn_a"}, {"barn_id": "barn_b"}
    assert schedule_fences._key(a, "trainers", "t1") == schedule_fences._key(b, "trainers", "t1")
    assert schedule_fences._key(a, "riders", "r1") != schedule_fences._key(b, "riders", "r1")
    assert schedule_fences._key(a, "horses", "h1") != schedule_fences._key(b, "horses", "h1")


def test_a_start_that_can_t_be_read_elsewhere_warns_and_still_books_as_it_does_here(client, guest):
    opening = ok(publish(client))
    request = ok(ask(client, opening))
    elsewhere(guest, start=f"{br.DAY3.isoformat()}Tnot-a-time")
    done = ok(decide(client, request, user="manager_br", decision="approve"))
    assert done["status"] == "approved" and done["overlaps"] == [{"subject": "trainer", "state": "unknown"}]


def test_an_approval_waits_for_a_booking_going_through_at_another_barn(client, guest):
    """Deterministic: a booking at the other barn holds the trainer's fence uncommitted. The approval here conflicts on
    it, retries after it commits, sees that lesson and is refused. Without a shared fence each barn books past the other."""
    import threading
    import time
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    opening = ok(publish(client))
    request = ok(ask(client, opening))
    fence = schedule_fences._key({"barn_id": OTHER}, "trainers", GUEST)
    for name in ("lessons", "safety_stops", "lesson_subject_fences"):
        if name not in guest.list_collection_names():
            guest.create_collection(name)
    guest.lesson_subject_fences.update_one({"_id": fence}, {"$setOnInsert": {"revision": 0}}, upsert=True)
    result = {}
    with guest.client.start_session() as session:
        session.start_transaction(read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"))
        guest.lesson_subject_fences.update_one({"_id": fence}, {"$inc": {"revision": 1}}, session=session)
        guest.lessons.insert_one({"id": "l_racing", "barn_id": OTHER, "rider_id": "r_elsewhere", "trainer_id": GUEST,
                                  "start_time": ok(client.get("/api/lesson-booking-requests", headers=h("manager_br")))["requests"][0]["start_time"],
                                  "duration_min": 45}, session=session)
        worker = threading.Thread(target=lambda: result.update(answer=decide(client, request, user="manager_br", decision="approve")))
        worker.start()
        time.sleep(1.5)
        assert worker.is_alive(), "waiting on the trainer's fence, not booking past the uncommitted lesson"
        session.commit_transaction()
    worker.join(30)
    assert code(result["answer"]) == "trainer_busy", result["answer"].text
    assert guest.lessons.count_documents({"barn_id": br.BARN}) == 0


def test_a_read_cut_off_at_its_bound_isn_t_clear(client, guest, monkeypatch):
    from core import trainer_elsewhere
    monkeypatch.setattr(trainer_elsewhere, "ROW_LIMIT", 1)
    ok(publish(client))
    far = datetime.now(timezone.utc) + timedelta(days=5)
    elsewhere(guest, lesson_id="l_1", start=f"{br.DAY3.isoformat()}T15:00:00+00:00")
    elsewhere(guest, lesson_id="l_2", start=far.isoformat())
    assert br.DAY3.isoformat() not in times(client), "a read that couldn't finish never says the trainer is free"
