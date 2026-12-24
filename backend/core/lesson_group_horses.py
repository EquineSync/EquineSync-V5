"""Group lessons, part B: a horse's owner side reads the group lessons the horse is in, with the other horses.

When a horse is in a group lesson with another family's horse or rider, the horse's owners can always see that. This
read lists, for one horse, the group lessons where it is the lesson's horse (``lesson_outcome.ridden_horse``: the
horse recorded for the lesson's current start, else the substitute, else the planned horse), planned and past. A horse
swapped out before the lesson was not in it. Each lesson gives its date and time, the trainer's short name, the other
horses' names, how many horses aren't chosen yet and how many riders are booked. It gives no rider's name and nothing
else of the lesson: no notes, goals, money or payer. ``owner_visible`` governs a lesson's notes, not the fact that
horses were together, so it hides nothing here.

Who reads: the horse's owner side (``leasee_grants.reads_as_owner``: the owner, a person on an owner record the horse
names, a minor owner, and a minor owner's guardian through a link that stands) and a current lessee
(``provider_lessee_reads.is_active_lessee``). Anyone else is answered 404, as if the horse weren't there.

A past lesson says the horses were together only where attendance is recorded as attended for this horse's booking
and the other's. Otherwise the other horse is listed as planned. A booking recorded as a no-show or a late cancel
rides no horse, and a cancelled booking is not in the lesson. Past lessons are read whatever their opening's status
is now. 50 lessons a page, newest first; ``before`` asks for the page after the last one shown. No notice is sent.
Behind the group bookings switch.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import lesson_group_bookings as groups, lesson_group_roster as roster, lesson_outcome
from core.horse_scope import horse_read_filter
from core.rider_ride_entries import NOT_RIDDEN_ATTENDANCE

PAGE = 50
FIELDS = {"_id": 0, **dict.fromkeys(("id", "start_time", "duration_min", "group_opening_id", "group_date", "horse_id",
                                     "substitute_horse_id", "actuals_history", "trainer_name", "substitute_trainer_id",
                                     "substitute_trainer_name"), 1)}


async def reader(db, user: Dict[str, Any], horse_id: str) -> Dict[str, Any]:
    from core import leasee_grants
    from core.provider_lessee_reads import is_active_lessee
    groups._on()
    horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0})
    if horse and await leasee_grants.reads_as_owner(db, user, horse):
        return horse
    if horse and await is_active_lessee(db, await db.users.find_one({"id": user.get("id")}, {"_id": 0}) or user, horse):
        return horse
    raise HTTPException(404, "Horse not found")


def _rides(row: Dict[str, Any]) -> bool:
    return lesson_outcome.attendance(row) not in NOT_RIDDEN_ATTENDANCE


def _cursor(row: Dict[str, Any]) -> str:
    return f"{row.get('start_time') or ''}|{row['id']}"


def _past(row: Dict[str, Any], now: datetime) -> bool:
    try:
        start = datetime.fromisoformat(str(row.get("start_time")).replace("Z", "+00:00"))
        if start.tzinfo is not None:
            return start <= now
    except ValueError:
        pass
    return str(row.get("group_date") or "") < now.date().isoformat()


async def _names(db, barn_id: Optional[str], ids: set) -> Dict[str, str]:
    if not ids:
        return {}
    rows = await db.horses.find({"barn_id": barn_id, "id": {"$in": sorted(ids)}},
                                {"_id": 0, "id": 1, "name": 1, "barn_name": 1}).to_list(len(ids))
    return {row["id"]: row.get("barn_name") or row.get("name") for row in rows if row.get("barn_name") or row.get("name")}


async def group_lessons(db, user: Dict[str, Any], horse_id: str, before: Optional[str] = None,
                        now: Optional[datetime] = None) -> Dict[str, Any]:
    from core import barn_clock
    horse = await reader(db, user, horse_id)
    hid, barn = horse["id"], horse.get("barn_id")
    now = now or datetime.now(timezone.utc)
    found = await db.lessons.find(
        {"barn_id": barn, "group_opening_id": {"$nin": [None, ""]}, **groups.ACTIVE,
         "$or": [{"horse_id": hid}, {"substitute_horse_id": hid}, {"actuals_history.actual_horse_id": hid}]},
        FIELDS).to_list(length=None)
    # One entry for each lesson the horse is in, even when it is ridden in turn by two of its riders.
    seen, mine = set(), []
    for row in sorted(found, key=_cursor, reverse=True):
        key = (row.get("group_opening_id"), row.get("group_date"))
        if row.get("group_date") and key not in seen and _rides(row) and lesson_outcome.ridden_horse(row) == hid:
            seen.add(key)
            mine.append(row)
    if before:
        mine = [row for row in mine if _cursor(row) < before]
    page, more = mine[:PAGE], len(mine) > PAGE
    together: Dict[tuple, List[Dict[str, Any]]] = defaultdict(list)
    if page:
        clauses = [{"group_opening_id": r["group_opening_id"], "group_date": r["group_date"]} for r in page]
        for row in await db.lessons.find({"barn_id": barn, **groups.ACTIVE, "$or": clauses}, FIELDS).to_list(length=None):
            together[(row.get("group_opening_id"), row.get("group_date"))].append(row)
    others = {lesson_outcome.ridden_horse(row) for rows in together.values() for row in rows if _rides(row)}
    names = await _names(db, barn, {h for h in others if h and h != hid})
    lessons = []
    for row in page:
        occurrence = together[(row["group_opening_id"], row["group_date"])] or [row]
        rides = [r for r in occurrence if _rides(r)]
        attended = any(lesson_outcome.attendance(r) == "attended" for r in rides if lesson_outcome.ridden_horse(r) == hid)
        past = _past(row, now)
        with_us, planned = set(), set()
        for horse_row in rides:
            other = lesson_outcome.ridden_horse(horse_row)
            if not other or other == hid or other not in names:
                continue
            both = past and attended and lesson_outcome.attendance(horse_row) == "attended"
            (with_us if both else planned).add(other)
        planned -= with_us  # one horse ridden in turn, recorded once, was in the lesson
        trainer = row.get("substitute_trainer_name") if row.get("substitute_trainer_id") else row.get("trainer_name")
        lessons.append({"date": row["group_date"], "start_time": row.get("start_time"), "duration_min": row.get("duration_min"),
                        "trainer_name": roster._short_name(trainer, "Trainer"), "past": past,
                        "together": sorted((names[h] for h in with_us), key=str.casefold),
                        "planned_with": sorted((names[h] for h in planned), key=str.casefold),
                        "horses_not_chosen": sum(1 for r in rides if lesson_outcome.ridden_horse(r) is None),
                        "riders_booked": len(occurrence)})
    zone = getattr(await barn_clock.barn_zone(db, barn), "key", None)
    return {"horse_id": hid, "barn_timezone": zone, "lessons": lessons, "next_before": _cursor(page[-1]) if more else None}
