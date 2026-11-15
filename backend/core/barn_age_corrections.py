"""A barn correcting a rider's recorded age (founder answer 23, 14 Nov 2026: "23 correct. Barn owner/ managers and
Trainers may fix typos for profiles within their barns or programs"; lead's rulings 15 Nov).

``PUT /riders/{rider_id}/age`` (routes/care.py) records a missing age (the missing-ages prompt) or corrects one. Until
this, a correction needed no reason, kept no old or new date, told no guardian, and any trainer could correct any
rider in the barn. Unswitched (it closes a live gap):

- a correction (the rider already has an age on record) needs a written reason;
- a trainer corrects only riders in their programs: a rider whose current trainer they are (``trainer_id``), or one
  whose account they have an active trainer-client link with (core/trainer_clients). Barn owners, managers and admins
  correct any rider in their barn. Recording a missing age is unchanged: trainers are asked to record those for the
  barn's riders (core/missing_ages.py, founder 9 Nov 2026);
- a required audit row is written before the change, with the old and new age and date, the bands, who and why
  (core.audit.required_action), so no correction happens unaudited;
- when the rider is a minor before or after, every guardian who may be told about them gets an in-app notice, written
  after the response, with no link, naming the new band (never the old date).

Two crossings are EquineSync support's only (founder answer 23-1, 15 Nov 2026: "Support only"): moving a rider from
under 18 to 18 or over, and from under 13 to 13-17. Both end or loosen guardian control, so a barn role is refused with
words that send them to support, which corrects with evidence. Every other correction (within a band, or toward more
protection) stays with barn owners, managers, admins and program trainers.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core.minor_safety import (MINOR_STATUS_ADULT, MINOR_STATUS_UNDER_13, MINOR_STATUS_UNKNOWN,
                               normalize_minor_status)

logger = logging.getLogger(__name__)

AUDIT_ACTION = "rider.age_corrected"
MIN_REASON = 10
MAX_TEXT = 500
REASON_MISSING = "Say why the age is being corrected."
TRAINER_REFUSED = "Trainers correct the ages of riders in their own programs only."
SUPPORT = "support@equine-sync.com"
TO_ADULT_REFUSED = ("Moving a rider from under 18 to 18 or over is done by EquineSync support. Email " + SUPPORT +
                    " with the evidence of their age.")
FROM_UNDER_13_REFUSED = ("Moving a rider from under 13 to 13 or over is done by EquineSync support. Email " + SUPPORT +
                         " with the evidence of their age.")
_BAND_WORDS = {MINOR_STATUS_UNDER_13: "under 13", "minor_13_to_17": "13 to 17", MINOR_STATUS_ADULT: "18 or over"}


def _clean(text: Optional[str]) -> str:
    return " ".join(str(text or "").split())


def holds_age(rider: Dict[str, Any]) -> bool:
    """The rider already has an age on record, so writing one is a correction, not a first recording."""
    return bool(str(rider.get("birthdate") or "").strip()) or rider.get("age") is not None or \
        normalize_minor_status(rider.get("minor_status")) != MINOR_STATUS_UNKNOWN


def reason_for(rider: Dict[str, Any], reason: Optional[str]) -> Optional[str]:
    """The cleaned reason a correction must carry (422 without one); None for a first recording."""
    if not holds_age(rider):
        return None
    cleaned = _clean(reason)[:MAX_TEXT]
    if len(cleaned) < MIN_REASON:
        raise HTTPException(422, REASON_MISSING)
    return cleaned


def band_now(rider: Dict[str, Any]) -> str:
    """The band the rider record holds now: its stored band, or the one its age or date gives."""
    stored = normalize_minor_status(rider.get("minor_status"))
    if stored != MINOR_STATUS_UNKNOWN:
        return stored
    from core.rider_access import minor_status_for_rider_fields
    return normalize_minor_status(minor_status_for_rider_fields(rider.get("age"), rider.get("birthdate")))


def refuse_support_only(rider: Dict[str, Any], new_status: str) -> None:
    """Founder 23-1: the two crossings that end or loosen guardian control are support's (403, words to support)."""
    if not holds_age(rider):
        return
    old, new = band_now(rider), normalize_minor_status(new_status)
    if old in (MINOR_STATUS_UNDER_13, "minor_13_to_17") and new == MINOR_STATUS_ADULT:
        raise HTTPException(403, TO_ADULT_REFUSED)
    if old == MINOR_STATUS_UNDER_13 and new == "minor_13_to_17":
        raise HTTPException(403, FROM_UNDER_13_REFUSED)


