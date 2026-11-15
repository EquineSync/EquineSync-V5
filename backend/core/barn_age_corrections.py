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
under 18 to 18 or over, and from under 13 to 13-17. Both end or loosen guardian control. A barn role is refused with
words true today (support's rider-record route is the next PR; nothing here promises what support will do). The rule
counts the next boundary as well as today's band (lead's review): for a rider who is a minor today, the barn may set a
date only if it keeps the next boundary (the 13th or 18th birthday) more than a year from today, so a minor cannot be
moved to "17 years and 364 days" and left to come of age tomorrow. The band "today" is read from a readable date as of
today, or, without one, the stricter of the stored band and the typed age; a first recording takes it from the linked
student profile (minor_safety.minor_status_for_student), so "Save age" cannot set a known minor's row to adult.
Every other correction (within a band and clear of the boundary, or toward more protection) stays with barn owners,
managers, admins and program trainers.
"""
from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core.minor_safety import (MINOR_STATUS_ADULT, MINOR_STATUS_MINOR_13_TO_17, MINOR_STATUS_UNDER_13,
                               MINOR_STATUS_UNKNOWN, _parse_birthdate, minor_status_from_birthdate,
                               normalize_minor_status)

logger = logging.getLogger(__name__)

AUDIT_ACTION = "rider.age_corrected"
MIN_REASON = 10
MAX_TEXT = 500
REASON_MISSING = "Say why the age is being corrected."
TRAINER_REFUSED = "Trainers correct the ages of riders in their own programs only."
SUPPORT = "support@equine-sync.com"
SUPPORT_ONLY = "The barn can't make this change. Email " + SUPPORT + "."   # lead, 15 Nov 2026: true today, no promise
_RANK = {MINOR_STATUS_UNDER_13: 0, MINOR_STATUS_MINOR_13_TO_17: 1, MINOR_STATUS_ADULT: 2}
_NEXT_BOUNDARY_YEARS = {MINOR_STATUS_UNDER_13: 13, MINOR_STATUS_MINOR_13_TO_17: 18}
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


def band_now(rider: Dict[str, Any], *, today: Optional[date] = None) -> str:
    """The band the rider record holds today: from a readable date as of today; without one, the stricter of the
    stored band and the typed age (a stale band, or one that disagrees with the age, never loosens it)."""
    if str(rider.get("birthdate") or "").strip():
        from_date = minor_status_from_birthdate(rider.get("birthdate"), as_of=today)
        if from_date != MINOR_STATUS_UNKNOWN:
            return from_date
    from core.rider_access import minor_status_for_rider_fields
    known = [b for b in (normalize_minor_status(rider.get("minor_status")),
                         normalize_minor_status(minor_status_for_rider_fields(rider.get("age"), None))) if b in _RANK]
    return min(known, key=_RANK.get) if known else MINOR_STATUS_UNKNOWN


async def old_band_for(db, rider: Dict[str, Any], *, today: Optional[date] = None) -> str:
    """The band before the write: the record's own (band_now) once it holds an age; for a first recording, the linked
    student profile's (minor_status_for_student), so a known minor is never recorded as adult by a barn role."""
    if holds_age(rider):
        return band_now(rider, today=today)
    if not rider.get("student_profile_id"):
        return MINOR_STATUS_UNKNOWN
    from core.minor_safety import STUDENT_PROFILE_COLLECTION, minor_status_for_student
    profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": str(rider["student_profile_id"])}, {"_id": 0})
    return normalize_minor_status(minor_status_for_student(profile, as_of=today)) if profile else MINOR_STATUS_UNKNOWN


def _plus_years(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year + years)
    except ValueError:   # 29 February
        return day.replace(year=day.year + years, day=28)


def refuse_support_only(old_band: str, *, new_status: str, new_age: Any, new_birthdate: Any,
                        today: Optional[date] = None) -> None:
    """Founder 23-1, with the lead's next-boundary rule: for a rider who is a minor today, the barn may not move them to
    a looser band, nor to a date (or age) that leaves their next boundary a year away or less. 403, SUPPORT_ONLY."""
    old, new = normalize_minor_status(old_band), normalize_minor_status(new_status)
    if old not in _NEXT_BOUNDARY_YEARS:
        return   # adult or unknown today: nothing to loosen
    if new not in _RANK or _RANK[new] > _RANK[old]:
        raise HTTPException(403, SUPPORT_ONLY)
    years = _NEXT_BOUNDARY_YEARS[new]   # new is a minor band here (never looser than old)
    today = today or datetime.now(timezone.utc).date()
    born = _parse_birthdate(new_birthdate) if new_birthdate else None
    if born is not None:
        if _plus_years(born, years) <= _plus_years(today, 1):
            raise HTTPException(403, SUPPORT_ONLY)
    elif new_age is not None and int(new_age) >= years - 1:
        raise HTTPException(403, SUPPORT_ONLY)   # an age alone can't place the birthday: it may be within the year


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
    """One in-app notice per guardian (an adult told about their ward), with no link, naming the barn and the new band.
    Best effort: a failed write is logged, never raised (the correction already stands)."""
    from core import in_app_notices
    now = datetime.now(timezone.utc).isoformat()
    name = (rider.get("full_name") or "your rider").strip()
    band = _BAND_WORDS.get(normalize_minor_status(new_status))
    barn_id = rider.get("barn_id")
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "name": 1}) if barn_id else None
    barn_name = ((barn or {}).get("name") or "").strip() or "The barn"
    who = barn_name if (corrected_by.get("role") or "") != "trainer" else f"Their trainer at {barn_name}"
    summary = f"{who} corrected the age on {name}'s rider record."
    if band:
        summary += f" {name} is now recorded as {band}."
    told = 0
    for guardian_id in dict.fromkeys(guardian_ids):
        doc = {"id": uuid.uuid4().hex, "user_id": guardian_id, "event_id": f"rider_age_corrected:{rider.get('id')}",
               "event_type": AUDIT_ACTION, "category": "account", "title": f"{name}'s age was corrected",
               "summary": summary, "task_id": None, "subject_horse_ids": [], "occurred_at": now, "created_at": now,
               "read_at": None, "barn_id": barn_id, "barn_name": barn_name}
        try:
            if await in_app_notices.insert_one(db, doc, already_routed=True) is not None:
                told += 1
        except Exception:
            logger.exception("rider age correction notice for %s was not written", guardian_id)
    return told
