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
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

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
    dated: bool = False   # some linked record holds a readable date (even one that doesn't give the band)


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
    profile_ids = await profile_ids_for_rider(db, rider)
    records = [record for _kind, record in await linked_records(db, rider, profile_ids=profile_ids)]
    known = [(record_band(r, today=today), r.get("birthdate")) for r in records]
    known = [(b, d) for b, d in known if b in _RANK]
    if not known:
        # Lead's review (4): the app treats an unknown age as needing a guardian (minor_safety.requires_guardian), so
        # a guardian link standing for a linked profile makes the rider a minor here (13-17: the looser minor band, so
        # the barn still records a true age; moving them to adult is support's, with evidence).
        if await a_guardian_stands_for(db, profile_ids):
            return Before(MINOR_STATUS_MINOR_13_TO_17, None, first, False)
        return Before(MINOR_STATUS_UNKNOWN, None, first, False)
    band = min((b for b, _ in known), key=_RANK.get)
    # Only a date that itself gives the band (as the row's own path): a record stored stricter than its date (under 13
    # with a date 13 years ago) has a boundary already past, which would let a date a day from the line through.
    dates = [_readable(d) for b, d in known
             if b == band and _readable(d) and minor_status_from_birthdate(d, as_of=today) == band]
    return Before(band, max(dates).isoformat() if dates else None, first,
                  any(_readable(d) for _, d in known))


def record_band(record: Optional[Dict[str, Any]], *, today: Optional[date] = None) -> str:
    """A linked profile's or account's band, through minor_status_for_student. A stored band with a date that can't be
    read reads unknown there; the stored band still speaks (lead's review)."""
    from core.minor_safety import minor_status_for_student
    if not record:
        return MINOR_STATUS_UNKNOWN
    band = normalize_minor_status(minor_status_for_student(record, as_of=today))
    return band if band in _RANK else normalize_minor_status(record.get("minor_status"))


async def profile_ids_for_rider(db, rider: Dict[str, Any]) -> List[str]:
    """The row's student profile and the profiles linked to each account it names (_RIDER_USER_FIELDS, not the row's own
    id and not the payer): every profile the age readers and the guardian rule read for this rider."""
    from core import birthdate_corrections
    from core.minor_communication import _RIDER_USER_FIELDS
    profile_ids = [str(rider["student_profile_id"])] if rider.get("student_profile_id") else []
    for uid in [str(rider[f]) for f in _RIDER_USER_FIELDS if f != "id" and rider.get(f)]:
        for pid in await birthdate_corrections.linked_profile_ids(db, {"id": uid}):
            if pid not in profile_ids:
                profile_ids.append(pid)
    return [pid for pid in profile_ids if pid != rider.get(BROKEN_TIE)]


# Never stored: on a rider row read for support's correction, the profile id its tie names when the row has no claim on
# that profile (without_broken_tie). Every read of the rider's profiles leaves it out.
BROKEN_TIE = "_broken_student_profile_id"
TIE_BROKEN = ("This rider record is linked to a student profile that isn't a current one at this barn, so it can't be moved "
              "to 18 or over. The barn corrects that link first.")


async def tied_profile(db, rider: Dict[str, Any]) -> tuple:
    """(the student profile this row may speak for, whether its tie is broken), by rider_profile_links._audience's
    rule: exactly one profile has the id, it is in the row's barn, and it hasn't ended. A broken tie names someone this
    row says nothing about: their profile, login, guardian links and guardians are left alone."""
    from core.minor_safety import STUDENT_PROFILE_COLLECTION
    from core.rider_access import is_live_record
    pid = rider.get("student_profile_id")
    if not pid:
        return None, False
    rows = await db[STUDENT_PROFILE_COLLECTION].find({"id": str(pid)}, {"_id": 0}).to_list(2)
    if len(rows) != 1 or rows[0].get("barn_id") != rider.get("barn_id") or not is_live_record(rows[0]):
        return None, True
    return rows[0], False


def without_broken_tie(rider: Dict[str, Any]) -> Dict[str, Any]:
    """The row as support's correction reads it when its tie is broken."""
    return {**rider, "student_profile_id": None, BROKEN_TIE: str(rider.get("student_profile_id"))}


async def linked_records(db, rider: Dict[str, Any], *, profile_ids: Optional[List[str]] = None) -> List[tuple]:
    """(kind, record) for every linked profile and every account the row names, read now."""
    from core.minor_communication import _RIDER_USER_FIELDS
    from core.minor_safety import AGE_BASIS_FIELD, STUDENT_PROFILE_COLLECTION
    if profile_ids is None:
        profile_ids = await profile_ids_for_rider(db, rider)
    accounts = [str(rider[f]) for f in _RIDER_USER_FIELDS if f != "id" and rider.get(f)]
    out: List[tuple] = []
    if profile_ids:
        out += [("student_profile", r) for r in
                await db[STUDENT_PROFILE_COLLECTION].find({"id": {"$in": profile_ids}}, {"_id": 0}).to_list(50)]
    if accounts:
        # The basis too (as guardian_managed_login does): an under-13 written from a date reads 13-17 once it says so.
        out += [("account", r) for r in await db.users.find(
            {"id": {"$in": accounts}}, {"_id": 0, "id": 1, "birthdate": 1, "minor_status": 1, AGE_BASIS_FIELD: 1}
        ).to_list(50)]
    return out


