"""FF-15-R010: the shared booking helpers (core/schedule_fences.py) and the explained overlap view. Pure; no database."""
from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from core import schedule_fences as fences
from core import schedule_participant_availability as pa

DENVER = ZoneInfo("America/Denver")


def test_a_lesson_has_rider_horse_and_trainer_fences_and_a_legacy_trainer_counts():
    assert fences.lesson_subjects({"rider_id": "r", "horse_id": "h", "trainer_id": "t"}) == [
        ("riders", "r"), ("horses", "h"), ("trainers", "t")]
    assert fences.lesson_subjects({"rider_id": "r", "trainer_user_id": "t_old"}) == [("riders", "r"), ("trainers", "t_old")]


def test_the_window_is_barn_local_and_a_start_with_no_zone_is_wall_clock_time():
    expected = {"date": "2026-11-02", "start_time": "10:00", "end_time": "10:45", "start_at": "2026-11-02T17:00:00+00:00",
                "minutes": 45, "end_date": "2026-11-02"}
    assert fences.window("2026-11-02T17:00:00Z", 45, DENVER) == expected
    assert fences.window("2026-11-02T10:00:00", 45, DENVER) == expected
    assert fences.window("2026-11-02T10:00:00", None, DENVER)["end_time"] == "11:00"  # the default length, as LessonIn
    assert fences.window("2026-11-02T10:00:00", True, DENVER)["end_time"] == "11:00"  # a flag is not a length


def test_a_booking_crossing_midnight_keeps_its_real_span_and_no_readable_start_has_no_window():
    across = fences.window("2026-11-02T23:30:00", 60, DENVER)
    assert (across["date"], across["start_time"], across["end_time"], across["end_date"]) == (
        "2026-11-02", "23:30", "00:30", "2026-11-03")
    assert fences.window("2026-11-02T23:00:00", 60, DENVER)["end_date"] == "2026-11-02"  # ends at midnight: its own day
    assert fences.window("not a time", 60, DENVER) is None
    assert fences.window("0001-01-01T00:00:00", 60, ZoneInfo("Pacific/Auckland")) is None   # off the calendar in UTC
    assert fences.window("9999-12-31T23:30:00+00:00", 60, ZoneInfo("Pacific/Auckland")) is None   # off it in the barn's zone
    assert fences.window(None, 60, DENVER) is None


def _proposed():
    start = datetime(2026, 11, 2, 17, 0, tzinfo=timezone.utc)
    return start, start.replace(hour=18)


def test_explain_names_the_kind_of_booking_only_when_asked():
    rows = [("lessons", {"id": "l2", "trainer_id": "t", "start_time": "2026-11-02T17:30:00+00:00", "duration_min": 30})]
    plain, _ = pa.classify(_proposed(), date(2026, 11, 2), {"trainer": "t"}, rows, timezone.utc)
    assert plain["subjects"]["trainer"] == {"state": pa.CONFLICT, "conflict_count": 1}  # unchanged for every caller
    explained, _ = pa.classify(_proposed(), date(2026, 11, 2), {"trainer": "t"}, rows, timezone.utc, explain=True)
    assert explained["subjects"]["trainer"] == {"state": pa.CONFLICT, "conflict_count": 1, "with": ["lesson"]}


def test_explain_never_names_an_unknown_and_lists_each_kind_once():
    rows = [("training", {"id": "t1", "trainer_id": "t", "date": "2026-11-02"}),
            ("lessons", {"id": "l2", "trainer_id": "t", "start_time": "2026-11-02T17:00:00+00:00", "duration_min": 60}),
            ("lessons", {"id": "l3", "trainer_id": "t", "start_time": "2026-11-02T17:30:00+00:00", "duration_min": 30})]
    view, _ = pa.classify(_proposed(), date(2026, 11, 2), {"trainer": "t"}, rows, timezone.utc, explain=True)
    assert view["subjects"]["trainer"] == {"state": pa.CONFLICT, "conflict_count": 2, "with": ["lesson"]}
    unknown_only, _ = pa.classify(_proposed(), date(2026, 11, 2), {"trainer": "t"}, rows[:1], timezone.utc, explain=True)
    assert unknown_only["subjects"]["trainer"] == {"state": pa.UNKNOWN, "conflict_count": 0}
