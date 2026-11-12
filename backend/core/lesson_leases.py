"""C68 (FF-07-R002): a lesson on a leased horse goes ahead only when the lease allows it.

What the lease allows comes from ``core.lease_terms.permits(use="lesson")``: the lessee is answered from their own
lease's ``lessons`` right, and any other rider must be allowed by every lease in effect (founder, 3 Nov: the lease
decides who else may ride). The lease asked is the one in effect at the lesson's start, so a lesson after a lease
ends is not limited by it; a lesson already past is not asked. A lease without its own terms limits nothing.

A lesson names a rider record, not a login. The rider is every login the record names (their student profile's login
and the record's own user fields), and the record's id, which older records share with the rider's login. Where any of
those is the lessee, the lessee's answer decides; otherwise the rider goes ahead when any of them is allowed, since all
of them are the same person. A minor a guardian's lease covers (C80) is answered from that lease by permits
("lessee_minor") only where they are not allowed as another rider (the guardian's lease only adds), so that answer is
not given precedence here: an identity of theirs the lease allows lets them in.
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


async def start_at(db, start_time: Any, barn_id: Optional[str]) -> Optional[datetime]:
    """The lesson's start as an aware time; a wall-clock start is read at the barn, as stored lessons are."""
    try:
        parsed = datetime.fromisoformat(str(start_time).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None   # unreadable: the lease in effect now answers
    if parsed.tzinfo:
        return parsed
    from core.barn_clock import barn_zone
    return parsed.replace(tzinfo=await barn_zone(db, barn_id))


async def refusal(db, *, rider: Optional[Dict[str, Any]], horse_id: Optional[str], start_time: Any) -> Optional[Dict[str, str]]:
    """``{"code", "reason", "message"}`` when the horse's lease does not allow this rider in a lesson at
    ``start_time``, else None; nothing to check without a horse.

    Only a start still to come is asked. A lesson already past is a record of what happened (booked, substituted or
    moved after the fact), as a move to a past time is a correction for the conflict check; and a lease is in effect
    from its signing, so asking at a past start could apply a lease that had not begun (``effective_status`` reads
    only its end)."""
    if not horse_id or not rider:
        return None
    from core import lease_terms
    at = await start_at(db, start_time, rider.get("barn_id"))
    if at is not None and at <= datetime.now(timezone.utc):
        return None
    answers = [await lease_terms.permits(db, horse_id=horse_id, person_user_id=person, use="lesson", now=at)
               for person in await rider_people(db, rider)]
    deciding = [a for a in answers if a.get("role") == "lessee"] or answers
    if not deciding or any(not a.get("restricted") or a.get("allowed") for a in deciding):
        return None
    reason = deciding[0].get("reason") or "rider_not_allowed_by_lease"
    code, message = REFUSALS.get(reason, REFUSALS["rider_not_allowed_by_lease"])
    return {"code": code, "reason": reason, "message": message}


async def check(db, *, rider: Optional[Dict[str, Any]], horse_id: Optional[str], start_time: Any) -> None:
    """Refuse (409) what ``refusal`` refuses."""
    refused = await refusal(db, rider=rider, horse_id=horse_id, start_time=start_time)
    if refused:
        raise HTTPException(409, refused)


async def lesson_refusal(db, lesson: Dict[str, Any], *, start_time: Any) -> Optional[Dict[str, str]]:
    """``refusal`` for a lesson as it now stands (a substitute rider or horse in place of the original) at
    ``start_time``. A rider record that cannot be read is another rider, never unchecked."""
    rider_id = lesson.get("substitute_rider_id") or lesson.get("rider_id")
    if not rider_id:
        return None
    barn_id = lesson.get("barn_id")
    rider = await db.riders.find_one({"id": rider_id, "barn_id": barn_id}, {"_id": 0}) or {"id": rider_id, "barn_id": barn_id}
    return await refusal(db, rider=rider, horse_id=lesson.get("substitute_horse_id") or lesson.get("horse_id"),
                         start_time=start_time)


async def check_lesson(db, lesson: Dict[str, Any], *, start_time: Any) -> None:
    """Refuse (409) what ``lesson_refusal`` refuses."""
    refused = await lesson_refusal(db, lesson, start_time=start_time)
    if refused:
        raise HTTPException(409, refused)
