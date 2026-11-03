"""A substitution's own checks (lead ruling 3 Nov): routes/operations.py _substitution_plan and its transaction.

- A new horse or rider already booked then (a lesson, a training session, a lessee's planned ride) refuses the
  substitution, 409 horse_busy / rider_busy with the kinds only, as a move to that time would be; other overlaps, and
  a lesson already over, only warn.
- The write runs in one snapshot transaction on the subjects' fences, so a stop or a booking made meanwhile is seen.
- The Lessons screen's command runs the same checks first (core/lesson_substitution_guard.py), so a refused
  substitution, a safety stop included, is a rejected command, never one left pending.
Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core import schedule_fences
from test_lesson_booking_requests import BARN, db, h, ok  # noqa: F401 (db is the shared fixture)


def _at(days, hour=10):
    return (datetime.now(timezone.utc) + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0).isoformat()


START = _at(4)


@pytest.fixture(autouse=True)
def _horses(db):
    db.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Apple"}, {"id": "h2", "barn_id": BARN, "name": "Berry"}])


def _lesson(db, lid, *, rider="r_a", horse="h1", trainer="trainer_br", start=START, minutes=45):
    db.lessons.insert_one({"id": lid, "barn_id": BARN, "rider_id": rider, "horse_id": horse, "trainer_id": trainer,
                           "start_time": start, "duration_min": minutes, "status": "scheduled"})


def _substitute(client, lesson_id, **body):
    return client.post(f"/api/lessons/{lesson_id}/substitute", headers=h("trainer_br"), json={"reason": "Swap", **body})


def _refused(response, code, kinds):
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert (detail["code"], detail["with"]) == (code, kinds) and detail["message"]
    return detail


@pytest.mark.parametrize("busy_with", ["lesson", "planned_ride"])
def test_a_new_horse_already_booked_then_refuses_and_nothing_changes(client, db, busy_with):
    _lesson(db, "l_mine")
    if busy_with == "lesson":
        _lesson(db, "l_other", rider="r_b", horse="h2", trainer="trainer_2", start=_at(4, 10))
    else:
        db.planned_rides.insert_one({"id": "pr", "barn_id": BARN, "horse_id": "h2", "rider_user_id": "lessee_x",
                                     "start_time": START, "duration_min": 60, "status": "planned", "note": "Hack"})
    before = db.lessons.find_one({"id": "l_mine"}, {"_id": 0})
    detail = _refused(_substitute(client, "l_mine", substitute_horse_id="h2"), "horse_busy", [busy_with])
    assert "Hack" not in str(detail) and "lessee_x" not in str(detail)
    assert db.lessons.find_one({"id": "l_mine"}, {"_id": 0}) == before
    assert db.lesson_training_events.count_documents({"event_type": "lesson.substituted"}) == 0


def test_a_new_rider_already_booked_then_refuses(client, db):
    _lesson(db, "l_mine")
    _lesson(db, "l_other", rider="r_b", horse="h2", trainer="trainer_2")
    _refused(_substitute(client, "l_mine", substitute_rider_id="r_b"), "rider_busy", ["lesson"])


@pytest.mark.parametrize("prefilled", [False, True])
def test_an_overlap_on_a_subject_not_changed_only_warns(client, db, prefilled):
    """The Lessons screen sends the lesson's current rider and horse with every substitution (prefilled)."""
    _lesson(db, "l_mine")
    _lesson(db, "l_other", rider="r_b", horse="h1", trainer="trainer_2")   # the same horse, booked already
    current = {"substitute_rider_id": "r_a", "substitute_horse_id": "h1"} if prefilled else {}
    done = ok(_substitute(client, "l_mine", substitute_trainer_id="trainer_2", **current))
    assert done["substitute_trainer_id"] == "trainer_2"
    assert {"subject": "horse", "state": "recorded_conflict", "with": ["lesson"]} in done["overlaps"]


def test_a_free_horse_substitutes_and_its_fence_is_taken(client, db):
    _lesson(db, "l_mine")
    done = ok(_substitute(client, "l_mine", substitute_horse_id="h2"))
    assert done["substitute_horse_id"] == "h2" and "overlaps" not in done
    assert db[schedule_fences.COLLECTION].find_one({"_id": f"{BARN}:horses:h2"})["revision"] >= 1