async def a_guardian_stands_for(db, profile_ids: List[str]) -> bool:
    """Whether any guardian's link stands for any of these profiles (checked in full, as minor routing does)."""
    from core.care_item_instructions import guardian_stands_for_minor
    from core.minor_safety import GUARDIAN_LINK_ACTIVE, GUARDIAN_LINK_COLLECTION
    for pid in profile_ids:
        for link in await db[GUARDIAN_LINK_COLLECTION].find(
                {"student_profile_id": pid, "status": GUARDIAN_LINK_ACTIVE}, {"_id": 0, "guardian_user_id": 1}).to_list(50):
            if link.get("guardian_user_id") and await guardian_stands_for_minor(
                    db, str(link["guardian_user_id"]), {"student_profile_id": pid}):
                return True
    return False


def _plus_years(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year + years)
    except ValueError:   # 29 February
        return day.replace(year=day.year + years, day=28)


def refuse_support_only(before: Before, *, new_status: str, new_age: Any, new_birthdate: Any,
                        today: Optional[date] = None, first_recording_exception: bool = False) -> None:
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
            if old_born is not None:
                if boundary < _plus_years(old_born, years):
                    raise HTTPException(403, SUPPORT_ONLY)   # sooner than the old date's: a minor made older
            elif not (first_recording_exception and before.first_recording and not before.dated):
                # No old date: refused. Support alone (first_recording_exception, passed only by support_plan: the
                # lead's ruling on #1512) is not, on a first recording no linked record dates: nothing was set to move,
                # so a true 17-and-a-half year old's first date is recorded. The barn keeps the rule above.
                raise HTTPException(403, SUPPORT_ONLY)
    elif new_age is not None and int(new_age) >= years - 1 and not before.first_recording:
        raise HTTPException(403, SUPPORT_ONLY)   # an age alone can't place the birthday: it may be within the year


def _accounts(rider: Dict[str, Any]) -> List[str]:
    """The accounts a rider row names (its own account fields and the paying account), whose trainer-client links make
    a trainer the rider's own."""
    from core.minor_communication import _RIDER_USER_FIELDS
    return sorted({str(rider[f]) for f in _RIDER_USER_FIELDS if f != "id" and rider.get(f)}
                  | ({str(rider["account_user_id"])} if rider.get("account_user_id") else set()))


async def rider_trainer_ids(db, rider: Dict[str, Any]) -> set:
    """The trainers whose own rider this is: its current trainer (``trainer_id``), and every trainer with an active
    trainer-client link with an account the rider names, in the rider's barn. One rule for each reader: a trainer's
    age correction (trainer_may_correct) and, kept to those still current trainers of the rider's barn, who sees a
    family's shared event spending limit (core/training_event_costs.trainers_who_see, FF-36-R006)."""
    from core import trainer_clients
    found = {str(rider["trainer_id"])} if rider.get("trainer_id") else set()
    accounts = _accounts(rider)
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


# The rider row's own fields the checks read; a write is guarded on them (CodeRabbit on #1504), by the barn's route
# and by support's alike.
def guarded_fields() -> tuple:
    from core.minor_communication import _RIDER_USER_FIELDS
    return ("age", "birthdate", "minor_status", "account_user_id", "trainer_id", "student_profile_id",
            *(f for f in _RIDER_USER_FIELDS if f != "id"))


def write_guard(rider: Dict[str, Any], scope: Dict[str, Any]) -> Dict[str, Any]:
    """The update filter: ``scope`` (the row's id, and the barn filter for a barn role) plus every guarded field as read
    (absent stays absent), so a change between the check and the write matches nothing."""
    return {**scope, **{key: rider[key] if key in rider else {"$exists": False} for key in guarded_fields()}}


# --- The correction record (FF-43-R004 PR 3d; core/corrections.py) ---------------------------------------------------
# Both routes write one, the barn's and support's rider route (recorded as barn_age by its target: the owner's answer 6,
# #1672), with IDENTITY_FEATURES=audit_context and correction_record_barn_age both on. The rider's change and its record
# are then stored in one transaction, or neither is, and both required_action rows name the record under the action id
# the record carries. The record keeps field names only: the old and new age and date stay in the audit rows' metadata,
# so a minor's date is stored once. Either switch off: nothing here runs, and both routes write as before.

RECORD_KIND = "barn_age"
# The rider row's age fields a correction can change, in the order a record names them. Support's mark that it set the
# date (core/birthdate_corrections.SUPPORT_SET_FIELD) says who set it, not the age, so it isn't one of them.
RECORD_FIELDS = ("age", "birthdate", "minor_status", "account_user_id")
NOT_SAVED = {"code": "age_correction_not_saved", "message": "The age correction wasn't saved. Try again."}
UNCONFIRMED = {"code": "age_correction_unconfirmed",
               "message": "The age correction may have been saved. Check the rider's age before you save it again."}


def records_on() -> bool:
    """Whether a correction writes its record: the kind's switch and audit_context both on."""
    from core import corrections as records
    return records.kind_enabled(RECORD_KIND)


def changed_fields(rider: Dict[str, Any], update: Dict[str, Any]) -> List[str]:
    """The age fields whose stored value this correction changes."""
    return [field for field in RECORD_FIELDS if field in update and rider.get(field) != update[field]]


