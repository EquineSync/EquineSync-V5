"""The family group screens disclose only the booked names for a currently enrolled family."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest

import test_lesson_group_openings as gt
import test_lesson_group_waitlist as wt

db = gt.db
_dates_now = gt._dates_now


@pytest.fixture(autouse=True)
def consent(db):
    from core.minor_safety import WORKFLOW_LESSON_READY, student_workflow_scope
    db.guardian_workflow_consents.insert_one({
        "id": "consent_m", "barn_id": gt.BARN, "student_profile_id": "s_m", "guardian_user_id": "guardian_g",
        "workflow": WORKFLOW_LESSON_READY, "scope_reference": student_workflow_scope("s_m", WORKFLOW_LESSON_READY),
        "policy_version": "lesson-ready-v1", "status": "granted", "version": 1})


def participants(client, opening, user="rider_a", day=None, rider=None):
    own = {"rider_a": "r_a", "rider_b": "r_b", "rider_c": "r_c", "guardian_g": "r_m", "minor_g": "r_m"}
    return client.get(f"/api/my-lessons/group-lessons/{opening['id']}/participants",
                      params={"date": day or gt.DAY3.isoformat(), "rider_id": rider or own.get(user, "r_a")}, headers=gt.h(user))


def test_participants_are_for_booked_families_and_contain_only_short_labels(client, db):
    opening = gt.ok(gt.make_group(client))
    gt.ok(gt.join(client, opening))
    gt.ok(gt.join(client, opening, rider="r_m", user="guardian_g"))
    gt.ok(wt.enroll(client, opening, rider="r_b", user="rider_b"))
    result = participants(client, opening)
    assert "no-store" in result.headers["cache-control"] and "Authorization" in result.headers["vary"]
    expected = {"opening_id": opening["id"], "date": gt.DAY3.isoformat(), "rider_id": "r_a", "show_names": True,
                "booked_count": 2, "booked": ["Tia T."], "horses": [], "horses_not_chosen": 2}
    assert gt.ok(result) == expected
    assert gt.ok(participants(client, opening, "guardian_g")) == {**expected, "rider_id": "r_m", "booked": ["Ada A."]}
    assert participants(client, opening, "rider_b", rider="r_a").status_code == 404
    for actor in ("rider_b", "rider_c", "stranger_g", "minor_g"):
        assert participants(client, opening, actor).status_code == 404
    assert participants(client, opening, "trainer_g").status_code == 403


@pytest.mark.parametrize("flags,may_act", [("lessons,group_lessons", True), ("lessons", False), ("group_lessons", False), ("", False)])
def test_my_lessons_group_capability_requires_both_features_and_a_current_rider(client, db, monkeypatch, flags, may_act):
    monkeypatch.setenv("TRAINING_FEATURES", flags)
    view = gt.ok(client.get("/api/my-lessons", headers=gt.h("guardian_g")))
    if may_act:
        assert view["group_lessons_available"] is True
    else:
        assert "group_lessons_available" not in view and "group_bookings" not in view
    for actor in ("minor_g", "stranger_g"):
        assert "group_lessons_available" not in gt.ok(client.get("/api/my-lessons", headers=gt.h(actor)))


def test_participant_count_only_when_hidden_or_visibility_missing(client, db, monkeypatch):
    from core import lesson_group_roster as roster
    opening = gt.ok(gt.make_group(client))
    gt.ok(gt.join(client, opening))

    async def forbid(*args, **kwargs):
        pytest.fail("A hidden family roster must skip participant name lookup")

    monkeypatch.setattr(roster, "_rider_labels", forbid)
    for flag in [False, None, "true", 1]:
        db.lesson_openings.update_one({"id": opening["id"]}, {"$set": {"show_names": flag}})
        assert gt.ok(participants(client, opening)) == {"opening_id": opening["id"], "date": gt.DAY3.isoformat(),
                                                        "rider_id": "r_a", "show_names": False, "booked_count": 1, "booked": [],
                                                        "horses": [], "horses_not_chosen": 1}


def test_participant_authority_and_names_follow_effective_rider_and_exact_scope(client, db):
    opening = gt.ok(gt.make_group(client))
    gt.ok(gt.join(client, opening))
    gt.ok(gt.join(client, opening, rider="r_b", user="rider_b"))
    db.lessons.update_one({"rider_id": "r_a"}, {"$set": {"substitute_rider_id": "r_c"}})
    assert participants(client, opening, "rider_a").status_code == 404
    assert gt.ok(participants(client, opening, "rider_c"))["booked"] == ["Bea B."]
    db.lessons.update_one({"rider_id": "r_a"}, {"$set": {"cancelled": True}})
    assert participants(client, opening, "rider_c").status_code == 404
    assert gt.ok(participants(client, opening, "rider_b"))["booked"] == []
    assert participants(client, opening, "rider_b", (gt.DAY3 + timedelta(weeks=1)).isoformat()).status_code == 404
    db.lessons.update_one({"rider_id": "r_b"}, {"$set": {"barn_id": "another-barn"}})
    assert participants(client, opening, "rider_b").status_code == 404


@pytest.mark.parametrize("change", ["hide", "cancel", "guardian", "other_booking", "substitute", "disabled"])
def test_a_change_during_family_participant_read_cannot_release_stale_names(client, db, monkeypatch, change):
    from core import lesson_group_roster as roster
    opening = gt.ok(gt.make_group(client))
    gt.ok(gt.join(client, opening))
    gt.ok(gt.join(client, opening, rider="r_m", user="guardian_g"))
    ready, resume = Event(), Event()
    labels = roster._rider_labels

    async def paused(*args):
        out = await labels(*args)
        ready.set()
        assert await asyncio.to_thread(resume.wait, 10)
        return out

    monkeypatch.setattr(roster, "_rider_labels", paused)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(participants, client, opening, "guardian_g")
        try:
            assert ready.wait(10)
            if change == "hide":
                gt.ok(gt.patch(client, opening, show_names=False))
            elif change == "guardian":
                db.guardian_links.update_one({"id": "gl_g"}, {"$set": {"status": "revoked"}})
            elif change == "substitute":
                db.lessons.update_one({"rider_id": "r_m"}, {"$set": {"substitute_rider_id": "r_b"}})
            elif change == "disabled":
                monkeypatch.setenv("TRAINING_FEATURES", "lessons")
            else:
                rider = "r_m" if change == "cancel" else "r_a"
                db.lessons.update_one({"rider_id": rider}, {"$set": {"cancelled": True}})
        finally:
            resume.set()
        response = future.result(15)
    if change == "hide":
        assert gt.ok(response)["booked"] == [] and response.json()["show_names"] is False
    else:
        assert response.status_code in (403, 404, 409)
    assert "Ada A." not in response.text and "Tia T." not in response.text


def test_closed_or_mismatched_occurrences_and_disabled_feature_cannot_show_names(client, db, monkeypatch):
    opening = gt.ok(gt.make_group(client))
    gt.ok(gt.join(client, opening))
    assert participants(client, opening, day="bogus").status_code == 422
    for changes in [{"group": False}, {"status": "archived"}, {"start": "07:00"}]:
        db.lesson_openings.update_one({"id": opening["id"]}, {"$set": changes})
        assert participants(client, opening).status_code == 404
        db.lesson_openings.update_one({"id": opening["id"]}, {"$set": {key: opening[key] for key in changes}})
    for flags in ("lessons", "group_lessons", ""):
        monkeypatch.setenv("TRAINING_FEATURES", flags)
        assert participants(client, opening).status_code == 404


def test_confirmed_schedule_outlives_join_window_and_eligible_list_and_tracks_substitute(client, db, monkeypatch):
    opening = gt.ok(gt.make_group(client))
    joined = gt.ok(gt.join(client, opening))
    gt.ok(gt.join(client, opening, rider="r_b", user="rider_b"))
    gt.ok(gt.patch(client, opening, eligible=[], notice_hours=24 * 20))
    assert gt.dates(client) == []
    db.lessons.update_one({"id": joined["lesson_id"]}, {"$set": {"trainer_name": "Jordan Stone"}})
    expected = {"lesson_id": joined["lesson_id"], "rider_id": "r_a", "opening_id": opening["id"],
                "date": gt.DAY3.isoformat(), "start_time": gt.slot(), "duration_min": 45, "trainer_name": "Jordan S."}
    def schedule(user):
        return gt.ok(client.get("/api/my-lessons", headers=gt.h(user)))
    assert schedule("rider_a")["group_bookings"] == [expected]
    assert schedule("rider_a")["lessons"][0]["group"] is True
    assert gt.ok(participants(client, opening))["booked"] == ["Bea B."]
    db.lessons.update_one({"id": joined["lesson_id"]}, {"$set": {"substitute_rider_id": "r_c"}})
    assert schedule("rider_a")["group_bookings"] == []
    assert schedule("rider_c")["group_bookings"] == [{**expected, "rider_id": "r_c"}]
    assert participants(client, opening).status_code == 404
    assert gt.ok(participants(client, opening, "rider_c"))["booked"] == ["Bea B."]
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    ordinary = schedule("rider_a")
    assert "group_bookings" not in ordinary and "group" not in ordinary["lessons"][0]


def test_guardian_selects_one_enrolled_child_and_cannot_borrow_a_siblings_place(client, db):
    opening = gt.ok(gt.make_group(client))
    db.student_profiles.insert_one({"id": "s_sibling", "barn_id": gt.BARN, "minor_status": "minor_13_to_17"})
    db.riders.insert_one({"id": "r_sibling", "barn_id": gt.BARN, "student_profile_id": "s_sibling", "full_name": "Kai Willow"})
    db.guardian_links.insert_one({"id": "gl_sibling", "barn_id": gt.BARN, "guardian_user_id": "guardian_g",
                                  "student_profile_id": "s_sibling", "status": "active", "consent_status": "granted",
                                  "authority_scopes": ["LESSON_PARTICIPATION"]})
    gt.ok(gt.join(client, opening, rider="r_m", user="guardian_g"))
    assert participants(client, opening, "guardian_g", rider="r_sibling").status_code == 404
    gt.lesson(db, "lesson_sibling", rider="r_sibling", group_opening_id=opening["id"], group_date=gt.DAY3.isoformat())
    assert gt.ok(participants(client, opening, "guardian_g", rider="r_sibling"))["booked"] == ["Tia T."]
    assert gt.ok(participants(client, opening, "guardian_g", rider="r_m"))["booked"] == ["Kai W."]


def test_cancelled_past_and_misaligned_lesson_rows_cannot_grant_enrollment(client, db, monkeypatch):
    from core import lesson_openings
    opening = gt.ok(gt.make_group(client))
    booking = gt.ok(gt.join(client, opening))
    row = db.lessons.find_one({"id": booking["lesson_id"]})
    for change in [{"status": "completed"}, {"deleted_at": "then"}, {"duration_min": 30},
                   {"start_time": gt.slot(at="11:00")}, {"group_date": (gt.DAY3 + timedelta(days=1)).isoformat()}]:
        db.lessons.update_one({"_id": row["_id"]}, {"$set": change})
        assert participants(client, opening).status_code == 404
        assert gt.ok(client.get("/api/my-lessons", headers=gt.h("rider_a")))["group_bookings"] == []
        db.lessons.replace_one({"_id": row["_id"]}, row)
    now = lesson_openings._now()
    monkeypatch.setattr(lesson_openings, "_now", lambda: now + timedelta(weeks=1))
    assert participants(client, opening).status_code == 404
    assert gt.ok(client.get("/api/my-lessons", headers=gt.h("rider_a")))["group_bookings"] == []


def test_changing_the_effective_rider_while_building_the_schedule_revokes_the_old_reference(client, db, monkeypatch):
    from core import lesson_group_family
    opening = gt.ok(gt.make_group(client))
    booked = gt.ok(gt.join(client, opening))
    ready, resume = Event(), Event()
    original = lesson_group_family._upcoming

    async def paused(db, user, session, lesson_ids=None):
        result = await original(db, user, session, lesson_ids)
        if lesson_ids is None:
            ready.set()
            assert await asyncio.to_thread(resume.wait, 10)
        return result

    monkeypatch.setattr(lesson_group_family, "_upcoming", paused)
    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(client.get, "/api/my-lessons", headers=gt.h("rider_a"))
        try:
            assert ready.wait(10)
            db.lessons.update_one({"id": booked["lesson_id"]}, {"$set": {"substitute_rider_id": "r_c"}})
        finally:
            resume.set()
        assert gt.ok(reading.result(15))["group_bookings"] == []


@pytest.mark.parametrize("changed", ["authority", "eligibility", "feature"])
def test_family_discovery_drops_a_date_if_access_changes_during_the_scan(client, db, monkeypatch, changed):
    from core import lesson_group_bookings as groups
    opening = gt.ok(gt.make_group(client))
    ready, resume = Event(), Event()
    original = groups._trainer_available

    async def paused(*args):
        allowed = await original(*args)
        ready.set()
        assert await asyncio.to_thread(resume.wait, 10)
        return allowed

    monkeypatch.setattr(groups, "_trainer_available", paused)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.get, "/api/my-lessons/group-lessons", headers=gt.h("guardian_g"))
        try:
            assert ready.wait(10)
            if changed == "authority":
                db.guardian_links.update_one({"id": "gl_g"}, {"$set": {"status": "revoked"}})
            elif changed == "eligibility":
                gt.ok(gt.patch(client, opening, eligible=[{"rider_id": "r_a"}]))
            else:
                monkeypatch.setenv("TRAINING_FEATURES", "lessons")
        finally:
            resume.set()
        result = pending.result(15)
    if changed == "feature":
        assert result.status_code == 404
    else:
        assert gt.ok(result) == {"dates": []}


@pytest.mark.parametrize("mode", ["off", "storage", "revoked"])
def test_optional_group_schedule_failure_preserves_private_workspace_but_never_bypasses_authority(client, db, monkeypatch, mode):
    from fastapi import HTTPException
    from core import lesson_group_family
    opening = gt.ok(gt.make_group(client))
    enrolled = gt.ok(gt.join(client, opening))
    gt.lesson(db, "my-private", rider="r_a", start=gt.slot(at="14:00"))

    async def unavailable(*args):
        if mode == "off":
            monkeypatch.setenv("TRAINING_FEATURES", "lessons")
            raise HTTPException(404)
        raise HTTPException(503 if mode == "storage" else 403)

    monkeypatch.setattr(lesson_group_family, "upcoming", unavailable)
    response = client.get("/api/my-lessons", headers=gt.h("rider_a"))
    if mode == "revoked":
        assert response.status_code == 403
        return
    result = gt.ok(response)
    assert {row["id"] for row in result["lessons"]} == {"my-private", enrolled["lesson_id"]}
    assert "group_bookings" not in result
    if mode == "off":
        assert "group_lessons_available" not in result and all("group" not in row for row in result["lessons"])
    else:
        assert result["group_lessons_available"] and result["group_schedule_unavailable"]


def test_occurrence_has_one_unambiguous_enrollment_in_fall_back_hour():
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    from core.lesson_group_family import _start
    now = datetime(2026, 10, 31, tzinfo=timezone.utc)
    zone = ZoneInfo("America/Chicago")
    opening = {"weekday": 6, "start": "01:30", "duration_min": 45, "valid_from": "2026-11-01", "valid_to": None}
    row = {"group_date": "2026-11-01", "duration_min": 45, "start_time": "2026-11-01T06:30:00+00:00"}
    assert _start(row, opening, zone, now) is not None
    assert _start({**row, "start_time": "2026-11-01T07:30:00+00:00"}, opening, zone, now) is None
    assert _start(row, {**opening, "valid_to": True}, zone, now) is None


# Horses in a group lesson: each horse's owners can see which horses were together, and it is never hidden from them.

def horse(db, horse_id, name, **fields):
    db.horses.insert_one({"id": horse_id, "barn_id": gt.BARN, "name": name, "status": "active", **fields})


def ride(db, rider, **fields):
    db.lessons.update_one({"rider_id": rider}, {"$set": fields})


def horses_of(result):
    return result["horses"], result["horses_not_chosen"]


def test_the_panel_names_the_lessons_horses_without_pairing_them_with_riders(client, db):
    opening = gt.ok(gt.make_group(client))
    gt.ok(gt.join(client, opening))
    gt.ok(gt.join(client, opening, rider="r_m", user="guardian_g"))
    horse(db, "h_z", "Zephyr")
    horse(db, "h_b", "Bramble", barn_name="Bram")
    ride(db, "r_a", horse_id="h_z")
    assert horses_of(gt.ok(participants(client, opening))) == (["Zephyr"], 1)  # no horse yet: counted, not dropped
    ride(db, "r_m", horse_id="h_b")
    for actor in ("rider_a", "guardian_g"):
        result = gt.ok(participants(client, opening, actor))
        # By name, never in booking order (the first rider booked rides Zephyr), and the barn's name first.
        assert horses_of(result) == (["Bram", "Zephyr"], 0)
        assert set(result) == {"opening_id", "date", "rider_id", "show_names", "booked_count", "booked", "horses",
                               "horses_not_chosen"}
        assert "h_z" not in str(result) and "h_b" not in str(result)
    ride(db, "r_m", horse_id="h_z")  # one horse ridden in turn is one horse in the lesson
    assert horses_of(gt.ok(participants(client, opening))) == (["Zephyr"], 0)


def test_hidden_rider_names_still_show_the_horses_and_the_count(client, db):
    opening = gt.ok(gt.make_group(client))
    gt.ok(gt.join(client, opening))
    gt.ok(gt.join(client, opening, rider="r_m", user="guardian_g"))
    opening = gt.ok(gt.patch(client, opening, show_names=False))
    horse(db, "h_z", "Zephyr")
    ride(db, "r_m", horse_id="h_z")
    result = gt.ok(participants(client, opening))
    assert (result["show_names"], result["booked"], result["booked_count"]) == (False, [], 2)
    assert horses_of(result) == (["Zephyr"], 1)


def test_the_horse_is_the_substitute_then_the_planned_one_for_the_current_start(client, db):
    opening = gt.ok(gt.make_group(client))
    gt.ok(gt.join(client, opening))
    for horse_id, name in (("h_plan", "Planned"), ("h_sub", "Substitute"), ("h_old", "Earlier")):
        horse(db, horse_id, name)
    ride(db, "r_a", horse_id="h_plan")
    # A horse recorded for an earlier start of this lesson, before it moved, is not this occurrence's horse.
    db.lessons.update_one({"rider_id": "r_a"}, {"$push": {"actuals_history": {
        "request_id": "earlier-1", "actual_horse_id": "h_old", "attendance": "attended", "lesson_start_time": "2026-01-05T10:00:00-06:00"}}})
    assert horses_of(gt.ok(participants(client, opening))) == (["Planned"], 0)
    ride(db, "r_a", substitute_horse_id="h_sub")
    assert horses_of(gt.ok(participants(client, opening))) == (["Substitute"], 0)


def test_a_late_cancel_marked_before_the_start_takes_its_horse_out(client, db):
    opening = gt.ok(gt.make_group(client))
    gt.ok(gt.join(client, opening))
    gt.ok(gt.join(client, opening, rider="r_m", user="guardian_g"))
    horse(db, "h_z", "Zephyr")
    horse(db, "h_b", "Bramble")
    ride(db, "r_a", horse_id="h_z")
    ride(db, "r_m", horse_id="h_b")
    row = db.lessons.find_one({"rider_id": "r_m"})
    db.lessons.update_one({"id": row["id"]}, {"$set": {"attendance": "late_cancel"}, "$push": {"actuals_history": {
        "request_id": "late-1", "actual_horse_id": None, "attendance": "late_cancel", "lesson_start_time": row["start_time"]}}})
    result = gt.ok(participants(client, opening))
    assert horses_of(result) == (["Zephyr"], 0)
    assert result["booked_count"] == 2  # the riders are counted as before


def test_a_horse_change_during_the_read_is_refused_even_with_names_hidden(client, db, monkeypatch):
    from core import lesson_group_family as family
    opening = gt.ok(gt.make_group(client))
    gt.ok(gt.join(client, opening))
    opening = gt.ok(gt.patch(client, opening, show_names=False))
    horse(db, "h_z", "Zephyr")
    horse(db, "h_b", "Bramble")
    ride(db, "r_a", horse_id="h_z")
    ready, resume = Event(), Event()
    names = family._horse_names

    async def paused(*args):
        out = await names(*args)
        ready.set()
        assert await asyncio.to_thread(resume.wait, 10)
        return out

    monkeypatch.setattr(family, "_horse_names", paused)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(participants, client, opening)
        try:
            assert ready.wait(10)
            ride(db, "r_a", substitute_horse_id="h_b")
        finally:
            resume.set()
        response = future.result(15)
    assert response.status_code == 409 and "Zephyr" not in response.text
    assert horses_of(gt.ok(participants(client, opening))) == (["Bramble"], 0)
