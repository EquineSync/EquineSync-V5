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
  in a held task the response does not wait for, with no link, naming the new band (never the old date).

Two crossings are EquineSync support's only (founder answer 23-1, 15 Nov 2026: "Support only"): moving a rider from
under 18 to 18 or over, and from under 13 to 13-17. Both end or loosen guardian control. A barn role is refused with
words true today (support's rider-record route is the next PR; nothing here promises what support will do). The rule
counts the next boundary as well as today's band (lead's review): for a rider who is a minor today, the barn may set a
date only if it keeps the next boundary (the 13th or 18th birthday) more than a year from today, so a minor cannot be
moved to "17 years and 364 days" and left to come of age tomorrow. The band "today" is read from a readable date as of
today, or, without one, the stricter of the stored band and the typed age. A row with no age, or none that can be
read, takes the strictest of what its linked records say: the student profile, the profiles linked to the accounts it
names, and those accounts' own age (lead's review), so "Save age" cannot set a known minor's row to adult.
Toward more protection is always the barn's. Within a band, a date is refused only when its next boundary is within a
year AND earlier than the old date's (a minor corrected younger stays the barn's); with no old date, any boundary
within a year is refused. On a first recording an age alone within the linked records' band is the barn's (the true
age of a profile-known 17-year-old). Every other correction stays with barn owners, managers, admins and program
trainers.
"""
from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List, NamedTuple, Optional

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


class Before(NamedTuple):
    """The rider's age before the write: the band, the date it came from (None when no date gave it), and whether this
    is a first recording (the row held no age)."""
    band: str
    birthdate: Optional[str]
    first_recording: bool


def _readable(value: Any) -> Optional[date]:
    return _parse_birthdate(value) if str(value or "").strip() else None


async def before_for(db, rider: Dict[str, Any], *, today: Optional[date] = None) -> Before:
    """The record's own band (band_now) when it holds a readable age. Otherwise (no age, or none that can be read) the
    STRICTEST of what its linked records say (lead's review): the student profile, the profiles linked to each account
    the row names (_RIDER_USER_FIELDS, as guardians_for_rider gathers them) and those accounts' own age, all through
    minor_status_for_student (a stored band whose date can't be read still counts). So a legacy row naming a minor's
    account is never recorded as adult by a barn role. The date kept is the youngest that itself gives that band (the
    latest boundary still ahead), so the boundary rule errs toward protection."""
    first = not holds_age(rider)
    if not first:
        band = band_now(rider, today=today)
        if band != MINOR_STATUS_UNKNOWN:
            own = rider.get("birthdate") if minor_status_from_birthdate(rider.get("birthdate"), as_of=today) == band \
                and _readable(rider.get("birthdate")) else None
            return Before(band, own, False)
    from core import birthdate_corrections
    from core.minor_communication import _RIDER_USER_FIELDS
    from core.minor_safety import AGE_BASIS_FIELD, STUDENT_PROFILE_COLLECTION, minor_status_for_student
    accounts = [str(rider[f]) for f in _RIDER_USER_FIELDS if f != "id" and rider.get(f)]
    profile_ids = [str(rider["student_profile_id"])] if rider.get("student_profile_id") else []
    for uid in accounts:
        for pid in await birthdate_corrections.linked_profile_ids(db, {"id": uid}):
            if pid not in profile_ids:
                profile_ids.append(pid)
    records = []
    if profile_ids:
        records += await db[STUDENT_PROFILE_COLLECTION].find({"id": {"$in": profile_ids}}, {"_id": 0}).to_list(50)
    if accounts:
        # The basis too (as guardian_managed_login does): an under-13 written from a date reads 13-17 once it says so.
        records += await db.users.find({"id": {"$in": accounts}},
                                       {"_id": 0, "birthdate": 1, "minor_status": 1, AGE_BASIS_FIELD: 1}).to_list(50)

    def band_of(record: Dict[str, Any]) -> str:
        band = normalize_minor_status(minor_status_for_student(record, as_of=today))
        # A stored band with a date that can't be read reads unknown there; the stored band still speaks (lead).
        return band if band in _RANK else normalize_minor_status(record.get("minor_status"))
    known = [(band_of(r), r.get("birthdate")) for r in records]
    known = [(b, d) for b, d in known if b in _RANK]
    if not known:
        return Before(MINOR_STATUS_UNKNOWN, None, first)
    band = min((b for b, _ in known), key=_RANK.get)
    # Only a date that itself gives the band (as the row's own path): a record stored stricter than its date (under 13
    # with a date 13 years ago) has a boundary already past, which would let a date a day from the line through.
    dates = [_readable(d) for b, d in known
             if b == band and _readable(d) and minor_status_from_birthdate(d, as_of=today) == band]
    return Before(band, max(dates).isoformat() if dates else None, first)


def _plus_years(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year + years)
    except ValueError:   # 29 February
        return day.replace(year=day.year + years, day=28)


def refuse_support_only(before: Before, *, new_status: str, new_age: Any, new_birthdate: Any,
                        today: Optional[date] = None) -> None:
    """Founder 23-1, with the lead's next-boundary rule and review: for a rider who is a minor today, the barn may not
    move them to a looser band; within the band, not to a date whose next boundary is a year away or less and earlier
    than the old date's (or, with no old date, any within the year); nor to an age alone one below the boundary, except
    on a first recording (the linked records' band, the true age). Toward more protection is always the barn's. 403."""
    old, new = normalize_minor_status(before.band), normalize_minor_status(new_status)
    if old not in _NEXT_BOUNDARY_YEARS:
        return   # adult or unknown today: nothing to loosen
    if new not in _RANK or _RANK[new] > _RANK[old]:
        raise HTTPException(403, SUPPORT_ONLY)
    if _RANK[new] < _RANK[old]:
        return   # toward more protection (lead, 15 Nov 2026): 15 corrected to 12 and a half is the barn's
    years = _NEXT_BOUNDARY_YEARS[new]   # the same band as old here
    today = today or datetime.now(timezone.utc).date()
    born = _parse_birthdate(new_birthdate) if new_birthdate else None
    if born is not None:
        boundary = _plus_years(born, years)
        if boundary <= _plus_years(today, 1):
            old_born = _readable(before.birthdate)
            if old_born is None or boundary < _plus_years(old_born, years):
                raise HTTPException(403, SUPPORT_ONLY)   # sooner than the old date's: a minor made older, near the line
    elif new_age is not None and int(new_age) >= years - 1 and not before.first_recording:
        raise HTTPException(403, SUPPORT_ONLY)   # an age alone can't place the birthday: it may be within the year


async def rider_trainer_ids(db, rider: Dict[str, Any]) -> set:
    """The trainers whose own rider this is: its current trainer (``trainer_id``), and every trainer with an active
    trainer-client link with an account the rider names, in the rider's barn. One rule for each reader: a trainer's
    age correction (trainer_may_correct) and, kept to those still current trainers of the rider's barn, who sees a
    family's shared event spending limit (core/training_event_costs.trainers_who_see, FF-36-R006)."""
    from core import trainer_clients
    from core.minor_communication import _RIDER_USER_FIELDS
    found = {str(rider["trainer_id"])} if rider.get("trainer_id") else set()
    accounts = sorted({str(rider[f]) for f in _RIDER_USER_FIELDS if f != "id" and rider.get(f)}
                      | ({str(rider["account_user_id"])} if rider.get("account_user_id") else set()))
    if accounts:
        links = await db[trainer_clients.LINKS].find(
            {"client_user_id": {"$in": accounts}, "live": True, "state": trainer_clients.ACTIVE,
             "barn_id": rider.get("barn_id")}, {"_id": 0, "trainer_user_id": 1}).to_list(None)
        found |= {str(link["trainer_user_id"]) for link in links if link.get("trainer_user_id")}
    return found


async def trainer_may_correct(db, user: Dict[str, Any], rider: Dict[str, Any]) -> bool:
    """A trainer's own rider: its current trainer, or an active trainer-client link with an account the rider names."""
    uid = str(user.get("id") or "")
    return bool(uid) and uid in await rider_trainer_ids(db, rider)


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
    """Wait for notices still being written. Nothing calls it today: the app never waits (a deploy in the second after a
    correction can drop the notice; the correction's audit row is written either way), and the tests poll _tasks."""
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
