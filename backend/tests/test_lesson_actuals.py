"""FF-15-R005: the horse actually used and attendance, recorded after a lesson, beside the planned horse.

Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_la"
ROLES = {"trainer_la": "trainer", "trainer_2": "trainer", "manager_la": "barn_manager", "owner_la": "horse_owner", "other_bm": "barn_manager"}
PAST = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
FUTURE = (datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")


def h(user="trainer_la"):
    barn = "barn_la_other" if user == "other_bm" else BARN
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], barn)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def code(response):
    return response.json()["detail"]["code"]


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "LA", "status": "active"}, {"id": "barn_la_other", "name": "O", "status": "active"}])
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                            "barn_id": "barn_la_other" if uid == "other_bm" else BARN, "email_verified": True,
                            "account_status": "active", "role_status": "active", "minor_status": "adult"})
    d.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Apple"}, {"id": "h2", "barn_id": BARN, "name": "Berry"},
                          {"id": "h_far", "barn_id": "barn_la_other", "name": "Far"}])
    d.riders.insert_one({"id": "r1", "barn_id": BARN, "full_name": "Ada", "minor_status": "adult", "account_user_id": "owner_la"})
    base = {"barn_id": BARN, "rider_id": "r1", "trainer_id": "trainer_la", "duration_min": 45, "updated_at": "2026-10-01T00:00:00+00:00"}
    d.lessons.insert_many([{**base, "id": "l_past", "start_time": PAST, "horse_id": "h1"},
                           {**base, "id": "l_nohorse", "start_time": PAST},
                           {**base, "id": "l_future", "start_time": FUTURE, "horse_id": "h1"},
                           {**base, "id": "l_cancelled", "start_time": PAST, "status": "cancelled", "cancelled": True},
                           {**base, "id": "l_other", "start_time": PAST, "trainer_id": "trainer_2"}])
    return d


def record(client, lesson="l_past", rid="la-rec-1", user="trainer_la", **body):
    return client.post(f"/api/lessons/{lesson}/actuals", headers=h(user), json={"request_id": rid, "attendance": "attended", **body})


def test_the_actual_horse_sits_beside_the_planned_one(client, db):
    view = ok(record(client, actual_horse_id="h2"))
    assert (view["planned_horse_id"], view["actual_horse_id"], view["attendance"]) == ("h1", "h2", "attended")
    stored = db.lessons.find_one({"id": "l_past"})
    assert stored["horse_id"] == "h1" and stored.get("completed") is not True  # planned kept; nothing completed


def test_a_lesson_booked_without_a_horse_records_its_actual_horse_later(client, db):
    assert ok(record(client, lesson="l_nohorse", actual_horse_id="h2"))["actual_horse_id"] == "h2"
    assert ok(record(client, lesson="l_past", rid="la-rec-2", actual_horse_id=None))["actual_horse_id"] is None


def test_a_correction_needs_a_reason_and_keeps_the_previous_value(client, db):
    ok(record(client, actual_horse_id="h2"))
    assert record(client, rid="la-rec-2", actual_horse_id="h1").status_code == 422
    fixed = ok(record(client, rid="la-rec-3", actual_horse_id="h1", attendance="attended", reason="Swapped at the mounting block"))
    assert fixed["history"][-1]["previous"] == {"actual_horse_id": "h2", "attendance": "attended"}
    assert fixed["history"][-1]["reason"] == "Swapped at the mounting block"
    assert code(record(client, rid="la-rec-4", actual_horse_id="h1", reason="again")) == "no_change"


def test_replays_and_reused_ids(client, db):
    first = ok(record(client, actual_horse_id="h2"))
    assert ok(record(client, actual_horse_id="h2"))["history"] == first["history"]
    assert code(record(client, attendance="no_show")) == "request_id_reused"


def test_not_before_the_lesson_and_not_for_a_cancelled_one(client, db):
    assert code(record(client, lesson="l_future")) == "not_yet"
    assert code(record(client, lesson="l_cancelled")) == "lesson_cancelled"


@pytest.mark.parametrize("body", [{"attendance": "maybe"}, {"actual_horse_id": "h_far"}, {"actual_horse_id": 7}])
def test_values_are_checked(client, db, body):
    assert record(client, **body).status_code == 422


def test_who_may_record(client, db):
    assert record(client, lesson="l_other").status_code == 404  # another trainer's lesson
    assert ok(record(client, lesson="l_other", user="manager_la"))["attendance"] == "attended"
    assert record(client, user="owner_la").status_code == 403
    assert record(client, user="other_bm").status_code == 404


def test_a_removed_custodian_horse_cannot_be_named(client, db):
    from core.horse_scope import REMOVED_FIELD
    db.horses.update_one({"id": "h2"}, {"$set": {REMOVED_FIELD: ["trainer_la"]}})
    assert record(client, actual_horse_id="h2").status_code == 422


def test_families_see_the_actuals_but_not_who_recorded_them(client, db):
    ok(record(client, actual_horse_id="h2"))
    rows = ok(client.get("/api/lessons", headers=h("owner_la")))
    mine = next(r for r in rows if r["id"] == "l_past")
    assert mine["actual_horse_id"] == "h2" and "actuals_history" not in mine


def test_recording_is_audited_and_the_switch_hides_it(client, db, monkeypatch):
    ok(record(client, actual_horse_id="h2"))
    assert db.audit_log.find_one({"action": "lesson.actuals_recorded", "resource_id": "l_past"})
    monkeypatch.delenv("TRAINING_FEATURES")
    assert record(client, rid="la-rec-9").status_code == 404


def test_a_non_staff_holder_of_training_write_cannot_record(client, db, monkeypatch):
    from core import permissions
    monkeypatch.setitem(permissions.CAPABILITIES, "training:write", permissions.CAPABILITIES["training:write"] | {"horse_owner"})
    assert record(client, user="owner_la").status_code == 403


def test_a_rescheduled_lesson_starts_a_fresh_record_and_keeps_the_old_one(client, db):
    ok(record(client, attendance="no_show"))
    later = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.lessons.update_one({"id": "l_past"}, {"$set": {"start_time": later}})  # a make-up, as reschedule leaves it
    fresh = ok(record(client, rid="la-rec-2", actual_horse_id="h2", attendance="attended"))  # no reason: not a correction
    first, second = fresh["history"]
    assert (first["attendance"], first["lesson_start_time"]) == ("no_show", PAST)
    assert (second["attendance"], second["lesson_start_time"], second["previous"]) == ("attended", later, None)


def test_an_attendance_only_correction(client, db):
    ok(record(client, actual_horse_id="h1"))
    fixed = ok(record(client, rid="la-rec-2", actual_horse_id="h1", attendance="no_show", reason="Rider never arrived"))
    assert fixed["attendance"] == "no_show" and fixed["history"][-1]["previous"]["attendance"] == "attended"


def test_a_late_cancel_is_recorded_before_the_start_and_has_no_horse(client, db):
    assert ok(record(client, lesson="l_future", attendance="late_cancel"))["attendance"] == "late_cancel"
    assert record(client, lesson="l_future", rid="la-rec-2", attendance="late_cancel", actual_horse_id="h1").status_code == 422


def test_recorded_actuals_stay_correctable_after_a_cancellation(client, db):
    ok(record(client, actual_horse_id="h1"))
    db.lessons.update_one({"id": "l_past"}, {"$set": {"status": "cancelled", "cancelled": True}})
    assert ok(record(client, rid="la-rec-2", actual_horse_id="h1", attendance="no_show", reason="Recorded in error"))["attendance"] == "no_show"


def test_a_naive_start_is_read_in_the_barns_zone(client, db):
    # A wall-clock time two hours ahead of UTC's: still ahead in Honolulu (UTC-10), long past in Kiritimati (UTC+14).
    soon = (datetime.now(timezone.utc) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")
    db.lessons.update_one({"id": "l_nohorse"}, {"$set": {"start_time": soon}})
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "Pacific/Honolulu"}})
    assert code(record(client, lesson="l_nohorse")) == "not_yet"
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "Pacific/Kiritimati"}})
    assert ok(record(client, lesson="l_nohorse", rid="la-rec-kir"))["attendance"] == "attended"


def test_completion_still_works_after_actuals_are_recorded(client, db):
    ok(record(client, actual_horse_id="h2"))
    done = client.post("/api/lessons/l_past/complete", headers=h(), json={})
    assert done.status_code == 200, done.text
    stored = db.lessons.find_one({"id": "l_past"})
    assert stored["completed"] is True and stored["actual_horse_id"] == "h2" and stored["horse_id"] == "h1"
