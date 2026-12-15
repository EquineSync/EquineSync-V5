"""Every sample-barn date hangs off one anchor: today, in the barn's time zone.

The anchor is pinned here at a month end and at both clock-change days. No test reads the clock, and no test id
carries a date that moves.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from scripts.sample_barn import clock
from scripts.sample_barn.clock import Anchor

UTC = timezone.utc

# Fixed days in the barn's zone (America/New_York), chosen for what they are, not for when the suite runs.
MONTH_END = date(2026, 3, 31)          # the last day of a 31-day month, a month after a 28-day February
LEAP_DAY = date(2028, 2, 29)
SPRING_FORWARD = date(2026, 3, 8)      # 02:00 does not exist: the day is 23 hours long
FALL_BACK = date(2026, 11, 1)          # 01:00 happens twice: the day is 25 hours long
YEAR_END = date(2026, 12, 31)

PINNED = {"month-end": MONTH_END, "leap-day": LEAP_DAY, "spring-forward": SPRING_FORWARD,
          "fall-back": FALL_BACK, "year-end": YEAR_END}


def test_the_barn_zone_is_the_cast_sheet_zone():
    assert clock.BARN_ZONE_NAME == "America/New_York"


# ---- the anchor is today at the barn, not today in UTC -------------------------------------------------------

def test_the_anchor_is_the_barn_date_late_in_the_evening():
    # 23:30 at the barn on 31 March is already 1 April in UTC.
    assert clock.anchor_at(datetime(2026, 4, 1, 3, 30, tzinfo=UTC)) == Anchor(MONTH_END)


def test_the_anchor_turns_over_at_barn_midnight():
    assert clock.anchor_at(datetime(2026, 4, 1, 3, 59, tzinfo=UTC)).today == MONTH_END
    assert clock.anchor_at(datetime(2026, 4, 1, 4, 0, tzinfo=UTC)).today == date(2026, 4, 1)


def test_an_instant_without_a_zone_is_refused():
    with pytest.raises(ValueError):
        clock.anchor_at(datetime(2026, 3, 31, 12, 0))


def test_running_on_a_later_day_moves_every_date_with_it():
    first, later = Anchor(MONTH_END), Anchor(MONTH_END + timedelta(days=9))
    for offset in (-400, -30, -1, 0, 1, 14, 60):
        assert later.day(offset) - first.day(offset) == timedelta(days=9)
        assert later.at(offset, 7).date() >= first.at(offset, 7).date()


# ---- month ends ----------------------------------------------------------------------------------------------

def test_a_month_back_from_a_month_end_is_the_end_of_the_shorter_month():
    anchor = Anchor(MONTH_END)
    assert anchor.months_ago(1) == date(2026, 2, 28)
    assert anchor.months_ago(2) == date(2026, 1, 31)
    assert anchor.months_ago(4) == date(2025, 11, 30)
    assert anchor.months_ago(13) == date(2025, 2, 28)


def test_a_month_back_from_a_leap_day():
    anchor = Anchor(LEAP_DAY)
    assert anchor.months_ago(12) == date(2027, 2, 28)
    assert anchor.months_ago(48) == date(2024, 2, 29)


def test_months_back_across_a_year_end():
    assert Anchor(date(2026, 1, 31)).months_ago(1) == date(2025, 12, 31)
    assert Anchor(YEAR_END).months_ago(12) == date(2025, 12, 31)
    assert Anchor(YEAR_END).months_ago(10) == date(2026, 2, 28)


@pytest.mark.parametrize("name", sorted(PINNED))
def test_history_reaches_at_least_eighteen_months_back(name):
    anchor = Anchor(PINNED[name])
    start = anchor.history_start()
    months = (anchor.today.year - start.year) * 12 + (anchor.today.month - start.month)
    assert months == clock.HISTORY_MONTHS == 18
    assert (anchor.today - start).days >= 545
    assert anchor.offset_of(start) < 0 and anchor.day(anchor.offset_of(start)) == start


@pytest.mark.parametrize("name", sorted(PINNED))
def test_offsets_and_days_agree(name):
    anchor = Anchor(PINNED[name])
    for offset in (-548, -31, -1, 0, 1, 7, 60):
        assert anchor.offset_of(anchor.day(offset)) == offset
        assert anchor.date_iso(offset) == anchor.day(offset).isoformat()
    assert anchor.week_start().weekday() == 0
    assert 0 <= (anchor.today - anchor.week_start()).days <= 6


# ---- clock changes ------------------------------------------------------------------------------------------

def test_a_morning_feed_is_at_seven_on_the_wall_clock_either_side_of_spring_forward():
    anchor = Anchor(SPRING_FORWARD)
    assert anchor.at(-1, 7) == datetime(2026, 3, 7, 12, 0, tzinfo=UTC)    # 07:00 EST
    assert anchor.at(0, 7) == datetime(2026, 3, 8, 11, 0, tzinfo=UTC)     # 07:00 EDT
    assert anchor.at(1, 7) == datetime(2026, 3, 9, 11, 0, tzinfo=UTC)
    for offset in (-1, 0, 1):
        assert anchor.at(offset, 7).astimezone(clock.BARN_ZONE).hour == 7


def test_the_spring_forward_day_is_twenty_three_hours_long():
    anchor = Anchor(SPRING_FORWARD)
    assert anchor.at(1, 0) - anchor.at(0, 0) == timedelta(hours=23)
    assert clock.local_date_of(anchor.at(0, 23, 59)) == SPRING_FORWARD


def test_a_time_that_does_not_exist_lands_in_the_hour_that_does():
    anchor = Anchor(SPRING_FORWARD)
    skipped = anchor.at(0, 2, 30)
    assert skipped == datetime(2026, 3, 8, 7, 30, tzinfo=UTC)
    local = skipped.astimezone(clock.BARN_ZONE)
    assert (local.date(), local.hour, local.minute) == (SPRING_FORWARD, 3, 30)


def test_an_evening_feed_is_at_five_on_the_wall_clock_either_side_of_fall_back():
    anchor = Anchor(FALL_BACK)
    assert anchor.at(-1, 17) == datetime(2026, 10, 31, 21, 0, tzinfo=UTC)   # 17:00 EDT
    assert anchor.at(0, 17) == datetime(2026, 11, 1, 22, 0, tzinfo=UTC)     # 17:00 EST
    for offset in (-1, 0, 1):
        assert anchor.at(offset, 17).astimezone(clock.BARN_ZONE).hour == 17


def test_the_fall_back_day_is_twenty_five_hours_long():
    anchor = Anchor(FALL_BACK)
    assert anchor.at(1, 0) - anchor.at(0, 0) == timedelta(hours=25)
    assert clock.local_date_of(anchor.at(0, 23, 59)) == FALL_BACK


def test_a_time_that_happens_twice_is_the_first_of_the_two():
    anchor = Anchor(FALL_BACK)
    assert anchor.at(0, 1, 30) == datetime(2026, 11, 1, 5, 30, tzinfo=UTC)   # 01:30 EDT, before the change
    assert anchor.at(0, 1, 30) < anchor.at(0, 2, 0)


@pytest.mark.parametrize("name", sorted(PINNED))
def test_every_instant_of_a_day_falls_on_that_barn_day(name):
    anchor = Anchor(PINNED[name])
    for offset in (-1, 0, 1):
        for hour, minute in ((0, 0), (6, 40), (12, 0), (19, 0), (23, 59)):
            instant = anchor.at(offset, hour, minute)
            assert instant.tzinfo is not None and instant.utcoffset() == timedelta(0)
            assert clock.local_date_of(instant) == anchor.day(offset)
            assert anchor.iso(offset, hour, minute) == instant.isoformat()


def test_days_are_counted_on_the_calendar_not_in_twenty_four_hour_blocks():
    """Seven days after the day before spring-forward is seven calendar days later at the same wall time, which
    is 167 hours, not 168."""
    anchor = Anchor(SPRING_FORWARD - timedelta(days=1))
    assert anchor.at(7, 7) - anchor.at(0, 7) == timedelta(hours=167)
    assert anchor.at(7, 7).astimezone(clock.BARN_ZONE).hour == 7


# ---- whether a time on the anchor's day had passed when the run was anchored --------------------------------

def test_an_anchor_made_at_an_instant_keeps_it_and_one_made_from_a_day_has_none():
    instant = datetime(2026, 3, 31, 20, 0, tzinfo=UTC)          # 16:00 at the barn
    assert clock.anchor_at(instant).now == instant and Anchor(MONTH_END).now is None
    assert clock.anchor_at(instant) == Anchor(MONTH_END), "one day is one anchor, whatever the hour"


@pytest.mark.parametrize("name", sorted(PINNED))
def test_every_time_of_an_earlier_day_has_passed_and_none_of_a_later_day(name):
    day = PINNED[name]
    for anchor in (Anchor(day), clock.anchor_at(clock.local_instant(day, 12))):
        assert anchor.passed(-1, 23, 59) and anchor.passed(-30)
        assert not anchor.passed(1) and not anchor.passed(30, 23, 59)


def test_a_time_today_has_passed_once_the_run_was_anchored_at_or_after_it():
    anchor = clock.anchor_at(clock.local_instant(MONTH_END, 16, 0))
    assert anchor.passed(0, 15, 45) and anchor.passed(0, 16, 0)
    assert not anchor.passed(0, 16, 1) and not anchor.passed(0, 18, 45)


def test_on_an_anchor_made_from_a_day_alone_no_time_today_has_passed():
    assert not Anchor(MONTH_END).passed(0) and not Anchor(MONTH_END).passed(0, 23, 59)


def test_a_time_today_is_read_on_the_barns_wall_clock_on_a_clock_change_day():
    # 03:30 on the spring-forward day: 01:59 was before the missing hour, 03:31 is still to come.
    anchor = clock.anchor_at(clock.local_instant(SPRING_FORWARD, 3, 30))
    assert anchor.passed(0, 1, 59) and anchor.passed(0, 3, 30) and not anchor.passed(0, 3, 31)


def test_only_one_function_in_the_package_reads_the_clock():
    """Packs are handed an anchor; none reads the clock for itself."""
    import ast
    from pathlib import Path

    package = Path(clock.__file__).resolve().parent
    readers = []
    for path in sorted(package.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            for node in ast.walk(function):
                if isinstance(node, ast.Attribute) and node.attr in ("now", "utcnow", "today") \
                        and not (isinstance(node.value, ast.Name) and node.value.id in ("self", "anchor")):
                    readers.append(f"{path.relative_to(package)}:{function.name}")
                if isinstance(node, ast.Attribute) and node.attr == "time" \
                        and isinstance(node.value, ast.Name) and node.value.id == "time":
                    readers.append(f"{path.relative_to(package)}:{function.name}")
    assert sorted(set(readers)) == ["clock.py:anchor_now"]
