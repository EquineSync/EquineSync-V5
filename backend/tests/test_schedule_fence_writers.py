"""Every writer of a horse's, rider's or trainer's schedule takes their fences (core/schedule_fences.py).

A training session created or substituted, and a lesson moved, run in one snapshot transaction that bumps the
subjects' fences first, as a lesson booking, a substitution, a planned ride and a safety stop do. So two writers on
one subject never both commit on what they read: the later one waits, retries and sees the other. Concurrency is
shown directly: the test holds a fence in a transaction of its own (a booking in flight), the route waits on it, and
what the test commits in that transaction is what the route then sees. Real app and MongoDB (a replica set).
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from core import schedule_fences
from test_lesson_booking_requests import BARN, db, h, ok  # noqa: F401 (db is the shared fixture)


def _at(days, hour=10):
    return (datetime.now(timezone.utc) + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)


@pytest.fixture(autouse=True)
def _horses(db):
    db.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Apple"}, {"id": "h2", "barn_id": BARN, "name": "Berry"}])


def _lesson(db, lid, *, rider="r_a", horse="h1", trainer="trainer_br", start=None, minutes=45):
    db.lessons.insert_one({"id": lid, "barn_id": BARN, "rider_id": rider, "horse_id": horse, "trainer_id": trainer,
                           "start_time": (start or _at(4)).isoformat(), "duration_min": minutes, "status": "scheduled"})


class _Held:
    """A fence held in an open transaction, as a booking in flight holds it; ``commit`` lets the waiting route go."""

    def __init__(self, db, collection, subject_id):
        key = f"{BARN}:{collection}:{subject_id}"
        db[schedule_fences.COLLECTION].update_one({"_id": key}, {"$setOnInsert": {"revision": 0}}, upsert=True)
        self.db, self.session = db, db.client.start_session()
        self.session.start_transaction()
        db[schedule_fences.COLLECTION].update_one({"_id": key}, {"$inc": {"revision": 1}}, session=self.session)

    def commit(self, *writes):
        for write in writes:
            write(self.session)
        self.session.commit_transaction()
        self.session.end_session()


def _while_held(held, call, *writes):
    """Run ``call`` while ``held`` holds its fence: it must still be waiting after a while; then commit ``writes``."""
    out = {}
    worker = threading.Thread(target=lambda: out.setdefault("response", call()))
    worker.start()
    time.sleep(1.5)
    waiting = worker.is_alive()
    held.commit(*writes)
    worker.join(30)
    assert waiting, "the route did not wait on the held fence"
    return out["response"]


def test_a_training_session_waits_for_a_booking_holding_its_horse(client, db):
    held = _Held(db, "horses", "h1")
    response = _while_held(held, lambda: client.post("/api/training", headers=h("trainer_br"), json={
        "horse_id": "h1", "trainer_id": "trainer_br", "date": _at(3).date().isoformat()}))
    assert ok(response)["horse_id"] == "h1" and db.training.count_documents({"horse_id": "h1"}) == 1


def test_a_training_substitution_waits_for_a_booking_holding_its_new_horse(client, db):
    db.training.insert_one({"id": "t1", "barn_id": BARN, "horse_id": "h1", "trainer_id": "trainer_br",
                            "date": _at(3).date().isoformat(), "status": "scheduled"})
    held = _Held(db, "horses", "h2")
    response = _while_held(held, lambda: client.post("/api/training/t1/substitute", headers=h("trainer_br"),
                                                     json={"substitute_horse_id": "h2", "reason": "Swap"}))
    assert ok(response) and db.training.find_one({"id": "t1"})["substitute_horse_id"] == "h2"


def test_a_stop_committed_while_a_training_session_waits_refuses_it(client, db):
    held = _Held(db, "horses", "h1")
    response = _while_held(held, lambda: client.post("/api/training", headers=h("trainer_br"), json={
        "horse_id": "h1", "trainer_id": "trainer_br", "date": _at(3).date().isoformat()}),
        lambda s: db.safety_stops.insert_one({"id": "stop_h1", "barn_id": BARN, "subject_type": "horse",
                                              "subject_id": "h1", "status": "active"}, session=s))
    assert response.status_code == 409 and "Safety Stop" in response.text, response.text
    assert db.training.count_documents({}) == 0   # the route's checks before its transaction ran before the stop existed


def test_a_move_refuses_a_booking_committed_while_it_waited(client, db):
    """The move's checks before its transaction saw a clear time; the lesson booked meanwhile on its horse at the new
    time is seen inside the transaction, and the move is refused rather than double-booking the horse."""
    old, new = _at(4), _at(5)
    _lesson(db, "l_mine", start=old)
    held = _Held(db, "horses", "h1")
    response = _while_held(held, lambda: client.post("/api/lessons/l_mine/reschedule", headers=h("trainer_br"),
                                                     json={"start_time": new.isoformat(), "reason": "Moved"}),
                           lambda s: db.lessons.insert_one({"id": "l_other", "barn_id": BARN, "rider_id": "r_b",
                                                            "horse_id": "h1", "trainer_id": "trainer_2",
                                                            "start_time": new.isoformat(), "duration_min": 45,
                                                            "status": "scheduled"}, session=s))
    detail = response.json()["detail"]
    assert response.status_code == 409 and detail["code"] == "lesson_conflict_review_required", response.text
    assert "guardian" not in detail   # the transaction's own refusal, not the check before it (which names guardian)
    assert db.lessons.find_one({"id": "l_mine"})["start_time"] == old.isoformat()


def test_a_move_waits_for_the_fence_and_goes_ahead_when_the_time_stays_clear(client, db):
    _lesson(db, "l_mine")
    new = _at(5)
    held = _Held(db, "horses", "h1")
    response = _while_held(held, lambda: client.post("/api/lessons/l_mine/reschedule", headers=h("trainer_br"),
                                                     json={"start_time": new.isoformat(), "reason": "Moved"}))
    assert ok(response)["start_time"] == new.isoformat()


def test_a_move_to_a_time_already_past_is_a_correction_and_is_not_refused(client, db):
    past = _at(-1)
    _lesson(db, "l_mine")
    _lesson(db, "l_other", rider="r_b", trainer="trainer_2", start=past)
    ok(client.post("/api/lessons/l_mine/reschedule", headers=h("trainer_br"),
                   json={"start_time": past.isoformat(), "reason": "Recorded late"}))
