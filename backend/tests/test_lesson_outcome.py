"""FF-15-R010 slice 4: the lesson outcome is derived from what the lesson records. Pure; no database."""
from __future__ import annotations

import pytest

from core import lesson_outcome as lo

START = "2026-11-02T17:00:00+00:00"


@pytest.mark.parametrize("row,expected", [
    ({}, "scheduled"),
    ({"completed": True}, "completed"),
    ({"cancelled": True}, "cancelled"),
    ({"status": "cancelled"}, "cancelled"),
    ({"cancelled": True, "safety_stop": True}, "stopped"),
    ({"safety_stop": True}, "scheduled"),  # a stop raised on a completed or other lesson leaves this one as it is
    ({"cancelled": True, "safety_stop": "yes"}, "cancelled"),  # only a recorded stop reads as one
])
def test_the_booking_state(row, expected):
    assert lo.booking(row) == expected


def test_attendance_belongs_to_the_current_start_only():
    recorded = {"start_time": START, "attendance": "no_show",
                "actuals_history": [{"attendance": "attended", "lesson_start_time": START},
                                    {"attendance": "no_show", "lesson_start_time": START}]}
    assert lo.attendance(recorded) == "no_show"  # the latest record for this start
    moved = {**recorded, "start_time": "2026-11-09T17:00:00+00:00"}
    assert lo.attendance(moved) == "not_recorded"  # a reschedule begins a fresh record; the stored field is stale
    assert lo.attendance({"start_time": START, "attendance": "no_show"}) == "not_recorded"  # no record behind it
    assert lo.attendance({"start_time": START, "actuals_history": [{"attendance": "late", "lesson_start_time": START}]}) == "not_recorded"


def test_staff_read_every_part_and_a_family_only_booking_and_attendance():
    row = {"start_time": START, "completed": True, "substitution_state": "substituted", "rescheduled_at": "2026-11-01",
           "actuals_history": [{"attendance": "attended", "lesson_start_time": START}]}
    assert lo.outcome(row, {"delivery": "recorded", "allocation": "used"}) == {
        "booking": "completed", "substituted": True, "rescheduled": True, "attendance": "attended",
        "allocation": "used", "notice": "not_sent"}
    assert lo.outcome({}, None)["allocation"] is None
    assert lo.family_outcome(row) == {"booking": "completed", "attendance": "attended"}


def test_a_family_reads_no_attendance_after_another_rider_was_substituted_in():
    row = {"start_time": START, "rider_id": "r1", "substitute_rider_id": "r2",
           "actuals_history": [{"attendance": "no_show", "lesson_start_time": START}]}
    assert lo.family_outcome(row) == {"booking": "scheduled", "attendance": "not_recorded"}
    assert lo.outcome(row)["attendance"] == "no_show"  # staff still see what was recorded
    assert lo.family_outcome({**row, "substitute_rider_id": "r1"})["attendance"] == "no_show"  # the same rider
