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


FAMILY_KEYS = {"id", "rider_id", "start_time", "duration_min", "trainer_name", "horse_name", "actual_horse_id",
               "location_name", "location_source", "status", "completed", "outcome"}


def test_a_family_reads_only_the_shared_projection_even_for_a_stopped_lesson(client, db):
    """FF-15-R010 (lead, 3 Nov): a family's GET /lessons is the /my-lessons projection, never the stored row."""
    private = {"cancel_reason": "Safety stop: PRIVATE-STOP-REASON", "notes": "PRIVATE-TRAINER-NOTE",
               "completion_notes": "PRIVATE-COMPLETION-NOTE", "guardian_state_token": "PRIVATE-TOKEN",
               "guardian_guard_scope_reference": "PRIVATE-SCOPE", "package_credit_purchase_id": "PRIVATE-PURCHASE",
               "package_credit_event_id": "PRIVATE-EVENT", "lesson_credits_remaining": 7, "substitution_reason": "PRIVATE-SUB",
               "cancel_request": {"id": "PRIVATE-RID", "hash": "x", "by": "trainer_la"}, "editor_proofs": [{"request_id": "PRIVATE-PROOF"}],
               "actuals_history": [{"by": "PRIVATE-HISTORY"}]}
    db.lessons.update_one({"id": "l_past"}, {"$set": {**private, "completed": True, "attendance": "no_show"}})
    db.lessons.update_one({"id": "l_cancelled"}, {"$set": {**private, "safety_stop": True, "safety_stop_id": "PRIVATE-STOP-ID"}})
    db.lessons.insert_one({"id": "l_deleted", "barn_id": BARN, "rider_id": "r1", "trainer_id": "trainer_la", "start_time": PAST,
                           "duration_min": 45, "deleted_at": "2026-10-02T00:00:00+00:00"})
    response = client.get("/api/lessons", headers=h("owner_la"))
    rows = ok(response)
    assert rows and all(set(row) == FAMILY_KEYS for row in rows), rows
    assert "PRIVATE" not in response.text and '"lesson_credits_remaining"' not in response.text
    by_id = {row["id"]: row for row in rows}
    assert "l_deleted" not in by_id  # a deleted lesson is not the family's to read
    assert (by_id["l_cancelled"]["status"], by_id["l_past"]["status"], by_id["l_past"]["completed"]) == ("cancelled", "completed", True)
    # FF-15-R010 slice 4: a stop reads "stopped", never why; an attendance with no record behind it is not recorded
    assert by_id["l_cancelled"]["outcome"] == {"booking": "stopped", "attendance": "not_recorded"}
    assert by_id["l_past"]["outcome"] == {"booking": "completed", "attendance": "not_recorded"}
    # one projection for both: the family's lessons read the same on /my-lessons
    mine = ok(client.get("/api/my-lessons", headers=h("owner_la")))["lessons"]
    assert mine == rows  # the same rows in the same (start) order
    assert response.headers["cache-control"] == "no-store"
    staff = {row["id"]: row for row in ok(client.get("/api/lessons", headers=h("manager_la")))}
    assert staff["l_cancelled"]["cancel_reason"] == private["cancel_reason"]  # staff still read the stored row


def test_the_outcome_shows_recorded_attendance_until_the_lesson_moves(client, db):
    """FF-15-R010 slice 4: staff read every part, a family the booking state and attendance; a reschedule begins a
    fresh record, so the earlier no-show is not shown as this occurrence's."""
    ok(record(client, attendance="no_show"))
    family = {row["id"]: row for row in ok(client.get("/api/lessons", headers=h("owner_la")))}
    assert family["l_past"]["outcome"] == {"booking": "scheduled", "attendance": "no_show"}
    staff = {row["id"]: row for row in ok(client.get("/api/lessons", headers=h("manager_la")))}
    assert staff["l_past"]["outcome"] == {"booking": "scheduled", "substituted": False, "rescheduled": False,
                                          "attendance": "no_show", "allocation": "not_used", "notice": "not_sent"}
    moved = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ok(client.post("/api/lessons/l_past/reschedule", headers=h(), json={"start_time": moved, "reason": "Moved"}))
    staff = {row["id"]: row for row in ok(client.get("/api/lessons", headers=h("manager_la")))}
    assert (staff["l_past"]["outcome"]["attendance"], staff["l_past"]["outcome"]["rescheduled"]) == ("not_recorded", True)
    mine = {row["id"]: row for row in ok(client.get("/api/my-lessons", headers=h("owner_la")))["lessons"]}
    assert mine["l_past"]["outcome"] == {"booking": "scheduled", "attendance": "not_recorded"}


def test_an_account_with_no_lesson_workspace_reads_an_empty_list(client, db):
    """A non-staff role outside the family roles (a vet) has no riders of its own: an empty list, as before."""
    db.users.insert_one({"id": "vet_la", "email": "vet_la@example.test", "full_name": "vet", "role": "vet", "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})
    response = client.get("/api/lessons", headers={"Authorization": f"Bearer {create_token('vet_la', 'vet', BARN)}"})
    assert response.status_code == 200 and response.json() == [], response.text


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


def test_a_save_from_a_form_opened_before_a_reschedule_is_refused(client, db):
    """CodeRabbit (17 Nov, #1559): the screen sends the start time it showed; a lesson moved since is refused, so
    nothing is recorded against a time the person did not see. Optional: a caller that sends none is as before."""
    moved = (datetime.now(timezone.utc) - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.lessons.update_one({"id": "l_past"}, {"$set": {"start_time": moved}})
    refused = record(client, lesson_start_time=PAST)  # the start the form was opened for
    assert refused.status_code == 409 and code(refused) == "start_changed", refused.text
    assert "actuals_history" not in db.lessons.find_one({"id": "l_past"})  # nothing recorded
    assert ok(record(client, rid="la-rec-st2", lesson_start_time=moved))["attendance"] == "attended"
    assert ok(record(client, lesson="l_nohorse", rid="la-rec-st3"))["attendance"] == "attended"  # none sent: as before
    assert record(client, lesson="l_nohorse", rid="la-rec-st4", lesson_start_time=5).status_code == 422
    # An exact replay still answers as before, even with the start time sent.
    assert ok(record(client, rid="la-rec-st2", lesson_start_time=moved))["attendance"] == "attended"
    # And even after the lesson moves again: the replay is answered before the start is compared (lead's reviewer,
    # 17 Nov), so a retry of a save that landed never reads as refused.
    again = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.lessons.update_one({"id": "l_past"}, {"$set": {"start_time": again}})
    assert ok(record(client, rid="la-rec-st2", lesson_start_time=moved))["attendance"] == "attended"


def test_completion_still_works_after_actuals_are_recorded(client, db):
    ok(record(client, actual_horse_id="h2"))
    done = client.post("/api/lessons/l_past/complete", headers=h(), json={})
    assert done.status_code == 200, done.text
    stored = db.lessons.find_one({"id": "l_past"})
    assert stored["completed"] is True and stored["actual_horse_id"] == "h2" and stored["horse_id"] == "h1"