async def _trainer_link(db, trainer_id: str, rider: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The trainer's active trainer-client link with an account the rider names, in the rider's barn, as
    rider_trainer_ids counts them; the first by id when there are several, so the same one is named each time."""
    from core import trainer_clients
    accounts = _accounts(rider)
    if not accounts:
        return None
    return await db[trainer_clients.LINKS].find_one(
        {"client_user_id": {"$in": accounts}, "live": True, "state": trainer_clients.ACTIVE,
         "barn_id": rider.get("barn_id"), "trainer_user_id": trainer_id}, {"_id": 0, "id": 1}, sort=[("id", 1)])


async def barn_authority(db, user: Dict[str, Any], rider: Dict[str, Any]) -> Dict[str, Any]:
    """What allowed a barn role's correction, as refuse_if_not_theirs checks it (the owner's answer 5, #1672): a trainer
    named on the rider (``trainer_id``) by their barn role, ``trainer``; a trainer who reaches the rider through an
    active trainer-client link by that link's id; any other staff role by its role. Read once, before the intent row:
    a trainer with neither by then (the link ended after the check) is refused 403. A link that ends after this read,
    before the commit, isn't caught, as the check itself doesn't catch it (routes/care.py), and the record names the
    link that allowed the correction when it was checked."""
    from core import barn_scope
    role = barn_scope.role_of(user)
    uid = str(user.get("id") or "")
    if role != "trainer" or (uid and str(rider.get("trainer_id") or "") == uid):
        return {"kind": "barn_role", "ref": role}
    link = await _trainer_link(db, uid, rider)
    if link is None:
        raise HTTPException(403, TRAINER_REFUSED)
    return {"kind": "trainer_link", "ref": link.get("id")}


def record_plan(user: Dict[str, Any], rider: Dict[str, Any], update: Dict[str, Any], reason: str,
                authority: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """With the switches on (the caller checks records_on): the record of this correction, built and checked before
    anything is written, and the audit context naming it. A record names the rider row's age fields whose value
    changes (support's route included, for a row with no age of its own: the route is a correction). When none does
    (the same age saved again, support's retry of a move to 18 or over that waits, or a support correction of the
    rider's student profile alone), there is no record, since a barn_age record names a rider row; the context then
    names who acted alone, and the profile's change stays in the audit rows' metadata. A record that can't be
    completed raises core.corrections.CorrectionRecordInvalid (503), with nothing written."""
    from core import corrections as records
    fields = changed_fields(rider, update)
    if not fields:
        return None, {"authority": dict(authority)}
    record = records.build(kind=RECORD_KIND, target={"resource_type": "rider", "id": rider["id"],
                                                     "barn_id": rider.get("barn_id")},
                           fields=fields, before=None, after=None, reason={"text": reason}, user=user,
                           authority=authority, audit_action_id=uuid.uuid4().hex)
    return record, {"authority": dict(authority), "after": records.audit_reference(record)}


async def apply_with_record(db, guard: Dict[str, Any], ops: Dict[str, Any], record: Dict[str, Any]) -> bool:
    """The barn's correction of the row and its record in one transaction, as apply_support writes support's: both or
    neither. False when the row changed after it was read (nothing written). A store error is raised unchanged, for
    not_stored to settle."""
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern

    from core import corrections as records

    async def execute(session):
        row = await db.riders.update_one(guard, ops, session=session)
        if row.matched_count != 1:
            raise _Changed()
        await records.write(db, record, session=session)

    try:
        async with await db.client.start_session() as session:
            await session.with_transaction(execute, read_concern=ReadConcern("snapshot"),
                                           write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except _Changed:
        return False
    return True


class NotStored(Exception):
    """A correction and its record the store didn't take: raised out of the required_action block once its outcome row
    is written, then answered 503 with ``detail`` (answered_if_not_stored)."""

    def __init__(self, detail: Dict[str, str]):
        super().__init__(detail["code"])
        self.detail = detail


def not_stored(act, error: Exception) -> NotStored:
    """A store error from a correction's transaction. Unless its commit's answer was lost (the driver's
    UnknownTransactionCommitResult), the transaction ended unapplied: nothing was stored, so the outcome row says
    ``failed`` and the answer "wasn't saved". A lost answer may have been applied: ``uncertain``, and the answer says
    so. Logged with the error's class and code, never its message."""
    name = f"{type(error).__name__} code={getattr(error, 'code', None)}"
    if getattr(error, "has_error_label", lambda _label: False)("UnknownTransactionCommitResult"):
        logger.error("rider age correction not confirmed (%s)", name)
        return NotStored(UNCONFIRMED)
    act.no_effect()
    logger.error("rider age correction not saved (%s)", name)
    return NotStored(NOT_SAVED)


@asynccontextmanager
async def answered_if_not_stored():
    """Around a correction's required_action block: NotStored, raised out of it, is answered 503."""
    try:
        yield
    except NotStored as failure:
        raise HTTPException(503, failure.detail) from None


# --- EquineSync support's correction of a rider record (founder 23-1: "Support only") --------------------------------
# POST /admin/identity/birthdate-corrections/riders/{rider_id} (routes/birthdate_corrections.py). The barn's refusal
# sends these to support; the lead's rules for support's own account route apply: platform support roles, a fresh
# step-up, a reason, a written evidence note for a change the barn may not make, a required audit row before the
# change, and every guardian who may be told is told.

SUPPORT_AUDIT_ACTION = "rider.age_corrected_by_support"
MIN_EVIDENCE = 10
EVIDENCE_MISSING = "A change the barn may not make needs a written note of the evidence seen."


async def refuse_support_target(db, caller: Dict[str, Any], rider: Dict[str, Any]) -> None:
    """As support's account route refuses: a record naming your own account, or a platform account unless you are a
    super_admin."""
    from core.minor_communication import _RIDER_USER_FIELDS
    accounts = {str(rider[f]) for f in (*_RIDER_USER_FIELDS, "account_user_id") if f != "id" and rider.get(f)}
    if str(caller.get("id") or "") in accounts:
        raise HTTPException(403, "Another member of EquineSync support corrects a record naming your own account.")
    if accounts and caller.get("platform_role") != "super_admin" and await db.users.find_one(
            {"id": {"$in": sorted(accounts)}, "platform_role": {"$nin": [None, ""]}}, {"_id": 1}):
        raise HTTPException(403, "Only a super admin corrects a record naming a platform account.")
    from core import birthdate_corrections
    await birthdate_corrections.refuse_linked_caller(db, caller, await profile_ids_for_rider(db, rider))


def support_plan(rider: Dict[str, Any], before: Before, *, birthdate: str, reason: str,
                 evidence_note: Optional[str], profile: Optional[Dict[str, Any]] = None,
                 today: Optional[date] = None, tie_broken: bool = False) -> Dict[str, Any]:
    """What support's correction changes, or the refusal (422/409) in words that say what is missing. ``loosens`` is
    whether the barn would be refused this change (refuse_support_only, from the band the app reads now): such a change
    needs the evidence note. The row's own student profile, when it holds an age, is corrected in the same change
    (lead's review): otherwise it keeps the old age, the age readers keep the stricter, and support's account route
    stays refused by it. The band before is then the stricter of the row's and that profile's.

    A minor moved to 18 or over: the row changes now, and the profile keeps its own date and band, with the new date
    waiting on it as a mark (WAITS_FIELD) written in the same transaction. Every reader of the profile (the Terms, the
    under-13 lock, guardian access) goes on reading the minor until the coming-of-age step has read the other records
    again and written date and band together. While a mark stands, the same date again is a retry, not a refusal."""
    import re
    raw = str(birthdate or "").strip()
    status = minor_status_from_birthdate(raw, as_of=today) if re.match(r"^\d{4}-\d{2}-\d{2}$", raw) \
        else MINOR_STATUS_UNKNOWN
    if status == MINOR_STATUS_UNKNOWN:
        raise HTTPException(422, "Enter a valid date of birth as YYYY-MM-DD.")
    cleaned = _clean(reason)[:MAX_TEXT]
    if len(cleaned) < MIN_REASON:
        raise HTTPException(422, "Say why the date is being corrected.")
    from core.minor_communication import _holds_age
    from core.minor_safety import AGE_BASIS_BIRTHDATE, AGE_BASIS_FIELD
    from core.birthdate_corrections import SUPPORT_SET_FIELD
    with_profile = bool(profile) and _holds_age(profile)
    pending = bool(profile) and profile.get(WAITS_FIELD) is not None
    if str(rider.get("birthdate") or "").strip()[:10] == raw and not pending and \
            (not with_profile or str(profile.get("birthdate") or "").strip()[:10] == raw):
        raise HTTPException(409, "That is already the date on record.")
    if with_profile:
        p_band = record_band(profile, today=today)
        if p_band in _RANK and (before.band not in _RANK or _RANK[p_band] < _RANK[before.band]):
            p_date = profile.get("birthdate") if _readable(profile.get("birthdate")) and \
                minor_status_from_birthdate(profile.get("birthdate"), as_of=today) == p_band else None
            before = Before(p_band, p_date, before.first_recording,
                            before.dated or bool(_readable(profile.get("birthdate"))))
    try:
        refuse_support_only(before, new_status=status, new_age=None, new_birthdate=raw, today=today,
                            first_recording_exception=True)
        loosens = False
    except HTTPException:
        loosens = True
    if tie_broken and status == MINOR_STATUS_ADULT and normalize_minor_status(before.band) != MINOR_STATUS_ADULT:
        raise HTTPException(409, TIE_BROKEN)
    to_adult = status == MINOR_STATUS_ADULT and (is_minor(before.band) or pending)
    loosens = loosens or to_adult
    evidence = _clean(evidence_note)[:MAX_TEXT]
    if loosens and len(evidence) < MIN_EVIDENCE:
        raise HTTPException(422, EVIDENCE_MISSING)
    update: Dict[str, Any] = {"birthdate": raw, "age": None, "minor_status": status, SUPPORT_SET_FIELD: raw}
    if status != MINOR_STATUS_ADULT and rider.get("account_user_id"):
        update["account_user_id"] = None   # a minor is reached through a verified guardian, as the barn's route does
    profile_change = None
    if profile and (with_profile or pending or to_adult):
        now = datetime.now(timezone.utc).isoformat()
        p_set: Dict[str, Any] = {"updated_at": now}
        p_unset: Dict[str, Any] = {}
        if to_adult:
            p_set[WAITS_FIELD] = {"rider_id": rider["id"], "since": now, "for_birthdate": raw, "over": _own_age(profile)}
        else:
            p_unset[WAITS_FIELD] = ""   # a later correction, either way, ends an earlier wait
            if with_profile:
                p_set.update({"birthdate": raw, SUPPORT_SET_FIELD: raw, "minor_status": status})
                if status == MINOR_STATUS_UNDER_13:
                    p_set[AGE_BASIS_FIELD] = AGE_BASIS_BIRTHDATE   # as support's account route writes an under-13 date
                else:
                    p_unset[AGE_BASIS_FIELD] = ""
                if status != MINOR_STATUS_ADULT:
                    p_unset.update({"adult_since": "", "minor_status_source": ""})
        guard = {"id": profile["id"], **{key: profile[key] if key in profile else {"$exists": False}
                                         for key in ("birthdate", "minor_status", AGE_BASIS_FIELD, SUPPORT_SET_FIELD,
                                                     WAITS_FIELD, "barn_id", "status")}}
        profile_change = {"id": profile["id"], "guard": guard, "ops": {"$set": p_set, **({"$unset": p_unset} if p_unset else {})},
                          "corrected": with_profile and not to_adult, "record": profile,
                          "old_birthdate": profile.get("birthdate"), "old_minor_status": record_band(profile, today=today)}
    return {"update": update, "minor_status": status, "reason": cleaned, "evidence_note": evidence or None,
            "loosens": loosens, "old_band": before.band, "profile": profile_change,
            "first_recording": before.first_recording, "to_adult": to_adult, "ends_wait": pending and not to_adult}


class _Changed(Exception):
    """A guarded write matched nothing: the record changed after it was read."""


async def apply_support(db, rider: Dict[str, Any], change: Dict[str, Any], *,
                        record: Optional[Dict[str, Any]] = None) -> bool:
    """The rider row, its profile when the change touches it, and that profile's adulthood case, in one transaction,
    each guarded on what was read: either all change or none (False: one of them changed meanwhile). What a correction
    back to a minor undid is left in change["undone"]. Raises adulthood.CaseCompleting while a completion runs.
    ``record``, the correction's record (record_plan), is written in the same transaction."""
    from core import adulthood
    from core import corrections as records
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    from core.minor_safety import STUDENT_PROFILE_COLLECTION

    async def execute(session):
        row = await db.riders.update_one(write_guard(rider, {"id": rider["id"]}), {"$set": change["update"]},
                                         session=session)
        if row.matched_count != 1:
            raise _Changed()
        if change.get("profile"):
            prof = await db[STUDENT_PROFILE_COLLECTION].update_one(change["profile"]["guard"], change["profile"]["ops"],
                                                                   session=session)
            if prof.matched_count != 1:
                raise _Changed()
            change["undone"] = await adulthood.case_after_correction(
                db, change["profile"]["record"], birthdate=change["update"]["birthdate"], band=change["minor_status"],
                rider_id=rider["id"], session=session)
        if record is not None:
            await records.write(db, record, session=session)

    try:
        async with await db.client.start_session() as session:
            await session.with_transaction(execute, read_concern=ReadConcern("snapshot"),
                                           write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except _Changed:
        return False
    return True


# On a profile, while support's correction of its rider to 18 or over has not taken effect on it: {"rider_id", "since",
# "for_birthdate", "over"}, and "started" once the step has written the date (with "birthday" when the profile's own old
# date made them 18 first). It is the only copy of the new date on the
# profile, whose own date and band stay the minor's ("over": those, as corrected). It names no other record (those stay
# in the audit row). It ends when the step is done, when the row's or the profile's own age is changed later, or when
# the row no longer points at the profile.
WAITS_FIELD = "adulthood_waits_for"
WAITS, READY, BIRTHDAY, ENDED = "waits", "ready", "birthday", "ended"


def _own_age(profile: Dict[str, Any]) -> Dict[str, Any]:
    return {"birthdate": profile.get("birthdate"), "minor_status": profile.get("minor_status")}


async def mark_stands(db, profile: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The rider row a profile's mark speaks for, while it does (why_ended); None otherwise."""
    return (await _read_mark(db, profile))[0]


async def why_ended(db, profile: Dict[str, Any]) -> Optional[str]:
    """Why a profile's mark no longer stands, for the audit row; None while it does."""
    return (await _read_mark(db, profile))[1]


async def _read_mark(db, profile: Optional[Dict[str, Any]]) -> tuple:
    """(the rider row, None) while the mark stands, else (None, why): the row is live, still tied to this profile by the
    same rule as the correction (tied_profile), and still holds the date the mark waits to record; and the profile's
    own age is still the one it corrects (an age recorded on it since, by anyone, is newer)."""
    from core.rider_access import is_live_record
    mark = (profile or {}).get(WAITS_FIELD)
    if not isinstance(mark, dict) or not mark.get("rider_id") or not mark.get("since") or \
            minor_status_from_birthdate(mark.get("for_birthdate")) != MINOR_STATUS_ADULT:
        return None, "mark_unreadable"
    if mark.get("over") != _own_age(profile):
        return None, "newer_age_on_the_profile"
    rider = await db.riders.find_one({"id": str(mark["rider_id"])}, {"_id": 0})
    if not rider or not is_live_record(rider):
        return None, "rider_record_ended"
    if band_now(rider) != MINOR_STATUS_ADULT or str(rider.get("birthdate") or "")[:10] != str(mark["for_birthdate"])[:10]:
        return None, "newer_age_on_the_rider_record"
    tied, _broken = await tied_profile(db, rider)
    return (rider, None) if tied and tied["id"] == profile["id"] else (None, "profile_link_changed")


async def waiting_state(db, profile: Dict[str, Any], *, today: Optional[date] = None) -> tuple:
    """(state, the records it waits for) of a profile carrying a mark, read now: READY once every other record agrees
    (or the step has started: it is finished, never left half done), WAITS while one is stricter or can't be read
    ("unread": fail closed), ENDED when the mark no longer stands. BIRTHDAY when the profile's own date, the one being
    corrected, says 18 by now: they would have come of age today without any correction, whatever the others say. Only
    with adulthood on: with it off no 18th birthday writes anything, so the others still decide."""
    mark = profile.get(WAITS_FIELD)
    if isinstance(mark, dict) and mark.get("started"):
        return READY, []
    try:
        rider = await mark_stands(db, profile)
        if rider is None:
            return ENDED, []
        from core import adulthood
        own = adulthood.own_day(profile)
        if own and adulthood.enabled() and own <= (today or adulthood.today_utc()):
            return BIRTHDAY, []
        stricter = await records_that_disagree(db, rider, MINOR_STATUS_ADULT, skip_profile_ids=(profile["id"],),
                                               step=(profile["id"], mark["for_birthdate"]))
    except Exception:
        logger.exception("the records a waiting profile %s follows could not be read", profile.get("id"))
        return WAITS, "unread"
    return (WAITS, stricter) if stricter else (READY, [])


async def record_waiting_date(db, profile_id: str, mark: Dict[str, Any], adult: Dict[str, Any], *,
                              birthday: bool = False) -> bool:
    """The step's own write: the mark's date and the adult band together, only while the profile carries this mark as
    read. The mark stays, marked as started, until clear_mark."""
    from core.birthdate_corrections import SUPPORT_SET_FIELD
    from core.minor_safety import AGE_BASIS_FIELD, STUDENT_PROFILE_COLLECTION
    date_ = str(mark["for_birthdate"])[:10]
    done = await db[STUDENT_PROFILE_COLLECTION].update_one(
        {"id": profile_id, WAITS_FIELD: mark},
        {"$set": {**adult, "birthdate": date_, SUPPORT_SET_FIELD: date_, f"{WAITS_FIELD}.started": adult["updated_at"],
                  **({f"{WAITS_FIELD}.birthday": True} if birthday else {})},
         "$unset": {AGE_BASIS_FIELD: ""}})
    return done.matched_count == 1


async def clear_mark(db, profile_id: str, mark: Dict[str, Any]) -> None:
    """The step is done. Only this mark: a newer correction's stays."""
    from core.minor_safety import STUDENT_PROFILE_COLLECTION
    await db[STUDENT_PROFILE_COLLECTION].update_one(
        {"id": profile_id, f"{WAITS_FIELD}.since": mark["since"], f"{WAITS_FIELD}.rider_id": mark["rider_id"]},
        {"$unset": {WAITS_FIELD: ""}})


async def lift_agreeing_accounts(db, profile: Dict[str, Any], mark: Dict[str, Any]) -> List[Dict[str, Any]]:
    """With no adulthood case to do it (the switch off, or a case already completed): the profile's own accounts that
    agree only by their date (account_agrees) get the adult band too, so what the check counted on is true. Each is
    audited, and returned, with the band it had."""
    from core import adulthood, audit
    lifted: List[Dict[str, Any]] = []
    for uid in await adulthood.rider_user_ids(db, profile):
        if await account_agrees(db, uid, (profile["id"], mark["for_birthdate"])):
            done = await db.users.update_one({"id": uid, "minor_status": MINOR_STATUS_MINOR_13_TO_17},
                                             {"$set": {"minor_status": MINOR_STATUS_ADULT}})
            if done.matched_count:
                lifted.append({"id": uid, "old_minor_status": MINOR_STATUS_MINOR_13_TO_17})
                await audit.record(action="identity.adulthood.account_updated", actor_email="(system)", actor_role="(system)",
                                   barn_id=profile.get("barn_id"), resource_type="user", resource_id=uid, metadata={
                                       "student_profile_id": profile["id"], "source": "birthdate_correction",
                                       "before": {"minor_status": MINOR_STATUS_MINOR_13_TO_17},
                                       "after": {"minor_status": MINOR_STATUS_ADULT}})
    return lifted


async def logins_that_say_minor(db, account_ids: List[str], step: tuple) -> List[str]:
    """Which of these logins read as a minor now, apart from one that agrees by its date (account_agrees)."""
    from core.minor_safety import AGE_BASIS_FIELD
    rows = await db.users.find({"id": {"$in": account_ids}}, {"_id": 0, "id": 1, "birthdate": 1, "minor_status": 1,
                                                              AGE_BASIS_FIELD: 1}).to_list(50)
    return sorted([row["id"] for row in rows if is_minor(record_band(row)) and not await account_agrees(db, row["id"], step)])


async def account_agrees(db, account_id: str, step: Optional[tuple]) -> bool:
    """One rule for the route's check before the step and the sweep's still_waits (the lead's reviewer on 3b5a6179,
    SF-3): an account stored 13 to 17 agrees with a move to adult only when it is the step profile's own rider account
    (adulthood.rider_user_ids, so the step lifts its band: its case, or lift_agreeing_accounts), its own readable date
    says adult, and that date is the one the step is for. step: (the step profile's id, the date it is for)."""
    from core import adulthood
    if not step or not step[0]:
        return False
    from core.minor_safety import STUDENT_PROFILE_COLLECTION
    profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": str(step[0])}, {"_id": 0})
    if not profile or account_id not in await adulthood.rider_user_ids(db, profile):
        return False
    account = await db.users.find_one({"id": account_id}, {"_id": 0, "birthdate": 1, "minor_status": 1}) or {}
    born = account.get("birthdate")
    return (normalize_minor_status(account.get("minor_status")) == MINOR_STATUS_MINOR_13_TO_17 and bool(_readable(born))
            and minor_status_from_birthdate(born) == MINOR_STATUS_ADULT
            and str(born or "")[:10] == str(step[1] or "")[:10])


async def a_row_says_minor(db, profile: Dict[str, Any]) -> bool:
    """Whether a current rider row for this profile, in its own barn, says minor today."""
    from core.rider_access import is_live_record
    rows = await db.riders.find({"student_profile_id": profile["id"], "barn_id": profile.get("barn_id")},
                                {"_id": 0}).to_list(50)
    return any(is_live_record(row) and is_minor(band_now(row)) for row in rows)


async def _profile_band(db, record: Dict[str, Any]) -> str:
    """A linked profile's band. before_for's own rule (the lead's review, 4; the reviewer on #1512, B1): one of unknown
    age with a standing guardian is a minor (13 to 17), so the step waits rather than tell its guardian access ended."""
    band = record_band(record)
    if band not in _RANK and await a_guardian_stands_for(db, [str(record.get("id"))]):
        return MINOR_STATUS_MINOR_13_TO_17
    return band


async def records_that_disagree(db, rider_after: Dict[str, Any], new_status: str, *,
                                skip_profile_ids: tuple = (), step: Optional[tuple] = None) -> List[Dict[str, Any]]:
    """The linked records (profiles and accounts) that, read now, hold a STRICTER band than the new one: the age readers
    keep the stricter, so guardian access follows them, not this correction (a looser one changes nothing: the
    correction's band applies). Kinds and ids only. skip_profile_ids: profiles this correction itself is moving (the
    route asks before the coming-of-age step, while the corrected profile's band still waits for it)."""
    out: List[Dict[str, Any]] = []
    new = normalize_minor_status(new_status)
    for kind, record in await linked_records(db, rider_after):
        if kind == "student_profile" and record.get("id") in skip_profile_ids:
            continue
        band = await _profile_band(db, record) if kind == "student_profile" else record_band(record)
        if band in _RANK and new in _RANK and _RANK[band] < _RANK[new]:
            if kind == "account" and new == MINOR_STATUS_ADULT and await account_agrees(db, str(record.get("id")), step):
                continue
            out.append({"kind": kind, "id": record.get("id"), "minor_status": band})
    if step and step[0] and new == MINOR_STATUS_ADULT:
        # Every account the step's case would lift (adulthood.rider_user_ids: the profile's linked user and any account
        # carrying its id), not only those the row names: complete() reaches them, so the check reads them too (N6).
        from core import adulthood
        from core.minor_safety import AGE_BASIS_FIELD, STUDENT_PROFILE_COLLECTION
        step_profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": str(step[0])}, {"_id": 0})
        seen = {str(r["id"]) for r in out if r["kind"] == "account"} | {
            str(record.get("id")) for kind, record in await linked_records(db, rider_after) if kind == "account"}
        logins = await adulthood.rider_user_ids(db, step_profile) if step_profile else []
        extra = [uid for uid in logins if uid not in seen]
        for account in await db.users.find({"id": {"$in": extra}}, {"_id": 0, "id": 1, "birthdate": 1, "minor_status": 1,
                                                                  AGE_BASIS_FIELD: 1}).to_list(20) if extra else []:
            band = record_band(account)
            if band in _RANK and _RANK[band] < _RANK[new] and not await account_agrees(db, str(account["id"]), step):
                out.append({"kind": "account", "id": account.get("id"), "minor_status": band})
        # Another current profile of the same login is the same person (the review at 60d9f8e0): the step makes that
        # login an adult's, so what the other profile says counts too.
        from core.minor_communication import _STUDENT_USER_FIELDS
        from core.rider_access import is_live_record
        read = [str(step[0]), *skip_profile_ids, *(str(r["id"]) for r in out if r["kind"] == "student_profile")]
        for other in await db[STUDENT_PROFILE_COLLECTION].find(
                {"$or": [{f: {"$in": logins}} for f in _STUDENT_USER_FIELDS], "id": {"$nin": read}},
                {"_id": 0}).to_list(50) if logins else []:
            band = await _profile_band(db, other) if is_live_record(other) else MINOR_STATUS_UNKNOWN
            if band in _RANK and _RANK[band] < _RANK[new]:
                out.append({"kind": "student_profile", "id": other.get("id"), "minor_status": band})
    for other in await other_rows_for(db, rider_after):
        band = band_now(other)
        if band in _RANK and new in _RANK and _RANK[band] < _RANK[new]:
            out.append({"kind": "rider", "id": other.get("id"), "minor_status": band})
    return out


async def other_rows_for(db, rider: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every other current rider row for the same person (the sixth round, F4): tied to the same profile in the same
    barn, or naming an account that is theirs (one this row names, or the profile's own login)."""
    from core import adulthood
    from core.minor_communication import _RIDER_USER_FIELDS
    from core.rider_access import is_live_record
    fields = [f for f in _RIDER_USER_FIELDS if f != "id"]
    accounts = {str(rider[f]) for f in fields if rider.get(f)}
    profile, _broken = await tied_profile(db, rider)
    match: List[Dict[str, Any]] = []
    if profile:
        accounts |= set(await adulthood.rider_user_ids(db, profile))
        match.append({"student_profile_id": profile["id"], "barn_id": rider.get("barn_id")})
    match += [{f: {"$in": sorted(accounts)}} for f in fields] if accounts else []
    if not match:
        return []
    rows = await db.riders.find({"$or": match, "id": {"$ne": rider.get("id")}}, {"_id": 0}).to_list(50)
    return [row for row in rows if is_live_record(row)]


async def tell_after_support(db, rider: Dict[str, Any], change: Dict[str, Any], *, before: Before,
                             guardians_before: Optional[List[str]], corrected_by: Dict[str, Any],
                             disagree: bool = False, released: Optional[set] = None,
                             unfinished: bool = False) -> Dict[str, Any]:
    """When the rider is a minor before or after: every guardian who may be told, before or after the change, gets one
    notice (no link, the new band, never the old date). A counts-only audit row records it; a failed guardian read is
    recorded as failed. Awaited, as support's account route does."""
    from core import audit
    after_row = {**rider, **change["update"]}
    if not (is_minor(before.band) or is_minor(change.get("old_band")) or is_minor(change["minor_status"])):
        return {"guardians": 0, "told": 0}
    told, failed, after, second_read = 0, guardians_before is None, [], True
    guardians_before = guardians_before or []   # None: the read just after the write failed (told nobody from it)
    try:
        after = await guardians_for_rider(db, after_row)
    except Exception:   # the guardians read just after the write are still told
        failed, second_read = True, False
        logger.exception("support's rider age correction: guardians of %s after the change not read", rider.get("id"))
    from core.birthdate_corrections import join_guardian_reads
    guardians = join_guardian_reads(guardians_before, after, released or set()) if second_read \
        else list(dict.fromkeys(guardians_before))
    # Those read before the change are checked again for withholding now (CodeRabbit on #1512): a protected report
    # opened during the correction withholds them. If that read fails, no guardian is told (fail closed); the counts
    # row says failed.
    try:
        from core import birthdate_corrections
        withheld_now = await birthdate_corrections.withheld_guardians(db, await profile_ids_for_rider(db, after_row))
        guardians = [g for g in guardians if g not in withheld_now]
    except Exception:
        failed = True
        logger.exception("support's rider age correction: withholding for %s not read again", rider.get("id"))
        guardians = []
    try:
        told = await tell_guardians(db, after_row, guardians, new_status=change["minor_status"],
                                    corrected_by=corrected_by, by_support=True, disagree=disagree,
                                    to_adult=bool(change.get("to_adult")), released=released, unfinished=unfinished)
    except Exception:
        failed = True
        logger.exception("support's rider age correction: guardians of %s not told", rider.get("id"))
    if not guardians and not failed:
        logger.warning("support's rider age correction: rider %s has no guardian to tell", rider.get("id"))
    counts = {"guardians": len(guardians), "told": told, **({"failed": True} if failed else {})}
    await audit.record(action=SUPPORT_AUDIT_ACTION + ".notice", user=corrected_by, resource_type="rider",
                       resource_id=str(rider.get("id")), metadata=counts)
    return counts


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
    profile_ids = await profile_ids_for_rider(db, rider)
    # A guardian withheld for ANY of these profiles is told through none of them (guardians_for_profile_ids).
    return await birthdate_corrections.guardians_for_profile_ids(db, profile_ids)


async def tell_guardians(db, rider: Dict[str, Any], guardian_ids: List[str], *, new_status: str,
                         corrected_by: Dict[str, Any], by_support: bool = False, disagree: bool = False,
                         to_adult: bool = False, released: Optional[set] = None, unfinished: bool = False) -> int:
    """One in-app notice per guardian (an adult told about their ward), with no link, naming the barn and the new band.
    Best effort: a failed write is logged, never raised (the correction already stands)."""
    from core import in_app_notices
    now = datetime.now(timezone.utc).isoformat()
    name = (rider.get("full_name") or "your rider").strip()
    band = _BAND_WORDS.get(normalize_minor_status(new_status))
    barn_id = rider.get("barn_id")
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "name": 1}) if barn_id else None
    barn_name = ((barn or {}).get("name") or "").strip() or "The barn"
    if by_support:
        who = "EquineSync support"
    else:
        who = barn_name if (corrected_by.get("role") or "") != "trainer" else f"Their trainer at {barn_name}"
    summary = f"{who} corrected the age on {name}'s rider record" + (f" at {barn_name}." if by_support else ".")
    # Lead's review: true when another record the age readers consult still holds a different age.
    cautious = (f"EquineSync support corrected the date of birth on {name}'s rider record at {barn_name}. Another "
                f"record still holds a different age, so guardian access hasn't changed yet.")
    if unfinished:
        # No other record is known to hold it: the step itself stopped. The sweep that finishes it tells them then, and
        # only runs with adulthood on.
        from core import adulthood
        cautious = (f"EquineSync support corrected the date of birth on {name}'s rider record at {barn_name}. The change "
                    "isn't finished yet." + (" We'll tell you if your guardian access ends." if adulthood.enabled() else ""))
    ends = None
    if band and to_adult:
        from core import adulthood
        # As support's account route says it (lead's review of #1512), and only to a guardian whose link this
        # correction's own step ended (the reviewer on #1512, B1), whatever the read after the step said (SF-1).
        ends = summary + (f" {name} is now recorded as 18 or over, so your guardian access ends as it does at 18"
                          + (", unless you chose to continue for billing or horse care." if adulthood.enabled() else "."))
    if by_support and disagree:
        summary = cautious
    elif band and to_adult:
        summary = cautious if by_support else summary + f" {name} is now recorded as {band}."
    elif band:
        summary += f" {name} is now recorded as {band}."
    if by_support:
        summary += f" If this is wrong, contact {SUPPORT}."
        if ends:
            ends += f" If this is wrong, contact {SUPPORT}."
    told = 0
    action = SUPPORT_AUDIT_ACTION if by_support else AUDIT_ACTION
    for guardian_id in dict.fromkeys(guardian_ids):
        doc = {"id": uuid.uuid4().hex, "user_id": guardian_id, "event_id": f"rider_age_corrected:{rider.get('id')}",
               "event_type": action, "category": "account", "title": f"{name}'s age was corrected",
               "summary": ends if ends and guardian_id in (released or set()) else summary,
               "task_id": None, "subject_horse_ids": [], "occurred_at": now, "created_at": now,
               "read_at": None, "barn_id": barn_id, "barn_name": barn_name}
        try:
            if await in_app_notices.insert_one(db, doc, already_routed=True) is not None:
                told += 1
        except Exception:
            logger.exception("rider age correction notice for %s was not written", guardian_id)
    return told
