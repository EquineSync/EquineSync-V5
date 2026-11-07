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


def test_a_lesson_at_this_barn_is_still_read_once(client, guest):
    ok(publish(client))
    guest.lessons.insert_one({"id": "l_here", "barn_id": br.BARN, "trainer_id": GUEST, "rider_id": "r_b", "start_time": at_ten(), "duration_min": 45})
    assert br.DAY3.isoformat() not in times(client)


def test_a_booked_lesson_warns_a_manager_that_the_trainer_is_busy_and_names_nothing(client, guest):
    elsewhere(guest)
    start = at_ten()
    made = client.post("/api/lessons", headers=h("manager_br"), json={"rider_id": "r_a", "trainer_id": GUEST, "start_time": start, "duration_min": 45})
    assert OTHER not in made.text and SECRET not in made.text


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


def test_an_unreadable_read_past_the_bound_isn_t_clear(client, guest, monkeypatch):
    from core import trainer_elsewhere
    monkeypatch.setattr(trainer_elsewhere, "ROW_LIMIT", 1)
    ok(publish(client))
    far = datetime.now(timezone.utc) + timedelta(days=5)
    elsewhere(guest, lesson_id="l_1", start=f"{br.DAY3.isoformat()}T15:00:00+00:00")
    elsewhere(guest, lesson_id="l_2", start=far.isoformat())
    assert br.DAY3.isoformat() not in times(client), "a read that couldn't finish never says the trainer is free"
