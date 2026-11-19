"""R003 review regressions, real app/MongoDB; source proposal only until admitted.

Reuse the original group fixtures and dynamic dates. Each race pauses at an
observed receipt miss, not a sleep that guesses which request committed first.
"""
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from core import lesson_openings as lo
import test_lesson_group_openings as gt

db = gt.db
group = gt.group
_dates_now = gt._dates_now


def _one_join(db, request_id, lesson_id):
    assert db.lessons.count_documents({}) == 1
    assert db.lessons.find_one({"id": lesson_id})
    assert db.lesson_group_join_receipts.count_documents({"request_id": request_id}) == 1
    assert db.audit_log.count_documents({"action": "lesson_group.joined"}) == 1


@pytest.mark.parametrize("changed", ["eligibility", "preparation_safety", "guardian_authority"])
def test_a_retry_reconciles_a_committed_receipt_after_mutable_preflight_refuses(client, db, group, monkeypatch, changed):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, Lock
    from core import lesson_group_bookings as groups
    from core.minor_safety import WORKFLOW_LESSON_READY, student_workflow_scope

    rider, user = ("r_m", "guardian_g") if changed == "guardian_authority" else ("r_a", "rider_a")
    if changed == "guardian_authority":
        db.guardian_workflow_consents.insert_one({
            "id": "consent_preflight_retry", "barn_id": gt.BARN, "student_profile_id": "s_m", "guardian_user_id": "guardian_g",
            "workflow": WORKFLOW_LESSON_READY, "scope_reference": student_workflow_scope("s_m", WORKFLOW_LESSON_READY),
            "policy_version": "lesson-ready-v1", "status": "granted", "version": 1})
    request_id = "gj-early-retry-" + changed
    missed, release, claim = Event(), Event(), Lock()
    state = {"held": False}
    original = groups._receipt

    async def pause_first_miss(db_arg, key, body_hash, session=None):
        observed = await original(db_arg, key, body_hash, session=session)
        should_hold = False
        if session is None and key.get("request_id") == request_id:
            with claim:
                if not state["held"]:
                    state["held"] = True
                    should_hold = True
        if should_hold:
            assert observed is None, "the losing call must have observed no committed receipt"
            missed.set()
            assert await asyncio.to_thread(release.wait, 30), "winner never released the observed receipt miss"
        return observed

    monkeypatch.setattr(groups, "_receipt", pause_first_miss)
    with ThreadPoolExecutor(1) as pool:
        losing = pool.submit(gt.join, client, group, rider, user, request_id)
        try:
            assert missed.wait(30), "losing call never reached its first receipt read"
            winner = gt.ok(gt.join(client, group, rider=rider, user=user, rid=request_id))
            _one_join(db, request_id, winner["lesson_id"])
            if changed == "preparation_safety":
                db.riders.update_one({"id": rider}, {"$set": {"safety_stop_active": True}})
            else:
                gt.ok(gt.patch(client, group, rid="remove-after-winner-" + changed,
                               eligible=[entry for entry in group["eligible"] if entry["rider_id"] != rider]))
                if changed == "guardian_authority":
                    db.guardian_links.update_one({"id": "gl_g"}, {"$set": {"status": "revoked"}})
        finally:
            release.set()
        answer = losing.result(timeout=30)

    if changed == "guardian_authority":
        assert answer.status_code == 404 and answer.json().get("detail") == "Rider not found", answer.text
        assert "lesson_id" not in answer.json()
    else:
        assert answer.status_code == 200, answer.text
        assert answer.json() == winner
        fresh = gt.join(client, group, rider=rider, user=user, rid=request_id + "-fresh")
        assert fresh.status_code == (409 if changed == "preparation_safety" else 404), fresh.text
        if changed == "preparation_safety":
            assert fresh.json().get("detail") == "Safety Stop blocks lesson/training participation", fresh.text
    _one_join(db, request_id, winner["lesson_id"])


def test_a_preflight_refusal_without_a_committed_receipt_still_refuses(client, db, group):
    gt.ok(gt.patch(client, group, eligible=[entry for entry in group["eligible"] if entry["rider_id"] != "r_a"]))
    refused = gt.join(client, group, rid="gj-no-receipt")
    assert refused.status_code == 404, refused.text
    assert db.lessons.count_documents({}) == 0
    assert db.lesson_group_join_receipts.count_documents({}) == 0
    assert db.audit_log.count_documents({"action": "lesson_group.joined"}) == 0


