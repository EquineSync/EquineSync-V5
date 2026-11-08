"""When a trainer teaches at another barn (FF-15-R001's precondition, lead 4 Nov 2026).

Lessons, availability and fences are scoped to a barn, so a guest trainer's lesson at their home barn couldn't be seen,
and the same instant could be offered and approved here. This is the one read across barns, and it returns only when:
no barn, rider, horse or lesson leaves this module, so a caller has nothing to reveal. A caller says the trainer is busy
in the words it uses for a clash here.

Two records hold a trainer: a lesson, and a standing commitment, which holds an opening's weekly time and creates no
lesson. A training session has a day and no time, so it stays with its own barn. Only a barn the trainer still works at
counts: nothing ends a departed trainer's future lessons, and the barn here couldn't see why a time was gone.

A stored time that can't be read blocks its day, and a read past its bound says nothing is known about that trainer,
because neither is ever "free". A time stored in some other shape falls outside the stored-day range and isn't read.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, Iterable, List, Set, Tuple

ROW_LIMIT = 500
_LESSON_FIELDS = {"_id": 0, "barn_id": 1, "start_time": 1, "duration_min": 1, "trainer_id": 1, "trainer_user_id": 1,
                  "substitute_trainer_id": 1, "cancelled": 1, "status": 1, "completed": 1}

Span = Tuple[datetime, datetime]


@dataclass
class Away:
    spans: Dict[str, List[Span]] = field(default_factory=dict)  # trainer: when they teach elsewhere
    unreadable: Set[Tuple[str, str]] = field(default_factory=set)  # (trainer, day) of a time that can't be read
    incomplete: Set[str] = field(default_factory=set)  # trainers whose read stopped at its bound
    _zones: Dict[Any, Any] = field(default_factory=dict)
    _works: Dict[Tuple[Any, str], bool] = field(default_factory=dict)

    def clashes(self, trainer: str, start: datetime, end: datetime) -> bool:
        return any(begin < end and start < finish for begin, finish in self.spans.get(trainer, []))


async def _zone(db, away: Away, barn_id: Any):
    from core.barn_clock import barn_zone
    if barn_id not in away._zones:
        away._zones[barn_id] = await barn_zone(db, barn_id)
    return away._zones[barn_id]


async def _works_there(db, away: Away, barn_id: Any, trainer: str) -> bool:
    from core.barn_members import ANY_ROLE, members  # call time: harnesses stub core modules
    key = (barn_id, trainer)
    if key not in away._works:
        away._works[key] = trainer in await members(db, barn_id, ANY_ROLE, only=[trainer])
    return away._works[key]


async def _lessons(db, away: Away, trainer: str, barn_id: str, first_day: str, last_day: str, session) -> None:
    from core.lesson_openings import _instant  # call time: lesson_openings reads this module
    # $nin, not $ne: hand-built test stores answer the plain operators only. In the query, so this barn's own lessons
    # never count toward the bound.
    query = {"barn_id": {"$nin": [barn_id]}, "deleted_at": {"$exists": False}, "start_time": {"$gte": first_day, "$lt": last_day},
             "$or": [{key: trainer} for key in ("trainer_id", "trainer_user_id", "substitute_trainer_id")]}
    rows = await db.lessons.find(query, _LESSON_FIELDS, session=session).sort("start_time", 1).to_list(ROW_LIMIT + 1)
    if len(rows) > ROW_LIMIT:
        away.incomplete.add(trainer)
    for row in rows[:ROW_LIMIT]:
        if row.get("cancelled") or row.get("status") in ("cancelled", "completed") or row.get("completed"):
            continue
        if (row.get("substitute_trainer_id") or row.get("trainer_id") or row.get("trainer_user_id")) != trainer:
            continue
        if not await _works_there(db, away, row.get("barn_id"), trainer):
            continue
        start = _instant(row.get("start_time"), await _zone(db, away, row.get("barn_id")))
        if not start:
            away.unreadable.add((trainer, str(row.get("start_time"))[:10]))
            continue
        length = row.get("duration_min") if type(row.get("duration_min")) is int and row["duration_min"] > 0 else 60
        away.spans.setdefault(trainer, []).append((start, start + timedelta(minutes=length)))


async def _standing(db, away: Away, trainer: str, barn_id: str, first_day: str, last_day: str, session) -> None:
    from core.lesson_openings import COMMITMENTS, OPENINGS, _holds
    found = await db[OPENINGS].find({"barn_id": {"$nin": [barn_id]}, "status": "active", "trainer_user_id": trainer}, {"_id": 0},
                                    session=session).to_list(ROW_LIMIT + 1)
    if len(found) > ROW_LIMIT:
        away.incomplete.add(trainer)
    openings = {row["id"]: row for row in found[:ROW_LIMIT]}
    if not openings:
        return
    held = await db[COMMITMENTS].find({"opening_id": {"$in": sorted(openings)}, "starts_on": {"$lt": last_day},
                                       "$or": [{"ends_on": None}, {"ends_on": {"$gte": first_day}}]}, {"_id": 0}, session=session).to_list(ROW_LIMIT + 1)
    if len(held) > ROW_LIMIT:
        away.incomplete.add(trainer)
    for commitment in held[:ROW_LIMIT]:
        opening = openings.get(commitment.get("opening_id"))
        if not opening or not await _works_there(db, away, opening.get("barn_id"), trainer):
            continue
        zone = await _zone(db, away, opening.get("barn_id"))
        hours, minutes = (int(part) for part in opening["start"].split(":"))
        day = date.fromisoformat(first_day)
        day += timedelta(days=(opening["weekday"] - day.weekday()) % 7)
        while day.isoformat() < last_day:
            iso = day.isoformat()
            if _holds(commitment, iso) and opening["valid_from"] <= iso and (not opening.get("valid_to") or iso <= opening["valid_to"]):
                # Barn wall time to UTC, so a clock change moves the instant, not the arithmetic.
                start = datetime.combine(day, time(hours, minutes), tzinfo=zone).astimezone(timezone.utc)
                away.spans.setdefault(trainer, []).append((start, start + timedelta(minutes=opening["duration_min"])))
            day += timedelta(days=7)


async def read(db, trainer_ids: Iterable[str], barn_id: str, first_day: str, last_day: str, session=None, *, lessons: bool = True) -> Away:
    """When each trainer teaches outside ``barn_id`` in [first_day, last_day). Days are stored text, so a caller passes a
    day either side of what it asks about (days_around). ``lessons=False`` reads standing commitments alone."""
    away = Away()
    for trainer in sorted({t for t in trainer_ids if isinstance(t, str) and t}):
        if lessons:
            await _lessons(db, away, trainer, barn_id, first_day, last_day, session)
        await _standing(db, away, trainer, barn_id, first_day, last_day, session)
    return away


def days_around(start: datetime, end: datetime) -> Tuple[str, str]:
    """The stored-day range that holds any lesson touching this span, wherever its barn is."""
    return (start - timedelta(days=2)).date().isoformat(), (end + timedelta(days=2)).date().isoformat()


def busy(away: Away, trainer: Any, start: datetime, end: datetime, days: Iterable[str]) -> bool:
    """Whether ``away`` keeps this trainer from this span: a clash, a day it can't read, or a read that didn't finish."""
    return bool(trainer) and (trainer in away.incomplete or away.clashes(trainer, start, end)
                              or any((trainer, day) in away.unreadable for day in days))
