"""Riders with no age on file, and recording one (founder C47 readiness, 3 Nov 2026).

A rider account the recipient rules classify as unknown age is treated as a
possible minor (FF-04-R008): messages to it go through a guardian or are held,
and with C47 in effect it reads only messages that name it. The rider is asked
at sign-in (``POST /me/birthdate``); this lets the people who know the age
record it too:

- barn management and trainers (``rider_access.RIDER_MANAGE_ROLES``, judged by
  the role they hold in the barn now) for the barn's rider accounts;
- a guardian with an active link, for that student.

The age is written where the classifier reads it
(core.minor_communication._student_for_user): the linked student profile, else
the linked rider row, else the account. Only a missing age is filled; a recorded
one is never replaced here (the rider record's own editor corrects it). A rider
row is left to its own route (``PUT /riders/{id}/age``), which keeps that
record's editor proof and its paying-account rule; the list names that route.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from core.minor_safety import (GUARDIAN_LINK_ACTIVE, GUARDIAN_LINK_COLLECTION, MINOR_STATUS_UNKNOWN,
                               STUDENT_PROFILE_COLLECTION, minor_status_for_student, minor_status_from_birthdate)

KIND_ACCOUNT = "account"
KIND_STUDENT_PROFILE = "student_profile"
KIND_RIDER = "rider"
ALREADY_RECORDED = "An age is already on file for this rider. Correct it from the rider's record."
_ENDED = {"deleted", "disabled", "suspended"}


def _missing(row: Optional[Dict[str, Any]]) -> bool:
    status = str((row or {}).get("minor_status") or "").strip().lower()
    return not (row or {}).get("birthdate") and status in ("", MINOR_STATUS_UNKNOWN) and (row or {}).get("age") is None


async def _target(db, user_row: Dict[str, Any]) -> Tuple[str, str]:
    """Where this account's age belongs: (kind, id). The order follows _student_for_user."""
    from core.minor_communication import _RIDER_USER_FIELDS, _STUDENT_USER_FIELDS
    uid = str(user_row.get("id") or "")
    if user_row.get("student_profile_id"):
        if await db[STUDENT_PROFILE_COLLECTION].find_one({"id": str(user_row["student_profile_id"])}, {"_id": 0, "id": 1}):
            return KIND_STUDENT_PROFILE, str(user_row["student_profile_id"])
    for field in _STUDENT_USER_FIELDS:
        row = await db[STUDENT_PROFILE_COLLECTION].find_one({field: uid}, {"_id": 0, "id": 1})
        if row:
            return KIND_STUDENT_PROFILE, str(row["id"])
    for field in _RIDER_USER_FIELDS:
        row = await db.riders.find_one({field: uid}, {"_id": 0, "id": 1, "student_profile_id": 1})
        if row:
            if row.get("student_profile_id") and await db[STUDENT_PROFILE_COLLECTION].find_one(
                    {"id": str(row["student_profile_id"])}, {"_id": 0, "id": 1}):
                return KIND_STUDENT_PROFILE, str(row["student_profile_id"])
            return KIND_RIDER, str(row["id"])
    return KIND_ACCOUNT, uid


async def _barn_rider_ids(db, barn_id: str) -> List[str]:
    ids = set()
    async for row in db.users.find({"role": "rider", "barn_id": barn_id},
                                   {"_id": 0, "id": 1, "account_status": 1, "deleted_at": 1}):
        if not row.get("deleted_at") and str(row.get("account_status") or "active").lower() not in _ENDED:
            ids.add(str(row["id"]))
    async for row in db.account_memberships.find({"role": "rider", "barn_id": barn_id, "membership_status": "active"},
                                                 {"_id": 0, "user_id": 1}):
        if row.get("user_id"):
            ids.add(str(row["user_id"]))
    return sorted(ids)


async def _is_barn_rider(db, barn_id: str, user_id: str) -> bool:
    return user_id in await _barn_rider_ids(db, barn_id)


async def _manages_riders(db, barn_id: Optional[str], user: Dict[str, Any]) -> bool:
    from core import rider_access
    from core.minor_sender_policy import role_here
    return (await role_here(db, barn_id, user)) in rider_access.RIDER_MANAGE_ROLES


async def _guardian_profile_ids(db, user_id: str) -> List[str]:
    rows = await db[GUARDIAN_LINK_COLLECTION].find(
        {"guardian_user_id": user_id, "status": GUARDIAN_LINK_ACTIVE}, {"_id": 0, "student_profile_id": 1}).to_list(100)
    return sorted({str(r["student_profile_id"]) for r in rows if r.get("student_profile_id")})