def _copies_of_opening(db, opening, count, prefix):
    stored = db.lesson_openings.find_one({"id": opening["id"]}, {"_id": 0})
    copies = []
    for number in range(count):
        row = deepcopy(stored)
        row["id"] = prefix + "-" + str(number)
        row["create_request_id"] = prefix + "-create-" + str(number)
        copies.append(row)
    db.lesson_openings.insert_many(copies)


@pytest.mark.parametrize("outside", ["expired", "future"])
def test_out_of_window_openings_do_not_consume_the_discovery_cap(client, db, outside):
    if outside == "expired":
        dates = {"valid_from": (gt.TODAY - timedelta(days=28)).isoformat(),
                 "valid_to": (gt.TODAY - timedelta(days=14)).isoformat()}
    else:
        dates = {"valid_from": (gt.TODAY + timedelta(days=90)).isoformat()}
    historical = gt.ok(gt.make_group(client, rid="window-" + outside, **dates))
    _copies_of_opening(db, historical, 499, "window-copy-" + outside)
    current = gt.ok(gt.make_group(client, rid="window-current"))
    assert db.lesson_openings.count_documents({}) == 501
    shown = gt.dates(client)
    assert any(row["opening_id"] == current["id"] and row["date"] == gt.DAY3.isoformat() for row in shown)
    assert {row["opening_id"] for row in shown} == {current["id"]}
    # A narrower window also succeeds instead of repeating the same unbounded503.
    assert gt.dates(client, days=1) == []


def test_too_many_relevant_openings_refuse_without_returning_a_partial_or_empty_list(client, db, group):
    _copies_of_opening(db, group, 500, "relevant-cap")
    response = client.get("/api/my-lessons/group-lessons?days=14", headers=gt.h())
    assert response.status_code == 503, response.text
    assert "dates" not in response.json()


def test_an_out_of_window_max_date_does_not_overflow_the_discovery_weekday(client, db):
    far = gt.ok(gt.make_group(client, rid="far-max-date", weekday=0, valid_from=date.max.isoformat()))
    current = gt.ok(gt.make_group(client, rid="max-date-current"))
    try:
        shown = gt.dates(client)
    except OverflowError as error:
        pytest.fail(f"An out-of-window maximum date overflowed discovery: {error}")
    assert any(row["opening_id"] == current["id"] and row["date"] == gt.DAY3.isoformat() for row in shown)
    assert not any(row["opening_id"] == far["id"] for row in shown)


ZONE = ZoneInfo("America/New_York")


@pytest.fixture
def spring_calendar(db, _dates_now, monkeypatch):
    """Next year's spring transition is future even for the API's real clock.

    Freeze only the opening/discovery clock to the preceding local day, so
    discovery can reach it without an excessive days parameter. Other API
    future-time checks still see dates later than the actual current year.
    """
    march_eighth = date(gt.TODAY.year + 1, 3, 8)
    spring_sunday = march_eighth + timedelta(days=(6 - march_eighth.weekday()) % 7)
    now = datetime.combine(spring_sunday - timedelta(days=1), time(12), tzinfo=timezone.utc)
    monkeypatch.setattr(lo, "_now", lambda: now)
    db.barns.update_one({"id": gt.BARN}, {"$set": {"timezone": ZONE.key}})
    return spring_sunday


def _made_on(client, request_id, day, *, at, minutes, **extra):
    return gt.ok(gt.make_group(
        client, rid=request_id, weekday=day.weekday(), start=at,
        duration_min=minutes, valid_from=day.isoformat(), valid_to=day.isoformat(),
        notice_hours=0, horizon_days=14, **extra))


def _assert_no_join_effect(db, opening, day, request_id):
    assert db.lessons.count_documents({"barn_id": gt.BARN, "group_opening_id": opening["id"],
                                      "group_date": day.isoformat()}) == 0
    assert db.lesson_group_join_receipts.count_documents({"barn_id": gt.BARN, "request_id": request_id}) == 0
    assert db.audit_log.count_documents({"action": "lesson_group.joined", "metadata.opening_id": opening["id"],
                                        "metadata.date": day.isoformat()}) == 0


