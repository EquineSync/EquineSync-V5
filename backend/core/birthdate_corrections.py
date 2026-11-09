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


async def barn_record_holds_age(db, target: Dict[str, Any]) -> bool:
    """A barn record (the account's student profile, or a profile or rider row naming it) that holds an age: that
    record speaks for the person's age, so correcting the account alone would change nothing anyone reads."""
    from core.minor_communication import _holds_age, _recorded_student_for_user
    if target.get("student_profile_id"):
        own = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": str(target["student_profile_id"])}, {"_id": 0})
        if _holds_age(own):
            return True
    recorded = await _recorded_student_for_user(db, barn_id=str(target.get("barn_id") or ""), user_id=str(target.get("id")))
    return _holds_age(recorded)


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


async def apply(db, target: Dict[str, Any], change: Dict[str, Any]) -> bool:
    """Write the new date only if the account still holds the date and band that were read (no lost update)."""
    update: Dict[str, Any] = {"birthdate": change["birthdate"], "minor_status": change["minor_status"]}
    ops: Dict[str, Any] = {"$set": update}
    if change["minor_status"] == MINOR_STATUS_UNDER_13:
        update[AGE_BASIS_FIELD] = AGE_BASIS_BIRTHDATE
    else:
        ops["$unset"] = {AGE_BASIS_FIELD: ""}
    query = {"id": target["id"], "birthdate": target.get("birthdate"), "minor_status": target.get("minor_status")}
    result = await db.users.update_one(query, ops)
    return result.matched_count == 1


async def guardians_who_may_be_told(db, target: Dict[str, Any]) -> List[str]:
    """The guardians who stand for the student profiles linked to this account (the fields minor routing reads),
    each checked as minor routing checks them: an active link (a link the C48/HLF-115 rule withholds, for an open or
    withholding protected report about that guardian, is left out), a current guardian account
    (without_terminated_principals), and the link itself standing in full (not restricted, disputed, suspended or
    expired: care_item_instructions.guardian_stands_for_minor). Profiles are read directly, because a correction
    reaches only accounts whose age no barn record holds, and minor routing then stands in for the profile."""
    from core.care_item_instructions import guardian_stands_for_minor
    from core.minor_communication import _RIDER_USER_FIELDS, _STUDENT_USER_FIELDS, without_terminated_principals
    from core.minor_safety import GUARDIAN_LINK_ACTIVE, GUARDIAN_LINK_COLLECTION
    from core.safeguarding import guardian_notice_exceptions
    uid = str(target.get("id") or "")
    match = [{field: uid} for field in _STUDENT_USER_FIELDS]
    if target.get("student_profile_id"):
        match.append({"id": str(target["student_profile_id"])})
    profile_ids = [str(p["id"]) for p in await db[STUDENT_PROFILE_COLLECTION].find({"$or": match}, {"_id": 0, "id": 1}).to_list(20)]
    for rider in await db.riders.find({"$or": [{field: uid} for field in _RIDER_USER_FIELDS]},
                                      {"_id": 0, "student_profile_id": 1}).to_list(20):
        if rider.get("student_profile_id") and str(rider["student_profile_id"]) not in profile_ids:
            profile_ids.append(str(rider["student_profile_id"]))
    out: List[str] = []
    for profile_id in profile_ids:
        links = await db[GUARDIAN_LINK_COLLECTION].find(
            {"student_profile_id": profile_id, "status": GUARDIAN_LINK_ACTIVE}, {"_id": 0, "guardian_user_id": 1}).to_list(50)
        candidates = sorted({str(l["guardian_user_id"]) for l in links if l.get("guardian_user_id")} - {uid})
        withheld = await guardian_notice_exceptions(db, profile_id)
        for guardian_id in await without_terminated_principals(db, candidates):
            if guardian_id in withheld or guardian_id in out:
                continue
            if await guardian_stands_for_minor(db, guardian_id, {"student_profile_id": profile_id}):
                out.append(guardian_id)
    return out


async def tell(db, target: Dict[str, Any], change: Dict[str, Any], *, guardians_before: List[str]) -> int:
    """One account notice each, per recipient (one failure never stops the others; each is logged)."""
    from core import in_app_notices
    from core.minor_sender_policy import in_effect
    now = datetime.now(timezone.utc).isoformat()
    name = (target.get("full_name") or "this account").strip()

    def row(user_id: str, title: str, summary: str) -> Dict[str, Any]:
        return {"id": uuid.uuid4().hex, "user_id": user_id, "event_id": f"birthdate_correction:{target['id']}",
                "event_type": AUDIT_ACTION, "category": "account", "title": title, "summary": summary,
                "task_id": None, "subject_horse_ids": [], "occurred_at": now, "created_at": now, "read_at": None}

    holder = row(str(target["id"]), "Your date of birth was corrected",
                 f"EquineSync support corrected the date of birth on your account to {change['birthdate']}. "
                 f"If this is wrong, contact {SUPPORT}.")
    sends: List[tuple] = []
    if in_effect():
        sends.append((holder, False))         # C47 routes a minor's notice to their guardians, by its own rules
    else:
        sends.append((holder, True))
        after = await guardians_who_may_be_told(db, {**target, **change})
        for guardian_id in dict.fromkeys([*guardians_before, *after]):
            sends.append((row(guardian_id, f"{name}'s date of birth was corrected",
                              f"EquineSync support corrected the date of birth on {name}'s account to "
                              f"{change['birthdate']}. If this is wrong, contact {SUPPORT}."), True))
    told = 0
    for doc, routed in sends:
        try:
            await in_app_notices.insert_one(db, doc, already_routed=routed)
            told += 1
        except Exception:
            logger.exception("birthdate correction notice for %s was not written", doc["user_id"])
    return told