def test_a_lesson_already_over_is_a_record_and_only_warns(client, db):
    past = _at(-1)
    _lesson(db, "l_mine", start=past)
    _lesson(db, "l_other", rider="r_b", horse="h2", trainer="trainer_2", start=past)
    done = ok(_substitute(client, "l_mine", substitute_horse_id="h2"))
    assert {"subject": "horse", "state": "recorded_conflict", "with": ["lesson"]} in done["overlaps"]


def test_the_transactions_own_check_refuses_what_the_first_read_missed(client, db, monkeypatch):
    """A booking made between the checks and the write: the overlap read inside the transaction sees it."""
    _lesson(db, "l_mine")
    _lesson(db, "l_other", rider="r_b", horse="h2", trainer="trainer_2")
    real = schedule_fences.lesson_overlaps

    async def first_read_clear(database, user, doc, session):
        return [] if session is None else await real(database, user, doc, session)
    monkeypatch.setattr(schedule_fences, "lesson_overlaps", first_read_clear)
    _refused(_substitute(client, "l_mine", substitute_horse_id="h2"), "horse_busy", ["lesson"])
    assert not db.lessons.find_one({"id": "l_mine"}).get("substitute_horse_id")


def test_a_stop_raised_after_the_first_checks_still_refuses(client, db, monkeypatch):
    _lesson(db, "l_mine")
    real = schedule_fences.bump_subject_fences

    async def stop_meanwhile(database, user, subjects, session):
        await database.safety_stops.insert_one({"id": "stop_h2", "barn_id": BARN, "subject_type": "horse",
                                                "subject_id": "h2", "status": "active"})
        await real(database, user, subjects, session)
    monkeypatch.setattr(schedule_fences, "bump_subject_fences", stop_meanwhile)
    response = _substitute(client, "l_mine", substitute_horse_id="h2")
    assert response.status_code == 409 and "Safety Stop" in response.text, response.text
    assert not db.lessons.find_one({"id": "l_mine"}).get("substitute_horse_id")


def _command(client, lesson_id, request_id, **payload):
    params = {"subject_id": lesson_id + ":substitute", "record_id": lesson_id}
    source = ok(client.get("/api/editor-sources/lesson_action", headers=h("trainer_br"), params=params))
    return client.post("/api/editor-commands/lesson_action/substitute", headers=h("trainer_br"), json={
        "request_id": request_id, "base_version": source["source_version"],
        "context": {**params, "source_version": "everyday-editor:v1"},
        "data": {"target_id": lesson_id, "payload": {"reason": "Swap", **payload}}})


@pytest.mark.parametrize("refusal", ["overlap", "safety_stop"])
def test_the_lessons_screen_substitution_is_rejected_not_left_pending(client, db, refusal):
    from core.editor_commands import COLLECTION
    _lesson(db, "l_mine")
    if refusal == "overlap":
        _lesson(db, "l_other", rider="r_b", horse="h2", trainer="trainer_2")
    else:
        db.horses.update_one({"id": "h2"}, {"$set": {"safety_stop_active": True}})
    refused = _command(client, "l_mine", "sub-cmd-0001", substitute_horse_id="h2")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "editor_command_rejected", refused.text
    assert db[COLLECTION].find_one({"request_id": "sub-cmd-0001"}) is None
    assert not db.lessons.find_one({"id": "l_mine"}).get("substitute_horse_id")
    # The screen's own payload for a new trainer: the current rider and horse sent with it.
    done = _command(client, "l_mine", "sub-cmd-0002", substitute_trainer_id="trainer_2",
                    substitute_rider_id="r_a", substitute_horse_id="h1")
    assert done.status_code == 200 and done.json()["state"] == "completed", done.text


def test_the_lessons_screen_is_told_of_an_overlap_it_did_not_change(client, db):
    _lesson(db, "l_mine")
    _lesson(db, "l_other", rider="r_b", horse="h1", trainer="trainer_2")
    done = _command(client, "l_mine", "sub-cmd-0003", substitute_trainer_id="trainer_2",
                    substitute_rider_id="r_a", substitute_horse_id="h1")
    assert done.status_code == 200, done.text
    assert {"subject": "horse", "state": "recorded_conflict", "with": ["lesson"]} in done.json()["result"]["overlaps"]
