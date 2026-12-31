"""Who may tie a rider record or a lesson to a student profile, and to which profile (#1736).

A rider record's ``student_profile_id``, and a lesson's own, tie that record to a child's profile: other rules read the
tie by this stored id (the signed-copies rule for a child's agreement among them, core/child_rider_trainers.py). So
the id is checked where it is written, for every reader:

- the lead, 28 Nov 2026 16:04Z: "the tie is barn management's to make." Only admin, barn owner and barn manager may
  set it; from anyone else a request that sets it is refused and writes nothing, and the same request without the
  field saves as before;
- the issue: the profile must exist, must not have ended, and must be in the writer's barn. One answer for all three,
  so a refusal says nothing about another barn's ids.

The role is asked first, so a writer who may not tie learns nothing about which ids are profiles. Called before
anything is written: by ``POST /riders`` (and Quick Add, which runs that handler) and by the one place every lesson is
built (``_prepare_lesson``: a direct booking, and the lesson an approved request books from the approver's body).
The rider profile link editor calls the same check for changes after creation.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import HTTPException

from core import barn_scope, rider_access, student_reach
from core.tenancy import barn_filter

NO_SUCH_PROFILE = "No current student profile in this barn has that id."


def may_write(user: Optional[Dict[str, Any]]) -> bool:
    """Admin, barn owner or barn manager, in the barn the request runs in (core/active_barn sets the role)."""
    return barn_scope.is_barn_management(user)


async def check(db, user: Dict[str, Any], student_profile_id: Optional[str], *, record: str) -> Optional[str]:
    """Refuse a tie this writer may not make, or one to a profile that is not current in its barn. ``record`` names
    what is being tied ("rider record", "lesson") in the refusal. Returns the id to store: without surrounding spaces,
    or None when nothing is being set (None, "", or only spaces), which is never refused."""
    tie = student_profile_id.strip() if isinstance(student_profile_id, str) else None
    if not tie:
        return None
    if not may_write(user):
        raise HTTPException(403, f"Only barn management ties a {record} to a student profile.")
    profile = await db.student_profiles.find_one(barn_filter(user, {"id": tie}), {"_id": 0})
    if not profile or not rider_access.is_live_record(profile):
        raise HTTPException(422, NO_SUCH_PROFILE)
    # A person withheld from the student gets the same answer as for a profile that isn't there (core/student_reach.py).
    if (await student_reach.withheld_from(db, user_id=user.get("id"), unread=student_reach.RIDER_UNREAD)).names(
            profile_id=tie):
        raise HTTPException(422, NO_SUCH_PROFILE)
    return tie
