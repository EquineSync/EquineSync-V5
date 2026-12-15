"""#1811. Recorded-week source limits and overlapping owner and trainer permissions."""
from datetime import datetime, timedelta, timezone
from operator import itemgetter

import pytest

from tests.test_training_programs import decide, program, propose
from tests.test_training_program_week_readers import (
    BARN, MON, SUN, THU, TUE, WED, clock, days, db, enrollment, h, lesson, ok, on, week, withheld,
)


def _accepted_program(client, label, weekdays, sessions_per_week):
    offer = ok(program(client, rid=f"program-{label}", name=f"Week plan {label}",
                       commitment={"days": weekdays, "sessions_per_week": sessions_per_week}))
    proposal = ok(propose(client, offer, rid=f"proposal-{label}"))
    accepted = ok(decide(client, proposal, rid=f"accept-{label}"))
    assert accepted["state"] == "accepted"
    return accepted["id"]


def _plan_items(client, enrollment_id, slot, *, day=None):
    period = {"week_of": MON} if day is None else {"date": day}
    return ok(client.post(f"/api/training-enrollments/{enrollment_id}/work", headers=h("trainer_tp"), json={
        **period, "request_id": f"work-{enrollment_id}-{day or 'week'}-{slot}", "slot": slot,
        "planned_category": {1: "ride", 2: "groundwork", 3: "lunge"}[slot],
    }))["items"]


def _assert_dated_sessions(view, expected):
    shown = [(day["date"], session) for day in view["days"] for session in day["sessions"]]
    assert len(shown) == len(expected)
    for actual, wanted in zip(shown, expected, strict=True):
        assert actual == wanted


def test_owner_week_shows_200_planned_work_items_and_flags_the_201st(client, db, clock):
    weekdays = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    planned = []
    for number in range(14):
        accepted = _accepted_program(client, f"full-{number}", weekdays, 14)
        for slot in (1, 2):
            planned.extend(_plan_items(client, accepted, slot))
    last = _accepted_program(client, "partial", ["mon", "tue", "wed", "thu", "sun"], 5)
    for day in (MON, TUE, WED, THU):
        planned.extend(_plan_items(client, last, 1, day=day))
    assert len(planned) == len({item["id"] for item in planned}) == 200

    expected = [
        (item["date"], {"kind": "program_work", "id": item["id"], "slot": item["slot"],
                        "planned": item["planned_category"], "state": "open", "counts_toward_review": True})
        for item in sorted(planned, key=itemgetter("date", "slot", "id"))
    ]
    exact = ok(week(client, "owner_tp"))
    assert exact["truncated"] is False
    _assert_dated_sessions(exact, expected)

    # Sunday slot 3 sorts strictly after the final Sunday slot 2, regardless of the generated IDs.
    [extra] = _plan_items(client, last, 3, day=SUN)
    assert extra["id"] not in {item["id"] for item in planned}
    overflow = ok(week(client, "owner_tp"))
    assert overflow["truncated"] is True
    assert overflow["days"] == exact["days"]


@pytest.fixture
def rider(db):
    record = {"id": "week-rider", "barn_id": BARN, "full_name": "Synthetic rider", "minor_status": "adult"}
    db.riders.insert_one(record.copy())
    return record


def _recorded_lesson(rider, row_id, start, *, attendance="attended", owner_visible=True):
    # Both horses and the teaching trainer belong to this barn. Record an actual horse only for attended lessons.
    attended = attendance == "attended"
    actual_horse = "h1" if attended else None
    start_time = start.isoformat()
    recorded_at = (start + timedelta(minutes=5)).isoformat()
    return lesson(
        row_id, start_time, trainer="trainer_2", horse_id="h2" if attended else "h1", actual_horse_id=actual_horse,
        rider_id=rider["id"], rider_name=rider["full_name"], duration_min=5, owner_visible=owner_visible,
        attendance=attendance, updated_at=recorded_at, actuals_history=[{
            "request_id": f"actual-{row_id}", "actual_horse_id": actual_horse, "attendance": attendance,
            "reason": None, "previous": None, "lesson_start_time": start_time, "by_user_id": "trainer_2", "at": recorded_at,
        }],
    )


def test_owner_week_shows_500_safe_lesson_summaries_and_flags_the_501st(client, db, clock, rider):
    # Seventy-two non-overlapping five-minute appointments per full day, all in a past Chicago week.
    first = datetime(2026, 10, 19, 14, tzinfo=timezone.utc)
    rows = []
    expected = []
    for index in range(501):
        day, slot = divmod(index, 72)
        start = first + timedelta(days=day, minutes=slot * 5)
        row = _recorded_lesson(rider, f"shared-lesson-{index:03d}", start)
        rows.append(row)
        expected.append((start.date().isoformat(), {
            "kind": "lesson", "id": row["id"], "start_time": start.isoformat(), "duration_min": 5,
            "trainer_name": "trainer_2", "actual_recorded": True, "counts_toward_review": True,
        }))

    # Insertion order is deliberately different from the read contract's chronological order.
    db.lessons.insert_many(rows[:500][::-1])
    monday = first.date().isoformat()
    exact = ok(week(client, "owner_tp", monday=monday))
    assert exact["truncated"] is False
    _assert_dated_sessions(exact, expected[:500])

    db.lessons.insert_one(rows[500])
    overflow = ok(week(client, "owner_tp", monday=monday))
    assert overflow["truncated"] is True
    assert overflow["days"] == exact["days"]


def test_assigned_co_owner_gets_other_trainers_shared_detail_and_private_presence(client, db, clock, rider):
    enrollment(client, start=TUE)
    assert db.barn_privilege_grants.count_documents({
        "barn_id": BARN, "kind": "lesson_cover", "grantee_user_id": "trainer_tp",
        "grantor_user_id": "trainer_2", "status": "active",
    }) == 0
    start = datetime(2026, 11, 4, 15, tzinfo=timezone.utc)
    db.lessons.insert_many([
        _recorded_lesson(rider, "shared-by-other", start),
        _recorded_lesson(rider, "private-by-other", start + timedelta(hours=1), attendance="no_show", owner_visible=False),
        _recorded_lesson(rider, "private-before-assignment", start - timedelta(days=2), owner_visible=False),
    ])
    shared_summary = {"kind": "lesson", "id": "shared-by-other", "start_time": start.isoformat(), "duration_min": 5,
                      "trainer_name": "trainer_2", "actual_recorded": True, "counts_toward_review": True}
    active_mask = {"kind": "other_trainer_session", "counts_toward_review": True}
    no_show_mask = {"kind": "other_trainer_session", "counts_toward_review": False}
    token = h("trainer_tp")
    trainer_only = ok(week(client, headers=token))
    assert days(trainer_only)[WED]["sessions"] == [active_mask, no_show_mask]
    withheld(trainer_only, MON)
    owner_only = ok(week(client, "owner_tp"))
    assert days(owner_only)[WED]["sessions"] == [shared_summary]

    db.horses.update_one({"id": "h1", "barn_id": BARN}, {"$addToSet": {"secondary_owner_ids": "trainer_tp"}})
    both = days(ok(week(client, headers=token)))
    sessions = both[WED]["sessions"]
    assert sessions[:1] == [shared_summary]
    assert sessions[1:] == [no_show_mask]
    assert both[WED]["review"] is None
    assert both[MON]["sessions"] == [] and both[MON]["review"] is None
