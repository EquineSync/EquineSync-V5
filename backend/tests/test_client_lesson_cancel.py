"""FF-15-R008 slice 1: a rider or guardian cancels a lesson (founder C87).

Accepted at once. Less than 24 hours before the lesson is a late cancel, the trainer is told, and nothing moves a credit.
Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from test_lesson_booking_requests import BARN, ROLES, code, db, h, ok  # noqa: F401 (shared fixtures)

ON = "lessons,lesson_notices,client_cancel"


def url(lesson_id="l1"):
    return f"/api/my-lessons/{lesson_id}/cancel"


def lesson(database, *, hours=72.0, rider="r_a", lesson_id="l1", **fields):
    start = (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()
    row = {"id": lesson_id, "barn_id": BARN, "rider_id": rider, "trainer_id": "trainer_br", "start_time": start, "duration_min": 60,
           "status": "scheduled", "created_at": start, **fields}
    database.lessons.insert_one(row)
    return row


def stored(database, lesson_id="l1"):
    return database.lessons.find_one({"id": lesson_id})


def cancel(client, user="rider_br", request_id="cancel-request-1", lesson_id="l1"):
    return client.post(url(lesson_id), headers=h(user), json={"request_id": request_id})


def titles(database, user):
    return [n["title"] for n in database.notifications.find({"user_id": user})]


@pytest.fixture(autouse=True)
def switched_on(db, monkeypatch):  # noqa: F811 (after db, which sets the same variable)
    monkeypatch.setenv("TRAINING_FEATURES", ON)


def test_an_adult_rider_cancels_at_once_and_it_isn_t_late(client, db, monkeypatch):  # noqa: F811
    from core import lesson_client_cancel

    authorize = lesson_client_cancel._family_lesson
    authorized_statuses = []

    async def record_authorized_lesson(database, user, lesson_id):
        row = await authorize(database, user, lesson_id)
        authorized_statuses.append(row["status"])
        return row

    monkeypatch.setattr(lesson_client_cancel, "_family_lesson", record_authorized_lesson)
    lesson(db, hours=72)
    view = ok(cancel(client))
    assert view["status"] == "cancelled" and view["late"] is False
    assert view["rider_id"] == "r_a"
    assert authorized_statuses == ["scheduled", "cancelled"]
    row = stored(db)
    assert row["cancelled"] is True and row["cancelled_by_user_id"] == "rider_br" and row["cancel_late"] is False
    assert "attendance" not in row and "actuals_history" not in row
    assert titles(db, "trainer_br") == ["Lesson cancelled"]


@pytest.mark.parametrize("changed_rider", [{"rider_id": "r_b"}, {"substitute_rider_id": "r_b"}])
def test_cancellation_receipt_refuses_changed_rider(client, db, monkeypatch, changed_rider):
    from core import lesson_client_cancel

    authorize = lesson_client_cancel._family_lesson

    async def authorized_snapshot(database, user, lesson_id):
        row = await authorize(database, user, lesson_id)
        return {**row, **changed_rider} if row["status"] == "cancelled" else row

    monkeypatch.setattr(lesson_client_cancel, "_family_lesson", authorized_snapshot)
    lesson(db, hours=72)
    response = cancel(client)
    assert response.status_code == 404
    assert response.json() == {"detail": "Lesson not found"}
    assert stored(db)["status"] == "cancelled"
    assert titles(db, "trainer_br") == ["Lesson cancelled"]


def test_under_24_hours_is_a_late_cancel_and_the_trainer_is_told_so(client, db):  # noqa: F811
    lesson(db, hours=23.9)
    view = ok(cancel(client))
    assert view["status"] == "cancelled" and view["late"] is True
    assert view["outcome"]["attendance"] == "late_cancel"
    row = stored(db)
    assert row["cancel_late"] is True and row["attendance"] == "late_cancel"
    entry = row["actuals_history"][-1]
    assert (entry["attendance"], entry["by_user_id"], entry["lesson_start_time"]) == ("late_cancel", "rider_br", row["start_time"])
    assert titles(db, "trainer_br") == ["Lesson cancelled late"]
    summary = db.notifications.find_one({"user_id": "trainer_br"})["summary"]
    assert "less than 24 hours" in summary and "credit" not in summary.lower()


def test_24_hours_and_a_little_is_not_late(client, db):  # noqa: F811
    lesson(db, hours=24.1)
    assert ok(cancel(client))["late"] is False


def test_nothing_moves_a_credit(client, db):  # noqa: F811
    db.trainer_package_purchases.insert_one({"id": "p1", "barn_id": BARN, "rider_id": "r_a", "lesson_credits_remaining": 5})
    lesson(db, hours=2, package_credit_purchase_id="p1")
    ok(cancel(client))
    assert db.trainer_package_purchases.find_one({"id": "p1"})["lesson_credits_remaining"] == 5
    assert "package_credit_event_id" not in stored(db)


def test_a_trainer_can_correct_a_late_cancel_with_a_reason(client, db):  # noqa: F811
    lesson(db, hours=2)
    ok(cancel(client))
    corrected = client.post("/api/lessons/l1/actuals", headers=h("trainer_br"), json={
        "request_id": "correct-late-1", "attendance": "not_recorded", "reason": "They told me a week ago"})
    assert corrected.status_code == 200, corrected.text
    assert stored(db)["attendance"] == "not_recorded"


def test_clearing_a_late_cancel_can_t_record_a_horse_on_a_lesson_that_won_t_happen(client, db):  # noqa: F811
    db.horses.insert_one({"id": "h1", "barn_id": BARN, "name": "Horse", "status": "active"})
    lesson(db, hours=2)
    ok(cancel(client))
    refused = client.post("/api/lessons/l1/actuals", headers=h("trainer_br"), json={
        "request_id": "horse-early-1", "attendance": "not_recorded", "actual_horse_id": "h1", "reason": "No"})
    assert refused.status_code == 409 and code(refused) == "not_yet"
    assert stored(db).get("actual_horse_id") is None


def test_a_cancelled_lesson_that_hasn_t_started_still_can_t_be_marked_attended(client, db):  # noqa: F811
    lesson(db, hours=2)
    ok(cancel(client))
    refused = client.post("/api/lessons/l1/actuals", headers=h("trainer_br"), json={
        "request_id": "attended-early-1", "attendance": "attended", "reason": "No"})
    assert refused.status_code == 409 and code(refused) == "not_yet"


def test_staff_early_actuals_on_a_cancelled_lesson_are_as_they_were(client, db):  # noqa: F811
    lesson(db, hours=2, cancelled=True, status="cancelled", attendance="late_cancel",
           actuals_history=[{"request_id": "staff-late-1", "attendance": "late_cancel", "actual_horse_id": None, "reason": None}])
    db.lessons.update_one({"id": "l1"}, {"$set": {"actuals_history.0.lesson_start_time": stored(db)["start_time"]}})
    refused = client.post("/api/lessons/l1/actuals", headers=h("trainer_br"), json={
        "request_id": "not-recorded-1", "attendance": "not_recorded", "reason": "No"})
    assert refused.status_code == 409 and code(refused) == "not_yet", "the early path is only for a family's late cancel"


def test_a_lesson_another_rider_took_over_isn_t_the_first_family_s_to_cancel(client, db):  # noqa: F811
    lesson(db, substitute_rider_id="r_b", substitution_state="applied")
    refused = cancel(client)
    assert refused.status_code == 409 and code(refused) == "lesson_substituted"
    assert stored(db).get("cancelled") is None


@pytest.mark.parametrize("value", [None, "", "r_a"], ids=["none", "blank", "same"])
def test_a_substitute_field_that_changes_nothing_doesn_t_refuse(client, db, value):  # noqa: F811
    lesson(db, substitute_rider_id=value)
    ok(cancel(client))


def test_a_deleted_lesson_isn_t_found(client, db):  # noqa: F811
    lesson(db, deleted_at="2026-01-01T00:00:00+00:00")
    assert cancel(client).status_code == 404


def test_one_audit_row_however_many_retries(client, db, monkeypatch):  # noqa: F811
    from core import audit
    rows = []

    async def record(**fields):
        rows.append((fields["action"], fields["metadata"]))

    monkeypatch.setattr(audit, "record", record)
    lesson(db, hours=2)
    ok(cancel(client))
    ok(cancel(client))
    assert [r for r in rows if r[0] == "lesson.cancelled_by_family"] == [("lesson.cancelled_by_family", {"late": True})]


def test_a_retry_sends_a_notice_the_first_attempt_didn_t(client, db, monkeypatch):  # noqa: F811
    from core import lesson_notices
    lesson(db, hours=2)
    real = lesson_notices.deliver_safely

    async def lost(*args):
        return {}

    with monkeypatch.context() as down:
        down.setattr(lesson_notices, "deliver_safely", lost)
        ok(cancel(client))
    assert titles(db, "trainer_br") == []
    assert lesson_notices.deliver_safely is real
    ok(cancel(client))
    assert titles(db, "trainer_br") == ["Lesson cancelled late"]


def test_a_guardian_cancels_for_their_minor(client, db):  # noqa: F811
    lesson(db, rider="r_m", hours=2)
    assert ok(cancel(client, "guardian_br"))["late"] is True
    assert stored(db)["cancelled_by_user_id"] == "guardian_br"


def test_a_minor_never_cancels_alone(client, db):  # noqa: F811
    lesson(db, rider="r_m")
    refused = cancel(client, "minor_br")
    assert refused.status_code == 403 and "guardian" in refused.json()["detail"].lower()
    assert stored(db).get("cancelled") is None


def test_a_login_that_a_student_record_says_is_a_minor_is_refused(client, db):  # noqa: F811
    lesson(db)
    db.student_profiles.update_one({"id": "s_a"}, {"$set": {"minor_status": "minor_13_to_17"}})
    assert cancel(client).status_code == 403
    assert stored(db).get("cancelled") is None


@pytest.mark.parametrize("user", ["stranger_br", "rider_b"])
def test_nobody_else_can_cancel_it(client, db, user):  # noqa: F811
    lesson(db)
    assert cancel(client, user).status_code in (403, 404)
    assert stored(db).get("cancelled") is None


def test_a_guardian_whose_consent_was_withdrawn_can_t(client, db):  # noqa: F811
    lesson(db, rider="r_m")
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"consent_status": "revoked"}})
    assert cancel(client, "guardian_br").status_code in (403, 404)
    assert stored(db).get("cancelled") is None


def test_a_guardian_without_the_lesson_scope_can_t(client, db):  # noqa: F811
    lesson(db, rider="r_m")
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"authority_scopes": ["EVENT_SIGNUP"]}})
    assert cancel(client, "guardian_br").status_code in (403, 404)
    assert stored(db).get("cancelled") is None


def test_a_suspended_guardian_link_can_t(client, db):  # noqa: F811
    lesson(db, rider="r_m")
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "suspended"}})
    assert cancel(client, "guardian_br").status_code in (403, 404)
    assert stored(db).get("cancelled") is None


def test_a_disabled_barn_can_t(client, db):  # noqa: F811
    lesson(db)
    db.barns.update_one({"id": BARN}, {"$set": {"status": "disabled"}})
    assert cancel(client).status_code in (403, 404)
    assert stored(db).get("cancelled") is None


def test_staff_use_their_own_route(client, db):  # noqa: F811
    lesson(db)
    assert cancel(client, "trainer_br").status_code == 403


def test_a_lesson_in_another_barn_isn_t_found(client, db):  # noqa: F811
    lesson(db, lesson_id="other")
    db.lessons.update_one({"id": "other"}, {"$set": {"barn_id": "barn_elsewhere"}})
    assert cancel(client, lesson_id="other").status_code == 404


@pytest.mark.parametrize("fields", [{"hours": -1}, {"hours": 0.0}], ids=["started", "starting"])
def test_a_lesson_that_has_started_can_t_be_cancelled(client, db, fields):  # noqa: F811
    lesson(db, **fields)
    refused = cancel(client)
    assert refused.status_code == 409 and code(refused) == "lesson_started"
    assert stored(db).get("cancelled") is None


def test_a_completed_lesson_can_t_be_cancelled(client, db):  # noqa: F811
    lesson(db, completed=True)
    refused = cancel(client)
    assert refused.status_code == 409 and code(refused) == "lesson_completed"


def test_a_lesson_with_only_a_date_can_t_be_called_late_or_not(client, db):  # noqa: F811
    lesson(db)
    db.lessons.update_one({"id": "l1"}, {"$set": {"start_time": "2099-03-10"}})
    refused = cancel(client)
    assert refused.status_code == 409 and code(refused) == "start_unknown"


@pytest.mark.parametrize("barn_zone,hours,late", [("Pacific/Honolulu", 30, False), ("Pacific/Auckland", 20, True)], ids=["west", "east"])
def test_a_wall_clock_start_is_read_at_the_barn(client, db, barn_zone, hours, late):  # noqa: F811
    from zoneinfo import ZoneInfo
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": barn_zone}})
    start = (datetime.now(ZoneInfo(barn_zone)) + timedelta(hours=hours)).replace(tzinfo=None).isoformat()
    lesson(db)
    db.lessons.update_one({"id": "l1"}, {"$set": {"start_time": start}})
    assert ok(cancel(client))["late"] is late, "these read the other way if the wall clock is taken as UTC"


def test_the_same_request_twice_cancels_once(client, db):  # noqa: F811
    lesson(db, hours=2)
    first = ok(cancel(client))
    assert ok(cancel(client))["status"] == first["status"]
    row = stored(db)
    assert len(row["actuals_history"]) == 1
    assert db.lesson_training_events.count_documents({"record_id": "l1"}) == 1
    assert titles(db, "trainer_br") == ["Lesson cancelled late"]


def test_a_second_cancel_with_a_new_request_says_it_s_already_cancelled(client, db):  # noqa: F811
    lesson(db)
    ok(cancel(client))
    assert cancel(client, request_id="cancel-request-2").status_code == 409


def test_a_lesson_changed_underneath_the_cancel_is_refused(client, db, monkeypatch):  # noqa: F811
    from core import lesson_client_cancel as cc
    lesson(db)
    real = cc.is_late

    def changes_first(*args):
        db.lessons.update_one({"id": "l1"}, {"$set": {"trainer_id": "trainer_2"}})
        return real(*args)

    monkeypatch.setattr(cc, "is_late", changes_first)
    assert cancel(client).status_code == 409
    assert stored(db).get("cancelled") is None


def test_a_request_id_is_required(client, db):  # noqa: F811
    lesson(db)
    assert client.post(url(), headers=h(), json={}).status_code == 422


@pytest.mark.parametrize("features", ["", "lessons", "lessons,client_cancel", "lessons,lesson_notices", "client_cancel,lesson_notices"])
def test_off_unless_all_three_switches_are_on(client, db, monkeypatch, features):  # noqa: F811
    monkeypatch.setenv("TRAINING_FEATURES", features)
    lesson(db)
    assert cancel(client).status_code == 404
    assert stored(db).get("cancelled") is None


def test_the_family_read_offers_it_only_where_the_server_would_take_it(client, db, monkeypatch):  # noqa: F811
    lesson(db)
    lesson(db, rider="r_m", lesson_id="l2")
    assert ok(client.get("/api/my-lessons", headers=h("rider_br")))["cancellable_rider_ids"] == ["r_a"]
    assert ok(client.get("/api/my-lessons", headers=h("guardian_br")))["cancellable_rider_ids"] == ["r_m"]
    assert ok(client.get("/api/my-lessons", headers=h("minor_br")))["cancellable_rider_ids"] == []
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    assert "cancellable_rider_ids" not in ok(client.get("/api/my-lessons", headers=h("rider_br")))  # off, the read is as it was


def test_every_role_in_the_fixture_is_known():
    assert {"rider_br", "guardian_br", "minor_br"} <= set(ROLES)
