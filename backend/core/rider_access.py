"""Who may see rider records (safeguarding, 2 Oct 2026).

A rider record carries a name, an age and birthdate, a minor status, an
emergency contact and a photo. Until this module, ``GET /riders`` handed the
barn's whole list to every signed-in barn member except care providers, so one
family's account could read every other family's children.

The rule: the barn's staff see the barn's riders. Everyone else sees only the
riders they may act for: their own record, a child they are a verified guardian
of, and an adult rider the barn has linked to their account as the one who
pays. A minor is never reached through the paying-account link; that takes a
verified guardian link, the same authority every guarded action requires.
"""
from __future__ import annotations

from typing import Any, Dict, List

from core.minor_safety import MINOR_STATUS_ADULT, load_verified_guardian_linked_students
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
    except (TypeError, ValueError):
        return False


async def riders_visible_to(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The riders a non-staff account may act for, newest first."""
    uid = str(user.get("id") or "")
    barn_id = user.get("barn_id") or "primary"
    student_ids = set()
    if user.get("student_profile_id"):
        student_ids.add(str(user["student_profile_id"]))
    own = await db.student_profiles.find({"barn_id": barn_id, "linked_user_id": uid}, {"_id": 0, "id": 1}).to_list(length=50)
    student_ids.update(str(s.get("id")) for s in own if s.get("id"))
    linked = await load_verified_guardian_linked_students(db, barn_id=barn_id, guardian_user_id=uid)
    student_ids.update(str(item["student"].get("id")) for item in linked if item.get("student", {}).get("id"))
    rows = await db.riders.find(barn_filter(user, {}), {"_id": 0}).sort("created_at", -1).to_list(length=2000)
    out = []
    for rider in rows:
        if rider.get("student_profile_id") and str(rider["student_profile_id"]) in student_ids:
            out.append(rider)
        elif uid and rider.get("account_user_id") == uid and rider_is_adult(rider):
            out.append(rider)
    return out
