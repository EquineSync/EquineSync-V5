"""Group joins ignore inactive history and prove later legacy rows are disjoint.

Real application/MongoDB. The first peer is booked through the group API. Dense
historical and malformed recorded rows are fixture inputs, never a substituted
availability answer. All date values come from the current gt fixture.
"""
from copy import deepcopy

import pytest
import test_lesson_group_openings as gt

db = gt.db
_dates_now = gt._dates_now


def _first_peer(client, db):
    opening = gt.ok(gt.make_group(client, rid="trainer-scan-opening"))
    first = gt.ok(gt.join(client, opening, rid="trainer-scan-first"))
    row = db.lessons.find_one({"id": first["lesson_id"]})
    assert row["group_opening_id"] == opening["id"] and row["group_date"] == gt.DAY3.isoformat()
    # Shared availability sorts by id. Keep a genuine conflict in its first page,
    # so a read cap cannot replace the strict same-group path with an unknown warning.
    assert row["id"] < "z-trainer-scan-0000", row["id"]
    return opening, first


def _this_date(client, opening):
    return next((entry for entry in gt.dates(client, user="rider_b")
                 if entry["opening_id"] == opening["id"] and entry["date"] == gt.DAY3.isoformat()), None)


def _second(client, opening):
    return gt.join(client, opening, rider="r_b", user="rider_b", rid="trainer-scan-second")


def _booked_twice(db, opening, joined):
    assert joined["opening_id"] == opening["id"] and joined["date"] == gt.DAY3.isoformat()
    assert joined["start_time"] == gt.slot() and joined["duration_min"] == 45
    assert db.lessons.count_documents({"group_opening_id": opening["id"], "group_date": gt.DAY3.isoformat()}) == 2
    assert db.lesson_group_join_receipts.count_documents({}) == 2
    assert db.audit_log.count_documents({"action": "lesson_group.joined"}) == 2


def _refused_without_join(client, db, opening, first):
    before = deepcopy(db.lessons.find_one({"id": first["lesson_id"]}))
    refused = _second(client, opening)
    assert refused.status_code == 409, refused.text
    assert gt.code(refused) == "trainer_busy", refused.text
    assert db.lessons.find_one({"id": first["lesson_id"]}) == before
    assert db.lessons.count_documents({"group_opening_id": opening["id"]}) == 1
    assert db.lesson_group_join_receipts.count_documents({}) == 1
    assert db.audit_log.count_documents({"action": "lesson_group.joined"}) == 1


@pytest.mark.parametrize("inactive", [
    {"status": "cancelled"}, {"status": "completed"}, {"status": "not_ridden"},
    {"cancelled": True}, {"completed": True},
], ids=["status-cancelled", "status-completed", "status-not-ridden", "cancelled-true", "completed-true"])
@pytest.mark.parametrize("first_check", ["discovery", "join"])
def test_inactive_history_cannot_consume_group_discovery_or_join_scan_caps(client, db, inactive, first_check):
    opening, _ = _first_peer(client, db)
    # Natural insertion order and the shared read's id ordering both put the
    # genuine group peer first. Only inactive historical rows take the next501 slots.
    db.lessons.insert_many([
        {"id": f"z-trainer-scan-{n:04}", "barn_id": gt.BARN, "trainer_id": "trainer_g", "rider_id": "r_c",
         "start_time": gt.slot(), "duration_min": 45, **inactive}
        for n in range(501)
    ])
    if first_check == "discovery":
        offered = _this_date(client, opening)
        assert offered is not None, "Inactive history hid an otherwise joinable group date."
        assert offered["places_left"] == 1 and offered["for_rider_ids"] == ["r_b"], offered
    joined = gt.ok(_second(client, opening))
    _booked_twice(db, opening, joined)
    shown = _this_date(client, opening)
    assert shown is not None and shown["places_left"] == 0 and shown["joined_rider_ids"] == ["r_b"], shown


@pytest.mark.parametrize("malformed", [
    {"status": ["cancelled"]}, {"cancelled": [True]}, {"completed": 1},
], ids=["status-array", "cancelled-array", "completed-number"])
def test_malformed_inactive_markers_still_refuse_a_live_private_overlap(client, db, malformed):
    opening, first = _first_peer(client, db)
    # _inactive accepts only scalar named statuses and actual boolTrue. Mongo
    # multikey matching/truthiness must not discard this real private conflict.
    gt.lesson(db, "z-trainer-scan-private", rider="r_c", **malformed)
    _refused_without_join(client, db, opening, first)
    assert _this_date(client, opening) is None


def _legacy_private(client, db, at, *, naive=False):
    # The normal create API supplies a duration. Removing it is an explicit
    # supported legacy-record fixture; the join itself always uses the real router.
    private = gt.ok(client.post("/api/lessons", headers=gt.h("trainer_g"), json={
        "rider_id": "r_c", "trainer_id": "trainer_g", "start_time": gt.slot(at=at), "duration_min": 45}))
    update = {"$unset": {"duration_min": ""}}
    if naive:
        update["$set"] = {"start_time": gt.slot(at=at).removesuffix("+00:00")}
    db.lessons.update_one({"id": private["id"]}, update)
    stored = db.lessons.find_one({"id": private["id"]})
    assert "duration_min" not in stored
    return stored


@pytest.mark.parametrize("at", ["10:45", "12:00"], ids=["exact-end", "later"])
def test_an_aware_later_start_proves_missing_duration_does_not_block_a_group(client, db, at):
    opening, _ = _first_peer(client, db)
    legacy = _legacy_private(client, db, at)
    offered = _this_date(client, opening)
    assert offered is not None and offered["places_left"] == 1, offered
    joined = gt.ok(_second(client, opening))
    _booked_twice(db, opening, joined)
    assert db.lessons.find_one({"id": legacy["id"]}) == legacy


@pytest.mark.parametrize("shape", ["earlier", "naive-later"])
def test_unknown_duration_cannot_infer_an_earlier_end_or_trust_a_naive_later_start(client, db, shape):
    opening, first = _first_peer(client, db)
    #09:00+legacy default60 ends exactly at10:00; that default is not proof
    # of the real end. A naive12:00 is likewise not a known UTC start.
    legacy = _legacy_private(client, db, "09:00" if shape == "earlier" else "12:00", naive=shape == "naive-later")
    _refused_without_join(client, db, opening, first)
    assert db.lessons.find_one({"id": legacy["id"]}) == legacy
