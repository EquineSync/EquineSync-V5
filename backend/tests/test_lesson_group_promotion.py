"""Single-occurrence group waitlist booking through the real cancellation routes."""
from datetime import datetime, timedelta
from functools import partial

import pytest

from core import lesson_openings
from core.minor_safety import WORKFLOW_LESSON_READY, student_workflow_scope
import test_lesson_group_openings as gt
import test_lesson_group_waitlist as wt

db = gt.db
_dates_now = gt._dates_now
FEATURES = "lessons,group_lessons,client_cancel,lesson_notices"


@pytest.fixture
def full(client, db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", FEATURES)
    opening = gt.ok(gt.make_group(client, notice_hours=0))
    for rider in ("b", "c"):
        gt.ok(gt.join(client, opening, rider=f"r_{rider}", user=f"rider_{rider}"))
    return opening


def staff_cancel(client, lesson):
    return client.post(f"/api/lessons/{lesson['id']}/cancel", headers=gt.h("trainer_g"),
                       json={"reason": "Synthetic freed place", "request_id": f"staff-cancel-{lesson['id']}"})


def family_cancel(client, lesson, user):
    return client.post(f"/api/my-lessons/{lesson['id']}/cancel", headers=gt.h(user),
                       json={"request_id": f"cancel-{lesson['id']}"})


def active(db, rider):
    return db.lessons.find_one({"barn_id": gt.BARN, "group_date": gt.DAY3.isoformat(),
                                "rider_id": rider, "cancelled": {"$ne": True}})


def ward_waits(client, db, opening):
    db.guardian_workflow_consents.insert_one({
        "id": "consent_m", "barn_id": gt.BARN, "student_profile_id": "s_m", "guardian_user_id": "guardian_g",
        "workflow": WORKFLOW_LESSON_READY, "scope_reference": student_workflow_scope("s_m", WORKFLOW_LESSON_READY),
        "policy_version": "lesson-ready-v1", "status": "granted", "version": 1})
    return gt.ok(wt.enroll(client, opening, user="guardian_g", rider="r_m", request_id="promote-ward"))


def freeze_at_cutoff(monkeypatch, seconds):
    now = datetime.fromisoformat(gt.slot()) - timedelta(hours=2) + timedelta(seconds=seconds)
    monkeypatch.setattr(lesson_openings, "_now", lambda: now)


def recipients(db, lesson):
    return sorted(row["user_id"] for row in db.notifications.find(
        {"event_id": lesson["id"], "event_type": "lesson.booked"}))


@pytest.mark.parametrize("family", [False, True], ids=["staff", "family"])
def test_cancellation_books_first_family_once_and_notifies_them(client, db, full, family):
    first = ward_waits(client, db, full)
    second = gt.ok(wt.enroll(client, full))
    original = active(db, "r_b")

    def cancel():
        if family:
            return family_cancel(client, original, "rider_b")
        return staff_cancel(client, original)

    gt.ok(cancel())
    assert gt.booked(db) == ["r_c", "r_m"]
    lesson = active(db, "r_m")
    assert lesson["group_waitlist_entry_id"] == first["id"]
    assert db.lesson_group_waitlist.find_one({"id": first["id"]})["lesson_id"] == lesson["id"]
    assert wt.mine(client) == [second]
    for user, row, policy in (("guardian_g", lesson, "waitlist"), ("rider_c", active(db, "r_c"), "direct")):
        own = gt.ok(client.get("/api/my-lessons", headers=gt.h(user)))["lessons"]
        view = next(item for item in own if item["id"] == row["id"])
        assert view["group_cancel_policy"] == policy
        assert "group_waitlist_entry_id" not in view
    assert "guardian_g" in recipients(db, lesson)
    assert "rider_a" not in recipients(db, lesson)
    gt.ok(cancel())
    assert db.lessons.count_documents({"group_waitlist_entry_id": first["id"]}) == 1
    assert recipients(db, lesson).count("guardian_g") == 1


@pytest.mark.parametrize("changed", ["guardian", "consent", "safety", "clash", "eligibility"])
def test_current_admission_skips_an_ineligible_head_then_books_the_next_rider(client, db, full, changed):
    first = ward_waits(client, db, full)
    second = gt.ok(wt.enroll(client, full))
    if changed == "guardian":
        db.guardian_links.update_one({"id": "gl_g"}, {"$set": {"status": "revoked"}})
    elif changed == "consent":
        db.guardian_workflow_consents.update_one({"id": "consent_m"}, {"$set": {"status": "revoked"}})
    elif changed == "safety":
        db.safety_stops.insert_one({"id": "stop-promote", "barn_id": gt.BARN, "subject_type": "rider",
                                    "subject_id": "r_m", "status": "active", "reason": "Synthetic stop"})
    elif changed == "clash":
        gt.lesson(db, "other-lesson", rider="r_m", trainer="trainer_x")
    else:
        db.lesson_openings.update_one({"id": full["id"]}, {"$pull": {"eligible": {"rider_id": "r_m"}}})
    gt.ok(staff_cancel(client, active(db, "r_b")))
    assert gt.booked(db) == ["r_a", "r_c"]
    assert active(db, "r_a")["group_waitlist_entry_id"] == second["id"]
    assert db.lessons.count_documents({"group_waitlist_entry_id": first["id"]}) == 0
    assert "rider_a" in recipients(db, active(db, "r_a"))


@pytest.mark.parametrize("seconds,booked", [(-1, True), (0, False), (1, False)])
def test_auto_booking_stops_at_the_two_hour_boundary(client, db, full, monkeypatch, seconds, booked):
    entry = gt.ok(wt.enroll(client, full))
    freeze_at_cutoff(monkeypatch, seconds)
    gt.ok(staff_cancel(client, active(db, "r_b")))
    assert bool(active(db, "r_a")) is booked
    assert db.lessons.count_documents({"group_waitlist_entry_id": entry["id"]}) == int(booked)
    assert gt.booked(db) == (["r_a", "r_c"] if booked else ["r_c"])


@pytest.mark.parametrize("seconds,sole,late", [(-1, True, False), (0, True, False),
                                              (1, True, True), (1, False, False)])
def test_promoted_family_cancellation_grace_and_sole_rider_rule(client, db, full, monkeypatch, seconds, sole, late):
    gt.ok(wt.enroll(client, full))
    freeze_at_cutoff(monkeypatch, -60)
    gt.ok(staff_cancel(client, active(db, "r_b")))
    promoted = active(db, "r_a")
    assert promoted
    if sole:
        gt.ok(staff_cancel(client, active(db, "r_c")))
    freeze_at_cutoff(monkeypatch, seconds)
    result = gt.ok(family_cancel(client, promoted, "rider_a"))
    assert result["late"] is late
    stored = db.lessons.find_one({"id": promoted["id"]})
    assert (stored.get("attendance") == "late_cancel") is late
    freeze_at_cutoff(monkeypatch, 1800)
    assert gt.ok(family_cancel(client, promoted, "rider_a"))["late"] is late


@pytest.mark.parametrize("sole", [True, False])
def test_direct_group_booking_keeps_the_ordinary_sole_rider_rule(client, db, full, monkeypatch, sole):
    if sole:
        gt.ok(staff_cancel(client, active(db, "r_c")))
    freeze_at_cutoff(monkeypatch, -1800)
    assert gt.ok(family_cancel(client, active(db, "r_b"), "rider_b"))["late"] is sole


@pytest.mark.parametrize("missing", ["group_lessons", "lesson_notices"])
def test_disabled_feature_never_consumes_intent_or_writes_an_auto_booking(client, db, full, monkeypatch, missing):
    entry = gt.ok(wt.enroll(client, full))
    monkeypatch.setenv("TRAINING_FEATURES", ",".join(f for f in FEATURES.split(",") if f != missing))
    original = active(db, "r_b")
    gt.ok(staff_cancel(client, original))
    assert gt.booked(db) == ["r_c"]
    assert db.lesson_group_waitlist.find_one({"id": entry["id"]})["status"] == "waiting"
    assert db.lessons.find_one({"id": original["id"]}).get("group_waitlist_promotion_pending") is not True


def test_private_cancellation_never_releases_a_group_seat(client, db, full):
    gt.ok(wt.enroll(client, full))
    gt.lesson(db, "private-to-cancel", rider="r_a", start=gt.slot(at="14:00"))
    gt.ok(staff_cancel(client, {"id": "private-to-cancel"}))
    assert gt.booked(db) == ["r_b", "r_c"]
    assert db.lessons.find_one({"id": "private-to-cancel"}).get("group_waitlist_promotion_pending") is not True


def test_concurrent_cancellations_fill_two_distinct_seats_once(client, db, full):
    first = ward_waits(client, db, full)
    second = gt.ok(wt.enroll(client, full))
    b, c = active(db, "r_b"), active(db, "r_c")
    for response in wt._race((lambda: staff_cancel(client, b), lambda: family_cancel(client, c, "rider_c"))):
        gt.ok(response)
    assert gt.booked(db) == ["r_a", "r_m"]
    for rider, entry in (("r_m", first), ("r_a", second)):
        assert db.lessons.count_documents({"group_waitlist_entry_id": entry["id"]}) == 1
        assert active(db, rider)["group_waitlist_entry_id"] == entry["id"]


def test_openings_own_notice_window_still_applies_three_hours_before_start(client, db, full, monkeypatch):
    entry = gt.ok(wt.enroll(client, full))
    gt.ok(gt.patch(client, full, notice_hours=12))
    freeze_at_cutoff(monkeypatch, -3600)
    gt.ok(staff_cancel(client, active(db, "r_b")))
    assert gt.booked(db) == ["r_c"]
    assert db.lessons.count_documents({"group_waitlist_entry_id": entry["id"]}) == 0


@pytest.mark.parametrize("at_cutoff", [False, True])
def test_interrupted_fill_is_swept_once_using_the_recovery_clock(client, db, full, monkeypatch, at_cutoff):
    from core import lesson_group_promotion, lesson_group_vacancies
    import server

    entry = gt.ok(wt.enroll(client, full))
    original = active(db, "r_b")

    async def interrupted(*args, **kwargs):
        raise RuntimeError("Synthetic interruption while filling the seat")

    with monkeypatch.context() as down:
        down.setattr(lesson_group_promotion, "fill_vacancy", interrupted)
        gt.ok(family_cancel(client, original, "rider_b"))
    marked = db.lessons.find_one({"id": original["id"]})
    assert marked["cancelled"] is True and marked["group_waitlist_promotion_pending"] is True
    assert wt.mine(client) == [entry]
    freeze_at_cutoff(monkeypatch, 0 if at_cutoff else -1)

    def sweep():
        return client.portal.call(lesson_group_vacancies.sweep, server.db, server.operations_router)

    assert wt._race((sweep, sweep)) == [0, 0]
    assert sweep() == 0
    assert db.lessons.find_one({"id": original["id"]}).get("group_waitlist_promotion_pending") is not True
    expected = int(not at_cutoff)
    assert db.lessons.count_documents({"group_waitlist_entry_id": entry["id"]}) == expected
    assert bool(active(db, "r_a")) is (not at_cutoff)
    if expected:
        assert recipients(db, active(db, "r_a")).count("rider_a") == 1


def test_cutoff_crossed_inside_booking_rolls_back_every_part_of_promotion(client, db, full, monkeypatch):
    from core import lesson_group_waitlist

    entry = gt.ok(wt.enroll(client, full))
    freeze_at_cutoff(monkeypatch, -1)
    audit = lesson_group_waitlist._audit
    settled = []

    async def reach_cutoff_after_settlement(database, user, row, action, request, session):
        await audit(database, user, row, action, request, session)
        if action == "lesson_group.waitlist_booked":
            settled.append(row["id"])
            freeze_at_cutoff(monkeypatch, 0)

    monkeypatch.setattr(lesson_group_waitlist, "_audit", reach_cutoff_after_settlement)
    original = active(db, "r_b")
    gt.ok(staff_cancel(client, original))
    assert settled == [entry["id"]]
    assert gt.booked(db) == ["r_c"]
    assert wt.mine(client) == [entry]
    assert db.lessons.count_documents({"group_waitlist_entry_id": entry["id"]}) == 0
    assert db.audit_log.count_documents({"action": "lesson_group.waitlist_booked"}) == 0
    assert db.notifications.count_documents({"event_type": "lesson.booked", "user_id": "rider_a"}) == 0
    assert db.lessons.find_one({"id": original["id"]}).get("group_waitlist_promotion_pending") is not True


def test_configured_notice_crossed_inside_booking_rolls_back_promotion(client, db, full, monkeypatch):
    from core import lesson_group_waitlist

    entry = gt.ok(wt.enroll(client, full))
    gt.ok(gt.patch(client, full, notice_hours=12))
    start = datetime.fromisoformat(gt.slot())
    clock = [start - timedelta(hours=12, seconds=1)]
    monkeypatch.setattr(lesson_openings, "_now", lambda: clock[0])
    audit = lesson_group_waitlist._audit
    settled = []

    async def reach_notice_limit(database, user, row, action, request, session):
        await audit(database, user, row, action, request, session)
        if action == "lesson_group.waitlist_booked":
            settled.append(row["id"])
            clock[0] = start - timedelta(hours=12) + timedelta(seconds=1)

    monkeypatch.setattr(lesson_group_waitlist, "_audit", reach_notice_limit)
    gt.ok(staff_cancel(client, active(db, "r_b")))
    assert settled == [entry["id"]]
    assert gt.booked(db) == ["r_c"] and wt.mine(client) == [entry]
    assert db.lessons.count_documents({"group_waitlist_entry_id": entry["id"]}) == 0
    assert db.audit_log.count_documents({"action": "lesson_group.waitlist_booked"}) == 0


def test_direct_join_during_unresolved_vacancy_cannot_pass_the_waitlist(client, db, full, monkeypatch):
    from core import lesson_group_promotion, lesson_group_vacancies
    import server

    first = ward_waits(client, db, full)
    original = active(db, "r_b")

    async def defer(*args, **kwargs):
        return False

    with monkeypatch.context() as down:
        down.setattr(lesson_group_promotion, "fill_vacancy", defer)
        gt.ok(staff_cancel(client, original))
        attempt = gt.join(client, full, rid="manual-during-promotion")
        assert attempt.status_code == 409 and gt.code(attempt) == "group_waitlist_pending", attempt.text
    assert client.portal.call(lesson_group_vacancies.sweep, server.db, server.operations_router) == 0
    assert gt.booked(db) == ["r_c", "r_m"]
    assert active(db, "r_m")["group_waitlist_entry_id"] == first["id"]


def test_waitlist_entry_from_another_week_cannot_fill_this_lessons_vacancy(client, db, full):
    next_week = gt.DAY3 + timedelta(days=7)
    for rider in ("b", "c"):
        gt.ok(gt.join(client, full, rider=f"r_{rider}", user=f"rider_{rider}", day=next_week))
    later = gt.ok(wt.enroll(client, full, day=next_week))
    this_week = ward_waits(client, db, full)
    gt.ok(staff_cancel(client, active(db, "r_b")))
    assert gt.booked(db) == ["r_c", "r_m"]
    assert active(db, "r_m")["group_waitlist_entry_id"] == this_week["id"]
    assert wt.mine(client) == [later]
    assert gt.booked(db, next_week) == ["r_b", "r_c"]


@pytest.mark.parametrize("seconds,expected", [(-1, ["r_a", "r_b", "r_c", "r_m"]), (0, ["r_b", "r_c"])])
def test_capacity_increase_fills_only_new_seats_before_cutoff(client, db, full, monkeypatch, seconds, expected):
    from core import lesson_group_vacancies
    import server

    monkeypatch.setitem(gt.ROLES, "rider_d", "rider")
    db.users.insert_one({**db.users.find_one({"id": "rider_a"}, {"_id": 0}), "id": "rider_d",
                         "email": "rider_d@example.test"})
    db.student_profiles.insert_one({"id": "s_d", "barn_id": gt.BARN, "minor_status": "adult",
                                    "linked_user_id": "rider_d"})
    db.riders.insert_one({"id": "r_d", "barn_id": gt.BARN, "full_name": "Dana Dove", "student_profile_id": "s_d",
                          "minor_status": "adult"})
    opening = gt.ok(gt.patch(client, full, rid="allow-dana", eligible=[*full["eligible"], {"rider_id": "r_d"}]))
    first = ward_waits(client, db, opening)
    second = gt.ok(wt.enroll(client, opening))
    third = gt.ok(wt.enroll(client, opening, user="rider_d", rider="r_d", request_id="wait-third"))
    freeze_at_cutoff(monkeypatch, seconds)

    def grow():
        return gt.patch(client, opening, rid="add-two-seats", capacity=4)

    updated = gt.ok(grow())
    assert updated["capacity"] == 4
    # The edit records work atomically; either immediate delivery or the normal recovery pass can complete it.
    assert client.portal.call(lesson_group_vacancies.sweep, server.db, server.operations_router) == 0
    assert gt.booked(db) == expected
    assert gt.ok(grow()) == updated
    assert client.portal.call(lesson_group_vacancies.sweep, server.db, server.operations_router) == 0
    for entry in (first, second):
        assert db.lessons.count_documents({"group_waitlist_entry_id": entry["id"]}) == int(seconds < 0)
    assert gt.booked(db) == expected
    assert wt.mine(client, "rider_d") == [third]


def test_unreadable_guest_guardian_membership_preserves_the_vacancy_and_fifo(client, db, full, monkeypatch):
    from pymongo.errors import AutoReconnect
    from core import lesson_group_vacancies
    import server

    first = ward_waits(client, db, full)
    gt.ok(wt.enroll(client, full))
    db.barns.insert_one({"id": "guardian-home", "status": "active", "timezone": "UTC"})
    db.users.update_one({"id": "guardian_g"}, {"$set": {"barn_id": "guardian-home"}})
    db.account_memberships.insert_one({
        "id": "guest-guardian", "user_id": "guardian_g", "source": "invite", "account_type": "facility",
        "account_id": gt.BARN, "barn_id": gt.BARN, "membership_status": "active", "role_status": "active",
        "role": "parent", "compatibility_key": "guest-guardian"})
    original = active(db, "r_b")
    collection = type(server.db.account_memberships)
    find = collection.find
    failures = []

    def temporarily_unavailable(store, query, *args, **kwargs):
        if store.name == "account_memberships" and query.get("user_id") == "guardian_g":
            failures.append(True)
            raise AutoReconnect("Synthetic unavailable membership store")
        return find(store, query, *args, **kwargs)

    with monkeypatch.context() as down:
        down.setattr(collection, "find", temporarily_unavailable)
        gt.ok(staff_cancel(client, original))
    assert failures
    assert gt.booked(db) == ["r_c"]
    assert db.lessons.find_one({"id": original["id"]})["group_waitlist_promotion_pending"] is True
    assert client.portal.call(lesson_group_vacancies.sweep, server.db, server.operations_router) == 0
    assert active(db, "r_m")["group_waitlist_entry_id"] == first["id"]
    assert gt.booked(db) == ["r_c", "r_m"]


@pytest.mark.parametrize("orphaned", [False, True])
def test_rider_safety_stop_survives_missing_opening_and_only_a_real_vacancy_promotes(client, db, full, orphaned):
    entry = gt.ok(wt.enroll(client, full))
    original = active(db, "r_b")
    if orphaned:
        db.lesson_openings.delete_one({"id": full["id"]})
    stop = gt.ok(client.post(f"/api/lessons/{original['id']}/safety-stop", headers=gt.h("trainer_g"),
                             json={"subject": "rider", "reason": "Synthetic rider stop"}))
    assert db.safety_stops.find_one({"id": stop["id"], "subject_id": "r_b"})["status"] == "active"
    stopped = db.lessons.find_one({"id": original["id"]})
    assert stopped["cancelled"] is True and stopped["safety_stop_id"] == stop["id"]
    assert stopped.get("group_waitlist_promotion_pending") is not True
    if orphaned:
        assert gt.booked(db) == ["r_c"] and wt.mine(client) == [entry]
    else:
        assert active(db, "r_a")["group_waitlist_entry_id"] == entry["id"]


def test_completed_lesson_cannot_generate_an_automatic_booking(client, db, full):
    entry = gt.ok(wt.enroll(client, full))
    original = active(db, "r_b")
    db.lessons.update_one({"id": original["id"]}, {"$set": {"completed": True, "status": "completed",
                                                            "completed_at": gt.slot()}})
    response = staff_cancel(client, original)
    # Staff can correct the historical status; that correction never creates a new seat for another family.
    assert response.status_code in (200, 409), response.text
    stored = db.lessons.find_one({"id": original["id"]})
    assert stored["completed"] is True and stored.get("group_waitlist_promotion_pending") is not True
    assert db.lessons.count_documents({"group_waitlist_entry_id": entry["id"]}) == 0
    assert wt.mine(client) == [entry]


def test_simultaneous_family_cancels_apply_late_only_to_last_direct_rider(client, db, full, monkeypatch):
    freeze_at_cutoff(monkeypatch, 1800)
    b, c = active(db, "r_b"), active(db, "r_c")
    responses = wt._race((lambda: family_cancel(client, b, "rider_b"), lambda: family_cancel(client, c, "rider_c")))
    assert sorted(gt.ok(response)["late"] for response in responses) == [False, True]
    assert gt.booked(db) == []


def test_sweep_retries_other_dates_while_one_occurrence_has_a_persistent_failure(client, db, full, monkeypatch):
    from core import lesson_group_promotion, lesson_group_vacancies
    import server

    next_week = gt.DAY3 + timedelta(days=7)
    first = gt.ok(wt.enroll(client, full))
    next_b = gt.ok(gt.join(client, full, rider="r_b", user="rider_b", day=next_week))
    gt.ok(gt.join(client, full, rider="r_c", user="rider_c", day=next_week))
    second = gt.ok(wt.enroll(client, full, day=next_week, request_id="later-week"))
    fill = lesson_group_promotion.fill_vacancy
    available_dates = set()

    async def selective_fill(database, source, **kwargs):
        if source["group_date"] not in available_dates:
            return False
        return await fill(database, source, **kwargs)

    monkeypatch.setattr(lesson_group_promotion, "fill_vacancy", selective_fill)
    gt.ok(staff_cancel(client, active(db, "r_b")))
    gt.ok(staff_cancel(client, {"id": next_b["lesson_id"]}))
    assert db.lessons.count_documents({"group_waitlist_promotion_pending": True}) == 2
    available_dates.add(next_week.isoformat())
    sweep_one = partial(lesson_group_vacancies.sweep, server.db, server.operations_router, limit=1)
    assert client.portal.call(sweep_one) == 1
    assert client.portal.call(sweep_one) == 0
    assert gt.booked(db, next_week) == ["r_a", "r_c"] and wt.mine(client) == [first]
    assert db.lessons.count_documents({"group_waitlist_entry_id": second["id"]}) == 1
    available_dates.add(gt.DAY3.isoformat())
    assert client.portal.call(sweep_one) == 0
    assert gt.booked(db) == ["r_a", "r_c"] and wt.mine(client) == []


def test_bounded_sweep_resumes_after_the_last_definitely_ineligible_rider(client, db, full, monkeypatch):
    from core import lesson_group_promotion, lesson_group_vacancies
    import server

    first = ward_waits(client, db, full)
    second = gt.ok(wt.enroll(client, full))
    db.guardian_links.update_one({"id": "gl_g"}, {"$set": {"status": "revoked"}})
    monkeypatch.setattr(lesson_group_promotion, "BATCH_SIZE", 1)
    original = active(db, "r_b")
    gt.ok(staff_cancel(client, original))
    assert gt.booked(db) == ["r_c"]
    assert db.lessons.find_one({"id": original["id"]})["group_waitlist_promotion_pending"] is True
    assert client.portal.call(lesson_group_vacancies.sweep, server.db, server.operations_router) == 0
    assert gt.booked(db) == ["r_a", "r_c"]
    assert active(db, "r_a")["group_waitlist_entry_id"] == second["id"]
    assert db.lessons.count_documents({"group_waitlist_entry_id": first["id"]}) == 0


@pytest.mark.parametrize("vacancy", ["cancellation", "capacity"])
def test_linked_adult_without_personal_login_waits_while_next_family_gets_the_seat(client, db, full, vacancy):
    # The staging case: this account may act for the adult but is not their student-profile login.
    db.riders.update_one({"id": "r_a"}, {"$set": {"account_user_id": "stranger_g"}, "$unset": {"student_profile_id": ""}})
    first = gt.ok(wt.enroll(client, full, user="stranger_g"))
    second = ward_waits(client, db, full)
    if vacancy == "cancellation":
        gt.ok(staff_cancel(client, active(db, "r_b")))
    else:
        gt.ok(gt.patch(client, full, capacity=3))
    assert wt.mine(client, "stranger_g") == [first]
    assert db.lessons.count_documents({"group_waitlist_entry_id": first["id"]}) == 0
    replacement = active(db, "r_m")
    assert replacement["group_waitlist_entry_id"] == second["id"]
    assert "guardian_g" in recipients(db, replacement)
    assert db.notifications.count_documents({"user_id": "stranger_g", "event_type": "lesson.booked"}) == 0


def test_adult_notifies_personal_login_even_when_another_authorized_account_enrolled(client, db, full):
    db.riders.update_one({"id": "r_a"}, {"$set": {"account_user_id": "stranger_g"}})
    entry = gt.ok(wt.enroll(client, full, user="stranger_g"))
    original = active(db, "r_b")
    gt.ok(staff_cancel(client, original))
    gt.ok(staff_cancel(client, original))
    replacement = active(db, "r_a")
    assert replacement["group_waitlist_entry_id"] == entry["id"]
    assert recipients(db, replacement) == ["rider_a", "trainer_g"]


def past_18(db, guardian="stranger_g"):
    """Ada is an adult, and this guardian is still linked to her from before she turned 18."""
    db.guardian_links.insert_one({"id": "gl_ada", "barn_id": gt.BARN, "guardian_user_id": guardian, "student_profile_id": "s_a",
                                  "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})


@pytest.mark.parametrize("own_login", [True, False])
def test_an_adult_riders_guardian_who_enrolled_them_still_gets_them_the_place(client, db, full, own_login):
    """The rider's own notice is what gives them the place; without a login of their own, their guardian's does."""
    past_18(db)
    if not own_login:
        db.student_profiles.update_one({"id": "s_a"}, {"$unset": {"linked_user_id": ""}})
    entry = gt.ok(wt.enroll(client, full, user="stranger_g"))
    gt.ok(staff_cancel(client, active(db, "r_b")))
    replacement = active(db, "r_a")
    assert replacement and replacement["group_waitlist_entry_id"] == entry["id"]
    assert recipients(db, replacement) == (["rider_a"] if own_login else []) + ["stranger_g", "trainer_g"]


@pytest.mark.parametrize("enrolled_by,taken_over", [("stranger_g", False), ("stranger_g", True), ("guardian_a", True)],
                         ids=["before_takeover", "after_takeover", "enrolled_by_the_stopped_guardian"])
def test_a_guardian_who_stopped_at_the_billing_takeover_never_gets_an_adult_rider_the_place(
        client, db, full, monkeypatch, enrolled_by, taken_over):
    """Ada's own login can't be told: it was suspended. A guardian who still acts for her gets her the place. Once she has
    taken over the billing that guardian doesn't, and the next family gets it: when the account holder, who may still act
    for her, enrolled her, and when the guardian did before stopping."""
    monkeypatch.setitem(gt.ROLES, "guardian_a", "parent")
    parent = db.users.find_one({"id": "stranger_g"}, {"_id": 0})
    db.users.insert_one({**parent, "id": "guardian_a", "email": "guardian_a@example.test"})
    past_18(db, "guardian_a")
    db.riders.update_one({"id": "r_a"}, {"$set": {"account_user_id": "stranger_g"}})
    first = gt.ok(wt.enroll(client, full, user=enrolled_by))
    second = ward_waits(client, db, full)
    if taken_over:
        db.billing_responsibilities.insert_one({
            "id": "br_ada", "barn_id": gt.BARN, "payer_user_id": "rider_a", "rider_id": "r_a", "student_profile_id": None,
            "horse_id": None, "status": "active", "version": 1, "accepted_version": 1, "effective_from": "2026-01-01",
            "effective_through": None})
    db.users.update_one({"id": "rider_a"}, {"$set": {"account_status": "suspended"}})
    gt.ok(staff_cancel(client, active(db, "r_b")))
    rider, entry = ("r_m", second) if taken_over else ("r_a", first)
    assert gt.booked(db) == sorted(["r_c", rider])
    assert active(db, rider)["group_waitlist_entry_id"] == entry["id"]
    told = db.notifications.count_documents({"user_id": "guardian_a", "event_type": "lesson.booked"})
    assert told == (0 if taken_over else 1)


@pytest.mark.parametrize("enrolled_by", ["rider_a", "stranger_g"])
def test_while_who_pays_cannot_be_read_an_adult_rider_never_loses_the_place(client, db, full, monkeypatch, enrolled_by):
    """The rider's own enrollment is filled at once, and their guardian is told later. A guardian's enrollment can't be
    checked yet, so it keeps its turn: the next family doesn't get the place."""
    from pymongo.errors import AutoReconnect
    from core import lesson_group_vacancies, lesson_notices, rider_billing
    import server

    async def unread(*args, **kwargs):
        raise AutoReconnect("synthetic outage")
    past_18(db)
    entry = gt.ok(wt.enroll(client, full, user=enrolled_by))
    ward_waits(client, db, full)
    original = active(db, "r_b")
    with monkeypatch.context() as down:
        down.setattr(rider_billing, "accepted_payers", unread)
        gt.ok(staff_cancel(client, original))
        booked = active(db, "r_a")
        assert bool(booked) is (enrolled_by == "rider_a") and active(db, "r_m") is None
        if booked:
            assert recipients(db, booked) == ["rider_a", "trainer_g"]
            assert [owed["op"] for owed in booked["notice_outbox"]] == ["booked"]
            told = db.lesson_notice_deliveries.find_one({"_id": f"{booked['id']}:booked:{booked['id']}"})["sent"]
            assert told == {"rider_a": "rider", "trainer_g": "trainer"}  # recorded as told, though no guardian is yet
        else:
            assert db.lessons.find_one({"id": original["id"]})["group_waitlist_promotion_pending"] is True
    assert client.portal.call(lesson_group_vacancies.sweep, server.db, server.operations_router) == 0
    client.portal.call(lesson_notices.sweep, server.db)
    replacement = active(db, "r_a")
    assert replacement["group_waitlist_entry_id"] == entry["id"]
    assert recipients(db, replacement) == ["rider_a", "stranger_g", "trainer_g"] and replacement["notice_outbox"] == []


def withhold(db, guardian="guardian_g"):
    db.safeguarding_reports.insert_one({"id": "sg_wait", "barn_id": gt.BARN, "student_profile_id": "s_m",
                                        "status": "open", "guardian_notice_exception": True,
                                        "about_user_id": guardian})


@pytest.mark.parametrize("why", ["link-without-lessons", "withheld"])
def test_with_the_minors_policy_on_a_skipped_second_guardian_gets_no_copy_and_the_minor_hears_of_their_place(
        client, db, full, monkeypatch, why):
    """The lesson rule decides which guardians hear of the place, and the inbox's policy follows it."""
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    entry = ward_waits(client, db, full)
    db.guardian_links.insert_one({
        "id": "gl_second", "barn_id": gt.BARN, "guardian_user_id": "stranger_g", "student_profile_id": "s_m",
        "status": "active", "consent_status": "granted",
        "authority_scopes": ["LESSON_PARTICIPATION" if why == "withheld" else "COMMUNICATION"]})
    if why == "withheld":
        withhold(db, "stranger_g")
    gt.ok(staff_cancel(client, active(db, "r_b")))
    replacement = active(db, "r_m")
    assert replacement["group_waitlist_entry_id"] == entry["id"]
    assert recipients(db, replacement) == ["guardian_g", "minor_g", "trainer_g"]
    assert db.notifications.count_documents({"guardian_copy_for": {"$exists": True}}) == 0


def test_with_the_minors_policy_on_a_minor_trainer_hears_of_the_place_and_their_guardian_gets_a_copy(
        client, db, full, monkeypatch):
    """Their guardian isn't the rider's, and was told nothing of the place. The inbox's own rule applies to the trainer's
    notice, as for any other lesson."""
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    db.users.update_one({"id": "trainer_g"}, {"$set": {"minor_status": "minor_13_to_17"}})
    db.student_profiles.insert_one({"id": "s_t", "barn_id": gt.BARN, "minor_status": "minor_13_to_17", "linked_user_id": "trainer_g"})
    db.guardian_links.insert_one({
        "id": "gl_t", "barn_id": gt.BARN, "guardian_user_id": "stranger_g", "student_profile_id": "s_t", "status": "active",
        "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
    ward_waits(client, db, full)
    gt.ok(staff_cancel(client, active(db, "r_b")))
    assert recipients(db, active(db, "r_m")) == ["guardian_g", "minor_g", "stranger_g", "trainer_g"]
    copies = list(db.notifications.find({"guardian_copy_for": {"$exists": True}}))
    assert [(copy["user_id"], copy["guardian_copy_for"]) for copy in copies] == [("stranger_g", "trainer_g")]


@pytest.mark.parametrize("policy", ["", "minor_sender_policy"], ids=["policy-off", "policy-on"])
def test_a_minor_is_not_told_of_their_place_when_their_guardian_can_no_longer_open_the_app(
        client, db, full, monkeypatch, policy):
    """The guardian was told as the place was booked. Before the rest are told, they change their email and haven't
    confirmed the new one, so this delivery tells no guardian and the minor's notice waits for none."""
    from core import lesson_notices
    import server

    async def later(*args, **kwargs):
        return {}
    monkeypatch.setenv("COMMS_FEATURES", policy)
    monkeypatch.setenv("ENFORCE_EMAIL_VERIFICATION", "true")
    db.users.update_many({}, {"$set": {"email_verified": True}})
    entry = ward_waits(client, db, full)
    with monkeypatch.context() as down:
        down.setattr(lesson_notices, "deliver_safely", later)
        gt.ok(staff_cancel(client, active(db, "r_b")))
    replacement = active(db, "r_m")
    assert replacement["group_waitlist_entry_id"] == entry["id"] and recipients(db, replacement) == ["guardian_g"]
    db.users.update_one({"id": "guardian_g"}, {"$set": {"email_verified": False}})
    client.portal.call(lesson_notices.sweep, server.db)
    assert recipients(db, replacement) == ["guardian_g", "trainer_g"]
    assert db.lesson_notice_deliveries.find_one({"_id": f"{replacement['id']}:booked:{replacement['id']}"})["sent"] == {
        "trainer_g": "trainer"}


@pytest.mark.parametrize("policy", ["", "minor_sender_policy"], ids=["policy-off", "policy-on"])
def test_withheld_guardian_and_teen_alone_do_not_qualify_for_automatic_booking(client, db, full, monkeypatch, policy):
    monkeypatch.setenv("COMMS_FEATURES", policy)
    first = ward_waits(client, db, full)
    second = gt.ok(wt.enroll(client, full))
    withhold(db)
    gt.ok(staff_cancel(client, active(db, "r_b")))
    assert db.lesson_group_waitlist.find_one({"id": first["id"]})["status"] == "waiting"
    assert db.lessons.count_documents({"group_waitlist_entry_id": first["id"]}) == 0
    assert active(db, "r_a")["group_waitlist_entry_id"] == second["id"]
    assert db.notifications.count_documents({"user_id": {"$in": ["minor_g", "guardian_g"]},
                                              "event_type": "lesson.booked"}) == 0


@pytest.mark.parametrize("failure", ["safeguarding_read", "family_notice_write"])
def test_transient_notice_failure_keeps_head_and_vacancy_for_retry(client, db, full, monkeypatch, failure):
    from core import in_app_notices, lesson_group_vacancies, safeguarding
    import server

    first = ward_waits(client, db, full)
    second = gt.ok(wt.enroll(client, full))
    original = active(db, "r_b")
    write = in_app_notices.update_one
    failed = []

    async def unavailable_reports(*args, **kwargs):
        failed.append("read")
        raise RuntimeError("Synthetic report store outage")

    async def unavailable_guardian_notice(database, query, update, **kwargs):
        notice = update.get("$setOnInsert", {})
        if notice.get("event_type") == "lesson.booked" and notice.get("user_id") == "guardian_g":
            failed.append("write")
            raise RuntimeError("Synthetic family notice store outage")
        return await write(database, query, update, **kwargs)

    with monkeypatch.context() as down:
        if failure == "safeguarding_read":
            down.setattr(safeguarding, "notice_cases", unavailable_reports)
        else:
            down.setattr(in_app_notices, "update_one", unavailable_guardian_notice)
        gt.ok(staff_cancel(client, original))
    assert failed
    assert gt.booked(db) == ["r_c"]
    assert db.lessons.find_one({"id": original["id"]})["group_waitlist_promotion_pending"] is True
    assert wt.mine(client, "guardian_g") == [first] and wt.mine(client) == [second]
    assert db.notifications.count_documents({"user_id": {"$in": ["minor_g", "guardian_g"]},
                                              "event_type": "lesson.booked"}) == 0
    for _ in range(2):
        assert client.portal.call(lesson_group_vacancies.sweep, server.db, server.operations_router) == 0
    replacement = active(db, "r_m")
    assert replacement["group_waitlist_entry_id"] == first["id"]
    assert recipients(db, replacement).count("guardian_g") == 1
    assert wt.mine(client) == [second]


def test_minor_messaging_hold_cannot_count_as_family_notification(client, db, full, monkeypatch):
    # The rider/profile still say adult. The stricter login record makes the bell hold delivery.
    db.riders.update_one({"id": "r_a"}, {"$set": {"account_user_id": "stranger_g"}})
    first = gt.ok(wt.enroll(client, full, user="stranger_g"))
    second = ward_waits(client, db, full)
    db.users.update_one({"id": "rider_a"}, {"$set": {"minor_status": "under_13", "student_profile_id": "s_a"}})
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    gt.ok(staff_cancel(client, active(db, "r_b")))
    assert db.lessons.count_documents({"group_waitlist_entry_id": first["id"]}) == 0
    assert wt.mine(client, "stranger_g") == [first]
    replacement = active(db, "r_m")
    assert replacement["group_waitlist_entry_id"] == second["id"]
    assert recipients(db, replacement).count("guardian_g") == 1
    assert db.notifications.count_documents({"user_id": "rider_a", "event_type": "lesson.booked"}) == 0


def test_suspended_personal_login_can_receive_a_later_vacancy_once_reactivated(client, db, full):
    db.riders.update_one({"id": "r_a"}, {"$set": {"account_user_id": "stranger_g"}})
    first = gt.ok(wt.enroll(client, full, user="stranger_g"))
    second = ward_waits(client, db, full)
    db.users.update_one({"id": "rider_a"}, {"$set": {"account_status": "suspended"}})
    gt.ok(staff_cancel(client, active(db, "r_b")))
    assert active(db, "r_m")["group_waitlist_entry_id"] == second["id"]
    assert wt.mine(client, "stranger_g") == [first]
    assert active(db, "r_a") is None

    db.users.update_one({"id": "rider_a"}, {"$set": {"account_status": "active"}})
    gt.ok(staff_cancel(client, active(db, "r_c")))
    replacement = active(db, "r_a")
    assert replacement["group_waitlist_entry_id"] == first["id"]
    assert recipients(db, replacement) == ["rider_a", "trainer_g"]
    assert wt.mine(client, "stranger_g") == []


@pytest.mark.parametrize("restriction,status", [("unverified_email", 403), ("guardian_managed_login", 401)])
def test_recipient_must_be_able_to_open_their_own_inbox(client, db, full, monkeypatch, restriction, status):
    db.riders.update_one({"id": "r_a"}, {"$set": {"account_user_id": "stranger_g"}})
    first = gt.ok(wt.enroll(client, full, user="stranger_g"))
    second = ward_waits(client, db, full)
    if restriction == "unverified_email":
        monkeypatch.setenv("ENFORCE_EMAIL_VERIFICATION", "true")
        db.users.update_one({"id": "rider_a"}, {"$set": {"email_verified": False}})
    else:
        monkeypatch.setenv("IDENTITY_FEATURES", "under_13_guardian_profiles")
        monkeypatch.delenv("COMMS_FEATURES", raising=False)
        db.student_profiles.insert_one({"id": "s_child", "barn_id": gt.BARN,
                                        "linked_user_id": "rider_a", "minor_status": "under_13"})
        db.guardian_links.insert_one({"id": "gl_child", "barn_id": gt.BARN, "student_profile_id": "s_child",
                                      "guardian_user_id": "guardian_g", "status": "active"})
    assert client.get("/api/notifications", headers=gt.h("rider_a")).status_code == status
    gt.ok(staff_cancel(client, active(db, "r_b")))
    assert wt.mine(client, "stranger_g") == [first]
    assert db.lessons.count_documents({"group_waitlist_entry_id": first["id"]}) == 0
    replacement = active(db, "r_m")
    assert replacement["group_waitlist_entry_id"] == second["id"]
    assert recipients(db, replacement).count("guardian_g") == 1
    assert db.notifications.count_documents({"user_id": "rider_a", "event_type": "lesson.booked"}) == 0
