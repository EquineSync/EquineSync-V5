"""A platform administrator's free period: a comped plan with an end.

A free period is a comp row (core/comped_plans.py) that carries ``free_period_ends_at``, a UTC instant. Everything a
comp is, it is: ``status`` active, ``billing_provider`` comped, the workspace's pointer naming it, the account
projection synced. The end is the only difference, and it is read here.

The lead's answer on the design (slice 1):
- In force means ``now < free_period_ends_at``. At the instant itself it is over.
- The switch ``FINANCE_FEATURES=free_period`` decides only whether the admin routes exist. A row that carries an end
  is read with it whatever the switch says, so switching off never turns a dated free period into an open-ended one.
- A barn plan or one of the three trainer plans: the paywall gate's own families (``paywall_gate.ROLE_PLANS``; a test
  holds them equal). "Barn plan" is that family, so an enterprise or community plan is not one.
- An end may be at most 36 months after the request that sets it (a mistyped year, not a policy).
- After the end, what the account is, is answered by ``after_end``, and only there: ``never_paid`` for now. Nothing
  else may assume that answer.

A row without the field is today's open-ended comp and reads exactly as before, at any instant.

A leaf: imports nothing of the gate's or the comps', so either may import it.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

logger = logging.getLogger(__name__)

FIELD = "free_period_ends_at"
# An open-ended comp once given on this record: {"account_id": the account it was given on, "comped_at": when}. An
# ended open-ended comp counts as money once collected (R6); a free period later written over the same record keeps
# that, so giving one never takes it away. It counts only for that account (``open_ended_comp_counts``): a record that
# moves to another account (core/barn_plan.py) takes the field along, never what it counted for.
OPEN_ENDED_COMP = "open_ended_comp_given_at"
NEVER_PAID = "never_paid"
BARN_PLANS = frozenset({"starter_barn", "advanced_barn", "elite_barn"})
TRAINER_PLANS = frozenset({"trainer_no_lesson", "trainer_lesson_15", "trainer_lesson_50"})
PLANS = BARN_PLANS | TRAINER_PLANS
LONGEST_YEARS = 3          # 36 months from the request that sets the end
IN_FORCE, ENDED = "in_force", "ended"
# The extended form, a date then hours and minutes at least: Python's fromisoformat also reads the basic form
# (20270301T170000Z), a week date (2027-W09-1T17:00Z) and an hour alone (2027-03-01T17Z) as instants.
_SHAPE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt ][0-9]{2}:[0-9]{2}")
# The shape ``stored`` writes, and the only one the admin list's filter and cursor take: ends of it compare and sort as
# text in time order. Anything else on a row was written outside the routes.
STORED_SHAPE = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}\+00:00$"


def now() -> datetime:
    """The instant every free-period read and write compares with. One function, so a test pins one clock."""
    return datetime.now(timezone.utc)


def stored(instant: datetime) -> str:
    """How an end is stored: UTC, to the microsecond, always the same length, so stored ends compare and sort as text
    in time order (the list's filter and cursor rely on it)."""
    return instant.astimezone(timezone.utc).isoformat(timespec="microseconds")


def parse_end(text: Any) -> Optional[datetime]:
    """An end as the routes take it: a date, a time (hours and minutes at least) and a zone (``Z`` or an offset), in
    the extended form. None for anything else, a date alone or a time without a zone included: an end is an instant,
    never a day read in some unnamed zone."""
    if not isinstance(text, str):
        return None
    value = text.strip()
    if not _SHAPE.match(value):
        return None
    if value[-1:] in ("Z", "z"):
        value = value[:-1] + "+00:00"
    try:
        instant = datetime.fromisoformat(value)
    except ValueError:
        return None
    if instant.tzinfo is None or instant.utcoffset() is None:
        return None
    try:
        return instant.astimezone(timezone.utc)
    except OverflowError:
        # 0001-01-01T00:00+01:00: a time Python reads, and cannot move to UTC (CodeRabbit on #1981). Not an instant.
        return None


def is_free_period(row: Optional[Mapping[str, Any]]) -> bool:
    """A comp row that carries an end (whatever the end says, and in force or not)."""
    return bool(row) and row.get(FIELD) is not None


def in_force(row: Optional[Mapping[str, Any]], at: datetime) -> bool:
    """Whether the row's end, if it has one, is still ahead of ``at``. A row without an end is in force at any instant
    (today's comps, and every other subscription row). An end that cannot be read is read as passed, and logged: only
    the routes write it, as ``stored`` writes it, so an unreadable one is damage, and damage never reads as a plan
    without an end."""
    raw = (row or {}).get(FIELD)
    if raw is None:
        return True
    end = parse_end(raw)
    if end is None:
        logger.error("free_periods: the end on %s cannot be read (%r); read as passed", (row or {}).get("id"), raw)
        return False
    return at < end


def state(row: Mapping[str, Any], at: datetime) -> str:
    """``in_force`` while the row is active and its end is ahead; ``ended`` once either is no longer so."""
    return IN_FORCE if row.get("status") == "active" and in_force(row, at) else ENDED


def open_ended_comp(account_id: str, comped_at: str) -> dict:
    """What a free period given over an ended open-ended comp keeps of it (``OPEN_ENDED_COMP``)."""
    return {"account_id": account_id, "comped_at": comped_at}


def open_ended_comp_counts(row: Mapping[str, Any]) -> bool:
    """Whether the row keeps an open-ended comp given on the account it is on now."""
    kept = row.get(OPEN_ENDED_COMP)
    return isinstance(kept, Mapping) and bool(kept.get("account_id")) and kept.get("account_id") == row.get("barn_id")


def after_end(row: Mapping[str, Any]) -> str:
    """What an account is once its free period is over: ``never_paid`` (the lead's answer). The one place this is
    decided; the gate asks it, and nothing else may assume the answer."""
    return NEVER_PAID


def latest_end(at: datetime) -> datetime:
    """The latest end a request made at ``at`` may set: 36 months on, the same wall time (29 February goes to the
    28th)."""
    try:
        return at.replace(year=at.year + LONGEST_YEARS)
    except ValueError:
        return at.replace(year=at.year + LONGEST_YEARS, day=28)
