"""When a trainer teaches at another barn (FF-15-R001's precondition, lead 4 Nov 2026).

Lessons, availability and fences are scoped to a barn, so a guest trainer's lesson at their home barn couldn't be seen,
and the same instant could be offered and approved here. This is the one read across barns, and it returns only when:
no barn, rider, horse or lesson leaves this module, so a caller has nothing to reveal. A caller says the trainer is busy
in the words it uses for a clash here.

A lesson is the only record read: a training session has a day and no time, and it stays with its own barn. A time that
can't be read blocks its day, and a read past its bound says nothing is known, because neither is ever "free".
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Optional, Set, Tuple

ROW_LIMIT = 500
_FIELDS = {"_id": 0, "barn_id": 1, "start_time": 1, "duration_min": 1, "trainer_id": 1, "trainer_user_id": 1, "substitute_trainer_id": 1,
           "cancelled": 1, "status": 1}

Span = Tuple[datetime, datetime]


@dataclass
class Away:
    spans: Dict[str, List[Span]] = field(default_factory=dict)  # trainer: when they teach elsewhere
    unreadable: Set[Tuple[str, str]] = field(default_factory=set)  # (trainer, day) of a time that can't be read
    incomplete: bool = False  # the read stopped at its bound, so nothing here says a trainer is free

    def clashes(self, trainer: str, start: datetime, end: datetime) -> bool:
        return any(begin < end and start < finish for begin, finish in self.spans.get(trainer, []))


async def read(db, trainer_ids: Iterable[str], barn_id: str, first_day: str, last_day: str, session=None) -> Away:
    """Each trainer's lessons outside ``barn_id`` whose stored start falls in [first_day, last_day). Days are stored text,
    so a caller passes a day either side of what it asks about."""
    from core.barn_clock import barn_zone
    from core.lesson_openings import _instant  # call time: lesson_openings reads this module
    trainers = sorted({t for t in trainer_ids if isinstance(t, str) and t})
    away = Away()
    if not trainers:
        return away
    query = {"barn_id": {"$ne": barn_id}, "deleted_at": {"$exists": False}, "start_time": {"$gte": first_day, "$lt": last_day},
             "$or": [{key: {"$in": trainers}} for key in ("trainer_id", "trainer_user_id", "substitute_trainer_id")]}
    rows = await db.lessons.find(query, _FIELDS, session=session).sort([("start_time", 1)]).to_list(ROW_LIMIT + 1)
    away.incomplete = len(rows) > ROW_LIMIT
    zones: Dict[str, object] = {}
    for row in rows[:ROW_LIMIT]:
        if row.get("cancelled") or row.get("status") == "cancelled":
            continue
        teacher = row.get("substitute_trainer_id") or row.get("trainer_id") or row.get("trainer_user_id")
        if teacher not in trainers:
            continue
        home = row.get("barn_id")
        if home not in zones:
            zones[home] = await barn_zone(db, home)
        start = _instant(row.get("start_time"), zones[home])
        if not start:
            away.unreadable.add((teacher, str(row.get("start_time"))[:10]))
            continue
        length = row.get("duration_min") if type(row.get("duration_min")) is int and row["duration_min"] > 0 else 60
        away.spans.setdefault(teacher, []).append((start, start + timedelta(minutes=length)))
    return away


def days_around(start: datetime, end: datetime) -> Tuple[str, str]:
    """The stored-day range that holds any lesson touching this span, wherever its barn is."""
    return (start - timedelta(days=2)).date().isoformat(), (end + timedelta(days=2)).date().isoformat()


def busy(away: Away, trainer: Optional[str], start: datetime, end: datetime, days: Iterable[str]) -> bool:
    """Whether ``away`` keeps this trainer from this span: a clash, a day it can't read, or a read that didn't finish."""
    return bool(trainer) and (away.incomplete or away.clashes(trainer, start, end) or any((trainer, day) in away.unreadable for day in days))