async def trainer_may_correct(db, user: Dict[str, Any], rider: Dict[str, Any]) -> bool:
    """A trainer's own rider: its current trainer, or an active trainer-client link with an account the rider names."""
    from core import trainer_clients
    from core.minor_communication import _RIDER_USER_FIELDS
    uid = str(user.get("id") or "")
    if not uid:
        return False
    if str(rider.get("trainer_id") or "") == uid:
        return True
    accounts = sorted({str(rider[f]) for f in _RIDER_USER_FIELDS if f != "id" and rider.get(f)}
                      | ({str(rider["account_user_id"])} if rider.get("account_user_id") else set()))
    if not accounts:
        return False
    return bool(await db[trainer_clients.LINKS].find_one(
        {"trainer_user_id": uid, "client_user_id": {"$in": accounts}, "live": True, "state": trainer_clients.ACTIVE,
         "barn_id": rider.get("barn_id")}, {"_id": 1}))


async def refuse_if_not_theirs(db, user: Dict[str, Any], rider: Dict[str, Any]) -> None:
    """A trainer's correction of a rider outside their programs is refused (403); other staff roles are not limited."""
    if (user.get("role") or "").strip().lower() == "trainer" and holds_age(rider) and \
            not await trainer_may_correct(db, user, rider):
        raise HTTPException(403, TRAINER_REFUSED)


_tasks: set = set()


def spawn(coro) -> None:
    """Tell the guardians after the response has gone (a held reference keeps the task alive), as
    core/guardian_envelopes does: the route's own declaration (core/declared_routes) takes no BackgroundTasks."""
    import asyncio
    task = asyncio.get_running_loop().create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def drain() -> None:
    """Wait for notices still being written (tests, shutdown)."""
    import asyncio
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)


def is_minor(status: Any) -> bool:
    return normalize_minor_status(status) in (MINOR_STATUS_UNDER_13, "minor_13_to_17")


async def guardians_for_rider(db, rider: Dict[str, Any]) -> List[str]:
    """The guardians who may be told about this rider: those standing for the rider's student profile and for the
    profiles linked to the accounts it names, checked as support's corrections check them."""
    from core import birthdate_corrections
    from core.minor_communication import _RIDER_USER_FIELDS
    profile_ids: List[str] = []
    if rider.get("student_profile_id"):
        profile_ids.append(str(rider["student_profile_id"]))
    for field in _RIDER_USER_FIELDS:
        if field != "id" and rider.get(field):
            for pid in await birthdate_corrections.linked_profile_ids(db, {"id": str(rider[field])}):
                if pid not in profile_ids:
                    profile_ids.append(pid)
    # A guardian withheld for ANY of these profiles (an open protected report, HLF-115) is told through none of them:
    # checked per profile alone, a guardian withheld for the rider's own profile could be told through another linked
    # one (CodeRabbit on #1504). A failed withholding read raises, so nobody is told (fail closed).
    from core.safeguarding import guardian_notice_exceptions
    withheld: set = set()
    for profile_id in profile_ids:
        withheld |= set(await guardian_notice_exceptions(db, profile_id))
    return [g for g in await birthdate_corrections.guardians_for_profile_ids(db, profile_ids) if g not in withheld]


async def tell_guardians(db, rider: Dict[str, Any], guardian_ids: List[str], *, new_status: str,
                         corrected_by: Dict[str, Any]) -> int:
    """One in-app notice per guardian (an adult told about their ward), with no link, naming the new band. Best effort:
    a failed write is logged, never raised (the correction already stands)."""
    from core import in_app_notices
    now = datetime.now(timezone.utc).isoformat()
    name = (rider.get("full_name") or "your rider").strip()
    band = _BAND_WORDS.get(normalize_minor_status(new_status))
    who = "the barn" if (corrected_by.get("role") or "") != "trainer" else "their trainer"
    summary = f"{who[0].upper() + who[1:]} corrected the age on {name}'s rider record."
    if band:
        summary += f" {name} is now recorded as {band}."
    told = 0
    for guardian_id in dict.fromkeys(guardian_ids):
        doc = {"id": uuid.uuid4().hex, "user_id": guardian_id, "event_id": f"rider_age_corrected:{rider.get('id')}",
               "event_type": AUDIT_ACTION, "category": "account", "title": f"{name}'s age was corrected",
               "summary": summary, "task_id": None, "subject_horse_ids": [], "occurred_at": now, "created_at": now,
               "read_at": None}
        try:
            if await in_app_notices.insert_one(db, doc, already_routed=True) is not None:
                told += 1
        except Exception:
            logger.exception("rider age correction notice for %s was not written", guardian_id)
    return told
