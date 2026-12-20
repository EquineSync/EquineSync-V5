"""Correcting a recorded date of birth (lead, 9 Nov 2026 19:58Z), behind IDENTITY_FEATURES=birthdate_required.

With the switch on every account records its own date once (core.signup_birthdate; POST /me/birthdate never
replaces one), so a mistyped year needs a way back. The lead's rules:

- EquineSync's platform admins only (super_admin, platform_admin, support_admin: support is who the app names for a
  wrong date), on a privileged session with a fresh step-up; no barn or self-service route;
- a reason is required and audited with the old date, the new date and who changed it: a required intent row is
  written before the change (core.audit.required_action), so no correction happens unaudited;
- moving someone from under 18 to 18 or over also needs a written evidence note (the safeguarding direction), judged
  from the age the app actually reads for them, not only the stored band;
- the account holder is told, and so is every guardian who may be told about them.

Refused: your own account; an ended account; another platform account unless you are a super_admin; and an account
whose age a barn record holds (that record is corrected from the rider's record, by the barn).

Who is told follows the app's own rules (lead's rule within founder C47): while the minor-sender policy is in effect
the holder's notice goes through the one in-app writer (core.in_app_notices), which routes a minor's notice to their
guardians by the C47 rules; otherwise the holder is told and each guardian who stands (link current, account current,
not withheld by an open protected report, HLF-115) gets their own notice.
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core.minor_safety import (AGE_BASIS_BIRTHDATE, AGE_BASIS_FIELD, MINOR_STATUS_ADULT, MINOR_STATUS_UNDER_13,
                               MINOR_STATUS_UNKNOWN, STUDENT_PROFILE_COLLECTION, minor_status_for_student,
                               minor_status_from_birthdate, normalize_minor_status)

logger = logging.getLogger(__name__)

SUPPORT = "EquineSync support (support@equine-sync.com)"
AUDIT_ACTION = "account.birthdate_corrected"
CORRECTION_ROLES = ("super_admin", "platform_admin", "support_admin")
MIN_REASON = 10
MIN_EVIDENCE = 10
MAX_TEXT = 500            # the audit store keeps 500 characters of a metadata string (core.audit)
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# The date support's rider-record route (POST .../riders/{id}) set on a rider row and its profile. While the record still
# holds that date it is support's own entry, not the barn's, so this route may correct the account behind it (the
# lead's review of #1512: otherwise the account route's 409 is a dead end). A barn's later correction changes the date,
# and the record is the barn's again.
SUPPORT_SET_FIELD = "birthdate_set_by_support"
_ENDED = {"deleted", "disabled", "suspended"}


def _clean(text: Optional[str]) -> str:
    return " ".join(str(text or "").split())


def refuse_target(caller: Dict[str, Any], target: Optional[Dict[str, Any]]) -> None:
    """Accounts this route never corrects."""
    if not target or target.get("deleted_at") or target.get("disabled") or \
            str(target.get("account_status") or "active").strip().lower() in _ENDED:
        raise HTTPException(404, "Account not found")
    if str(target.get("id")) == str(caller.get("id")):
        raise HTTPException(403, "Another member of EquineSync support corrects your own date of birth.")
    if target.get("platform_role") and caller.get("platform_role") != "super_admin":
        raise HTTPException(403, "Only a super admin corrects a platform account's date of birth.")


def support_entry(record: Optional[Dict[str, Any]]) -> bool:
    """A rider row or profile whose date is the one support's rider-record route set (and no age of another kind)."""
    if not record or record.get("age") is not None:
        return False
    marked = str(record.get(SUPPORT_SET_FIELD) or "").strip()
    return bool(marked) and str(record.get("birthdate") or "").strip()[:10] == marked


async def refuse_linked_caller(db, caller: Dict[str, Any], profile_ids: List[str]) -> None:
    """Support never corrects the age of someone it is linked to (the lead's review of #1512): refused when the caller
    has any guardian link to these profiles, or is named on one of them (the person themself)."""
    from core.minor_communication import _STUDENT_USER_FIELDS
    from core.minor_safety import GUARDIAN_LINK_COLLECTION
    uid = str(caller.get("id") or "")
    if not uid or not profile_ids:
        return
    if await db[GUARDIAN_LINK_COLLECTION].find_one({"student_profile_id": {"$in": profile_ids}, "guardian_user_id": uid},
                                                   {"_id": 1}):
        raise HTTPException(403, "Another member of EquineSync support corrects the age of someone you are a guardian of.")
    email = str(caller.get("email") or "").strip().lower()
    if email and await db.invites.find_one({"email": email, "role": "parent", "status": "pending",
                                            "intended_student_profile_ids": {"$in": profile_ids}}, {"_id": 1}):
        # A pending guardian invite (routes/student_guardians.py, GUARDIAN_INVITE_ROLE): about to be their guardian.
        raise HTTPException(403, "Another member of EquineSync support corrects the age of someone you are a guardian of.")
    own = await db.users.find_one({"id": uid}, {"_id": 0, "student_profile_id": 1}) or {}
    if str(own.get("student_profile_id") or caller.get("student_profile_id") or "") in profile_ids or \
            await db[STUDENT_PROFILE_COLLECTION].find_one(
                {"id": {"$in": profile_ids}, "$or": [{field: uid} for field in _STUDENT_USER_FIELDS]}, {"_id": 1}):
        raise HTTPException(403, "Another member of EquineSync support corrects your own date of birth.")


