"""Who may see rider records (safeguarding, 2 Oct 2026).

A rider record carries a name, an age and birthdate, a minor status, an
emergency contact and a photo. Until this module, ``GET /riders`` handed the
barn's whole list to every signed-in barn member except care providers, so one
family's account could read every other family's children.

Administrators, barn owners, barn managers and trainers see the barn's riders.
Other non-provider accounts see their own rider records, their verified wards
and adult riders the barn has linked to their account as the payer.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from core.minor_safety import (
    MINOR_STATUS_ADULT, MINOR_STATUS_MINOR_13_TO_17, MINOR_STATUS_UNDER_13, MINOR_STATUS_UNKNOWN,
    load_verified_guardian_linked_students, minor_status_for_student, minor_status_from_birthdate,
)
from core.tenancy import barn_filter

RIDER_STAFF_ROLES = frozenset({"admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"})
RIDER_MANAGE_ROLES = frozenset({"admin", "barn_owner", "barn_manager", "trainer"})


def is_rider_staff(user: Dict[str, Any]) -> bool:
    return (user or {}).get("role") in RIDER_STAFF_ROLES


def rider_is_adult(rider: Dict[str, Any]) -> bool:
    """Adult only when the record says so; an unknown age is not an adult."""
    if str(rider.get("minor_status") or "").strip().lower() == MINOR_STATUS_ADULT:
        return True
    try:
        return int(rider.get("age")) >= 18
    except (TypeError, ValueError, OverflowError):
        return False


_ENDED_PROFILE = frozenset({"deleted", "archived", "inactive"})


def is_live_record(row: Dict[str, Any]) -> bool:
    """An ended record says nothing about the person now, and no barn can correct it (the lead's Training ruling)."""
    return not row.get("deleted_at") and not row.get("archived_at") and str(row.get("status") or "").strip().lower() not in _ENDED_PROFILE


async def adult_on_every_record(db, rider: Dict[str, Any]) -> bool:
    """Whether a rider may be reached through a paying account link.

    Adult only when every recorded fact agrees, and at least one says so:
    the row's ``minor_status`` (if recorded; "unknown" is unrecorded) is
    adult; its date of birth, if recorded, gives adult, and then decides over
    any typed ``age``; with no date of birth, a typed age is 18 or over; and
    its linked student profile (if any) is a single, current, adult profile in
    the rider's barn. Anything missing, contradictory, duplicated, ended or
    unscoped fails closed: a minor is reached only through a verified guardian
    link, never an account link (27 Oct 2026).

    ``db`` may be the database or a transaction ``Store``.
    """
    status = str(rider.get("minor_status") or "").strip().lower()
    if status == MINOR_STATUS_UNKNOWN:
        status = ""                       # "unknown" is unrecorded, as every other module reads it
    if status and status != MINOR_STATUS_ADULT:
        return False
    birthdate = rider.get("birthdate")
    if birthdate:
        # A date of birth wins over a typed age (minor_status_for_rider_fields):
        # it stays right as the rider gets older, so an aged-out adult's old
        # typed age does not hide them. An unreadable one fails closed.
        if minor_status_from_birthdate(birthdate) != MINOR_STATUS_ADULT:
            return False
    else:
        age = rider.get("age")
        if age is not None:
            try:
                if int(age) < 18:
                    return False
            except (TypeError, ValueError, OverflowError):
                return False
        if not (status == MINOR_STATUS_ADULT or age is not None):
            return False
    profile_id = rider.get("student_profile_id")
    if not profile_id:
        return True
    if not rider.get("barn_id"):
        return False
    profiles = await db["student_profiles"].find(
        {"id": profile_id, "barn_id": rider["barn_id"]}, {"_id": 0}).to_list(2)
    if len(profiles) != 1:
        return False
    profile = profiles[0]
    if profile.get("deleted_at") or str(profile.get("status") or "").lower() in _ENDED_PROFILE:
        return False
    return minor_status_for_student(profile) == MINOR_STATUS_ADULT


async def riders_visible_to(
    db, user: Dict[str, Any], *, guardian_authority_as_of: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Related riders, newest first. The directory requires guardian authority current at the time of the read."""
    uid = str(user.get("id") or "")
    barn_id = user.get("barn_id") or "primary"
    student_ids = set()
    if user.get("student_profile_id"):
        student_ids.add(str(user["student_profile_id"]))
    own = await db.student_profiles.find({"barn_id": barn_id, "linked_user_id": uid}, {"_id": 0, "id": 1}).to_list(length=50)
    student_ids.update(str(s.get("id")) for s in own if s.get("id"))
    linked = await load_verified_guardian_linked_students(
        db, barn_id=barn_id, guardian_user_id=uid, authority_as_of=guardian_authority_as_of,
    )
    student_ids.update(str(item["student"].get("id")) for item in linked if item.get("student", {}).get("id"))
    rows = await db.riders.find(barn_filter(user, {}), {"_id": 0}).sort("created_at", -1).to_list(length=2000)
    out = []
    for rider in rows:
        if rider.get("student_profile_id") and str(rider["student_profile_id"]) in student_ids:
            out.append(rider)
        elif uid and rider.get("account_user_id") == uid and await adult_on_every_record(db, rider):
            out.append(rider)
    return out


def minor_status_for_rider_fields(age: Any, birthdate: Any) -> str:
    """The age band a rider record stores (F-25-1). A birthdate wins over a
    typed age, since it keeps being right as the rider gets older."""
    if birthdate:
        return minor_status_from_birthdate(birthdate)
    try:
        years = int(age)
    except (TypeError, ValueError, OverflowError):
        return MINOR_STATUS_UNKNOWN
    if years < 0 or years > 120:
        return MINOR_STATUS_UNKNOWN
    if years < 13:
        return MINOR_STATUS_UNDER_13
    if years < 18:
        return MINOR_STATUS_MINOR_13_TO_17
    return MINOR_STATUS_ADULT


def rider_needs_age(rider: Dict[str, Any]) -> bool:
    """True when the record cannot say whether the rider is an adult, which
    refuses every payment for them (unknown age fails closed)."""
    status = str(rider.get("minor_status") or "").strip().lower()
    if status in (MINOR_STATUS_ADULT, MINOR_STATUS_MINOR_13_TO_17, MINOR_STATUS_UNDER_13):
        return False
    return minor_status_for_rider_fields(rider.get("age"), rider.get("birthdate")) == MINOR_STATUS_UNKNOWN