@pytest.mark.parametrize("surface", ["discovery", "join"])
def test_nonexistent_spring_group_time_is_hidden_and_refused_with_normal_sunday_control(
        client, db, spring_calendar, surface):
    spring = spring_calendar
    normal = spring + timedelta(days=7)
    opening = gt.ok(gt.make_group(
        client, rid="slot-review-spring-group", weekday=spring.weekday(), start="02:30", duration_min=45,
        valid_from=spring.isoformat(), valid_to=normal.isoformat(), notice_hours=0, horizon_days=14))

    # The same opening, rider and authority work on the following normal Sunday.
    # A broad timezone, permission or future-window refusal cannot satisfy this.
    seen = gt.dates(client)
    assert any(row["opening_id"] == opening["id"] and row["date"] == normal.isoformat() for row in seen)
    ordinary = gt.ok(gt.join(client, opening, day=normal, rid="slot-review-spring-normal"))
    ordinary_start = datetime.fromisoformat(ordinary["start_time"]).astimezone(ZONE)
    assert (ordinary_start.date(), ordinary_start.hour, ordinary_start.minute) == (normal, 2, 30)

    refused_id = "slot-review-spring-nonexistent"
    if surface == "discovery":
        assert not any(row["opening_id"] == opening["id"] and row["date"] == spring.isoformat()
                       for row in seen), "discovery offered the nonexistent barn-local 02:30 occurrence"
    else:
        refused = gt.join(client, opening, day=spring, rid=refused_id)
        assert refused.status_code == 409 and gt.code(refused) == "group_unavailable", refused.text
    _assert_no_join_effect(db, opening, spring, refused_id)


@pytest.mark.parametrize("surface", ["discovery", "join"])
def test_overnight_group_respects_next_day_blackout_but_exact_midnight_end_is_allowed(
        client, db, _dates_now, surface):
    db.barns.update_one({"id": gt.BARN}, {"$set": {"timezone": ZONE.key}})
    day = gt.DAY3
    midnight_day = day + timedelta(days=7)
    blocked_days = [(day + timedelta(days=1)).isoformat(), (midnight_day + timedelta(days=1)).isoformat()]
    overnight = _made_on(client, "slot-review-overnight", day, at="23:30", minutes=60,
                         blackout_dates=blocked_days)
    midnight = _made_on(client, "slot-review-midnight", midnight_day, at="23:30", minutes=30)

    # The blackouts were published through the API and apply across the trainer's
    # openings. Next week's control has the same next-day blackout, but occupies
    # no instant of that day. Different dates keep its booking from masking the
    # target defect with a rider/trainer overlap.
    seen = gt.dates(client)
    assert any(row["opening_id"] == midnight["id"] and row["date"] == midnight_day.isoformat() for row in seen)
    control = gt.ok(gt.join(client, midnight, day=midnight_day, rid="slot-review-midnight-join"))
    end = datetime.fromisoformat(control["start_time"]) + timedelta(minutes=control["duration_min"])
    assert end.astimezone(ZONE).replace(tzinfo=None) == datetime.combine(midnight_day + timedelta(days=1), time())

    refused_id = "slot-review-overnight-join"
    if surface == "discovery":
        assert not any(row["opening_id"] == overnight["id"] and row["date"] == day.isoformat()
                       for row in seen), "discovery offered a group occupying the trainer's next-day blackout"
    else:
        refused = gt.join(client, overnight, day=day, rid=refused_id)
        assert refused.status_code == 409 and gt.code(refused) == "blackout", refused.text
    _assert_no_join_effect(db, overnight, day, refused_id)


def test_valid_spring_group_time_preserves_elapsed_duration(client, db, spring_calendar):
    spring = spring_calendar
    opening = _made_on(client, "slot-review-valid-spring", spring, at="01:30", minutes=120)
    shown = [row for row in gt.dates(client) if row["opening_id"] == opening["id"] and row["date"] == spring.isoformat()]
    assert len(shown) == 1 and shown[0]["duration_min"] == 120
    joined = gt.ok(gt.join(client, opening, day=spring, rid="slot-review-valid-spring-join"))
    start = datetime.fromisoformat(joined["start_time"])
    end = start + timedelta(minutes=joined["duration_min"])
    assert (start.astimezone(ZONE).hour, start.astimezone(ZONE).minute) == (1, 30)
    assert end.astimezone(ZONE).replace(tzinfo=None) == datetime.combine(spring, time(4, 30))
    stored = db.lessons.find_one({"id": joined["lesson_id"], "barn_id": gt.BARN})
    assert stored["duration_min"] == 120 and stored["start_time"] == joined["start_time"]
