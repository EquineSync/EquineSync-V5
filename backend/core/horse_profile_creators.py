"""Who made a horse's profile (founder answer 18, 9 Nov 2026; lead's approval the same day).

"Should the horse's owner not be enrolled, or is inactive then it goes to whomever made the profile (trainer or
facility owner/manager)." A new horse records who added it and in what role, kept here rather than on the horse so no
read of the horse ever hands it out: only the identity request routing reads it (core/horse_identity_requests). Horses
added before this have no record, and fall back to the barn's owner and managers. Nothing is backfilled from other
records (the lead: the turnout authority row isn't reliable).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from core import barn_scope

COLLECTION = "horse_profile_creators"


async def record(db, *, horse_id: str, barn_id: Optional[str], user: Dict[str, Any], now: str) -> None:
    """Once per horse id: written before the horse, so a horse never lacks it; a handler run that fails before its
    insert leaves an unused row behind, never a wrong one."""
    if not horse_id or await db[COLLECTION].find_one({"horse_id": horse_id}, {"_id": 0, "horse_id": 1}):
        return
    await db[COLLECTION].insert_one({"horse_id": horse_id, "barn_id": barn_id, "created_by_user_id": user.get("id"),
                                     "created_by_role": barn_scope.role_of(user), "created_at": now})


async def profile_managers(db, horse: Dict[str, Any], *, exclude: Optional[str] = None) -> List[str]:
    """Who manages the horse's profile when its owner can't be reached: whoever made it, while they are still a barn
    owner, manager or trainer at the horse's barn; otherwise the barn's owner and managers. ``exclude`` (the person who
    asked) never decides their own request: then it is the barn's owner and managers."""
    from core import barn_members
    barn_id = horse.get("barn_id")
    made = await db[COLLECTION].find_one({"horse_id": horse.get("id")}, {"_id": 0, "created_by_user_id": 1})
    creator = (made or {}).get("created_by_user_id")
    if creator and creator != exclude:
        leads = await barn_members.members(db, barn_id, barn_scope.BARN_LEAD_ROLES, only=[creator])
        if creator in leads:
            return [creator]
    return [uid for uid in await barn_members.member_ids(db, barn_id, barn_scope.BARN_MANAGEMENT_ROLES) if uid != exclude]
