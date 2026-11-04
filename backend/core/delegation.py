"""G1 WS-E identity (ES-FEAT-IDENTITY-012): delegation.

A manager or trainer hands a named capability to a named barn member for a
window (a week of leave, a show weekend), with a reason. The grant is
recorded, audited, revocable, and merged into the delegate's session on
every request, so the permission core sees it without any role change.
Only capabilities on the delegable list can be delegated, only by someone
who holds them, never platform roles or billing.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.access_editor_commands import update_one as access_update, final_insert, acknowledge_noop

from fastapi import HTTPException

from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
from core.permissions import has_capability
from core.tenancy import resolve_barn_id

COLLECTION = "delegations"
DELEGABLE_CAPABILITIES = (
    "operations:write", "training:write", "health:write", "incident:resolve", "safety_stop:lift",
    "care:acknowledge_miss", "stall_rest:manage", "service_request:approve", "service_request:decline",
    "owner_update:publish", "ai_draft:review", "staff:read",
)
DELEGATOR_ROLES = {"admin", "barn_manager", "trainer"}
MAX_DAYS = 90


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, "Dates must be ISO 8601")
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


async def active_delegated_capabilities(db, user: Dict[str, Any]) -> List[str]:
    """The capabilities delegated to this user right now, for the session."""
    uid = user.get("id")
    if not uid:
        return []
    now_iso = _now().isoformat()
    barn_id = resolve_barn_id(user)  # a blank barn id is the primary barn
    try:
        rows = await db[COLLECTION].find(
            {"to_user_id": uid, "barn_id": barn_id, "status": "active", "starts_at": {"$lte": now_iso}, "ends_at": {"$gt": now_iso}},
            {"_id": 0, "capabilities": 1, "from_user_id": 1},
        ).to_list(50)
        # FF-04-R009 (founder decision, 25 Oct 2026): a delegation passes on
        # the delegator's staff authority, so it works only while the
        # delegator is a current principal. Suspended pauses it (it works
        # again on reinstatement, nothing to re-grant); ended stops it. Read
        # at this barn: an account can be current while its row here has ended.
        from core.barn_members import ANY_ROLE, members
        delegators = {r.get("from_user_id") for r in rows if r.get("from_user_id")}
        current = set(await members(db, barn_id, ANY_ROLE, only=delegators)) if delegators else set()
    except Exception:  # a store that cannot answer grants nothing; the role's own capabilities stand
        return []
    out: List[str] = []
    for r in rows:
        if r.get("from_user_id") not in current:
            continue
        for c in r.get("capabilities") or []:
            if c in DELEGABLE_CAPABILITIES and c not in out:
                out.append(c)
    return out


async def grant(db, user: Dict[str, Any], *, to_user_id: str, capabilities: List[str], starts_at: Optional[str],
                ends_at: str, reason: str) -> Dict[str, Any]:
    if (user.get("role") or "").strip().lower() not in DELEGATOR_ROLES:
        raise HTTPException(403, "Only an admin, barn manager or trainer can delegate")
    caps = sorted({c.strip() for c in capabilities if c and c.strip()})
    if not caps:
        raise HTTPException(422, "Choose at least one capability")
    bad = [c for c in caps if c not in DELEGABLE_CAPABILITIES]
    if bad:
        raise HTTPException(422, f"{bad[0]} cannot be delegated")
    missing = [c for c in caps if not has_capability(user, c)]
    if missing:
        raise HTTPException(403, f"You do not hold {missing[0]} yourself")
    if to_user_id == user.get("id"):
        raise HTTPException(422, "Delegate to someone else")
    target = await db.users.find_one({"id": to_user_id}, {**PRINCIPAL_STATUS_PROJECTION, "barn_id": 1, "full_name": 1, "role": 1})
    if not target or target.get("barn_id") != user.get("barn_id"):
        raise HTTPException(404, "That person was not found in this barn")
    if (target.get("account_status") or "").lower() == "suspended":
        raise HTTPException(409, "That account is suspended")
    if not principal_is_current(target):
        raise HTTPException(409, "That account is not active")
    if not (reason or "").strip():
        raise HTTPException(422, "A reason is required")
    start = _parse(starts_at) or _now()
    end = _parse(ends_at)
    if not end or end <= start:
        raise HTTPException(422, "ends_at must be after starts_at")
    if (end - start).days > MAX_DAYS:
        raise HTTPException(422, f"A delegation runs at most {MAX_DAYS} days; renew it if it must go on")
    now = _now().isoformat()
    row = {
        "id": f"dlg_{uuid.uuid4().hex[:24]}", "barn_id": user.get("barn_id"), "status": "active",
        "from_user_id": user.get("id"), "from_name": user.get("full_name"), "from_role": user.get("role"),
        "to_user_id": to_user_id, "to_name": target.get("full_name"), "to_role": target.get("role"),
        "capabilities": caps, "reason": reason.strip()[:1000],
        "starts_at": start.isoformat(), "ends_at": end.isoformat(), "created_at": now,
    }
    await final_insert(db, COLLECTION, row)
    return row


async def revoke(db, user: Dict[str, Any], delegation_id: str, *, reason: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": delegation_id, "barn_id": user.get("barn_id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Delegation not found")
    role = (user.get("role") or "").strip().lower()
    if row.get("from_user_id") != user.get("id") and role not in {"admin", "barn_manager"}:
        raise HTTPException(403, "Only the delegator or a manager revokes a delegation")
    if row.get("status") != "active":
        raise HTTPException(409, "Delegation is not active")
    if not (reason or "").strip():
        raise HTTPException(422, "A reason is required")
    now = _now().isoformat()
    await access_update(db, COLLECTION, {"id": delegation_id}, {"$set": {"status": "revoked", "revoked_at": now, "revoked_by_user_id": user.get("id"),
                                                                     "revoked_by_name": user.get("full_name"), "revoke_reason": reason.strip()[:1000]}}, final_result={"id":delegation_id,"status":"revoked"})
    return await db[COLLECTION].find_one({"id": delegation_id}, {"_id": 0})


async def end_for_account(db, user_id: str, *, now: str) -> int:
    """FF-04-R009: an ended account's delegations, given or received, are
    revoked at deletion so the records match. Reads already ignore them."""
    result = await db[COLLECTION].update_many(
        {"status": "active", "$or": [{"from_user_id": user_id}, {"to_user_id": user_id}]},
        {"$set": {"status": "revoked", "revoked_at": now, "revoked_by_user_id": None,
                  "revoked_by_name": "EquineSync", "revoke_reason": "Account ended"}},
    )
    return int(getattr(result, "modified_count", 0) or 0)


async def list_for(db, user: Dict[str, Any]) -> Dict[str, Any]:
    barn_id = user.get("barn_id")
    role = (user.get("role") or "").strip().lower()
    q: Dict[str, Any] = {"barn_id": barn_id}
    if role not in {"admin", "barn_manager"}:
        q["$or"] = [{"from_user_id": user.get("id")}, {"to_user_id": user.get("id")}]
    rows = await db[COLLECTION].find(q, {"_id": 0}).sort("created_at", -1).to_list(200)
    now = _now().isoformat()
    for r in rows:
        r["live"] = r.get("status") == "active" and r.get("starts_at", "") <= now < r.get("ends_at", "")
    return {"delegations": rows, "delegable_capabilities": list(DELEGABLE_CAPABILITIES),
            "can_delegate": role in DELEGATOR_ROLES, "active_for_me": await active_delegated_capabilities(db, user)}