async def _age_from_a_correction(db, profile: Dict[str, Any]) -> bool:
    """A profile with no date whose "adult" a support correction wrote (come_of_age, directly or through the adulthood
    case it opened): support's own entry, not the barn's, so support may correct it again."""
    if not profile or str(profile.get("birthdate") or "").strip():
        return False
    source = profile.get("minor_status_source")
    if source == "birthdate_correction":
        return True
    if source == "adulthood_transition":
        from core import adulthood
        case = await adulthood.case_for(db, str(profile.get("id") or ""))
        return any(h.get("reason") == "birthdate_correction" for h in (case or {}).get("history") or [])
    return False


async def barn_record_holds_age(db, target: Dict[str, Any]) -> bool:
    """Any barn record naming this account that holds an age: its own student profile, every profile or rider row
    naming it, and the profile each such rider row links (every record the age readers read, as
    minor_communication.no_age_on_file does). Such a record speaks for the person's age, so correcting the account
    alone would leave the readers disagreeing."""
    from core.minor_communication import _RIDER_USER_FIELDS, _STUDENT_USER_FIELDS, _holds_age
    uid = str(target.get("id") or "")
    match = [{field: uid} for field in _STUDENT_USER_FIELDS]
    if target.get("student_profile_id"):
        match.append({"id": str(target["student_profile_id"])})
    # A profile with support's waiting mark is support's open entry: its own date is the one being corrected.
    from core.barn_age_corrections import mark_stands
    for profile in await db[STUDENT_PROFILE_COLLECTION].find({"$or": match}, {"_id": 0}).to_list(50):
        if _holds_age(profile) and not support_entry(profile) and not await _age_from_a_correction(db, profile) \
                and not await mark_stands(db, profile):
            return True
    for rider in await db.riders.find({"$or": [{field: uid} for field in _RIDER_USER_FIELDS]}, {"_id": 0}).to_list(50):
        linked = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": str(rider["student_profile_id"])}, {"_id": 0}) \
            if rider.get("student_profile_id") else None
        from_correction = bool(linked) and await _age_from_a_correction(db, linked)
        # A rider row whose only age is the "adult" the adulthood transition settled onto it after a correction
        # (no date or age of its own, its profile support's own entry) is support's too.
        settled = (from_correction and not str(rider.get("birthdate") or "").strip() and rider.get("age") is None
                   and normalize_minor_status(rider.get("minor_status")) in (MINOR_STATUS_ADULT, MINOR_STATUS_UNKNOWN))
        if _holds_age(rider) and not settled and not support_entry(rider):
            return True
        if _holds_age(linked) and not from_correction and not support_entry(linked) and not await mark_stands(db, linked):
            return True
    return False


def plan(target: Dict[str, Any], *, birthdate: str, reason: str, evidence_note: Optional[str]) -> Dict[str, Any]:
    """What a correction would change, or the refusal (422/409) in words that say what is missing."""
    raw = str(birthdate or "").strip()
    new_status = minor_status_from_birthdate(raw) if _DATE.match(raw) else MINOR_STATUS_UNKNOWN
    if new_status == MINOR_STATUS_UNKNOWN:
        raise HTTPException(422, "Enter a valid date of birth as YYYY-MM-DD.")
    reason = _clean(reason)
    if len(reason) < MIN_REASON:
        raise HTTPException(422, "Say why the date is being corrected.")
    old_birthdate = str(target.get("birthdate") or "").strip() or None
    if old_birthdate and old_birthdate[:10] == raw:
        raise HTTPException(409, "That is already the date on record.")
    # The safeguarding direction is judged from the age the app reads for them (a minor date wins over a stale
    # "adult" band), not the stored band alone.
    old_effective = minor_status_for_student(target)
    to_adult = old_effective != MINOR_STATUS_ADULT and new_status == MINOR_STATUS_ADULT
    evidence = _clean(evidence_note)
    if to_adult and len(evidence) < MIN_EVIDENCE:
        raise HTTPException(422, "Moving someone from under 18 to 18 or over needs a written note of the evidence seen.")
    return {"old_birthdate": old_birthdate, "old_status": normalize_minor_status(target.get("minor_status")),
            "old_effective_status": old_effective, "birthdate": raw, "minor_status": new_status, "reason": reason,
            "evidence_note": evidence or None, "to_adult": to_adult}


