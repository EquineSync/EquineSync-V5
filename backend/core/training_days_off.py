"""FF-13-R002 C3: a horse's planned days off on its training week (founder, 24 Dec 2026).

Who plans one: the horse's owner side as core/turnout_approvals counts it (never a minor's own account), the program
trainer assigned to the horse on that day, or barn management. Each day off shows who planned it. A day off with a
session on it is flagged on the week for a person to check, never blocked either way. Nobody is notified.

* A writer must also read that day of the week (core/training_program_week.reader): a day off is planned where it shows.
* One live day off per horse per day, held by a unique key, so two plans at once store one.
* Planned for today or a later barn-local day. One that has passed stays as it was recorded.
* Removed by the person who planned it, or by barn management. A removal is kept, with who removed it.
* The week shows the planner's name as the account reads now: a closed account shows only which side planned it.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

COLLECTION = "training_days_off"
LIVE = "live"
SIDES = ("owner", "trainer", "barn")
FIELDS = {"_id": 0, "id": 1, "horse_id": 1, "date": 1, "recorded_by": 1, "recorded_as": 1, "recorded_at": 1}

NO_SIDE = "Only the horse's owner, its program trainer or barn management plans a day off."
PAST = "A day off is planned for today or a later day."
TAKEN = "A day off is already planned for this day."
GONE = "This day off was already removed."
NOT_FOUND = "Day off not found."
PASSED = "A day off that has passed stays as it was recorded."
NOT_YOURS = "Only the person who planned this day off, or barn management, removes it."


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index([("barn_id", 1), ("horse_id", 1), ("date", 1), ("live_key", 1)], unique=True,
                                      name="training_days_off_one_per_day")


def _day(value: Any) -> str:
    try:
        return date.fromisoformat(value).isoformat() if isinstance(value, str) and len(value) == 10 else ""
    except ValueError:
        return ""


async def acting_owner(db, user: Dict[str, Any], who: Dict[str, Any]) -> bool:
    """The owner side as turnout counts it: the owner or a minor owner's guardian, never a minor's own account."""
    from core import turnout_approvals

    return await turnout_approvals.acting_owner_side(db, user, who["horse"], who["horse"]["barn_id"])


def side(who: Dict[str, Any], owner_side: bool, day: str) -> Optional[str]:
    """Which side this reader plans a day off on ``day`` from, or None. ``who`` is the week's reader() answer for them;
    ``owner_side`` is acting_owner() for them."""
    from core import barn_scope

    if owner_side:
        return "owner"
    if day in who["assigned_days"]:
        return "trainer"
    if who["role"] in barn_scope.BARN_MANAGEMENT_ROLES:
        return "barn"
    return None


async def live_on(db, horse: Dict[str, Any], days: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """{day: its live day off} for these days."""
    days = sorted(set(days))
    rows = db[COLLECTION].find({"barn_id": horse["barn_id"], "horse_id": horse["id"], "date": {"$in": days},
                                "live_key": LIVE}, FIELDS).limit(len(days) or 1)
    return {row["date"]: row async for row in rows if row.get("date") in days}


async def names(db, rows: Iterable[Dict[str, Any]]) -> Dict[str, str]:
    """The planners' names as their accounts read now. A closed or missing account has none."""
    ids = sorted({row.get("recorded_by") for row in rows if isinstance(row.get("recorded_by"), str)})
    if not ids:
        return {}
    out = {}
    async for person in db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1, "account_status": 1,
                                                             "deleted_at": 1}):
        name = person.get("full_name")
        if isinstance(name, str) and name.strip() and not person.get("deleted_at") \
                and person.get("account_status") not in ("deleted", "closed"):
            out[person["id"]] = name.strip()
    return out


def view(row: Dict[str, Any], named: Dict[str, str], *, may_remove: bool) -> Dict[str, Any]:
    recorded_as = row.get("recorded_as") if row.get("recorded_as") in SIDES else None
    return {"id": row.get("id"), "recorded_as": recorded_as, "recorded_by_name": named.get(row.get("recorded_by")),
            "recorded_at": row.get("recorded_at") if isinstance(row.get("recorded_at"), str) else None,
            "may_remove": may_remove}


def may_remove(user: Dict[str, Any], who: Dict[str, Any], row: Dict[str, Any], today: str, planner: Optional[str]) -> bool:
    """The planner, or barn management, while the day is today or later. ``planner`` is this reader's side that day."""
    from core import barn_scope

    if row.get("date", "") < today or planner is None:
        return False
    return row.get("recorded_by") == user.get("id") or who["role"] in barn_scope.BARN_MANAGEMENT_ROLES


async def plan(db, user: Dict[str, Any], horse_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    from core import training_program_week as program_week

    day = _day((body or {}).get("date"))
    if not day:
        raise HTTPException(422, "date must be a day (YYYY-MM-DD).")
    who = await program_week.reader(db, user, horse_id, [day])
    if day not in who["visible_days"]:
        raise HTTPException(404, "Horse not found")
    planner = side(who, await acting_owner(db, user, who), day)
    if planner is None:
        raise HTTPException(403, NO_SIDE)
    if day < who["today"]:
        raise HTTPException(422, PAST)
    horse = who["horse"]
    row = {"id": uuid.uuid4().hex, "barn_id": horse["barn_id"], "horse_id": horse["id"], "date": day, "live_key": LIVE,
           "recorded_by": user["id"], "recorded_as": planner, "recorded_at": _now(),
           "removed_at": None, "removed_by": None}
    await ensure_indexes(db)
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:
        raise HTTPException(409, TAKEN) from None
    named = await names(db, [row])
    return {"date": day, "day_off": view(row, named, may_remove=True)}


async def remove(db, user: Dict[str, Any], horse_id: str, day_off_id: str) -> Dict[str, Any]:
    from core import training_program_week as program_week

    if not isinstance(day_off_id, str) or not day_off_id or len(day_off_id) > 100:
        raise HTTPException(404, NOT_FOUND)
    row = await db[COLLECTION].find_one({"id": day_off_id, "horse_id": horse_id}, {"_id": 0})
    day = _day((row or {}).get("date"))
    if not row or not day:
        raise HTTPException(404, NOT_FOUND)
    who = await program_week.reader(db, user, horse_id, [day])
    if row.get("barn_id") != who["horse"]["barn_id"] or day not in who["visible_days"]:
        raise HTTPException(404, NOT_FOUND)
    if row.get("live_key") != LIVE:
        raise HTTPException(409, GONE)
    if day < who["today"]:
        raise HTTPException(409, PASSED)
    planner = side(who, await acting_owner(db, user, who), day)
    if not may_remove(user, who, row, who["today"], planner):
        raise HTTPException(403, NOT_YOURS)
    done = await db[COLLECTION].update_one({"id": day_off_id, "live_key": LIVE},
                                           {"$set": {"live_key": day_off_id, "removed_at": _now(), "removed_by": user["id"]}})
    if done.matched_count != 1:
        raise HTTPException(409, GONE)
    return {"date": day, "day_off": None}


def clash(day_off: Optional[Dict[str, Any]], sessions: List[Dict[str, Any]]) -> bool:
    """A day off with a counted session on it: flagged for a person, never blocked."""
    return day_off is not None and any(entry.get("counts_toward_review") for entry in sessions)
