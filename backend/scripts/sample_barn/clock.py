"""One anchor for every date in the sample barn: today, in the barn's zone.

Every seeded date is "the anchor, plus or minus so many days (or months), at
such a local time". Nothing in the packs reads the clock; they are handed an
``Anchor``. Running the seed on a later day builds a later anchor, and the
whole barn moves with it.

Calendar arithmetic is done on local dates, never by adding 24-hour blocks to
an instant, so a day that is 23 or 25 hours long (a clock change) still
starts and ends where the barn's wall clock says it does. A local time that
does not exist on a spring-forward day is moved forward by the missing hour;
one that happens twice on a fall-back day is the first of the two.

Nothing here imports from the app.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

#: The barn's time zone (the cast sheet's ``barn.time_zone``).
BARN_ZONE_NAME = "America/New_York"
BARN_ZONE = ZoneInfo(BARN_ZONE_NAME)

#: How far back the barn's history must reach, in whole months.
HISTORY_MONTHS = 18


@dataclass(frozen=True)
class Anchor:
    """Today's date at the barn. Build one with ``anchor_at`` or ``anchor_now``.

    One made at an instant also keeps that instant as ``now``, so a time on the anchor's own day can be told to have
    passed or not (``passed``). Two anchors on the same day are equal whatever their instants: every date and instant
    they give is the same.
    """

    today: date
    now: Optional[datetime] = field(default=None, compare=False)

    # ---- dates -----------------------------------------------------------
    def day(self, offset: int = 0) -> date:
        """The local date ``offset`` days from today (negative is the past)."""
        return self.today + timedelta(days=offset)

    def months_ago(self, months: int) -> date:
        """The same day of the month ``months`` months back, or that month's
        last day when it is shorter (31 March, one month back, is the last day
        of February)."""
        if months < 0:
            raise ValueError("months must not be negative")
        index = self.today.year * 12 + (self.today.month - 1) - months
        year, month = divmod(index, 12)
        month += 1
        last = calendar.monthrange(year, month)[1]
        return date(year, month, min(self.today.day, last))

    def history_start(self) -> date:
        """The first day of the barn's history: ``HISTORY_MONTHS`` back."""
        return self.months_ago(HISTORY_MONTHS)

    def offset_of(self, day: date) -> int:
        """How many days ``day`` is from today (negative is the past)."""
        return (day - self.today).days

    def week_start(self) -> date:
        """Monday of the anchor's week."""
        return self.today - timedelta(days=self.today.weekday())

    # ---- instants --------------------------------------------------------
    def at(self, offset: int = 0, hour: int = 0, minute: int = 0) -> datetime:
        """The instant of a wall-clock time at the barn on the day ``offset``
        days from today, as an aware UTC datetime."""
        return local_instant(self.day(offset), hour, minute)

    def iso(self, offset: int = 0, hour: int = 0, minute: int = 0) -> str:
        """``at`` as the ISO string the app stores (UTC, with offset)."""
        return self.at(offset, hour, minute).isoformat()

    def date_iso(self, offset: int = 0) -> str:
        """The local date ``offset`` days from today, as ``YYYY-MM-DD``."""
        return self.day(offset).isoformat()

    def passed(self, offset: int = 0, hour: int = 0, minute: int = 0) -> bool:
        """Whether the wall-clock time ``hour:minute`` on the day ``offset`` days from today had passed when the
        run was anchored: every time of an earlier day has, none of a later day has, and one today has when the
        anchor's instant is at or after it. An anchor made from a day alone has no instant: no time today has
        passed."""
        if offset != 0:
            return offset < 0
        return self.now is not None and self.at(0, hour, minute) <= self.now


def local_instant(day: date, hour: int = 0, minute: int = 0) -> datetime:
    """The UTC instant of ``hour:minute`` on the barn's wall clock on ``day``.

    A wall time skipped by a spring-forward change is read with the offset in
    force before the change, which lands one hour later on the wall clock (the
    hour that does exist). A wall time repeated by a fall-back change is the
    first of the two.
    """
    local = datetime.combine(day, time(hour, minute), tzinfo=BARN_ZONE)   # fold=0
    return local.astimezone(timezone.utc)


def local_date_of(instant: datetime) -> date:
    """The barn's local date at an aware instant."""
    if instant.tzinfo is None:
        raise ValueError("an instant must carry a time zone")
    return instant.astimezone(BARN_ZONE).date()


def anchor_at(instant: datetime) -> Anchor:
    """The anchor for an aware instant: that instant's date at the barn, keeping the instant."""
    return Anchor(today=local_date_of(instant), now=instant)


def anchor_now() -> Anchor:
    """The anchor for this moment. The only place this package reads the clock
    for a date."""
    return anchor_at(datetime.now(timezone.utc))
