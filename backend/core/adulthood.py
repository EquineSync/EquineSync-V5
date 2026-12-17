"""Adulthood transition (FF-04-R013).

Founder decisions, 27 Oct 2026:
- Under the age of majority a person is a minor unless verified authority says
  otherwise. Reaching it opens a transition case with notices 30, 15 and 3
  days before; the identity stays the same, and guardian access ends unless a
  continuing basis exists (IDENTITY-FD-010, adopted with additions).
- A guardian may opt in before the birthday to stay on for the rider's
  billing and/or horse care. It takes effect at adulthood and the adult rider
  can end it at any time.
- At adulthood the SafeSport communication restrictions lift: a guardian is no
  longer required for electronic communication between trainer and rider.
  That follows from the stored status becoming adult (the minor messaging
  rules read it); this module does not touch the messaging code.
- Stop-contact requests a guardian made on the minor's behalf end at
  adulthood; the rider is told which ended and can make their own.

Why a case and not a recompute: `minor_status_for_student` keeps the stricter of
the stored status and the birthdate, so a status stored at 15 never relaxes on
its own. Completing the case is the one controlled place where the stored
status becomes adult, with history.

Completion is resumable: it claims the case ("completing"), every step is
idempotent, and a claim older than COMPLETION_STALE_MINUTES is retried by the
next sweep. Until a case exists for a profile, the older lazy release in
core/minor_safety.py keeps working, so links are never left without a path
to end.

Thresholds are versioned per jurisdiction and never one global truth; until
legal input names any jurisdiction, every case uses the default and records
the version it used.

Behind ``IDENTITY_FEATURES=adulthood_transition``. While it is off nothing here
runs and the older lazy release is unchanged.
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from pymongo import ReturnDocument

from core.minor_safety import (
    CONSENT_GRANTED,
    GUARDIAN_LINK_ACTIVE,
    GUARDIAN_LINK_COLLECTION,
    GUARDIAN_LINK_REVOKED,
    GUARDIAN_WORKFLOW_CONSENT_COLLECTION,
    AGE_BASIS_BIRTHDATE,
    AGE_BASIS_FIELD,
    MINOR_STATUS_ADULT,
    MINOR_STATUS_MINOR_13_TO_17,
    MINOR_STATUS_UNDER_13,
    STUDENT_PROFILE_COLLECTION,
    minor_status_from_birthdate,
    normalize_minor_status,
)

ENV_VAR = "IDENTITY_FEATURES"
FEATURE = "adulthood_transition"
COLLECTION = "adulthood_transitions"
RESTRICTIONS = "minor_contact_restrictions"

# Versioned, per jurisdiction. Legal input will add entries; none is guessed.
THRESHOLDS: Dict[str, Any] = {"version": "majority-2026-10-27-v1", "default_age": 18, "by_jurisdiction": {}}
NOTICE_DAYS: Tuple[int, ...] = (30, 15, 3)
WINDOW_DAYS = max(NOTICE_DAYS)
COMPLETION_STALE_MINUTES = 10

# A guardian link that continues past adulthood leaves "active": every existing
# guardian check (visibility, messaging, consents) reads "active" only, so a
# continuing link grants none of those. What continues is named on the link and
# carried by its own records: horse care by horses.guardian_user_ids, billing by
# the guardian's existing billing_responsibilities rows (Finance-owned; listed
# for barn management to review, never ended here).
LINK_CONTINUING = "continuing"

SCHEDULED = "scheduled"
COMPLETING = "completing"
COMPLETED = "completed"
ENDED_AT_ADULTHOOD = "ended_at_adulthood"
LIMITS_ENDED_REASON = "rider_reached_adulthood"
# On a case: the accounts and rider rows its completion turned adult, for a correction back to a minor. In no view.
MADE_ADULT_FIELD = "made_adult"
CONTINUATION_ENDED = "continuation_ended_by_rider"
OWNER_FIELDS = ("owner_id", "primary_owner_id", "secondary_owner_ids", "owner_user_id", "owner_user_ids")
_indexed = False
logger = logging.getLogger(__name__)


class ContinuationRefused(Exception):
    """Why a guardian cannot opt in; the message is safe to show them."""


# On a case brought to today for a support correction that waits (barn_age_corrections.WAITS_FIELD): {"since": that mark's,
# "adult_on": the date to go back to if the correction doesn't finish it (None: the profile has no date to give one}).
# Such a case is due for the correction alone, so it doesn't complete without it.
FOR_MARK_FIELD = "for_waiting_correction"


class CaseCompleting(Exception):
    """A correction met a case whose completion is running: nothing is written, and the caller asks for a retry."""


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


def today_utc() -> date:
    return datetime.now(timezone.utc).date()


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _birthdate(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def majority_age(jurisdiction: Optional[str] = None) -> Tuple[int, str]:
    by = THRESHOLDS["by_jurisdiction"]
    key = (jurisdiction or "").strip().upper()
    return int(by.get(key, THRESHOLDS["default_age"])), THRESHOLDS["version"]


def _oldest_majority_age() -> int:
    return max([int(THRESHOLDS["default_age"]), *[int(v) for v in THRESHOLDS["by_jurisdiction"].values()]])


def adult_on(born: date, age: int) -> date:
    """The first day the person is ``age``; a 29 February birthday counts
    from 1 March in a common year, as minor_status_from_birthdate does."""
    try:
        return born.replace(year=born.year + age)
    except ValueError:
        return date(born.year + age, 3, 1)


def own_day(profile: Dict[str, Any]) -> Optional[date]:
    """The day the profile's own recorded date makes them an adult; None without a readable date."""
    born = _birthdate(profile.get("birthdate"))
    return adult_on(born, majority_age(profile.get("jurisdiction"))[0]) if born else None


def far_off(case: Dict[str, Any], *, today: Optional[date] = None) -> bool:
    """A scheduled case whose date is outside the notice window: one a correction moved to a later birthday."""
    on = _birthdate(case.get("adult_on"))
    return case.get("status") == SCHEDULED and bool(on) and (on - (today or today_utc())).days > WINDOW_DAYS