def changed_fields(target: Dict[str, Any], change: Dict[str, Any]) -> List[str]:
    """The names of the account's fields this correction changes, for the audit row's before and after references
    (FF-43-R004); the values themselves stay in its metadata. The fields are those ``apply`` writes: the date, the
    band, and the age basis, set from the date for under 13 and removed otherwise."""
    basis = AGE_BASIS_BIRTHDATE if change["minor_status"] == MINOR_STATUS_UNDER_13 else None
    after = {"birthdate": change["birthdate"], "minor_status": change["minor_status"], AGE_BASIS_FIELD: basis}
    return [field for field, value in after.items() if target.get(field) != value]


def _write(target: Dict[str, Any], change: Dict[str, Any]) -> tuple:
    """The account's update: its filter (the date and band that were read) and its operations."""
    update: Dict[str, Any] = {"birthdate": change["birthdate"], "minor_status": change["minor_status"]}
    ops: Dict[str, Any] = {"$set": update}
    if change["minor_status"] == MINOR_STATUS_UNDER_13:
        update[AGE_BASIS_FIELD] = AGE_BASIS_BIRTHDATE
    else:
        ops["$unset"] = {AGE_BASIS_FIELD: ""}
    query = {"id": target["id"], "birthdate": target.get("birthdate"), "minor_status": target.get("minor_status")}
    return query, ops


async def apply(db, target: Dict[str, Any], change: Dict[str, Any]) -> bool:
    """Write the new date only if the account still holds the date and band that were read (no lost update)."""
    query, ops = _write(target, change)
    result = await db.users.update_one(query, ops)
    return result.matched_count == 1


# --- The correction record (FF-43-R004 PR 3e; core/corrections.py) ---------------------------------------------------
# With IDENTITY_FEATURES=audit_context and correction_record_birthdate both on, a correction writes its record: the
# account's update and the record are stored in one transaction, or neither is, and both required_action rows name the
# record under the action id it carries. The coming-of-age step still runs after it, as before: it reads the stored
# date, and a linked profile it can't finish leaves the correction standing, with the outcome uncertain (the lead's
# review of #1512). The record keeps field names only; the old and new date stay in the audit rows' metadata. Either
# switch off: nothing here runs, and the route writes as before.

RECORD_KIND = "birthdate"
NOT_SAVED = {"code": "birthdate_correction_not_saved",
             "message": "The date of birth correction wasn't saved. Try again."}
UNCONFIRMED = {"code": "birthdate_correction_unconfirmed",
               "message": "The date of birth correction may have been saved. Check the account's date before you "
                          "save it again."}


def records_on() -> bool:
    """Whether a correction writes its record: the kind's switch and audit_context both on."""
    from core import corrections as records
    return records.kind_enabled(RECORD_KIND)


def record_plan(user: Dict[str, Any], target: Dict[str, Any], change: Dict[str, Any], fields: List[str],
                authority: Dict[str, Any]) -> Dict[str, Any]:
    """With the switches on (the caller checks records_on): the record of this correction, built and checked before
    anything is written. It names the account's fields this correction changes (changed_fields), the reason, who acted
    and their authority. A blank ``barn_id`` is no barn, as the app reads an account's (core/barn_joining.py). One
    that can't be completed raises core.corrections.CorrectionRecordInvalid (503), with nothing written."""
    from core import corrections as records
    barn = target.get("barn_id")
    if isinstance(barn, str) and not barn.strip():
        barn = None
    return records.build(kind=RECORD_KIND, target={"resource_type": "user", "id": target["id"], "barn_id": barn},
                         fields=fields, before=None, after=None, reason={"text": change["reason"]}, user=user,
                         authority=authority, audit_action_id=uuid.uuid4().hex)


class _Changed(Exception):
    """The guarded update matched nothing: the account changed after it was read."""