async def ages_to_record(db, barn_id: Optional[str], user: Dict[str, Any]) -> Dict[str, Any]:
    """What this viewer is asked to record: the barn's rider accounts with no age (management and trainers),
    and the students they are guardian of with no age. Names only, no dates."""
    from core.minor_communication import resolve_minor_recipients
    items: List[Dict[str, Any]] = []
    seen = set()
    if barn_id and await _manages_riders(db, barn_id, user):
        rider_ids = await _barn_rider_ids(db, barn_id)
        for start in range(0, len(rider_ids), 100):
            for item in await resolve_minor_recipients(db, barn_id=barn_id, user_ids=rider_ids[start:start + 100]):
                if str(item.get("minor_status") or "") != MINOR_STATUS_UNKNOWN:
                    continue
                row = await db.users.find_one({"id": item["user_id"]}, {"_id": 0})
                if not row:
                    continue
                kind, target_id = await _target(db, row)
                if (kind, target_id) in seen:
                    continue
                seen.add((kind, target_id))
                items.append({"kind": kind, "target_id": target_id, "user_id": row["id"],
                              "name": row.get("full_name") or "Rider", "relation": "rider",
                              "has_guardian": bool(item.get("guardian_user_ids"))})
    for profile_id in await _guardian_profile_ids(db, str(user.get("id") or "")):
        profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": profile_id}, {"_id": 0})
        if not profile or minor_status_for_student(profile) != MINOR_STATUS_UNKNOWN or not _missing(profile):
            continue
        if (KIND_STUDENT_PROFILE, profile_id) in seen:
            continue
        seen.add((KIND_STUDENT_PROFILE, profile_id))
        items.append({"kind": KIND_STUDENT_PROFILE, "target_id": profile_id, "user_id": None,
                      "name": profile.get("display_name") or profile.get("full_name") or "Your rider",
                      "relation": "guardian", "has_guardian": True})
    items.sort(key=lambda i: (i["relation"] != "guardian", str(i["name"]).lower()))
    return {"items": items}


async def record_age(db, barn_id: Optional[str], user: Dict[str, Any], *, kind: str, target_id: str,
                     birthdate: str) -> Dict[str, Any]:
    """Fill a missing age on a student profile or a rider account. Returns what was written, for the audit row."""
    status = minor_status_from_birthdate(birthdate)
    if status == MINOR_STATUS_UNKNOWN:
        raise HTTPException(422, "Enter a valid date of birth")
    if kind == KIND_STUDENT_PROFILE:
        profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": target_id}, {"_id": 0})
        if not profile:
            raise HTTPException(404, "Rider not found")
        guardian = target_id in await _guardian_profile_ids(db, str(user.get("id") or ""))
        if not guardian and not await _manages_riders(db, profile.get("barn_id"), user):
            raise HTTPException(404, "Rider not found")
        if not _missing(profile):
            raise HTTPException(409, ALREADY_RECORDED)
        result = await db[STUDENT_PROFILE_COLLECTION].update_one(
            {"id": target_id, "birthdate": {"$in": [None, ""]}, "minor_status": {"$in": [None, "", MINOR_STATUS_UNKNOWN]}},
            {"$set": {"birthdate": birthdate, "minor_status": status}})
        source = "guardian_entry" if guardian else "barn_staff_entry"
    elif kind == KIND_ACCOUNT:
        if not barn_id or not await _manages_riders(db, barn_id, user) or not await _is_barn_rider(db, barn_id, target_id):
            raise HTTPException(404, "Rider not found")
        row = await db.users.find_one({"id": target_id}, {"_id": 0})
        if not row or await _target(db, row) != (KIND_ACCOUNT, target_id):
            raise HTTPException(409, ALREADY_RECORDED)   # a barn record speaks for this rider's age
        if not _missing(row):
            raise HTTPException(409, ALREADY_RECORDED)
        result = await db.users.update_one(
            {"id": target_id, "birthdate": {"$in": [None, ""]}, "minor_status": {"$in": [None, "", MINOR_STATUS_UNKNOWN]}},
            {"$set": {"birthdate": birthdate, "minor_status": status}})
        source = "barn_staff_entry"
    else:
        raise HTTPException(422, "Record a rider record's age from the rider's record")
    if result.matched_count != 1:
        raise HTTPException(409, ALREADY_RECORDED)
    return {"kind": kind, "target_id": target_id, "minor_status": status, "source": source}