def view_for(case: Optional[Dict[str, Any]], *, audience: str, link_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """An allow-listed view per audience. Barn management sees the case;
    a guardian sees only their own choice; the rider sees the dates. A case
    years away is no news to a guardian or the rider: they see none."""
    if case is None or (audience != "management" and far_off(case)):
        return None
    fields = ("id", "student_profile_id", "adult_on", "status", "majority_age", "threshold_version")
    base = {k: case.get(k) for k in fields}
    if audience == "management":
        return {**base, **{k: case.get(k) for k in ("notices", "continuations", "outcome", "history", "completed_at")}}
    if audience == "guardian":
        return {**base, "my_continuation": (case.get("continuations") or {}).get(link_id)}
    return base


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index("student_profile_id", unique=True, name="adt_profile_unique")
    await db[COLLECTION].create_index([("status", 1), ("adult_on", 1)], name="adt_status_due")


async def _ensure_indexed(db) -> None:
    global _indexed
    if not _indexed:
        await ensure_indexes(db)
        _indexed = True


async def _profile(db, pid: str) -> Optional[Dict[str, Any]]:
    return await db[STUDENT_PROFILE_COLLECTION].find_one({"id": pid}, {"_id": 0})


async def rider_user_ids(db, profile: Dict[str, Any]) -> List[str]:
    """Every account that is this rider: the profile's linked user and any
    user carrying the profile id (an issued login), read fresh each time."""
    ids = {profile.get("linked_user_id")} if profile.get("linked_user_id") else set()
    for row in await db.users.find({"student_profile_id": profile["id"]}, {"_id": 0, "id": 1}).to_list(10):
        ids.add(row["id"])
    return sorted(i for i in ids if i)


async def _withheld_for(db, profile: Dict[str, Any]) -> set:
    """Every guardian a protected report withholds from this person's notices, whichever of their profiles it names:
    this one, those of their logins, and those their current rider rows here reach. A failed read raises."""
    from core import barn_age_corrections as rider_ages
    from core import birthdate_corrections
    from core.rider_access import is_live_record
    ids = {profile["id"]}
    logins = await rider_user_ids(db, profile)
    for login in await db.users.find({"id": {"$in": logins}}, {"_id": 0, "id": 1, "student_profile_id": 1}).to_list(10):
        ids.update(await birthdate_corrections.linked_profile_ids(db, login))   # its own student_profile_id too
    for row in await db.riders.find({"student_profile_id": profile["id"], "barn_id": profile.get("barn_id")},
                                    {"_id": 0}).to_list(50):
        if is_live_record(row):
            ids.update(await rider_ages.profile_ids_for_rider(db, row))
    return await birthdate_corrections.withheld_guardians(db, sorted(ids))


async def _active_links(db, profile_id: str) -> List[Dict[str, Any]]:
    return await db[GUARDIAN_LINK_COLLECTION].find(
        {"student_profile_id": profile_id, "status": GUARDIAN_LINK_ACTIVE}, {"_id": 0}).to_list(50)


async def _notify(db, user_id: Optional[str], *, case_id: str, event_type: str, title: str, summary: str,
                  barn_id: Optional[str] = None) -> None:
    """One in-app notice per user, case and event: safe to repeat."""
    if not user_id:
        return
    if await db.notifications.find_one({"user_id": user_id, "event_id": case_id, "event_type": event_type},
                                       {"_id": 1}):
        return
    now = _iso_now()
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    await in_app_notices.insert_one(db, {
        "id": str(uuid.uuid4()), "user_id": user_id, "event_id": case_id, "event_type": event_type,
        "category": "adulthood_transition", "title": title, "summary": summary, "task_id": None,
        "subject_horse_ids": [], "occurred_at": now, "read_at": None, "created_at": now,
        **({"barn_id": barn_id} if barn_id else {}),
    })


async def case_for(db, profile_id: str) -> Optional[Dict[str, Any]]:
    return await db[COLLECTION].find_one({"student_profile_id": profile_id}, {"_id": 0})


async def open_case(db, profile: Dict[str, Any], *, today: Optional[date] = None) -> Optional[Dict[str, Any]]:
    """The case for this profile, created if its adulthood falls within the
    notice window (or has passed) and it is not already adult. None without a
    usable birthdate."""
    today = today or today_utc()
    existing = await case_for(db, profile["id"])
    if existing:
        return existing
    if profile.get("minor_status") == MINOR_STATUS_ADULT:
        return None
    born = _birthdate(profile.get("birthdate"))
    if not born or born > today:
        return None
    age, version = majority_age(profile.get("jurisdiction"))
    on = adult_on(born, age)
    if (on - today).days > WINDOW_DAYS:
        return None
    await _ensure_indexed(db)
    row = {
        "id": f"adt_{uuid.uuid4().hex[:16]}", "student_profile_id": profile["id"], "barn_id": profile.get("barn_id"),
        "majority_age": age, "threshold_version": version, "adult_on": on.isoformat(), "status": SCHEDULED,
        "notices": {}, "continuations": {}, "created_at": _iso_now(),
        "history": [{"action": "opened", "at": _iso_now()}],
    }
    await db[COLLECTION].update_one({"student_profile_id": profile["id"]}, {"$setOnInsert": row}, upsert=True)
    return await case_for(db, profile["id"])


async def _send_due_notice(db, case: Dict[str, Any], *, today: date, waiting: bool = False) -> Optional[int]:
    """At most one notice per sweep: the latest stage that is due and unsent.
    A case opened late skips the stages it missed rather than sending them all.
    ``waiting``: support has recorded them as 18 or over already, and the change waits for another record. The profile's
    own old date is then the latest day it can take effect, so the words say "by" and never that they turn 18 then."""
    on = date.fromisoformat(case["adult_on"])
    left = (on - today).days
    if left <= 0:
        return None
    due = [d for d in NOTICE_DAYS if left <= d]
    if not due:
        return None
    stage = min(due)
    key = f"d{stage}"
    if key in (case.get("notices") or {}):
        return None
    # Before the stage is claimed: a failed read raises, so the next sweep sends it, to everyone who may be told.
    profile = await _profile(db, case["student_profile_id"]) or {"id": case["student_profile_id"]}
    withheld = await _withheld_for(db, profile)
    claimed = await db[COLLECTION].update_one(
        {"id": case["id"], "status": SCHEDULED, f"notices.{key}": {"$exists": False}},
        {"$set": {f"notices.{key}": _iso_now()}})
    if claimed.modified_count != 1:
        return None
    days = f"{left} day" if left == 1 else f"{left} days"
    summary = (f"This rider reaches adulthood on {case['adult_on']}. Guardian access then ends, except billing "
               "or horse care a guardian chooses to continue; the rider can end that at any time.")
    title, on_or_by, then = f"Adulthood in {days}", "On", "then"
    if waiting:
        title, on_or_by, then = f"Guardian access ends in {days}", "By", "by then"
        summary = (f"Guardian access for this rider ends by {case['adult_on']}, except billing or horse care a guardian "
                   "chooses to continue. The rider can end that at any time.")
    event = f"adulthood_notice_{stage}"
    for link in await _active_links(db, case["student_profile_id"]):
        if link.get("guardian_user_id") in withheld:
            continue
        await _notify(db, link.get("guardian_user_id"), case_id=case["id"], event_type=event,
                      title=title, summary=summary)
    from core import in_app_notices
    # The same words whoever was told, so they give nothing away; and no routed copy to a withheld guardian (routing
    # reads the withholding for one profile only).
    with in_app_notices.excluding_guardians(withheld):
        for uid in await rider_user_ids(db, profile):
            await _notify(db, uid, case_id=case["id"], event_type=event,
                          title=f"Your account becomes an adult account in {days}",
                          summary=(f"{on_or_by} {case['adult_on']} your account becomes an adult account. Guardian "
                                   f"access ends {then}, except billing or horse care a guardian chooses to continue. "
                                   "You can end that at any time."))
    return stage


async def continuation_refusal(db, link: Dict[str, Any]) -> Optional[str]:
    """Why this guardian may not continue past adulthood, or None."""
    if link.get("disputed") or link.get("restricted_scopes") or link.get("restricted_workflows"):
        return "This guardian relationship is disputed or restricted, so it cannot continue past adulthood."
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    guardian = await db.users.find_one({"id": link.get("guardian_user_id")}, PRINCIPAL_STATUS_PROJECTION)
    if not principal_is_current(guardian):
        return "This guardian's account is not active, so it cannot continue past adulthood."
    from core.safeguarding import guardian_notice_exceptions
    if link.get("guardian_user_id") in await guardian_notice_exceptions(db, link.get("student_profile_id")):
        return "This guardian relationship cannot continue past adulthood."
    return None


async def set_continuation(db, case: Dict[str, Any], link: Dict[str, Any], *, billing: bool, horse_care: bool,
                           actor_id: str, today: Optional[date] = None) -> Dict[str, Any]:
    today = today or today_utc()
    if case.get("status") != SCHEDULED or date.fromisoformat(case["adult_on"]) <= today:
        raise ContinuationRefused("This rider has reached adulthood; only the rider can change continued access now.")
    reason = await continuation_refusal(db, link)
    if reason:
        raise ContinuationRefused(reason)
    choice = {"billing": bool(billing), "horse_care": bool(horse_care), "guardian_user_id": link["guardian_user_id"],
              "chosen_by": actor_id, "chosen_at": _iso_now()}
    result = await db[COLLECTION].update_one(
        {"id": case["id"], "status": SCHEDULED},
        {"$set": {f"continuations.{link['id']}": choice},
         "$push": {"history": {"action": "continuation_set", "at": choice["chosen_at"], "link_id": link["id"],
                               "billing": choice["billing"], "horse_care": choice["horse_care"]}}})
    if result.matched_count != 1:
        raise ContinuationRefused("This rider has reached adulthood; only the rider can change continued access now.")
    return await case_for(db, case["student_profile_id"])


def _owned_by(user_ids: Iterable[str]) -> Dict[str, Any]:
    ids = [u for u in user_ids if u]
    return {"$or": [{field: {"$in": ids}} for field in OWNER_FIELDS]} if ids else {"id": "__none__"}


async def _pull_horse_guardian(db, rider_ids: List[str], guardian_user_id: Optional[str]) -> None:
    if not rider_ids or not guardian_user_id:
        return
    owned = _owned_by(rider_ids)
    await db.horses.update_many({**owned, "guardian_user_ids": guardian_user_id},
                                {"$pull": {"guardian_user_ids": guardian_user_id}})
    await db.horses.update_many({**owned, "guardian_user_id": guardian_user_id}, {"$set": {"guardian_user_id": None}})


async def _revoke_consents(db, profile_id: str, guardian_user_id: Optional[str], now: str) -> None:
    await db[GUARDIAN_WORKFLOW_CONSENT_COLLECTION].update_many(
        {"student_profile_id": profile_id, "guardian_user_id": guardian_user_id, "status": CONSENT_GRANTED},
        {"$set": {"status": "revoked", "revoked_at": now, "updated_at": now}, "$inc": {"version": 1}})


async def _end_link(db, link: Dict[str, Any], *, reason: str, now: str) -> None:
    await db[GUARDIAN_LINK_COLLECTION].update_one(
        {"id": link["id"], "status": {"$in": [GUARDIAN_LINK_ACTIVE, LINK_CONTINUING]}},
        {"$set": {"status": GUARDIAN_LINK_REVOKED, "revoked_at": now, "revoked_reason": reason, "updated_at": now},
         "$inc": {"version": 1}})
    await _revoke_consents(db, link["student_profile_id"], link.get("guardian_user_id"), now)


async def _claim(db, case_id: str, *, today: date) -> Optional[Dict[str, Any]]:
    """Single-winner claim of a due case, or of one whose earlier completion
    stopped part-way. Returns the claimed document as stored now."""
    stale = (datetime.now(timezone.utc) - timedelta(minutes=COMPLETION_STALE_MINUTES)).isoformat()
    return await db[COLLECTION].find_one_and_update(
        {"id": case_id, "$or": [{"status": SCHEDULED, "adult_on": {"$lte": today.isoformat()}},
                                {"status": COMPLETING, "completing_at": {"$lt": stale}}]},
        {"$set": {"status": COMPLETING, "completing_at": _iso_now()}},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER)


async def _unclaim(db, case: Dict[str, Any]) -> None:
    """Give back a claim this run took and did nothing with."""
    await _put_back(db, case, {"status": COMPLETING, "completing_at": case.get("completing_at")})


async def _put_back(db, case: Dict[str, Any], as_read: Dict[str, Any]) -> None:
    """Schedule a case again that nothing was done with. One brought to today for a waiting correction goes back to the
    date it had, with its notices and the guardians' answers: that day still comes, whether or not the wait ends."""
    back = (case.get(FOR_MARK_FIELD) or {}).get("adult_on")
    await db[COLLECTION].update_one({"id": case["id"], **as_read}, {
        "$set": {"status": SCHEDULED, **({"adult_on": back} if back else {})},
        "$unset": {"completing_at": "", MADE_ADULT_FIELD: "", **({FOR_MARK_FIELD: ""} if back else {})}})


def for_mark(case: Optional[Dict[str, Any]], profile: Dict[str, Any], mark: Dict[str, Any]) -> Dict[str, Any]:
    """FOR_MARK_FIELD's value when this case (None: a new one) is brought to today for this mark."""
    held, own = (case or {}).get(FOR_MARK_FIELD), own_day(profile)
    if held:   # already brought to today once: its own date is the one kept then
        back = held.get("adult_on")
    elif (case or {}).get("status") == SCHEDULED:
        back = case.get("adult_on")
    else:
        back = own.isoformat() if own else None
    return {"since": mark["since"], "adult_on": back}


async def move_case(db, case: Dict[str, Any], on: date, *, reason: str, for_mark: Optional[Dict[str, Any]] = None,
                    session=None) -> bool:
    """Schedule this case again on another date. What it had done goes into its history. Its id is a new one: each
    notice is sent once per case id (_notify), so under the old id the notices nearer the new date would never go. A
    guardian's answer for the old date isn't one for the new: they are asked again."""
    now = _iso_now()
    earlier = {k: case[k] for k in ("id", "adult_on", "status", "notices", "continuations", "outcome", "completed_at")
               if case.get(k)}
    moved = await db[COLLECTION].update_one(
        {"id": case["id"], "status": case["status"]},
        {"$set": {"id": f"adt_{uuid.uuid4().hex[:16]}", "adult_on": on.isoformat(), "status": SCHEDULED, "notices": {},
                  "continuations": {}, **({FOR_MARK_FIELD: for_mark} if for_mark else {})},
         "$unset": {"outcome": "", "completed_at": "", "completing_at": "", MADE_ADULT_FIELD: "",
                    **({} if for_mark else {FOR_MARK_FIELD: ""})},
         "$push": {"history": {"action": "rescheduled", "reason": reason, "at": now, "earlier": earlier}}}, session=session)
    return moved.matched_count == 1


async def case_after_correction(db, profile: Dict[str, Any], *, birthdate: str, band: str, rider_id: str,
                                session) -> Dict[str, Any]:
    """Support corrected this profile's person, in the correction's own transaction (core.barn_age_corrections.
    apply_support). To a minor: the case, open or completed, is scheduled again on the new date, and what a completion
    had set is undone; guardian links it ended stay ended. To adult: the case is only written to, so a completion
    claimed at the same moment and this correction can't both stand. CaseCompleting while a completion runs."""
    case = await db[COLLECTION].find_one({"student_profile_id": profile["id"]}, {"_id": 0}, session=session)
    if not case:
        return {}
    if case.get("status") == COMPLETING:
        raise CaseCompleting()
    if band == MINOR_STATUS_ADULT:
        await db[COLLECTION].update_one({"id": case["id"], "status": case["status"]},
                                        {"$set": {"corrected_at": _iso_now()}}, session=session)
        return {}
    undone = await _undo_completion(db, case, profile, band=band, rider_id=rider_id, session=session) \
        if case.get("status") == COMPLETED else {}
    on = adult_on(_birthdate(birthdate), int(case.get("majority_age") or THRESHOLDS["default_age"]))
    if not await move_case(db, case, on, reason="birthdate_correction", session=session):
        raise CaseCompleting()
    return undone


async def _undo_completion(db, case: Dict[str, Any], profile: Dict[str, Any], *, band: str, rider_id: str,
                           session) -> Dict[str, Any]:
    """What complete() set for someone who turns out to be a minor, put back: the accounts and rider rows it made
    adult, and the contact limits it ended. Each goes to the band the corrected date gives today, or to its own date's
    where it has one. An account it can't put back (its own date says 18 or over, or something else made it adult) is
    left as it is and named, for support. Counts and ids only: no names."""
    pid, outcome, made = case["student_profile_id"], case.get("outcome") or {}, case.get(MADE_ADULT_FIELD)
    ids = {profile.get("linked_user_id")} | {row["id"] for row in await db.users.find(
        {"student_profile_id": pid}, {"_id": 0, "id": 1}, session=session).to_list(10)}
    done: Dict[str, Any] = {"accounts_put_back": [], "accounts_left_adult": [], "rider_ids_put_back": [],
                            "rider_ids_left_adult": [], "contact_limits_put_back": 0}
    for account in await db.users.find(
            {"id": {"$in": sorted(i for i in ids if i)}, "minor_status": MINOR_STATUS_ADULT},
            {"_id": 0, "id": 1, "birthdate": 1, "adult_since": 1}, session=session).to_list(20):
        own = minor_status_from_birthdate(account.get("birthdate"))
        # A completion before this change recorded no accounts: there its own date on the account is the only trace.
        its_doing = account["id"] in (made.get("account_ids") or []) if made is not None \
            else account.get("adult_since") == case["adult_on"]
        if own == MINOR_STATUS_ADULT or not its_doing:
            done["accounts_left_adult"].append(account["id"])
            continue
        back = own if own in (MINOR_STATUS_UNDER_13, MINOR_STATUS_MINOR_13_TO_17) else band
        ops: Dict[str, Any] = {"$set": {"minor_status": back}, "$unset": {"adult_since": ""}}
        if back == MINOR_STATUS_UNDER_13 and own == back:
            ops["$set"][AGE_BASIS_FIELD] = AGE_BASIS_BIRTHDATE
        await db.users.update_one({"id": account["id"]}, ops, session=session)
        done["accounts_put_back"].append(account["id"])
    rows = {*(outcome.get("rider_ids_updated") or []), *((made or {}).get("rider_ids") or [])} - {rider_id}
    for row in await db.riders.find({"id": {"$in": sorted(rows)}, "student_profile_id": pid, "minor_status": MINOR_STATUS_ADULT},
                                    {"_id": 0, "id": 1, "birthdate": 1}, session=session).to_list(20):
        own = minor_status_from_birthdate(row.get("birthdate"))
        if own == MINOR_STATUS_ADULT:
            done["rider_ids_left_adult"].append(row["id"])
            continue
        back = own if own in (MINOR_STATUS_UNDER_13, MINOR_STATUS_MINOR_13_TO_17) else band
        await db.riders.update_one({"id": row["id"]}, {"$set": {
            "minor_status": back, "age": None, "updated_at": _iso_now()}}, session=session)
        done["rider_ids_put_back"].append(row["id"])
    limits = db[RESTRICTIONS]
    for limit in await limits.find(
            {"id": {"$in": outcome.get("ended_restriction_ids") or []}, "student_profile_id": pid,
             "status": ENDED_AT_ADULTHOOD, "ended_reason": LIMITS_ENDED_REASON},
            {"_id": 0, "id": 1, "scope": 1, "adult_user_id": 1}, session=session).to_list(200):
        same = {"student_profile_id": pid, "status": "active", "scope": limit.get("scope"),
                "adult_user_id": limit.get("adult_user_id")}
        if await limits.find_one(same, {"_id": 1}, session=session):
            continue   # a newer limit on the same person stands already
        await limits.update_one({"id": limit["id"]}, {"$set": {"status": "active"},
                                                      "$unset": {"ended_at": "", "ended_reason": ""}}, session=session)
        done["contact_limits_put_back"] += 1
    return done


async def complete(db, case_id: str, *, today: Optional[date] = None) -> Optional[Dict[str, Any]]:
    today = today or today_utc()
    case = await _claim(db, case_id, today=today)
    if case is None:
        return None
    now, pid = _iso_now(), case["student_profile_id"]
    profile = await _profile(db, pid) or {"id": pid}
    # A support correction to 18 or over waits on the profile as a mark (core.barn_age_corrections.WAITS_FIELD): the
    # records are read again here, and the mark's date is the one this completion records, with the band.
    from core import barn_age_corrections as rider_ages
    waits, mark, birthday = rider_ages.WAITS_FIELD, None, False
    if profile.get(waits) is not None:
        state, _records = await rider_ages.waiting_state(db, profile, today=today)
        if state in (rider_ages.READY, rider_ages.BIRTHDAY):
            mark = profile[waits]
            # Their own old date made them 18: everything below is written as on any 18th birthday, plus the mark's date.
            birthday = state == rider_ages.BIRTHDAY or bool(mark.get("birthday"))
            profile = {**profile, "birthdate": mark["for_birthdate"]}
        elif state == rider_ages.WAITS or not await drop_waiting_mark(db, profile):
            await _unclaim(db, case)
            return None
    held = case.get(FOR_MARK_FIELD) or {}
    own = own_day(profile)
    if mark is None and held and normalize_minor_status(profile.get("minor_status")) != MINOR_STATUS_ADULT and \
            (own is None or (own > today and own.isoformat() == held.get("adult_on"))):
        # Due only for a correction that no longer stands (it ended after the step read it): back to its own date, with
        # its notices and the guardians' answers. A date recorded since that gives another day is followed below.
        await _unclaim(db, case)
        return None
    born = _birthdate(profile.get("birthdate"))
    if mark is None and born:
        # A date that can be read and says minor stops it, whatever the case said: the case moves to that date.
        on = adult_on(born, int(case.get("majority_age") or THRESHOLDS["default_age"]))
        if on > today:
            await move_case(db, case, on, reason="profile_date_says_minor")
            return None
    elif mark is None and normalize_minor_status(profile.get("minor_status")) != MINOR_STATUS_ADULT and \
            await rider_ages.a_row_says_minor(db, profile):
        # A profile with no date completes as before, unless the barn's own record of this rider says minor. (One
        # already adult was begun: finish it.)
        await _unclaim(db, case)
        return None
    riders = await rider_user_ids(db, profile)
    # A step run for support's correction alone speaks for its own barn's records: another barn's row that names this
    # profile wasn't read by the check, and isn't written. Nor is a login or row that reads as a minor now: none did
    # when the step wrote its first record, so that is a newer correction, and it stands.
    correction = mark is not None and not birthday
    own_rows = {"barn_id": profile.get("barn_id")} if correction else {}
    left_minor = await rider_ages.logins_that_say_minor(db, riders, (pid, mark["for_birthdate"])) if correction else []
    made_adult = [uid for uid in riders if uid not in left_minor]
    if case.get(MADE_ADULT_FIELD) is None:   # before the first change, so a run after a crash doesn't lose any
        minors = {"minor_status": {"$ne": MINOR_STATUS_ADULT}}
        accounts = await db.users.find({"id": {"$in": riders}, **minors}, {"_id": 0, "id": 1}).to_list(20)
        rows = await db.riders.find({"student_profile_id": pid, **own_rows, **minors}, {"_id": 0, "id": 1}).to_list(20)
        await db[COLLECTION].update_one({"id": case["id"], MADE_ADULT_FIELD: {"$exists": False}}, {"$set": {
            MADE_ADULT_FIELD: {"account_ids": [r["id"] for r in accounts], "rider_ids": [r["id"] for r in rows]}}})
    adult: Dict[str, Any] = {"minor_status": MINOR_STATUS_ADULT, "minor_status_source": "adulthood_transition",
                             "adult_since": case["adult_on"], "updated_at": now}
    if mark is None:
        await db[STUDENT_PROFILE_COLLECTION].update_one({"id": pid}, {"$set": adult})
    elif not await rider_ages.record_waiting_date(db, pid, mark, adult, birthday=birthday):
        await _unclaim(db, case)   # the mark changed since it was read
        return None
    await db[STUDENT_PROFILE_COLLECTION].update_one(
        {"id": pid, "status_history.case_id": {"$ne": case["id"]}},
        {"$push": {"status_history": {"minor_status": MINOR_STATUS_ADULT, "at": now,
                                      "reason": "adulthood_transition", "case_id": case["id"]}}})
    if made_adult:
        await db.users.update_many({"id": {"$in": made_adult}},
                                   {"$set": {"minor_status": MINOR_STATUS_ADULT, "adult_since": case["adult_on"]}})
    settled_riders = await _settle_rider_rows(db, case, profile, today=today, now=now, only=own_rows,
                                              leave_minors=correction)

    continuations = case.get("continuations") or {}
    for link in await _active_links(db, pid):
        choice = continuations.get(link["id"]) or {}
        wants = bool(choice.get("billing") or choice.get("horse_care"))
        if wants and await continuation_refusal(db, link) is None:
            await db[GUARDIAN_LINK_COLLECTION].update_one(
                {"id": link["id"], "status": GUARDIAN_LINK_ACTIVE},
                {"$set": {"status": LINK_CONTINUING, "authority_scopes": [],
                          "continuation": {"billing": bool(choice.get("billing")),
                                           "horse_care": bool(choice.get("horse_care")),
                                           "since": case["adult_on"], "case_id": case["id"]},
                          "updated_at": now},
                 "$inc": {"version": 1}})
            await _revoke_consents(db, pid, link.get("guardian_user_id"), now)
            if not choice.get("horse_care"):
                await _pull_horse_guardian(db, riders, link.get("guardian_user_id"))
        else:
            await _end_link(db, link, reason="minor_reached_18", now=now)
            await _pull_horse_guardian(db, riders, link.get("guardian_user_id"))
            if wants:
                await _notify(db, link.get("guardian_user_id"), case_id=case["id"],
                              event_type="adulthood_continuation_refused",
                              title="Your continued access could not start",
                              summary="Your guardian access ended at the rider's adulthood and could not continue.")
    links = await db[GUARDIAN_LINK_COLLECTION].find({"student_profile_id": pid}, {"_id": 0}).to_list(50)
    # A guardian linked again has an older, ended link too: it must not take what their continuing one keeps.
    horse_care = {link.get("guardian_user_id") for link in links
                  if link.get("status") == LINK_CONTINUING and (link.get("continuation") or {}).get("horse_care")}
    # A retry after a crash between a link's status change and its follow-up
    # writes no longer sees that link as active, so finish them here for every
    # link: both writes are idempotent.
    for link in links:
        if link.get("status") == GUARDIAN_LINK_ACTIVE:
            continue
        await _revoke_consents(db, pid, link.get("guardian_user_id"), now)
        if link.get("guardian_user_id") not in horse_care:
            await _pull_horse_guardian(db, riders, link.get("guardian_user_id"))
    kept = [link["id"] for link in links if link.get("status") == LINK_CONTINUING]
    ended = [link["id"] for link in links if link.get("revoked_reason") == "minor_reached_18"]

    restrictions = await db[RESTRICTIONS].find(
        {"student_profile_id": pid, "status": {"$in": ["active", ENDED_AT_ADULTHOOD]}},
        {"_id": 0, "id": 1, "adult_user_id": 1, "status": 1}).to_list(200)
    await db[RESTRICTIONS].update_many(
        {"student_profile_id": pid, "status": "active"},
        {"$set": {"status": ENDED_AT_ADULTHOOD, "ended_at": now, "ended_reason": LIMITS_ENDED_REASON}})
    names = []
    for row in restrictions:
        person = await db.users.find_one({"id": row["adult_user_id"]}, {"_id": 0, "full_name": 1}) \
            if row.get("adult_user_id") else None
        names.append((person or {}).get("full_name") or ("a contact" if row.get("adult_user_id") else "an organization"))
    for uid in made_adult:
        if restrictions:
            await _notify(db, uid, case_id=case["id"], event_type="adulthood_restrictions_ended",
                          title="Contact limits your guardian set have ended",
                          summary=("These ended when you became an adult: " + ", ".join(names)
                                   + ". You can set your own limit on any of them in your messaging settings."))
        await _notify(db, uid, case_id=case["id"], event_type="adulthood_completed",
                      title="Your account is now an adult account",
                      summary=("Messages no longer copy a guardian. A guardian who chose to continue for billing or "
                               "horse care stays on for that only, and you can end it at any time."))
    for link in links:
        if link["id"] in kept:
            await _notify(db, link.get("guardian_user_id"), case_id=case["id"], event_type="adulthood_completed",
                          title="Your continued access has started",
                          summary="You stay on for the rider's billing and/or horse care until the rider ends it.")

    guardian_ids = [link.get("guardian_user_id") for link in links if link.get("guardian_user_id")]
    rider_rows = [r["id"] for r in await db.riders.find({"student_profile_id": pid}, {"_id": 0, "id": 1}).to_list(20)]
    payer_rows = await db.billing_responsibilities.find(
        {"payer_user_id": {"$in": guardian_ids}, "$or": [{"student_profile_id": pid}, {"rider_id": {"$in": rider_rows}}]},
        {"_id": 0, "id": 1}).to_list(100) if guardian_ids else []
    if payer_rows:
        from core.barn_members import member_ids  # home barn and second-barn memberships, current accounts (call time)
        for manager_id in await member_ids(db, case.get("barn_id") or "primary", ["barn_manager", "admin"]):
            await _notify(db, manager_id, case_id=case["id"], event_type="adulthood_billing_review", barn_id=case.get("barn_id"),
                          title="Review a rider's billing arrangements",
                          summary=(f"A rider reached adulthood. {len(payer_rows)} billing arrangement(s) still name a "
                                   "former guardian as payer; review whether each should continue."))
    outcome = {"kept_link_ids": kept, "ended_link_ids": ended,
               "ended_restriction_ids": [r["id"] for r in restrictions], **settled_riders,
               "billing_responsibility_ids_for_review": [r["id"] for r in payer_rows],
               **({"account_ids_left_minor": left_minor} if left_minor else {})}
    try:  # before the flip, as a retry can't reach anything after it; a transfer waiting on their guardian is theirs now
        from core import hlc_notices
        await hlc_notices.an_age_was_recorded(db, user_ids=riders)
    except Exception:  # noqa: BLE001 - a notice never holds up a rider's adulthood
        logger.exception("transfer notice failed for adulthood case %s", case["id"])
    await db[COLLECTION].update_one(
        {"id": case["id"], "status": COMPLETING},
        {"$set": {"status": COMPLETED, "completed_at": now, "outcome": outcome},
         "$push": {"history": {"action": "completed", "at": now, **outcome}}})
    if mark is not None:   # last: until the step is done the mark is what brings it back
        await rider_ages.clear_mark(db, pid, mark)
    return outcome


def _age_on(born: date, today: date) -> int:
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


async def _settle_rider_rows(db, case: Dict[str, Any], profile: Dict[str, Any], *, today: date,
                             now: str, source: str = "adulthood_transition",
                             rider_ids: Optional[List[str]] = None,
                             only: Optional[Dict[str, Any]] = None,
                             leave_minors: bool = False) -> Dict[str, List[str]]:
    """The rider rows for this person stop saying minor. Their minor_status
    becomes adult, and a typed age recorded while they were a minor is
    replaced by the age the profile's birthdate gives today (unset if it
    cannot be read), because with no birthdate on the row a typed age under
    18 keeps the rider hidden from account links (rider_access.
    adult_on_every_record). A row's own birthdate decides over a typed age and
    is never changed: a row whose birthdate still says minor is left as it is
    and listed for staff review. Each row changed is audited (``source`` names
    the caller: the transition, or scripts/repair_adult_rider_rows.py for
    riders who came of age before this; it passes ``rider_ids`` so only the
    rows it listed are written). ``leave_minors``: a current row that reads as a
    minor is left and listed too (complete() says when). Safe to repeat."""
    from core import audit
    born = _birthdate(profile.get("birthdate"))
    age_now = _age_on(born, today) if born else None
    updated: List[str] = []
    conflicts: List[str] = []
    left: List[str] = []
    from core import barn_age_corrections as rider_ages
    from core.rider_access import is_live_record
    query: Dict[str, Any] = {"student_profile_id": case["student_profile_id"], **(only or {})}
    if rider_ids is not None:
        query["id"] = {"$in": list(rider_ids)}
    for rider in await db.riders.find(query, {"_id": 0}).to_list(20):
        own = rider.get("birthdate")
        if own and minor_status_from_birthdate(own, as_of=today) != MINOR_STATUS_ADULT:
            conflicts.append(rider["id"])
        if leave_minors and is_live_record(rider) and rider_ages.is_minor(rider_ages.band_now(rider)):
            left.append(rider["id"])
            continue
        if rider["id"] in conflicts:
            continue
        change: Dict[str, Any] = {"$set": {}}
        if rider.get("minor_status") != MINOR_STATUS_ADULT:
            change["$set"]["minor_status"] = MINOR_STATUS_ADULT
        typed = rider.get("age")
        if not own and typed is not None and not _typed_adult(typed):
            if age_now is not None and age_now >= 18:
                change["$set"]["age"] = age_now
            else:
                change["$unset"] = {"age": ""}
        if not change["$set"] and "$unset" not in change:
            continue
        change["$set"]["updated_at"] = now
        await db.riders.update_one({"id": rider["id"]}, change)
        updated.append(rider["id"])
        after = {"minor_status": MINOR_STATUS_ADULT, "age": change["$set"].get("age", None if "$unset" in change else typed)}
        await audit.record(action="identity.adulthood.rider_row_updated", actor_email="(system)", actor_role="(system)",
                           barn_id=rider.get("barn_id") or case.get("barn_id"), resource_type="rider",
                           resource_id=rider["id"], metadata={
                               "case_id": case.get("id"), "student_profile_id": case["student_profile_id"], "source": source,
                               "before": {"minor_status": rider.get("minor_status"), "age": typed}, "after": after})
    return {"rider_ids_updated": updated, "rider_ids_birthdate_conflict": conflicts,
            **({"rider_ids_left_minor": left} if left else {})}


def _typed_adult(value: Any) -> bool:
    try:
        return int(value) >= 18
    except (TypeError, ValueError):
        return False


async def end_continuation(db, link: Dict[str, Any]) -> None:
    """The adult rider ends a guardian's continued access."""
    now = _iso_now()
    profile = await _profile(db, link["student_profile_id"]) or {"id": link["student_profile_id"]}
    await _pull_horse_guardian(db, await rider_user_ids(db, profile), link.get("guardian_user_id"))
    await _end_link(db, link, reason=CONTINUATION_ENDED, now=now)
    case = await case_for(db, link["student_profile_id"])
    await _notify(db, link.get("guardian_user_id"), case_id=(case or {}).get("id") or link["id"],
                  event_type="adulthood_continuation_ended", title="Your continued access has ended",
                  summary="The rider has ended your access for billing and horse care.")


async def case_in_progress(db, profile_id: Optional[str]) -> bool:
    """True when a case owns this profile's links (scheduled or completing)."""
    if not profile_id:
        return False
    return bool(await db[COLLECTION].find_one({"student_profile_id": profile_id,
                                               "status": {"$in": [SCHEDULED, COMPLETING]}}, {"_id": 1}))


async def drop_waiting_mark(db, profile: Dict[str, Any]) -> bool:
    """Remove a support correction's waiting mark that no longer stands, only as it was read: one a newer correction
    wrote meanwhile stays (the lead's reviewer on #1512, notes). An audit row says why the move never finished."""
    from core import audit, barn_age_corrections
    field = barn_age_corrections.WAITS_FIELD
    try:
        why = await barn_age_corrections.why_ended(db, profile)
    except Exception:
        logger.exception("why the wait on profile %s ended could not be read", profile.get("id"))
        why = "unread"
    result = await db[STUDENT_PROFILE_COLLECTION].update_one({"id": profile["id"], field: profile.get(field)},
                                                             {"$unset": {field: ""}})
    if not getattr(result, "modified_count", 0):
        return False
    mark = profile.get(field) if isinstance(profile.get(field), dict) else {}
    await audit.record(action="identity.adulthood.wait_ended", actor_email="(system)", actor_role="(system)",
                       barn_id=profile.get("barn_id"), resource_type="student_profile", resource_id=profile["id"],
                       metadata={"rider_id": mark.get("rider_id"), "since": mark.get("since"), "because": why})
    return True


async def _tell_wait_ended(db, profile: Dict[str, Any], since: str) -> None:
    """The guardians told "guardian access hasn't changed yet" are told when it does: each whose link ended at
    adulthood since the correction (the lead's reviewer on #1512, notes). Read from the links, so a completion that
    stopped part-way and ran again still tells them; each is told once per case. One who continues is told by
    complete() itself. A guardian a protected report withholds is left out, as the correction's own notice left them
    (the sixth round, F3); if that can't be read, nobody is told."""
    pid = profile["id"]
    withheld = await _withheld_for(db, profile)
    links = await db[GUARDIAN_LINK_COLLECTION].find({"student_profile_id": pid}, {"_id": 0}).to_list(50)
    still = {link.get("guardian_user_id") for link in links if link.get("status") in (GUARDIAN_LINK_ACTIVE, LINK_CONTINUING)}
    ended = {link.get("guardian_user_id") for link in links
             if link.get("revoked_reason") == "minor_reached_18" and str(link.get("revoked_at") or "") >= since}
    case = await case_for(db, pid) or {}
    name = (profile.get("display_name") or profile.get("full_name") or "Your rider").strip()
    for guardian_id in sorted(g for g in ended - still - withheld if g):
        await _notify(db, guardian_id, case_id=case.get("id") or pid, event_type="adulthood_wait_ended",
                      barn_id=profile.get("barn_id"), title=f"{name}'s guardian access has ended",
                      summary=(f"{name} is now recorded as 18 or over, so your guardian access has ended, as it does "
                               "at 18."))


async def _sweep_waiting(db, counts: Dict[str, int], *, today: date) -> None:
    """Support corrections to 18 or over that wait (core.barn_age_corrections.WAITS_FIELD), found by the mark: the
    profile still holds the old date. Each is done once every record agrees; a mark that no longer stands is dropped
    and the profile left as it is."""
    from core import barn_age_corrections as rider_ages
    from core import birthdate_corrections
    field = rider_ages.WAITS_FIELD
    for profile in await db[STUDENT_PROFILE_COLLECTION].find({field: {"$exists": True}}, {"_id": 0}).to_list(2000):
        try:
            state, _records = await rider_ages.waiting_state(db, profile, today=today)
            if state == rider_ages.ENDED:
                await drop_waiting_mark(db, profile)
            if state not in (rider_ages.READY, rider_ages.BIRTHDAY):
                case = await case_for(db, profile["id"]) or {}
                stale = (datetime.now(timezone.utc) - timedelta(minutes=COMPLETION_STALE_MINUTES)).isoformat()
                if case.get(FOR_MARK_FIELD) and case.get("status") == SCHEDULED:
                    await _put_back(db, case, {"status": SCHEDULED, FOR_MARK_FIELD: case[FOR_MARK_FIELD]})
                elif case.get(FOR_MARK_FIELD) and case.get("status") == COMPLETING and \
                        str(case.get("completing_at") or "") < stale:
                    # A step that claimed it and stopped before its first record: nothing was written (the date is
                    # what makes the state READY), so it goes back rather than refuse every correction meanwhile.
                    await _put_back(db, case, {"status": COMPLETING, "completing_at": case.get("completing_at")})
                continue
            row = await birthdate_corrections.come_of_age_one(db, profile["id"], today=today)
            if not birthdate_corrections.step_done(row):
                continue
            counts["completed"] += 1
            try:
                await _tell_wait_ended(db, profile, str(profile[field]["since"]))
            except Exception:   # the step is done; only its notice failed (round 5, 5)
                logger.exception("Adulthood transition: the wait-ended notice for %s failed", profile.get("id"))
        except Exception:
            counts["failed"] += 1
            logger.exception("Adulthood transition: waiting profile %s failed", profile.get("id"))


async def sweep(db, *, today: Optional[date] = None) -> Dict[str, int]:
    """Open cases inside the window, send due notices, complete due cases,
    and retry completions that stopped part-way."""
    counts = {"opened": 0, "notices": 0, "completed": 0, "failed": 0}
    if not enabled():
        return counts
    await _ensure_indexed(db)
    today = today or today_utc()
    await _sweep_waiting(db, counts, today=today)
    latest_birthdate = adult_on(today, -_oldest_majority_age()) + timedelta(days=WINDOW_DAYS)
    profiles = await db[STUDENT_PROFILE_COLLECTION].find(
        {"birthdate": {"$exists": True, "$ne": None, "$lte": latest_birthdate.isoformat()},
         "minor_status": {"$ne": MINOR_STATUS_ADULT}},
        {"_id": 0}).to_list(2000)
    case_ids: List[str] = []
    from core.barn_age_corrections import WAITS_FIELD
    for profile in profiles:
        try:
            # One whose correction waits too: the wait never delays the birthday its own old date gives.
            waiting = profile.get(WAITS_FIELD) is not None
            had = await case_for(db, profile["id"])
            case = await open_case(db, profile, today=today)
            if not case:
                continue
            counts["opened"] += 0 if had else 1
            if case.get("status") == SCHEDULED and await _send_due_notice(db, case, today=today, waiting=waiting):
                counts["notices"] += 1
            case_ids.append(case["id"])
        except Exception:
            counts["failed"] += 1
            logger.exception("Adulthood transition: profile %s failed", profile.get("id"))
    # Cases due or stuck whatever their profile now says (an edited birthdate or
    # a status set by hand must not leave a scheduled case holding its links).
    due = await db[COLLECTION].find(
        {"$or": [{"status": COMPLETING}, {"status": SCHEDULED, "adult_on": {"$lte": today.isoformat()}}]},
        {"_id": 0, "id": 1}).to_list(500)
    for case_id in dict.fromkeys(case_ids + [row["id"] for row in due]):
        try:
            case = await db[COLLECTION].find_one({"id": case_id}, {"_id": 0, "student_profile_id": 1}) or {}
            if await db[STUDENT_PROFILE_COLLECTION].find_one({"id": case.get("student_profile_id"),
                                                              WAITS_FIELD: {"$exists": True}}, {"_id": 1}):
                continue   # _sweep_waiting finishes a waiting profile's case, on the day it may
            if await complete(db, case_id, today=today) is not None:
                counts["completed"] += 1
        except Exception:
            counts["failed"] += 1
            logger.exception("Adulthood transition: case %s failed to complete", case_id)
    return counts