async def apply_with_record(db, target: Dict[str, Any], change: Dict[str, Any], record: Dict[str, Any]) -> bool:
    """apply, and the correction's record, in one transaction: both or neither. False when the account changed after
    it was read (nothing written). A store error is raised unchanged, for not_stored to settle."""
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern

    from core import corrections as records
    query, ops = _write(target, change)

    async def execute(session):
        result = await db.users.update_one(query, ops, session=session)
        if result.matched_count != 1:
            raise _Changed()
        await records.write(db, record, session=session)

    try:
        async with await db.client.start_session() as session:
            await session.with_transaction(execute, read_concern=ReadConcern("snapshot"),
                                           write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except _Changed:
        return False
    return True


def not_stored(act, error: Exception):
    """A store error from a date of birth correction's transaction, settled and worded as core.corrections.not_stored
    says: failed and "wasn't saved", or, when the commit's answer was lost, uncertain and "may have been saved"."""
    from core import corrections as records
    return records.not_stored(act, error, not_saved=NOT_SAVED, unconfirmed=UNCONFIRMED,
                              what="date of birth correction", log=logger)


async def linked_profile_ids(db, target: Dict[str, Any]) -> List[str]:
    """The student profiles linked to this account (the fields minor routing reads, and rider rows)."""
    from core.minor_communication import _RIDER_USER_FIELDS, _STUDENT_USER_FIELDS
    uid = str(target.get("id") or "")
    match = [{field: uid} for field in _STUDENT_USER_FIELDS]
    if target.get("student_profile_id"):
        match.append({"id": str(target["student_profile_id"])})
    profile_ids = [str(p["id"]) for p in await db[STUDENT_PROFILE_COLLECTION].find({"$or": match}, {"_id": 0, "id": 1}).to_list(20)]
    for rider in await db.riders.find({"$or": [{field: uid} for field in _RIDER_USER_FIELDS]},
                                      {"_id": 0, "student_profile_id": 1}).to_list(20):
        if rider.get("student_profile_id") and str(rider["student_profile_id"]) not in profile_ids:
            profile_ids.append(str(rider["student_profile_id"]))
    return profile_ids


async def come_of_age(db, target: Dict[str, Any], *, today=None) -> List[Dict[str, Any]]:
    """A correction that moves someone to 18 or over does what their 18th birthday would (lead, 9 Nov 2026): for each
    student profile linked to the account, the adulthood transition (core.adulthood, IDENTITY_FEATURES=
    adulthood_transition) completes now, using the profile's case if one is open (so a guardian's choice to continue
    for billing or horse care is honoured) or a case opened today; with that switch off, the profile reads adult and
    the app's own release ends its guardians' active links (core.minor_safety.release_adult_guardian_links), as it
    does for anyone who turns 18. Returns what each did."""
    from core import minor_safety
    today = today or minor_safety._today_utc()
    done: List[Dict[str, Any]] = []
    try:
        profile_ids = await linked_profile_ids(db, target)
    except Exception as exc:   # noted (uncertain) like a profile's failure; the notices still go out
        logger.exception("linked profiles for %s could not be read after a birthdate correction", target.get("id"))
        return [{"student_profile_id": None, "error": type(exc).__name__}]
    done += await come_of_age_profiles(db, profile_ids, today=today)
    return [row for row in done if row]


async def come_of_age_profiles(db, profile_ids: List[str], *, today=None,
                               expect_birthdate: Optional[str] = None) -> List[Dict[str, Any]]:
    """come_of_age for these profiles (also support's rider-record route, for the profile it corrects).
    expect_birthdate: the date the caller's correction left waiting. A profile waiting for another date since (a newer
    correction landed between the write and this step) is left as that newer correction set it (CodeRabbit on #1512)."""
    from core import minor_safety
    today = today or minor_safety._today_utc()
    done: List[Dict[str, Any]] = []
    for profile_id in profile_ids:
        try:
            done.append(await come_of_age_one(db, profile_id, today=today, expect_birthdate=expect_birthdate))
        except Exception as exc:   # one profile never stops the others; the outcome names it (uncertain)
            logger.exception("adulthood for profile %s after a birthdate correction did not complete", profile_id)
            done.append({"student_profile_id": profile_id, "error": type(exc).__name__})
    return [row for row in done if row]


WAITS_SKIP, REPLACED = "waits_for_records", "birthdate_changed_meanwhile"
WAIT_ENDED, DATE_SAYS_MINOR, ROW_SAYS_MINOR = "wait_ended", "profile_date_says_minor", "rider_record_says_minor"


async def come_of_age_one(db, profile_id: str, *, today, expect_birthdate: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The step for one profile: support's two routes and adulthood.sweep all run it here. A profile waiting for a
    support correction (barn_age_corrections.WAITS_FIELD) is finished on that correction's date, whoever asks, once
    every other record agrees; otherwise it stays as it is and the row says so. A profile whose own date can be read
    and says minor is left alone: its guardian access doesn't end because an account's date changed."""
    from core import adulthood, minor_safety
    from core import barn_age_corrections as rider_ages
    profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": profile_id}, {"_id": 0})
    if not profile:
        return None

    def skipped(why: str, **more: Any) -> Dict[str, Any]:
        return {"student_profile_id": profile_id, "skipped": why, **more}

    mark, birthday, lifted = None, False, []
    if profile.get(rider_ages.WAITS_FIELD) is not None:
        state, records = await rider_ages.waiting_state(db, profile, today=today)
        if state == rider_ages.WAITS:
            return skipped(WAITS_SKIP, waits_for=records)
        if state in (rider_ages.READY, rider_ages.BIRTHDAY):
            mark = profile[rider_ages.WAITS_FIELD]
            birthday = state == rider_ages.BIRTHDAY or bool(mark.get("birthday"))
        elif not await adulthood.drop_waiting_mark(db, profile) or expect_birthdate is not None:
            return skipped(REPLACED)
        else:
            return skipped(WAIT_ENDED)   # the correction no longer speaks for this profile: it is left as it is
    if expect_birthdate is not None and (mark or {}).get("for_birthdate") != expect_birthdate:
        return skipped(REPLACED)
    own = minor_status_from_birthdate(profile.get("birthdate"), as_of=today)
    if mark is None and own not in (MINOR_STATUS_ADULT, MINOR_STATUS_UNKNOWN):
        return skipped(DATE_SAYS_MINOR)
    if mark is None and own == MINOR_STATUS_UNKNOWN and \
            normalize_minor_status(profile.get("minor_status")) != MINOR_STATUS_ADULT and \
            await rider_ages.a_row_says_minor(db, profile):
        return skipped(ROW_SAYS_MINOR)   # no date of its own to say otherwise
    # The guardians whose link this step itself ends are told so (the lead's reviewer on #1512): read before and after.
    standing = await _active_guardian_ids(db, profile_id)
    case = await adulthood.case_for(db, profile_id) if adulthood.enabled() else None
    if (case or {}).get("status") == adulthood.COMPLETED and mark is not None:
        now_ = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": profile_id}, {"_id": 0}) or {}
        if now_.get(rider_ages.WAITS_FIELD) is None and minor_status_for_student(now_, as_of=today) == MINOR_STATUS_ADULT:
            # Another run finished this step after this one read the profile: never open the case again. The links
            # it ended at 18 since the mark count as released here, so their guardians aren't told "hasn't changed".
            from core.minor_safety import GUARDIAN_LINK_COLLECTION
            ended = await db[GUARDIAN_LINK_COLLECTION].find(
                {"student_profile_id": profile_id, "revoked_reason": "minor_reached_18",
                 "revoked_at": {"$gte": str(mark["since"])}}, {"_id": 0, "guardian_user_id": 1}).to_list(50)
            gone = {str(link["guardian_user_id"]) for link in ended if link.get("guardian_user_id")}
            return {"student_profile_id": profile_id, "adulthood_case_id": case["id"],
                    "outcome": case.get("outcome") or adulthood.COMPLETED,
                    RELEASED_KEY: sorted((standing | gone) - await _active_guardian_ids(db, profile_id))}
    done_already = (case or {}).get("status") == adulthood.COMPLETED and mark is not None \
        and minor_status_for_student(profile, as_of=today) == MINOR_STATUS_ADULT
    if adulthood.enabled() and not done_already:
        stamp = datetime.now(timezone.utc).isoformat()
        # On the birthday of the profile's own old date the case is due that day, as any other; for a correction alone
        # it is brought to today and goes back to its own date if the correction doesn't finish it.
        day = adulthood.own_day({**profile, "birthdate": mark["over"]["birthdate"]}) if birthday else today
        held = adulthood.for_mark(case, profile, mark) if mark is not None and not birthday else None
        if case is None:
            await adulthood._ensure_indexed(db)
            age, version = adulthood.majority_age(profile.get("jurisdiction"))
            row = {"id": f"adt_{uuid.uuid4().hex[:16]}", "student_profile_id": profile_id, "barn_id": profile.get("barn_id"),
                   "majority_age": age, "threshold_version": version, "adult_on": day.isoformat(),
                   "status": adulthood.SCHEDULED, "notices": {}, "continuations": {}, "created_at": stamp,
                   "history": [{"action": "opened", "at": stamp, "reason": "birthdate_correction"}],
                   **({adulthood.FOR_MARK_FIELD: held} if held else {})}
            await db[adulthood.COLLECTION].update_one({"student_profile_id": profile_id}, {"$setOnInsert": row}, upsert=True)
            case = await adulthood.case_for(db, profile_id)
        elif case.get("status") == adulthood.SCHEDULED:
            await db[adulthood.COLLECTION].update_one(
                {"id": case["id"], "status": adulthood.SCHEDULED},
                {"$set": {"adult_on": day.isoformat(), **({adulthood.FOR_MARK_FIELD: held} if held else {})},
                 **({} if held else {"$unset": {adulthood.FOR_MARK_FIELD: ""}}),
                 "$push": {"history": {"action": "brought_forward", "reason": "birthdate_correction", "at": stamp}}})
        elif case.get("status") == adulthood.COMPLETED and mark is not None:
            # Completed once, and the profile reads a minor since: only a case scheduled again can be completed.
            await adulthood.move_case(db, case, day, reason="birthdate_correction", for_mark=held)
            case = await adulthood.case_for(db, profile_id)
        outcome = await adulthood.complete(db, case["id"], today=today) if case else None
        if outcome is None and mark is not None:
            now_ = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": profile_id}, {"_id": 0}) or {}
            left = now_.get(rider_ages.WAITS_FIELD)
            if minor_status_for_student(now_, as_of=today) != MINOR_STATUS_ADULT and \
                    (left.get("since") if isinstance(left, dict) else None) != mark["since"]:
                return skipped(REPLACED)   # a newer correction wrote its own mark, or none, meanwhile
        # None: another run holds the case ("completing") and the sweep finishes it, or a record changed meanwhile.
        return {"student_profile_id": profile_id, "adulthood_case_id": (case or {}).get("id"),
                "outcome": outcome if outcome is not None else "already_completing",
                RELEASED_KEY: sorted(standing - await _active_guardian_ids(db, profile_id))}
    adult = {"minor_status": MINOR_STATUS_ADULT, "minor_status_source": "birthdate_correction",
             "updated_at": datetime.now(timezone.utc).isoformat()}
    if mark is None:
        await db[STUDENT_PROFILE_COLLECTION].update_one({"id": profile_id}, {"$set": adult})
    else:
        if not await rider_ages.record_waiting_date(db, profile_id, mark, adult, birthday=birthday):
            return skipped(REPLACED)
        lifted = await rider_ages.lift_agreeing_accounts(db, profile, mark)
        profile = {**profile, "birthdate": mark["for_birthdate"]}
    revoked = await minor_safety.release_adult_guardian_links(db, {**profile, "minor_status": MINOR_STATUS_ADULT})
    if mark is not None:
        await rider_ages.clear_mark(db, profile_id, mark)   # last: until then the mark brings the step back
    return {"student_profile_id": profile_id, "guardian_links_ended": revoked,
            **({"accounts_updated": lifted} if lifted else {}),
            RELEASED_KEY: sorted(standing - await _active_guardian_ids(db, profile_id))}


def step_done(row: Optional[Dict[str, Any]]) -> bool:
    """Whether a step's row says the profile is recorded as 18 or over: not skipped, failed or held by another run."""
    return bool(row) and not row.get("skipped") and not row.get("error") and row.get("outcome") != "already_completing"


def step_answer(rows: List[Dict[str, Any]]) -> Optional[str]:
    """The account route's one word for the profiles its correction reached: "waiting" while any isn't recorded as 18 or
    over (its records don't agree, or the step failed and will be tried again), else "replaced" when a newer correction
    took the place of one, else "done". None when there
    were none, or the only ones left are a minor's by their own date or their barn's record, or their correction no
    longer stands: this route doesn't change those."""
    rows = [row for row in rows if row.get("skipped") not in (WAIT_ENDED, DATE_SAYS_MINOR, ROW_SAYS_MINOR)]
    if any(not step_done(row) and row.get("skipped") != REPLACED for row in rows):
        return "waiting"
    return None if not rows else "replaced" if any(row.get("skipped") == REPLACED for row in rows) else "done"


_KIND_WORDS = (("account", "the rider's login"), ("student_profile", "another student profile"),
               ("rider", "another rider record"))


def waiting_words(records: Any) -> Optional[str]:
    """What a waiting change waits for, for support: kinds only, no ids or names. records: waiting_state's."""
    if not records:
        return None
    if not isinstance(records, list):
        return "This change is waiting because the rider's other records couldn't be read."
    kinds = {record.get("kind") for record in records}
    from core import signup_birthdate
    stuck = "account" in kinds and not signup_birthdate.enabled()   # the account route answers 404 then
    return ("This change is waiting. Still recorded as under 18: "
            + ", ".join(words for kind, words in _KIND_WORDS if kind in kinds) + "."
            + (" That login's date of birth can't be corrected here yet." if stuck else ""))


def what_waits(rows: List[Dict[str, Any]]) -> Any:
    """The records every waiting row in these steps waits for, for waiting_words."""
    found = [row.get("waits_for") for row in rows if row.get("skipped") == WAITS_SKIP]
    unread = [records for records in found if not isinstance(records, list)]
    return unread[0] if unread else [record for records in found for record in records]


INVITE_AGAIN = ("What ended for a guardian when this rider was recorded as 18 or over isn't restored: their guardian access, "
                "the consents they gave, and their entry on the rider's horses. The barn must invite the guardian again and, "
                "once they accept, link them to this rider. Through that link they see the horses this rider owns again; "
                "their consents must be given again.")
LIMITS_BACK = ("Contact limits a guardian had set for this rider are in force again. Only a guardian linked to this rider can "
               "lift one, so until the barn has invited and linked a guardian, nobody can.")


async def guardians_to_invite_again(db, change: Dict[str, Any]) -> Optional[int]:
    """After a correction from adult back to a minor: how many of the profile's guardian links had ended at adulthood
    (or were left for billing or horse care only) and stay so. None when the correction was not that, or they can't be
    read: the correction stands either way."""
    from core import adulthood
    from core.minor_safety import GUARDIAN_LINK_COLLECTION
    profile = change.get("profile") or {}
    if not profile.get("corrected") or change["minor_status"] == MINOR_STATUS_ADULT \
            or profile.get("old_minor_status") != MINOR_STATUS_ADULT:
        return None
    try:
        return await db[GUARDIAN_LINK_COLLECTION].count_documents(
            {"student_profile_id": profile["id"], "$or": [{"revoked_reason": "minor_reached_18"},
                                                          {"status": adulthood.LINK_CONTINUING}]})
    except Exception:
        logger.exception("ended guardian links of %s not read after a correction to a minor", profile.get("id"))
        return None


# The guardians a coming-of-age step released (user ids). Routes take it out of the row before noting or returning it.
RELEASED_KEY = "guardians_released"


def released_by(rows: List[Dict[str, Any]]) -> set:
    """Every guardian the steps in these rows released, and the rows without that key (for the audit and response)."""
    return {g for row in rows for g in (row.get(RELEASED_KEY) or [])}


def without_released(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{k: v for k, v in row.items() if k != RELEASED_KEY} for row in rows]


async def _active_guardian_ids(db, profile_id: str) -> set:
    from core.minor_safety import GUARDIAN_LINK_ACTIVE, GUARDIAN_LINK_COLLECTION
    links = await db[GUARDIAN_LINK_COLLECTION].find({"student_profile_id": profile_id, "status": GUARDIAN_LINK_ACTIVE},
                                                    {"_id": 0, "guardian_user_id": 1}).to_list(200)
    return {str(link["guardian_user_id"]) for link in links if link.get("guardian_user_id")}


def join_guardian_reads(first: List[str], second: List[str], released: set) -> List[str]:
    """The lead's reviewer on #1512: the guardians read just after the write are told only while they still stand at the
    second read, or when this correction's own coming-of-age step released them (they are told their access ends). A
    link revoked between the reads is never told. Those found only by the second read are told too."""
    keep = [g for g in first if g in second or g in released]
    return list(dict.fromkeys([*keep, *[g for g in second if g not in first]]))


async def guardians_who_may_be_told(db, target: Dict[str, Any]) -> List[str]:
    """The guardians who stand for the student profiles linked to this account (the fields minor routing reads),
    each checked as minor routing checks them: an active link (a link the C48/HLF-115 rule withholds, for an open or
    withholding protected report about that guardian, is left out), a current guardian account
    (without_terminated_principals), and the link itself standing in full (not restricted, disputed, suspended or
    expired: care_item_instructions.guardian_stands_for_minor). Profiles are read directly, because a correction
    reaches only accounts whose age no barn record holds, and minor routing then stands in for the profile."""
    return await guardians_for_profile_ids(db, await linked_profile_ids(db, target), exclude=str(target.get("id") or ""))


async def withheld_guardians(db, profile_ids: List[str]) -> set:
    """Every guardian withheld for ANY of these profiles (an open protected report, HLF-115). One person's profiles, so
    one withheld set. A failed read raises."""
    from core.safeguarding import guardian_notice_exceptions
    withheld: set = set()
    for profile_id in profile_ids:
        withheld |= set(await guardian_notice_exceptions(db, profile_id))
    return withheld


async def guardians_for_profile_ids(db, profile_ids: List[str], *, exclude: str = "") -> List[str]:
    """The guardians who stand for these student profiles, each checked as guardians_who_may_be_told checks them (also
    used by core/barn_age_corrections for a rider record). The profiles are one person's, so a guardian withheld for ANY
    of them (an open protected report, HLF-115) is told through none: checked per profile, a guardian withheld for one
    could be told through another (CodeRabbit on #1504). A failed withholding read raises, so nobody is told."""
    from core.care_item_instructions import guardian_stands_for_minor
    from core.minor_communication import without_terminated_principals
    from core.minor_safety import GUARDIAN_LINK_ACTIVE, GUARDIAN_LINK_COLLECTION
    uid = exclude
    out: List[str] = []
    withheld = await withheld_guardians(db, profile_ids)
    for profile_id in profile_ids:
        links = await db[GUARDIAN_LINK_COLLECTION].find(
            {"student_profile_id": profile_id, "status": GUARDIAN_LINK_ACTIVE}, {"_id": 0, "guardian_user_id": 1}).to_list(50)
        candidates = sorted({str(l["guardian_user_id"]) for l in links if l.get("guardian_user_id")} - {uid})
        for guardian_id in await without_terminated_principals(db, candidates):
            if guardian_id in withheld or guardian_id in out:
                continue
            if await guardian_stands_for_minor(db, guardian_id, {"student_profile_id": profile_id}):
                out.append(guardian_id)
    return out


async def tell(db, target: Dict[str, Any], change: Dict[str, Any], *, guardians_before: List[str],
               released: Optional[set] = None, replaced: bool = False) -> int:
    """The holder's notice, then one for each guardian who may be told (checked before and after the change). While the
    minor-sender policy (C47) is in effect the holder's row goes through the one in-app writer, which routes a minor's
    notice by C47; each checked guardian still gets their own row (an adult told about their ward, so C47 is kept),
    unless the writer already copied them. Returns how many rows reached someone; a held one is audited."""
    from core import in_app_notices
    from core.minor_sender_policy import in_effect
    now = datetime.now(timezone.utc).isoformat()
    name = (target.get("full_name") or "this account").strip()

    def row(user_id: str, title: str, summary: str) -> Dict[str, Any]:
        return {"id": uuid.uuid4().hex, "user_id": user_id, "event_id": f"birthdate_correction:{target['id']}",
                "event_type": AUDIT_ACTION, "category": "account", "title": title, "summary": summary,
                "task_id": None, "subject_horse_ids": [], "occurred_at": now, "created_at": now, "read_at": None}

    async def send(doc: Dict[str, Any], routed: bool):
        try:
            return await in_app_notices.insert_one(db, doc, already_routed=routed)
        except Exception:
            logger.exception("birthdate correction notice for %s was not written", doc["user_id"])
            return None

    holder = row(str(target["id"]), "Your date of birth was corrected",
                 f"EquineSync support corrected the date of birth on your account to {change['birthdate']}. "
                 f"If this is wrong, contact {SUPPORT}.")
    c47 = in_effect()
    told, held, guardians_told = 0, [], 0
    from core import audit
    withheld_pre: set = set()
    if c47:
        # The writer routes through one profile and checks withholding for that one alone; the account's profiles are
        # one person's, so every guardian withheld for ANY of them is read first and left out before any copy is
        # written (the lead's and CodeRabbit's reviews of #1512). If that read fails, nothing is sent: fail closed.
        try:
            withheld_pre = await withheld_guardians(db, await linked_profile_ids(db, target))
        except Exception:
            logger.exception("withholding for %s not read before a birthdate correction notice", target.get("id"))
            await audit.record(action=f"{AUDIT_ACTION}.notice_held", resource_type="user", resource_id=str(target["id"]),
                               outcome="held", metadata={
                                   "held_for": [str(target["id"])], "guardians_told": 0,
                                   "reason": "the guardian withholding could not be read, so nobody was told"})
            return 0
    with in_app_notices.excluding_guardians(withheld_pre):
        result = await send(holder, not c47)
    if result is not None:
        state = in_app_notices.outcome(result)
        if state == in_app_notices.HELD:
            held.append(holder["user_id"])     # C47: a minor with no guardian it may copy; nobody got the holder's row
        elif state is None:
            told += 1                          # the holder's own row was written
    copied = set()
    if c47 and result is not None:
        rows = await db.notifications.find({"guardian_copy_for": holder["user_id"],
                                            "id": {"$regex": "^" + re.escape(holder["id"]) + ":guardian:"}},
                                           {"_id": 0, "user_id": 1}).to_list(50)
        copied = {str(r["user_id"]) for r in rows}
        told += len(copied)
        guardians_told += len(copied)
    second_read = True
    try:
        after = await guardians_who_may_be_told(db, {**target, **change})
    except Exception:   # the correction is committed: tell those read just after the write, as the rider route does (N5)
        logger.exception("guardians of %s not read again after a birthdate correction", target.get("id"))
        after, second_read = [], False
    # Those read before the change are checked again for withholding now (CodeRabbit on #1512): a protected report
    # opened during the correction withholds them. If that read fails, no guardian is told (fail closed) and it is
    # recorded for support.
    unchecked = False
    try:
        withheld_now = await withheld_guardians(db, await linked_profile_ids(db, {**target, **change}))
        joined = join_guardian_reads(guardians_before, after, released or set()) if second_read \
            else list(dict.fromkeys(guardians_before))
        recipients = [g for g in joined if g not in withheld_now]
    except Exception:
        logger.exception("withholding for %s not read again after a birthdate correction", target.get("id"))
        recipients, unchecked = [], True
    for guardian_id in recipients:
        if guardian_id in copied:
            continue
        from core import adulthood
        ended = ""
        if change.get("to_adult") and guardian_id in (released or set()):
            # Only a guardian whose link this correction's own step ended is told it did (the lead's reviewer on #1512:
            # S2, with B1): a step that failed, or met a case another run holds or already finished, ended nobody's.
            ended = f" {name} is now recorded as 18 or over, so your guardian access ends as it does at 18"
            ended += (", unless you chose to continue for billing or horse care." if adulthood.enabled() else ".")
        elif change.get("to_adult") and not replaced:   # replaced: the newer correction tells them about access
            ended = " Guardian access hasn't changed yet."
        if await send(row(guardian_id, f"{name}'s date of birth was corrected",
                          f"EquineSync support corrected the date of birth on {name}'s account to "
                          f"{change['birthdate']}.{ended} If this is wrong, contact {SUPPORT}."), True) is not None:
            told += 1
            guardians_told += 1
    if unchecked:
        await audit.record(action=f"{AUDIT_ACTION}.notice_held", resource_type="user", resource_id=str(target["id"]),
                           outcome="held", metadata={
                               "held_for": [], "guardians_told": guardians_told,
                               "reason": "the guardian withholding could not be read again, so no guardian was told"})
    if held:
        # Lead, 9 Nov 2026: support can see that the person was not told, and why.
        await audit.record(action=f"{AUDIT_ACTION}.notice_held", resource_type="user", resource_id=str(target["id"]),
                           outcome="held", metadata={
                               "held_for": held, "guardians_told": guardians_told,
                               "reason": ("C47: the account holder is a minor and the in-app writer found no guardian it "
                                          "may copy, so the holder's own notice reached nobody")})
    return told
