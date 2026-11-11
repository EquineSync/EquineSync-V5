"""Who may see what inside one barn (role-scoping audit, batch 2, 2 Oct 2026).

Barn scope alone (``barn_filter``) answers "which barn"; it does not answer
"which member". Until this module most list routes stopped at the barn, so one
family's account could read every other family's lessons, health records,
messages and contacts. See docs/ROLE_SCOPING_AUDIT_2026-10-02.md.

The rule, the same one ``rider_access`` and ``billing_access`` apply: the
barn's staff see the barn; everyone else sees what is theirs (their horses,
the riders they may act for, the messages addressed to them). Care providers
keep their own grant-based paths and get nothing from the barn-wide ones.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import HTTPException

BARN_STAFF_ROLES = frozenset({"admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"})
BARN_MANAGEMENT_ROLES = frozenset({"admin", "barn_owner", "barn_manager"})
BARN_LEAD_ROLES = BARN_MANAGEMENT_ROLES | {"trainer"}
# Who records a horse's daily checks and closes its care alerts: the barn's staff, plus the vet and staff roles that
# gate always admitted. One set for the ledger, its recovery drafts, the alert-close editor and AI care handoffs.
DAILY_CHECK_ROLES = BARN_STAFF_ROLES | {"vet", "staff"}


def role_of(user: Optional[Dict[str, Any]]) -> str:
    return str((user or {}).get("role") or "").strip().lower()


def is_barn_staff(user: Optional[Dict[str, Any]]) -> bool:
    return role_of(user) in BARN_STAFF_ROLES


def is_barn_management(user: Optional[Dict[str, Any]]) -> bool:
    return role_of(user) in BARN_MANAGEMENT_ROLES


def is_barn_lead(user: Optional[Dict[str, Any]]) -> bool:
    return role_of(user) in BARN_LEAD_ROLES


def require_barn_staff(user: Optional[Dict[str, Any]], detail: str = "Barn staff only") -> None:
    if not is_barn_staff(user):
        raise HTTPException(403, detail)


def require_barn_management(user: Optional[Dict[str, Any]], detail: str = "Barn management only") -> None:
    if not is_barn_management(user):
        raise HTTPException(403, detail)


def require_barn_lead(user: Optional[Dict[str, Any]], detail: str = "Barn management or a trainer only") -> None:
    if not is_barn_lead(user):
        raise HTTPException(403, detail)


def _dedupe(values) -> List[str]:
    out: List[str] = []
    for value in values:
        if value and value not in out:
            out.append(value)
    return out


async def own_horse_ids(db, user: Dict[str, Any], barn_id: Optional[str] = None) -> List[str]:
    """Horses that are the caller's: owner, co-owner, guardian, rider or lessee.

    One rule, kept where the owner portal defined it (the readiness reports pin
    it there); imported at call time because that module imports this one.
    """
    from routes.backlog import _owned_horse_ids_for_user
    return await _owned_horse_ids_for_user(db, user, barn_id or user.get("barn_id") or "primary")


async def own_rider_ids(db, user: Dict[str, Any]) -> List[str]:
    """Rider records the caller may act for (``rider_access.riders_visible_to``)."""
    from core.rider_access import riders_visible_to
    return _dedupe([r.get("id") for r in await riders_visible_to(db, user)])


def message_visibility_clause(user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The ``messages`` clause for one reader; None means the whole barn.

    Management reads the barn's inbox (the safeguarding oversight the minor
    rules rely on). Everyone else reads what they sent, what is addressed to
    them or their role, the threads they are a participant in, and barn-wide
    notices; a ``staff_only`` notice reaches staff alone.
    """
    if is_barn_management(user):
        return None
    uid = user.get("id")
    role = role_of(user)
    unaddressed = {"to_user_id": {"$in": [None, ""]}, "to_role": {"$in": [None, ""]}}
    notice = dict(unaddressed) if is_barn_staff(user) else {**unaddressed, "visibility": {"$nin": ["staff_only", "internal", "provider"]}}
    named = [{"from_user_id": uid}, {"to_user_id": uid}, {"participant_user_ids": uid}, {"guardian_user_ids": uid}]
    if user.get("minor_reader"):
        # Founder C47: a minor reads only what names them (with their guardian attached), never a role or
        # barn-wide message (core.minor_communication.with_minor_reader marks the reader).
        return {"$or": named}
    return {"$or": [*named, {"to_role": role}, notice]}


def message_visible_to(user: Dict[str, Any], row: Dict[str, Any]) -> bool:
    """``message_visibility_clause`` for one row already in hand."""
    if is_barn_management(user):
        return True
    uid = user.get("id")
    if uid and (row.get("from_user_id") == uid or row.get("to_user_id") == uid
                or uid in (row.get("participant_user_ids") or []) or uid in (row.get("guardian_user_ids") or [])):
        return True
    if user.get("minor_reader"):
        return False
    if row.get("to_role") and row.get("to_role") == role_of(user):
        return True
    if row.get("to_user_id") or row.get("to_role"):
        return False
    return is_barn_staff(user) or row.get("visibility") not in ("staff_only", "internal", "provider")
