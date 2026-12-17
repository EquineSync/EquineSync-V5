"""A login a child under 13 holds is managed by their guardian (founder answer 13 for Communications, 9 Nov 2026).

Founder: no live user is under 13. Going forward, an existing login whose recorded age is under 13 stays
guardian-only (core.minor_communication) until a guardian is linked. Once a guardian's link is active, the login
is locked and the child is reached only through the guardian.

Behind IDENTITY_FEATURES=under_13_guardian_profiles, off by default. The lock is computed on each request, never
stored, so it lifts by itself when the link ends or the child's date of birth reaches 13:

- only a rider account (the role issue-login and rider sign-up give a child's own login) can be locked; a guardian,
  a paying account, staff and every other role never are;
- the records that speak for the account's age are the account itself, the student profiles linked to it and the
  rider rows linked to it (the same fields core.minor_communication reads). A record with a date of birth is read by
  that date, so an under 13 written from a date lifts on the 13th birthday; a band with no date stays under 13 until
  a date is recorded;
- the account is locked when any of those records is under 13 and one of its student profiles has an active
  (verified) guardian link.

One database read per check: a single aggregation over the linked profiles and rider rows with their guardian
links. Every branch of its two $or matches has an index (core.minor_safety.ensure_minor_safety_indexes), so a rider's
request never scans the collections. Nothing is cached, so a link that ends lifts the lock on the next request.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Dict, Iterable, Optional

from core.minor_safety import (AGE_BASIS_FIELD, GUARDIAN_LINK_ACTIVE, GUARDIAN_LINK_COLLECTION, MINOR_STATUS_UNDER_13,
                               STUDENT_PROFILE_COLLECTION, minor_status_from_birthdate, normalize_minor_status,
                               under_13_guardian_profiles_enabled)

# What the child sees, only after their password (and second factor) passed, and on a session that ends mid-way.
# The frontend shows this exact text on its sign-in page (frontend/src/lib/guardianManaged.js).
GUARDIAN_MANAGED_MESSAGE = "This account is managed by your parent or guardian. Ask them to sign in to EquineSync."

# The role of a child's own login: issue-login (routes/student_guardians.py) and rider sign-up create "rider".
CHILD_LOGIN_ROLES = frozenset({"rider"})


def _record_status(record: Dict[str, Any], *, as_of: Optional[date] = None) -> str:
    """A record's age band, read by its date of birth when it has one (so it ages), else by the band it holds."""
    if record.get("birthdate"):
        by_date = minor_status_from_birthdate(record.get("birthdate"), as_of=as_of)
        if by_date != "unknown":
            return by_date
    if record.get("age") not in (None, ""):
        from core.rider_access import minor_status_for_rider_fields
        return minor_status_for_rider_fields(record.get("age"), None)
    return normalize_minor_status(record.get("minor_status"))


def _source_pipelines(user: Dict[str, Any]):
    from core.minor_communication import _RIDER_USER_FIELDS, _STUDENT_USER_FIELDS
    uid = str(user.get("id") or "")
    own_profile = str(user.get("student_profile_id") or "")
    profile_match = [{field: uid} for field in _STUDENT_USER_FIELDS] + ([{"id": own_profile}] if own_profile else [])
    age_fields = {"birthdate": 1, "minor_status": 1, AGE_BASIS_FIELD: 1}
    profiles = [
        {"$match": {"$or": profile_match}},
        {"$project": {"_id": 0, "sid": "$id", **age_fields}},
    ]
    riders = [
        {"$match": {"$or": [{field: uid} for field in _RIDER_USER_FIELDS]}},
        {"$project": {"_id": 0, "sid": "$student_profile_id", "age": 1, **age_fields}},
    ]
    guardian = {"$lookup": {"from": GUARDIAN_LINK_COLLECTION, "let": {"sid": "$sid"}, "pipeline": [
            {"$match": {"$expr": {"$and": [{"$eq": ["$student_profile_id", "$$sid"]}, {"$ne": ["$$sid", None]}]},
                        "status": GUARDIAN_LINK_ACTIVE}},
            {"$limit": 1},
            {"$project": {"_id": 0, "id": 1}},
        ], "as": "guardian"}}
    return profiles, riders, guardian


def _pipeline(user: Dict[str, Any]) -> list:
    profiles, riders, guardian = _source_pipelines(user)
    return [*profiles, {"$unionWith": {"coll": "riders", "pipeline": riders}}, guardian, {"$limit": 20}]


def _under_13(records: Iterable[Dict[str, Any]], *, as_of: Optional[date]) -> bool:
    return any(_record_status(record, as_of=as_of) == MINOR_STATUS_UNDER_13 for record in records)


async def guardian_managed(db, user: Optional[Dict[str, Any]], *, as_of: Optional[date] = None,
                           in_transaction: bool = False) -> bool:
    """True when this account is a child's own login that a guardian now manages, so it may not be used."""
    if not user or not under_13_guardian_profiles_enabled():
        return False
    if str(user.get("role") or "").strip().lower() not in CHILD_LOGIN_ROLES or not user.get("id"):
        return False
    if in_transaction:
        # MongoDB forbids $unionWith in a transaction. Read the same sources in order,
        # on the caller's bound session and with the same total bound.
        profiles, riders, guardian = _source_pipelines(user)
        rows = await db[STUDENT_PROFILE_COLLECTION].aggregate([*profiles, guardian, {"$limit": 20}]).to_list(20)
        remaining = 20 - len(rows)
        if remaining:
            rows.extend(await db.riders.aggregate([*riders, guardian, {"$limit": remaining}]).to_list(remaining))
    else:
        rows = await db[STUDENT_PROFILE_COLLECTION].aggregate(_pipeline(user)).to_list(20)
    if not any(row.get("guardian") for row in rows):
        return False
    return _under_13([user, *rows], as_of=as_of)


async def login_state(db, profile: Dict[str, Any], *, as_of: Optional[date] = None) -> Optional[str]:
    """For the guardian's and the barn's view of a student profile: "guardian_managed" when a login linked to it is
    locked, "active" when it has a usable login that is not, None when it has no login, or only ended ones (deleted,
    disabled or suspended). Switch off: None."""
    if not under_13_guardian_profiles_enabled():
        return None
    from core.missing_ages import profile_logins
    login_ids = await profile_logins(db, profile)
    if not login_ids:
        return None
    accounts = [account for account in await db.users.find({"id": {"$in": login_ids}}, {"_id": 0, "password_hash": 0}).to_list(20)
                if not ended_login_status(account)]
    if not accounts:
        return None                     # only ended logins: nothing anyone can sign in with
    for account in accounts:
        if await guardian_managed(db, account, as_of=as_of):
            return "guardian_managed"
    return "active"


def ended_login_status(account: Dict[str, Any]) -> Optional[str]:
    """A login nobody can use: deleted, disabled (the flag core.auth refuses a token for, or the status), or
    suspended."""
    status = str(account.get("account_status") or "").strip().lower()
    if status in {"deleted", "disabled", "suspended"}:
        return status
    if account.get("deleted_at"):
        return "deleted"
    return "disabled" if account.get("disabled") else None


async def refuse_if_guardian_managed(db, user: Optional[Dict[str, Any]], *, status_code: int = 401) -> None:
    """Raise with the guardian message when this login is locked. Call it only after the person has proved who they
    are (a valid token, or a password and second factor), so the message never tells a stranger that the account
    exists or is a child's."""
    if await guardian_managed(db, user):
        from fastapi import HTTPException
        raise HTTPException(status_code=status_code, detail=GUARDIAN_MANAGED_MESSAGE)
