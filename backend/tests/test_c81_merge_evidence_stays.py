"""Founder C93 and the lead (11 Nov 2026): a horse merge keeps evidence of what was done on the old profile.

- A recorded training-event result stays beside its entry (training_event_entries already stays).
- A signed rider assessment stays: it names the horse the skills were shown on.
- A provider's visit note stays beside its visit (provider_visits already stays).
- A planned ride stays beside its lease: a live lease already holds the merge, and a ridden or cancelled ride is a charge
  fact. Planned rides generate nothing, so they are no longer first in the move order.
- A lesson booking request still waiting for the trainer moves; an approved, declined or withdrawn one is a decision and
  stays.
- A lesson moving to the kept horse also meets that horse record's own safety flags, as POST /lessons refuses them.
"""
from __future__ import annotations

import pytest

from core import horse_merge_registry as registry
from core import horse_merge_run
from test_c81_merge_run import BARN, _finish, _lesson, _merge, _seed, switched_on  # noqa: F401 (fixture)


def _run(client):
    return _finish(client, _merge(client).json()["run"]["id"])


STAYING = [
    ("training_event_results", {"event_id": "ev1", "entry_id": "en1", "placing": 2}),
    ("rider_assessments", {"rider_id": "r1", "date": "2026-11-01", "skills": ["canter"]}),
    ("provider_visit_notes", {"visit_date": "2026-11-01", "note": "Shoes reset"}),
    ("planned_rides", {"status": "planned", "start_time": "2030-06-10T15:00:00+00:00", "lease_id": "l1"}),
    ("planned_rides", {"status": "ridden", "start_time": "2026-11-01T15:00:00+00:00", "lease_id": "l1"}),
]


@pytest.mark.parametrize("collection,fields", STAYING,
                         ids=["result", "assessment", "visit_note", "planned_ride", "ridden_ride"])
def test_evidence_stays_on_the_old_profile(client, isolated_app_database, collection, fields):
    db = isolated_app_database
    _seed(db)
    db[collection].insert_one({"id": "row", "barn_id": BARN, "horse_id": "h_dup", **fields})
    run = _run(client)
    assert run["state"] == "completed"
    assert db[collection].find_one({"id": "row"})["horse_id"] == "h_dup"
    assert collection in registry.STAYS and collection not in registry.MOVES


def test_planned_rides_are_no_longer_a_generator_first_in_the_move_order():
    assert "planned_rides" not in horse_merge_run.GENERATORS
    assert all(collection in registry.MOVES for collection in horse_merge_run._order())


def test_a_waiting_booking_request_moves_and_a_decided_one_stays(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.lesson_booking_requests.insert_many([
        {"id": status, "barn_id": BARN, "horse_id": "h_dup", "status": status, "start_time": "2030-06-10T15:00:00Z"}
        for status in ("pending", "approved", "declined", "withdrawn")])
    _run(client)
    where = {r["id"]: r["horse_id"] for r in db.lesson_booking_requests.find({}, {"_id": 0, "id": 1, "horse_id": 1})}
    assert where == {"pending": "h_main", "approved": "h_dup", "declined": "h_dup", "withdrawn": "h_dup"}


def test_a_moved_request_names_the_kept_horse_and_a_decided_one_keeps_its_name(client, isolated_app_database):
    """horse_name is a display copy of the requested horse's name (core/lesson_booking_requests): a request that moves
    names the kept horse, journalled with its reference; one that stays keeps the name it was decided under."""
    db = isolated_app_database
    _seed(db)
    db.lesson_booking_requests.insert_many([
        {"id": status, "barn_id": BARN, "horse_id": "h_dup", "horse_name": "comet", "status": status,
         "start_time": "2030-06-10T15:00:00Z"} for status in ("pending", "approved")])
    db.lesson_booking_requests.insert_one({"id": "unnamed", "barn_id": BARN, "horse_id": "h_dup", "status": "pending",
                                           "start_time": "2030-06-11T15:00:00Z"})
    _run(client)
    rows = {r["id"]: r for r in db.lesson_booking_requests.find({}, {"_id": 0})}
    assert (rows["pending"]["horse_id"], rows["pending"]["horse_name"]) == ("h_main", "Comet")
    assert (rows["approved"]["horse_id"], rows["approved"]["horse_name"]) == ("h_dup", "comet")
    assert rows["unnamed"]["horse_id"] == "h_main" and "horse_name" not in rows["unnamed"]   # nothing invented
    pending_id = db.lesson_booking_requests.find_one({"id": "pending"})["_id"]
    entry = db.horse_merge_move_items.find_one({"collection": "lesson_booking_requests", "row_id": pending_id})
    assert {"path": "horse_name", "before": "comet", "after": "Comet"} in entry["changes"], entry



def test_a_kept_horse_name_that_is_not_text_is_never_copied(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horses.update_one({"id": "h_main"}, {"$set": {"name": 7}})
    db.lesson_booking_requests.insert_one({"id": "pending", "barn_id": BARN, "horse_id": "h_dup", "horse_name": "comet",
                                           "status": "pending", "start_time": "2030-06-10T15:00:00Z"})
    _run(client)
    row = db.lesson_booking_requests.find_one({"id": "pending"})
    assert (row["horse_id"], row["horse_name"]) == ("h_main", "comet")

@pytest.mark.parametrize("flags,reason", [
    ({"safety_stop_active": True}, "a safety stop is active on the kept horse"),
    ({"suitability_status": "blocked"}, "a safety stop is active on the kept horse"),
    ({"suitability_status": 7}, "the kept horse's safety status couldn't be read"),
], ids=["stop_flag", "blocked_suitability", "malformed"])
def test_a_lesson_meets_the_kept_horses_own_safety_flags(client, isolated_app_database, flags, reason):
    db = isolated_app_database
    _seed(db)
    db.horses.update_one({"id": "h_main"}, {"$set": flags})
    db.lessons.insert_one(_lesson("clear", "h_dup"))
    run = _run(client)
    assert run["left"] == 1 and db.lessons.find_one({"id": "clear"})["horse_id"] == "h_dup"
    assert db.horse_merge_move_items.find_one({"collection": "lessons", "state": "left"})["reason"] == reason


def test_the_preview_names_the_evidence_that_stays(client, isolated_app_database):
    """The person merging is told what won't follow the horse: these stay on the old profile."""
    from test_c81_merge_run import _headers
    db = isolated_app_database
    _seed(db)
    for collection, fields in STAYING[:4]:
        db[collection].insert_one({"id": f"{collection}_row", "barn_id": BARN, "horse_id": "h_dup", **fields})
    preview = client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers()).json()
    # The lead, 15 Nov 2026 (after #1505): provider visit notes reach anyone only through a share the owner side gave,
    # so the preview never counts them for the person merging. They still stay on the old profile.
    assert preview["stays"] == {"training_event_results": 1, "rider_assessments": 1, "planned_rides": 1}, preview
    assert db.provider_visit_notes.find_one({"id": "provider_visit_notes_row"})["horse_id"] == "h_dup"
