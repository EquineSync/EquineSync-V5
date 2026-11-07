"""Trainer-chosen visibility of a training plan's notes to the horse's owners (founder, 26 Oct 2026).

Founder: "Trainers can decide if they want their training notes kept private
or if they want to be visible by horse owners."

A plan's notes are private unless its trainer, or barn management, turns on
``notes_owner_visible``. Only an exact ``True`` shares them; every existing
plan is private. Each change keeps who, when and the value, and is audited.
The flag lives outside the plan's ``data``, so the generic plan editor cannot
set it.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict

from fastapi import HTTPException

PLANS = "training_plans"
MANAGEMENT_ROLES = frozenset({"admin", "barn_manager"})
HISTORY_LIMIT = 50


def _plan_trainers(row: Dict[str, Any]) -> set:
    """Every trainer id the plan records; a legacy ``trainer_id`` still names its trainer."""
    data = row.get("data") or {}
    return {v for v in (data.get("trainer_user_id"), data.get("trainer_id")) if v}


def plan_holder(data: Dict[str, Any]) -> Any:
    """Who a plan's data says holds it: the verified trainer, or the legacy id when none is named.

    A legacy id under a named trainer changes nothing here. Until #1142 a request could write
    one, so it can't be told from a forged claim, and the plan stays with the named trainer.
    It still lists the plan for that id (the trainer's own plan list), which adds no reach:
    a trainer can already read the barn's plans.
    """
    return data.get("trainer_user_id") or data.get("trainer_id")


def may_set(user: Dict[str, Any], row: Dict[str, Any]) -> bool:
    role = ((user or {}).get("role") or "").strip().lower()
    if role in MANAGEMENT_ROLES:
        return True
    # A trainer must be the plan's only recorded trainer, so a row another trainer stamped
    # before the editor refused it never hands over the legacy trainer's notes.
    return role == "trainer" and bool(user.get("id")) and _plan_trainers(row) == {user.get("id")}


async def check_archive(db, user: Dict[str, Any], row: Dict[str, Any]) -> None:
    """A plan is archived by management, its holder, or a delegate of its holder.

    A trainer may archive a plan nobody holds, as they may stamp one. A delegate acts for a
    trainer who delegated to them, so a plan nobody holds isn't theirs to end.
    """
    role = ((user or {}).get("role") or "").strip().lower()
    if role in MANAGEMENT_ROLES:
        return
    holder = plan_holder(row.get("data") or {})
    if role == "trainer":
        if holder not in (None, "", user.get("id")):
            raise HTTPException(403, "This plan belongs to another trainer. Barn management can archive it.")
        return
    from core.training_programs import _delegated_trainers  # call time: harnesses stub core modules
    if not isinstance(holder, str) or holder not in await _delegated_trainers(db, user):
        raise HTTPException(403, "Only the plan's trainer or barn management can archive it.")


def reassignment_reset(existing: Dict[str, Any], new_data: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
    """Fields the generic plan editor also writes when a shared plan changes trainer: sharing
    was the old trainer's choice, so it returns to private, with a history entry."""
    before = _plan_trainers(existing)
    after = {v for v in ((new_data or {}).get("trainer_user_id"), (new_data or {}).get("trainer_id")) if v}
    if existing.get("notes_owner_visible") is not True or before == after:
        return {}
    entry = {"request_id": None, "visible": False, "expected_visible": True, "by_user_id": user.get("id"),
             "at": datetime.now(timezone.utc).isoformat(), "reason": "trainer_changed"}
    return {"notes_owner_visible": False,
            "notes_visibility_history": ((existing.get("notes_visibility_history") or []) + [entry])[-HISTORY_LIMIT:]}


async def set_visibility(db, user: Dict[str, Any], plan_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    from core import training_events as te
    from core.permissions import require_permission
    from core.tenancy import barn_filter
    require_permission(user, "training:write")
    request_id = te.request_id_of(body.get("request_id"))
    visible, expected = body.get("visible"), body.get("expected_visible")
    if type(visible) is not bool or type(expected) is not bool:
        raise HTTPException(422, "visible and expected_visible must be true or false.")
    row = await db[PLANS].find_one(barn_filter(user, {"id": te._id(plan_id, "plan_id"), "archived_at": {"$exists": False}}), {"_id": 0})
    if not row:
        raise HTTPException(404, "Training plan not found")
    if not may_set(user, row):
        raise HTTPException(403, "Only the plan's trainer or barn management choose who sees its notes.")
    history = row.get("notes_visibility_history") or []
    prior = next((h for h in history if h.get("request_id") == request_id), None)
    if prior:
        if (prior.get("visible"), prior.get("expected_visible"), prior.get("by_user_id")) != (visible, expected, user.get("id")):
            raise te._changed("request_id_reused", "This request id was already used for a different choice.")
        return view(row)
    current = row.get("notes_owner_visible") is True
    if current != expected:
        raise te._changed("visibility_changed", "Who sees these notes changed. Review it again.", view(row))
    entry = {"request_id": request_id, "visible": visible, "expected_visible": expected, "by_user_id": user.get("id"),
             "at": datetime.now(timezone.utc).isoformat()}
    match = {"id": row["id"], "barn_id": row["barn_id"]}
    match.update({"notes_owner_visible": True} if current else {"notes_owner_visible": {"$ne": True}})
    result = await db[PLANS].update_one(match, {"$set": {"notes_owner_visible": visible},
                                                "$push": {"notes_visibility_history": {"$each": [entry], "$slice": -HISTORY_LIMIT}}})
    if result.modified_count != 1:
        raise te._changed("visibility_changed", "Who sees these notes changed. Review it again.")
    return view(await db[PLANS].find_one(match | {"notes_owner_visible": visible}, {"_id": 0}) or {**row, "notes_owner_visible": visible})


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": row.get("id"), "notes_owner_visible": row.get("notes_owner_visible") is True,
            "history": [{k: h.get(k) for k in ("visible", "by_user_id", "at", "reason")} for h in (row.get("notes_visibility_history") or [])][-10:]}
