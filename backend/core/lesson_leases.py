"""C68 (FF-07-R002): a lesson on a leased horse goes ahead only when the lease allows it.

What the lease allows comes from ``core.lease_terms.permits(use="lesson")``: the lessee is answered from their own
lease's ``lessons`` right, and any other rider must be allowed by every lease in effect (founder, 3 Nov: the lease
decides who else may ride). The lease asked is the one in effect at the lesson's start, so a lesson after a lease
ends is not limited by it. A lease without its own terms limits nothing.

A lesson names a rider record, not a login. The rider is every login the record names (their student profile's login
and the record's own user fields), and the record's id, which older records share with the rider's login. Where any of
those is the lessee, the lessee's answer decides; otherwise the rider goes ahead when any of them is allowed, since all
of them are the same person.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

# The rider record fields that name the rider's own login (core.minor_communication._RIDER_USER_FIELDS, less "id").
RIDER_USER_FIELDS = ("user_id", "rider_user_id", "minor_user_id", "student_user_id")

REFUSALS = {
    "lessons_not_granted": ("lease_lessons_not_granted", "This horse's lease does not include lessons."),
    "rider_not_allowed_by_lease": ("rider_not_allowed_by_lease",
                                   "This horse's lease does not allow this rider in lessons."),
}


async def rider_people(db, rider: Dict[str, Any]) -> List[str]:
    from core.lesson_notices import _rider_login
    found = [await _rider_login(db, rider), *(rider.get(f) for f in RIDER_USER_FIELDS), rider.get("id")]
    return list(dict.fromkeys(str(i) for i in found if isinstance(i, str) and i))


async def _at(db, start_time: Any, barn_id: Optional[str]) -> Optional[datetime]:
    """The lesson's start as an aware time; a wall-clock start is read at the barn, as stored lessons are."""
    try:
        parsed = datetime.fromisoformat(str(start_time).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None   # unreadable: the lease in effect now answers
    if parsed.tzinfo:
        return parsed
    from core.barn_clock import barn_zone
    return parsed.replace(tzinfo=await barn_zone(db, barn_id))


async def check(db, *, rider: Optional[Dict[str, Any]], horse_id: Optional[str], start_time: Any,
                ahead_only: bool = False) -> None:
    """Refuse (409) a lesson the horse's lease does not allow this rider; nothing to check without a horse.
    ``ahead_only`` (a move) checks only a start still to come."""
    if not horse_id or not rider:
        return
    from core import lease_terms
    at = await _at(db, start_time, rider.get("barn_id"))
    if ahead_only and (at is None or at <= datetime.now(timezone.utc)):
        return
    answers = [await lease_terms.permits(db, horse_id=horse_id, person_user_id=person, use="lesson", now=at)
               for person in await rider_people(db, rider)]
    deciding = [a for a in answers if a.get("role") == "lessee"] or answers
    if not deciding or any(not a.get("restricted") or a.get("allowed") for a in deciding):
        return
    reason = deciding[0].get("reason") or "rider_not_allowed_by_lease"
    code, message = REFUSALS.get(reason, REFUSALS["rider_not_allowed_by_lease"])
    raise HTTPException(409, {"code": code, "reason": reason, "message": message})
