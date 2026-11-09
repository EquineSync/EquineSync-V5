"""Correcting a recorded date of birth (lead, 9 Nov 2026 19:58Z), behind IDENTITY_FEATURES=birthdate_required.

With the switch on every account records its own date once (core.signup_birthdate; POST /me/birthdate never
replaces one), so a mistyped year needs a way back. The lead's rules:

- platform admins only, on a privileged session with a fresh step-up; no barn or self-service route;
- a reason is required and audited with the old date, the new date and who changed it (a required audit row: if it
  cannot be written the change is put back and refused);
- moving someone from under 18 to 18 or over also needs a written evidence note (the safeguarding direction);
- the account holder is told, and so is every guardian whose link to them stands.

Only the account's own date is corrected here (users.birthdate, users.minor_status from it); a barn record that
speaks for a rider's age is corrected from the rider's record, as before.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core.minor_safety import (AGE_BASIS_BIRTHDATE, AGE_BASIS_FIELD, GUARDIAN_LINK_ACTIVE, GUARDIAN_LINK_COLLECTION,
                               MINOR_STATUS_ADULT, MINOR_STATUS_UNDER_13, MINOR_STATUS_UNKNOWN,
                               STUDENT_PROFILE_COLLECTION, minor_status_from_birthdate, normalize_minor_status)

SUPPORT = "EquineSync support (support@equine-sync.com)"
AUDIT_ACTION = "account.birthdate_corrected"
MIN_REASON = 10
MIN_EVIDENCE = 10


def _clean(text: Optional[str]) -> str:
    return " ".join(str(text or "").split())


def plan(target: Dict[str, Any], *, birthdate: str, reason: str, evidence_note: Optional[str]) -> Dict[str, Any]:
    """What a correction would change, or the refusal (422/409) in words that say what is missing."""
    new_status = minor_status_from_birthdate(birthdate)
    if new_status == MINOR_STATUS_UNKNOWN:
        raise HTTPException(422, "Enter a valid date of birth.")
    reason = _clean(reason)
    if len(reason) < MIN_REASON:
        raise HTTPException(422, "Say why the date is being corrected.")
    old_birthdate = str(target.get("birthdate") or "").strip() or None
    old_status = normalize_minor_status(target.get("minor_status"))
    if old_birthdate == str(birthdate).strip()[:10]:
        raise HTTPException(409, "That is already the date on record.")
    # The safeguarding direction: someone recorded (or treated) as under 18 becomes an adult, reached directly.
    to_adult = old_status != MINOR_STATUS_ADULT and new_status == MINOR_STATUS_ADULT
    evidence = _clean(evidence_note)
    if to_adult and len(evidence) < MIN_EVIDENCE:
        raise HTTPException(422, "Moving someone from under 18 to 18 or over needs a written note of the evidence seen.")
    return {"old_birthdate": old_birthdate, "old_status": old_status, "birthdate": str(birthdate).strip()[:10],
            "minor_status": new_status, "reason": reason, "evidence_note": evidence or None, "to_adult": to_adult}


async def guardian_ids(db, user: Dict[str, Any]) -> List[str]:
    """Guardians whose link stands to a student profile this account is linked to (the fields minor routing reads)."""
    from core.minor_communication import _RIDER_USER_FIELDS, _STUDENT_USER_FIELDS
    uid = str(user.get("id") or "")
    match = [{field: uid} for field in _STUDENT_USER_FIELDS]
    if user.get("student_profile_id"):
        match.append({"id": str(user["student_profile_id"])})
    profile_ids = {str(p["id"]) for p in await db[STUDENT_PROFILE_COLLECTION].find({"$or": match}, {"_id": 0, "id": 1}).to_list(20)}
    for rider in await db.riders.find({"$or": [{field: uid} for field in _RIDER_USER_FIELDS]},
                                      {"_id": 0, "student_profile_id": 1}).to_list(20):
        if rider.get("student_profile_id"):
            profile_ids.add(str(rider["student_profile_id"]))
    if not profile_ids:
        return []
    links = await db[GUARDIAN_LINK_COLLECTION].find(
        {"student_profile_id": {"$in": sorted(profile_ids)}, "status": GUARDIAN_LINK_ACTIVE},
        {"_id": 0, "guardian_user_id": 1}).to_list(50)
    return sorted({str(link["guardian_user_id"]) for link in links if link.get("guardian_user_id")} - {uid})


async def apply(db, target: Dict[str, Any], change: Dict[str, Any]) -> bool:
    """Write the new date only if the account still holds the date and band that were read (no lost update)."""
    update: Dict[str, Any] = {"birthdate": change["birthdate"], "minor_status": change["minor_status"]}
    unset: Dict[str, Any] = {}
    if change["minor_status"] == MINOR_STATUS_UNDER_13:
        update[AGE_BASIS_FIELD] = AGE_BASIS_BIRTHDATE
    else:
        unset[AGE_BASIS_FIELD] = ""
    query = {"id": target["id"], "birthdate": target.get("birthdate"), "minor_status": target.get("minor_status")}
    result = await db.users.update_one(query, {"$set": update, **({"$unset": unset} if unset else {})})
    return result.matched_count == 1


async def put_back(db, target: Dict[str, Any], change: Dict[str, Any]) -> None:
    """Undo a correction whose audit row could not be written (only if nothing changed it since)."""
    restore = {"birthdate": target.get("birthdate"), "minor_status": target.get("minor_status")}
    basis = target.get(AGE_BASIS_FIELD)
    ops: Dict[str, Any] = {"$set": {**restore, **({AGE_BASIS_FIELD: basis} if basis is not None else {})}}
    if basis is None:
        ops["$unset"] = {AGE_BASIS_FIELD: ""}
    await db.users.update_one({"id": target["id"], "birthdate": change["birthdate"], "minor_status": change["minor_status"]},
                              ops)


async def tell(db, target: Dict[str, Any], change: Dict[str, Any]) -> int:
    """The account holder and each standing guardian get one account notice. Written as given (already routed): the
    lead's rule names both, whatever the messaging switches say."""
    from core import in_app_notices
    now = datetime.now(timezone.utc).isoformat()
    name = (target.get("full_name") or "this account").strip()
    rows = [(str(target["id"]), "Your date of birth was corrected",
             f"EquineSync support corrected the date of birth on your account to {change['birthdate']}. "
             f"If this is wrong, contact {SUPPORT}.")]
    for guardian_id in await guardian_ids(db, target):
        rows.append((guardian_id, f"{name}'s date of birth was corrected",
                     f"EquineSync support corrected the date of birth on {name}'s account to {change['birthdate']}. "
                     f"If this is wrong, contact {SUPPORT}."))
    for user_id, title, summary in rows:
        await in_app_notices.insert_one(db, {
            "id": uuid.uuid4().hex, "user_id": user_id, "event_id": f"birthdate_correction:{target['id']}",
            "event_type": "account.birthdate_corrected", "category": "account", "title": title, "summary": summary,
            "task_id": None, "subject_horse_ids": [], "occurred_at": now, "created_at": now, "read_at": None,
        }, already_routed=True)
    return len(rows)
