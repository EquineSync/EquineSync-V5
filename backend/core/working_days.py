"""Working days, for a review's age (founder, Q24-2, 15 Nov 2026: "Q24-2 3": a waiting check is overdue after 3
working days).

A working day is Monday to Friday in the platform's default zone (``barn_clock.DEFAULT_TIMEZONE``), measured in
wall-clock time there, so each working day counts as 24 hours even on a day the clocks change. Weekends don't count.
Public holidays are not known to the platform and count as working days (a known limit).
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from core.barn_clock import DEFAULT_TIMEZONE

DAY_SECONDS = 24 * 60 * 60
_MAX_DAYS = 3660   # ten years: nothing waits longer, and a bad date can't make the loop run away


def _local(value: datetime, zone: ZoneInfo) -> datetime:
    aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return aware.astimezone(zone).replace(tzinfo=None)   # wall-clock time in the zone


def working_seconds_between(start: Optional[datetime], end: Optional[datetime], tz: str = DEFAULT_TIMEZONE) -> float:
    """Working time between two instants: the part of each Monday-to-Friday local day that lies between them."""
    if start is None or end is None:
        return 0.0
    zone = ZoneInfo(tz)
    s, e = _local(start, zone), _local(end, zone)
    if e <= s:
        return 0.0
    total, day = 0.0, s.date()
    for _ in range(_MAX_DAYS):
        if day > e.date():
            break
        if day.weekday() < 5:
            lo = max(s, datetime.combine(day, time.min))
            hi = min(e, datetime.combine(day + timedelta(days=1), time.min))
            if hi > lo:
                total += (hi - lo).total_seconds()
        day += timedelta(days=1)
    return total


def working_days_between(start: Optional[datetime], end: Optional[datetime], tz: str = DEFAULT_TIMEZONE) -> int:
    """Whole working days between two instants."""
    return int(working_seconds_between(start, end, tz) // DAY_SECONDS)


def is_overdue(start: Optional[datetime], end: Optional[datetime], limit_days: int,
               tz: str = DEFAULT_TIMEZONE) -> bool:
    """True once more than ``limit_days`` full working days have passed."""
    return working_seconds_between(start, end, tz) > limit_days * DAY_SECONDS
