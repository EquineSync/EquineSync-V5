"""core/setup_step_assignments.py — who has an operational setup step (FF-05-R010, founder C86, 4 Nov 2026).

An assignment is an explicit record, never inferred from a role. It never adds authority: a step can go only to a current
member of the barn whose role there already reaches setup, and the setup routes go on deciding by role alone, so losing
the role ends what the person can do whatever this record says. A person who has left or changed role reads as
unassigned, and the step shows as open.

Only operational steps can be assigned. Launching setup stays with the people who may launch it, and a person's own setup,
such as a horse owner's horse editor, is personal: it isn't a step here and can't be handed over.

Behind ``HLC_FEATURES=setup_step_assignment``.
"""
from __future__ import annotations

from typing import Any, Dict, List

from fastapi import HTTPException

from core import hlc_features

FEATURE = hlc_features.SETUP_STEP_ASSIGNMENT
COLLECTION = "setup_step_assignments"
OPERATIONAL_STEPS = ("barn", "locations", "owners", "horses", "riders", "feed_templates", "inventory", "operations_setup", "staff")
SETUP_ROLES = ("admin", "barn_owner", "barn_manager")


def enabled() -> bool:
    return hlc_features.enabled(FEATURE)


async def people(db, barn_id: str) -> Dict[str, str]:
    """{user id: role here} for who a step can go to."""
    from core import barn_members
    return await barn_members.members(db, barn_id, SETUP_ROLES)


async def current(db, barn_id: str) -> Dict[str, Any]:
    """The assignments that still stand, the people a step can go to, and which steps can be assigned."""
    held = await people(db, barn_id)
    rows = await db[COLLECTION].find({"barn_id": barn_id}, {"_id": 0}).to_list(len(OPERATIONAL_STEPS))
    named = await db.users.find({"id": {"$in": sorted(held)}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(None)
    names = {row["id"]: row.get("full_name") or "Team member" for row in named}
    standing = [{"step_id": row["step_id"], "assignee_user_id": row["assignee_user_id"], "assignee_name": names[row["assignee_user_id"]],
                 "assigned_at": row.get("assigned_at")} for row in rows if row.get("assignee_user_id") in held]
    choices: List[Dict[str, Any]] = [{"id": uid, "name": names.get(uid, "Team member"), "role": role} for uid, role in sorted(held.items())]
    return {"assignments": standing, "people": choices, "steps": list(OPERATIONAL_STEPS)}


async def assign(db, *, barn_id: str, step_id: str, assignee_id: Any, user: Dict[str, Any], now: str) -> Dict[str, Any]:
    if step_id not in OPERATIONAL_STEPS:
        raise HTTPException(422, {"code": "step_not_assignable", "message": "This step stays with the people who may launch setup."})
    held = await people(db, barn_id)
    if not isinstance(assignee_id, str) or assignee_id not in held:
        raise HTTPException(422, {"code": "assignee_not_allowed", "message": "Choose someone whose role here already covers setup."})
    row = {"barn_id": barn_id, "step_id": step_id, "assignee_user_id": assignee_id, "assigned_by_user_id": user.get("id"), "assigned_at": now}
    await db[COLLECTION].update_one({"_id": f"{barn_id}:{step_id}"}, {"$set": row}, upsert=True)
    return row


async def unassign(db, *, barn_id: str, step_id: str) -> bool:
    return (await db[COLLECTION].delete_one({"_id": f"{barn_id}:{step_id}"})).deleted_count > 0


async def tell_assignee(db, row: Dict[str, Any], *, label: str, now: str) -> None:
    from core import in_app_notices
    notice_id = f"setup_step:{row['barn_id']}:{row['step_id']}:{row['assignee_user_id']}:{now}"
    await in_app_notices.update_one(db, {"id": notice_id}, {"$setOnInsert": {
        "id": notice_id, "user_id": row["assignee_user_id"], "barn_id": row["barn_id"], "event_id": notice_id,
        "event_type": "setup_step.assigned", "category": "setup", "title": f"A setup step is yours: {label}",
        "summary": "It's on your barn's setup page.", "link": "/setup/facility", "link_label": "Open setup",
        "occurred_at": now, "read_at": None, "created_at": now}}, upsert=True)
