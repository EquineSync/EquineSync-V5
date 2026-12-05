"""routes/admin_portal/users.py — Phase Admin-7A.2b per-surface
split of the locked Admin-1..6 surface.

Behaviour is byte-identical to the previous in-`portal.py` block —
this file lifts the route handler(s) (and surface-specific helpers /
constants) into a dedicated module that `portal.py::build_router`
calls via `register(router, ctx)`.

Locked behaviour (no role / route / audit / response changes). The
route map preservation invariant from `test_admin_portal_admin7a.py`
guarantees the surface keeps registering under the same paths +
methods.
"""
from __future__ import annotations

import asyncio
import logging
import re as _re_module
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from core import admin_action_claims as claims
from core import audit
from core import platform_authority, privileged_session
from core.permissions import (
    PLATFORM_ROLES,
    platform_role,
    require_platform_role,
)

from ._helpers import (
    SECTION_CAPABILITIES,
    _sections_for,
    _ACTIVITY_PREFIXES,
    _ACTIVITY_EXCLUDE_PREFIXES,
    _METADATA_SCRUB_KEYS,
    _redact_stripe_in_string,
    _scrub_metadata,
    _scrub_metadata_value,
    _scrub_text,
    _admin_ref,
    _resolve_admin_ref,
    _attach_admin_ref,
    _strip_keys,
)


logger = logging.getLogger(__name__)
# --------------------------------------------------------------------
# Module-level constants + helpers (lifted from portal.py).
# --------------------------------------------------------------------
_USER_READ_ROLES = set(PLATFORM_ROLES)  # every platform role can read
_USER_FULL_MUTATION_ROLES = {"super_admin", "platform_admin"}
_USER_REQUEST_INFO_ROLES = {"super_admin", "platform_admin", "support_admin"}

# Safe Mongo projection for user reads — explicitly excludes every
# sensitive field. Defense-in-depth: even if the user model grows new
# sensitive keys, they don't leak through admin endpoints unless added
# to this allowlist.
_USER_SAFE_FIELDS = {
    "_id": 0,
    "id": 1, "email": 1, "full_name": 1, "role": 1, "role_status": 1,
    "account_status": 1, "platform_role": 1, "platform_role_updated_at": 1,
    "barn_id": 1, "signup_source": 1, "created_at": 1, "updated_at": 1,
    "last_login_at": 1, "last_login_ip": 1,
    "review_note": 1, "review_decided_at": 1, "review_decided_by": 1,
    "info_requested_at": 1, "suspended_at": 1, "reactivated_at": 1,
    "membership_tier": 1, "subscription_status": 1,
}

# A deleted account's rider-health purge that failed and stopped retrying (FF-48-R005). That a person used rider
# health is itself health data, so only the roles that see the rider_health_purge_failed alert read it, and only on
# the user detail, never in the shared projection above.
_RIDER_HEALTH_PURGE_FIELDS = {"_id": 0, "rider_health_purge_failed_at": 1, "rider_health_purge_attempts": 1}
_RIDER_HEALTH_PURGE_ROLES = {"super_admin", "platform_admin", "support_admin"}

# Note cap to keep audit metadata bounded + prevent free-text abuse.
_REVIEW_NOTE_MAX_LEN = 500


def _truthy_status(value: Optional[str]) -> str:
    return (value or "").strip().lower()


def _is_super_admin(u: Optional[Dict[str, Any]]) -> bool:
    return _truthy_status(platform_role(u) if u else "") == "super_admin"


def _normalise_note(note: Optional[str]) -> Optional[str]:
    """Trim and cap a free-text review note. None / empty → None."""
    if note is None:
        return None
    text = str(note).strip()
    if not text:
        return None
    if len(text) > _REVIEW_NOTE_MAX_LEN:
        text = text[:_REVIEW_NOTE_MAX_LEN]
    return text


def _check_user_mutation_allowed(actor: Dict[str, Any], target: Dict[str, Any],
                                 action: str) -> None:
    """Raise 403 if `actor` cannot perform `action` on `target`.

    Rules (per Admin-3 plan):
      - No admin can suspend/reactivate themselves (and we extend this
        to approve/reject/request-info as well — operators should never
        act on their own account from the admin surface).
      - No admin can reject/suspend a super_admin target.
      - platform_admin cannot mutate super_admin AT ALL (defensive
        extension — super_admin is sacred).
      - support_admin: request-info only.
      - billing_admin / read_only_auditor: read-only (no mutations).
    """
    actor_role = platform_role(actor)
    if actor.get("id") == target.get("id"):
        raise HTTPException(403, "Cannot perform admin actions on your own account.")

    if _is_super_admin(target) and actor_role != "super_admin":
        # platform_admin (and below) cannot touch super_admin.
        raise HTTPException(403, "Only a super_admin may mutate another super_admin.")

    if action == "request-info":
        if actor_role not in _USER_REQUEST_INFO_ROLES:
            raise HTTPException(403, "Your platform role cannot request info.")
        return

    if action in ("approve", "reject", "suspend", "reactivate"):
        if actor_role not in _USER_FULL_MUTATION_ROLES:
            raise HTTPException(403, f"Your platform role cannot {action} users.")
        # The lead's ruling of 15 Nov (I1 record): a deleted account's details are already removed, so reactivating it
        # restores nothing, and it would leave an active empty account the 90-day purge then skips for good.
        if action == "reactivate" and str(target.get("account_status") or "").strip().lower() == "deleted":
            raise HTTPException(409, "This account was deleted, so it can't be reactivated.")
        return

    # Unknown action — defensive default-deny.
    raise HTTPException(403, "Action not permitted.")


def _user_status_snapshot(user_doc: Dict[str, Any]) -> Dict[str, Any]:
    """Tiny before/after snapshot for audit metadata — only status fields,
    no PII beyond the user id."""
    return {
        "role_status": user_doc.get("role_status"),
        "account_status": user_doc.get("account_status"),
    }


# Body models live at module scope so FastAPI binds them as request body
# (defining Pydantic models inside the endpoint function causes FastAPI
# to fall back to query parameter parsing → spurious 422s).
class _ApproveBody(BaseModel):
    barn_id: Optional[str] = Field(default=None, max_length=200)


class _NoteBody(BaseModel):
    review_note: Optional[str] = Field(default=None, max_length=_REVIEW_NOTE_MAX_LEN)



def register(router, ctx, *, release_reinstated_notices) -> None:
    """Register this surface's routes onto `router` with the
    shared `ctx` (db, get_current_user, plus any cross-surface
    helpers needed by this surface)."""
    db = ctx.db
    get_current_user = ctx.get_current_user

    # ------------------------------------------------------------------
    # Admin-3 — user management (first mutation surface)
    # ------------------------------------------------------------------
    async def _fetch_target_user(user_id: str) -> Dict[str, Any]:
        """Single-source fetch with generic-404 for missing targets."""
        target = await db.users.find_one({"id": user_id}, _USER_SAFE_FIELDS)
        if not target:
            # Generic 404 (per the plan): don't disclose whether the user
            # exists but is hidden vs simply not present.
            raise HTTPException(404, "User not found.")
        return target

    async def _apply_user_mutation(*, user_id: str, action: str,
                                   actor: Dict[str, Any], request: Request,
                                   set_doc: Dict[str, Any],
                                   note: Optional[str] = None,
                                   noop_when: Optional[Dict[str, Any]] = None,
                                   required: bool = False,
                                   payload: Optional[Dict[str, Any]] = None,
                                   after_effect=None,
                                  ) -> Dict[str, Any]:
        """Shared mutation pipeline: fetch + permission + idempotent
        early-return + update + audit + safe-return. Every mutation
        endpoint funnels through here so the audit shape stays uniform.

        ``required`` (P01-E, D-08: the critical ``suspend``) makes the write
        fail-closed: an ``admin.user.<action>.intent`` row must be acknowledged
        before the update, and the ``admin.user.<action>`` row becomes the
        linked outcome; the result carries ``audit_action_id`` and whether
        that outcome row was confirmed.

        P01-E2 (R-487-01, D08): the fail-closed branch runs under a durable action
        identity (``core.admin_action_claims``): the caller's ``Idempotency-Key``
        (required) or an alias's own receipt id names the action, the user row
        carries the action's proof in the same update, and a retry under the
        same key confirms the action instead of repeating it. ``payload`` is the
        caller's input, for the identity's fingerprint."""
        action_name = f"admin.user.{action.replace('-', '_')}"
        if required:
            # R-487-D01: the actor's authority over the target is checked on every
            # path (fresh, replay, reconciliation); the target read is reused by
            # the preconditions of a fresh run.
            seen: Dict[str, Any] = {}

            async def authorize() -> None:
                seen["before"] = await _fetch_target_user(user_id)
                _check_user_mutation_allowed(actor, seen["before"], action)

            async def prepare() -> Dict[str, Any]:
                before = seen.pop("before", None) or await _fetch_target_user(user_id)
                # Idempotency: the desired terminal state already holds.
                if noop_when and all(before.get(k) == v for k, v in noop_when.items()):
                    raise claims.NoEffect({**before, "_noop": True})
                # N-487-D01: the review note is not kept on the action record; the
                # effect takes it from its own request (the claim pins the input).
                return {"intent": {"before": _user_status_snapshot(before), "note_present": bool(note),
                                   "target_email_masked": (before.get("email") or "").split("@")[0][:3] + "…"},
                        "set": dict(set_doc)}

            async def effect(attempt) -> Optional[bool]:
                # R-420-02 / R-487-D03: the write is fenced on this action's proof and
                # stamps it in the same update; a late delivery matches nothing.
                values = {**attempt.plan["set"], **({"review_note": note} if note is not None else {})}
                return claims.matched(await db.users.update_one(
                    {"id": user_id, **attempt.absent()}, attempt.stamp({"$set": values})))

            async def receipt(attempt) -> Dict[str, Any]:
                return await db.users.find_one({"id": user_id}, _USER_SAFE_FIELDS) or {"id": user_id}

            async def complete(attempt) -> Dict[str, Any]:
                after = await receipt(attempt)
                intent = attempt.plan.get("intent") or {}
                before_snapshot = intent.get("before") or {}
                # R-487-D02: the action's after-state is its before-state with its own
                # write applied (from the plan); the record as read now is a separate,
                # named observation (a later action may already have changed it).
                own_after = {**before_snapshot, **{k: v for k, v in (attempt.plan.get("set") or {}).items()
                                                   if k in before_snapshot}}
                attempt.note(before=before_snapshot, after=own_after, observed_now=_user_status_snapshot(after),
                             note_present=intent.get("note_present"),
                             target_email_masked=intent.get("target_email_masked"))
                if after_effect is not None:
                    await after_effect(attempt)
                return after

            return await claims.run(
                db, request=request, user=actor, action=action_name, resource_type="user", resource_id=user_id,
                payload={"user_id": user_id, "action": action, **(payload or {})}, authorize=authorize,
                prepare=prepare, effect=effect, complete=complete, receipt=receipt,
                landed=lambda attempt: claims.landed_on(db.users, {"id": user_id}, attempt))

        if note is not None:
            set_doc["review_note"] = note
        before = await _fetch_target_user(user_id)
        _check_user_mutation_allowed(actor, before, action)

        # Idempotency — if the target is already in the desired terminal
        # state, return success/no-op without re-writing or re-auditing.
        if noop_when and all(before.get(k) == v for k, v in noop_when.items()):
            return {**before, "_noop": True}

        common = {
            "note_present": bool(note),
            "target_email_masked": (before.get("email") or "").split("@")[0][:3] + "…",
        }
        await db.users.update_one({"id": user_id}, {"$set": set_doc})
        after = await db.users.find_one({"id": user_id}, _USER_SAFE_FIELDS)
        await audit.record(
            action=action_name,
            user=actor, request=request,
            resource_type="user", resource_id=user_id,
            outcome="success", status_code=200,
            metadata={
                "before": _user_status_snapshot(before),
                "after": _user_status_snapshot(after or {}),
                **common,
            },
        )
        return after or before

    @router.get("/admin/portal/platform-roles")
    async def list_platform_role_holders(request: Request, user=Depends(get_current_user)):
        """FD-2026-09-20-28 PA-04: who holds a platform role, readable by
        super_admin only, so the founder can attest the list without a
        database query. Email, role, set-at and set-by (the bootstrap
        script's audit entry); nothing else about the account. No route
        sets a platform role; the only path is scripts/bootstrap_platform_admin.py."""
        require_platform_role(user, "super_admin", "read_only_auditor")
        rows = await db.users.find(
            {"platform_role": {"$in": sorted(PLATFORM_ROLES)}},
            {"_id": 0, "id": 1, "email": 1, "platform_role": 1, "platform_role_updated_at": 1, "full_name": 1},
        ).sort("email", 1).to_list(200)
        items = []
        for row in rows:
            audit_rows = await db.audit_log.find(
                {"action": "admin.platform_role.bootstrap", "resource_id": row.get("id")},
                {"_id": 0, "ts": 1, "actor_email": 1, "metadata": 1},
            ).sort("ts", -1).to_list(1)
            last = audit_rows[0] if audit_rows else {}
            items.append({
                "user_id": row.get("id"),
                "email": row.get("email"),
                "full_name": row.get("full_name"),
                "platform_role": row.get("platform_role"),
                "set_at": row.get("platform_role_updated_at") or last.get("ts"),
                "set_by": last.get("actor_email") or "(not recorded)",
                "set_from": (last.get("metadata") or {}).get("previous_platform_role"),
            })
        await audit.record(
            action="admin.platform_roles.listed", user=user, request=request,
            resource_type="platform_roles", resource_id=None, outcome="success", status_code=200,
            metadata={"count": len(items), "roles": sorted({i["platform_role"] for i in items})},
        )
        return {"items": items, "count": len(items), "roles": sorted(PLATFORM_ROLES),
                "assignment_path": "scripts/bootstrap_platform_admin.py", "policy": "FD-2026-09-20-28"}

    @router.get("/admin/portal/users")
    async def list_users(
        request: Request,
        q: Optional[str] = Query(default=None, max_length=200),
        role: Optional[str] = Query(default=None, max_length=64),
        role_status: Optional[str] = Query(default=None, max_length=32),
        platform_role_filter: Optional[str] = Query(default=None, alias="platform_role", max_length=32),
        barn_id: Optional[str] = Query(default=None, max_length=64),
        created_from: Optional[str] = Query(default=None, max_length=40),
        created_to: Optional[str] = Query(default=None, max_length=40),
        limit: int = Query(default=25, ge=1, le=100),
        cursor: int = Query(default=0, ge=0),
        user=Depends(get_current_user),
    ):
        require_platform_role(user, *platform_authority.roles("GET /api/admin/portal/users"))  # FF-42-R001 H1
        # Build the Mongo query from optional filters.
        mongo_q: Dict[str, Any] = {}
        if role:
            mongo_q["role"] = role
        if role_status:
            mongo_q["role_status"] = role_status
        if platform_role_filter:
            mongo_q["platform_role"] = platform_role_filter
        if barn_id:
            mongo_q["barn_id"] = barn_id
        created_filter: Dict[str, Any] = {}
        if created_from:
            created_filter["$gte"] = created_from
        if created_to:
            created_filter["$lte"] = created_to
        if created_filter:
            mongo_q["created_at"] = created_filter
        if q:
            # Case-insensitive substring on email + full_name. We escape
            # regex-meta chars defensively to avoid ReDoS via crafted `q`.
            import re as _re
            safe = _re.escape(q)
            mongo_q["$or"] = [
                {"email": {"$regex": safe, "$options": "i"}},
                {"full_name": {"$regex": safe, "$options": "i"}},
            ]

        total = await db.users.count_documents(mongo_q)
        cursor_doc = db.users.find(mongo_q, _USER_SAFE_FIELDS).sort("created_at", -1).skip(cursor).limit(limit)
        items = await cursor_doc.to_list(length=limit)
        next_cursor = cursor + len(items) if (cursor + len(items)) < total else None

        await audit.record(
            action="admin.portal.read.users",
            user=user, request=request,
            resource_type="admin_portal", resource_id="users",
            outcome="success", status_code=200,
            metadata={"filter_keys": sorted([k for k in mongo_q.keys() if k != "$or"]),
                      "limit": limit, "cursor": cursor, "count": len(items)},
        )
        return {"items": items, "total": total, "limit": limit,
                "cursor": cursor, "next_cursor": next_cursor}

    @router.get("/admin/portal/users/{user_id}")
    async def get_user_detail(user_id: str, request: Request, user=Depends(get_current_user)):
        require_platform_role(user, *platform_authority.roles("GET /api/admin/portal/users/{user_id}"))  # FF-42-R001 H1
        target = await _fetch_target_user(user_id)
        if platform_role(user) in _RIDER_HEALTH_PURGE_ROLES:
            target.update(await db.users.find_one({"id": user_id}, _RIDER_HEALTH_PURGE_FIELDS) or {})

        # Barn summary (safe fields only). Codex 7A.2b round-2 fix:
        # `subscription_id` must NEVER cross the API boundary on the
        # Admin Portal — Admin-4 already enforces this on the facility
        # list/detail surface, and the locked invariant applies here
        # too. Drop the field from the projection entirely.
        barn = None
        if target.get("barn_id"):
            barn = await db.barns.find_one(
                {"id": target["barn_id"]},
                {"_id": 0, "id": 1, "name": 1, "subscription_tier_code": 1,
                 "created_at": 1},
            )

        # Horses count + small recent sample (last 5 — for context only).
        try:
            from core.leasee_grants import owner_clause  # every owner field (founder C91)
            horses_count = await db.horses.count_documents(owner_clause(user_id))
            horses_recent = await db.horses.find(
                owner_clause(user_id),
                {"_id": 0, "id": 1, "name": 1, "created_at": 1},
            ).sort("created_at", -1).limit(5).to_list(length=5)
        except Exception:
            horses_count, horses_recent = 0, []

        # Recent audit entries that reference this user.
        try:
            recent_audit = await db.audit_log.find(
                {"$or": [{"resource_id": user_id, "resource_type": "user"},
                         {"actor_email": target.get("email")}]},
                {"_id": 0, "id": 1, "ts": 1, "action": 1, "actor_email": 1,
                 "outcome": 1, "metadata": 1},
            ).sort("ts", -1).limit(10).to_list(length=10)
            for row in recent_audit:
                row["metadata"] = _scrub_metadata(row.get("metadata"))
        except Exception:
            recent_audit = []

        await audit.record(
            action="admin.portal.read.user_detail",
            user=user, request=request,
            resource_type="user", resource_id=user_id,
            outcome="success", status_code=200,
        )
        return {
            "user": target,
            "barn": barn,
            "horses": {"count": horses_count, "recent": horses_recent},
            "recent_audit": recent_audit,
            # FF-42-R001 H2: whether this reader may approve / reject / suspend / reactivate, as those routes' own gate
            # decides it (IDENTITY_FEATURES=platform_role_matrix), so the drawer offers no action the server refuses.
            # It comes with the record the actions act on: there is no moment the drawer has one without the other.
            "capabilities": {"users_write": platform_role(user) in platform_authority.roles(
                "POST /api/admin/portal/users/{user_id}/approve", sorted(_USER_FULL_MUTATION_ROLES))},
        }

    @router.get("/admin/portal/approvals")
    async def list_approvals(request: Request,
                             limit: int = Query(default=50, ge=1, le=200),
                             user=Depends(get_current_user)):
        require_platform_role(user, *platform_authority.roles("GET /api/admin/portal/approvals"))  # FF-42-R001 H1
        items = await db.users.find(
            {"role_status": "pending_review"}, _USER_SAFE_FIELDS,
        ).sort("created_at", -1).limit(limit).to_list(length=limit)
        await audit.record(
            action="admin.portal.read.approvals",
            user=user, request=request,
            resource_type="admin_portal", resource_id="approvals",
            outcome="success", status_code=200,
            metadata={"count": len(items)},
        )
        return {"items": items, "count": len(items)}

    @router.post("/admin/portal/users/{user_id}/approve")
    async def approve_user(user_id: str, body: _ApproveBody, request: Request,
                           user=Depends(get_current_user)):
        require_platform_role(user, *platform_authority.roles("POST /api/admin/portal/users/{user_id}/approve"))  # FF-42-R001 H2
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        set_doc: Dict[str, Any] = {
            "role_status": "active",
            "review_decided_at": datetime.now(timezone.utc).isoformat(),
            "review_decided_by": user["id"],
        }
        if body.barn_id:
            # Validate barn exists before assignment.
            exists = await db.barns.find_one({"id": body.barn_id}, {"_id": 0, "id": 1})
            if not exists:
                raise HTTPException(404, "Barn not found.")
            set_doc["barn_id"] = body.barn_id
        return await _apply_user_mutation(
            user_id=user_id, action="approve", actor=user, request=request,
            set_doc=set_doc, payload={"barn_id": body.barn_id},
            noop_when={"role_status": "active"},
            required=True,  # P01-E2 (D-08a): access change, fail-closed
        )

    @router.post("/admin/portal/users/{user_id}/reject")
    async def reject_user(user_id: str, body: _NoteBody, request: Request,
                          user=Depends(get_current_user)):
        require_platform_role(user, *platform_authority.roles("POST /api/admin/portal/users/{user_id}/reject"))  # FF-42-R001 H2
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        note = _normalise_note(body.review_note)
        set_doc = {
            "role_status": "rejected",
            "review_decided_at": datetime.now(timezone.utc).isoformat(),
            "review_decided_by": user["id"],
        }
        return await _apply_user_mutation(
            user_id=user_id, action="reject", actor=user, request=request,
            set_doc=set_doc, note=note, payload={"review_note": note},
            noop_when={"role_status": "rejected"},
            required=True,  # P01-E2 (D-08a): access change, fail-closed
        )

    @router.post("/admin/portal/users/{user_id}/request-info")
    async def request_info(user_id: str, body: _NoteBody, request: Request,
                           user=Depends(get_current_user)):
        require_platform_role(user)
        note = _normalise_note(body.review_note)
        set_doc = {
            "info_requested_at": datetime.now(timezone.utc).isoformat(),
            "info_requested_by": user["id"],
        }
        # request-info DOES NOT change role_status — target stays pending.
        return await _apply_user_mutation(
            user_id=user_id, action="request-info", actor=user, request=request,
            set_doc=set_doc, note=note, payload={"review_note": note},
            required=True,  # P01-E2 (D-08a): administrative mutation, fail-closed
        )

    @router.post("/admin/portal/users/{user_id}/suspend")
    async def suspend_user(user_id: str, request: Request, user=Depends(get_current_user)):
        require_platform_role(user, *platform_authority.roles("POST /api/admin/portal/users/{user_id}/suspend"))  # FF-42-R001 H2
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        set_doc = {
            "account_status": "suspended",
            "suspended_at": datetime.now(timezone.utc).isoformat(),
            "suspended_by": user["id"],
        }
        # Admin-3 (round-2 Codex blocker): suspension MUST be real, not
        # cosmetic. Revoke every outstanding refresh token for the target
        # so the suspended user cannot mint a new session via refresh
        # after their current access token expires. The get_current_user
        # gate already blocks the LIVE token on the next request — this
        # closes the refresh window. Best-effort: if the collection is
        # missing or the call errors we still return success on suspend.
        # R-487-D01: the revoke is part of this action's completion, bounded to
        # the original operation: only while the target is still suspended by
        # THIS action, and only tokens issued before it. A replay never runs it;
        # a later reactivation's new sessions are never touched.
        async def revoke_sessions(attempt) -> None:
            suspended_at = (attempt.plan.get("set") or {}).get("suspended_at")
            # The cutoff is taken before ownership is read: a token issued after a
            # reactivation that lands between the two is newer than the cutoff.
            now_iso = datetime.now(timezone.utc).isoformat()
            try:
                current = await db.users.find_one({"id": user_id}, {"_id": 0, "account_status": 1, "suspended_at": 1})
                if not suspended_at or not current or current.get("account_status") != "suspended" \
                        or current.get("suspended_at") != suspended_at:
                    return
                # While the user is still suspended by this action no session can be
                # minted, so every session issued up to the cutoff predates the
                # suspension's end. ``revoked`` is the field every refresh-token
                # reader honours (#488); the time and the reason are kept beside it.
                await db.refresh_tokens.update_many(
                    {"user_id": user_id, "revoked": {"$ne": True}, "created_at": {"$lte": now_iso}},
                    {"$set": {"revoked": True,
                              "revoked_at": now_iso,
                              "revoked_reason": "admin.user.suspend"}},
                )
            except Exception:
                logger.exception("admin.user.suspend: refresh-token revoke failed")

        return await _apply_user_mutation(
            user_id=user_id, action="suspend", actor=user, request=request,
            set_doc=set_doc,
            noop_when={"account_status": "suspended"},
            required=True,  # P01-E (D-08): critical user-state action, fail-closed
            after_effect=revoke_sessions,
        )

    @router.post("/admin/portal/users/{user_id}/reactivate")
    async def reactivate_user(user_id: str, request: Request, user=Depends(get_current_user)):
        require_platform_role(user, *platform_authority.roles("POST /api/admin/portal/users/{user_id}/reactivate"))  # FF-42-R001 H2
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        set_doc = {
            "account_status": "active",
            "reactivated_at": datetime.now(timezone.utc).isoformat(),
            "reactivated_by": user["id"],
        }
        result = await _apply_user_mutation(
            user_id=user_id, action="reactivate", actor=user, request=request,
            set_doc=set_doc,
            noop_when={"account_status": "active"},
            required=True,  # P01-E2 (D-08a): access change, fail-closed
        )
        # Reinstatement (lead, 2 Nov): a guardian's held and parked rider-assessment
        # notices are looked at again once their account is active. Best-effort; it
        # never fails the reactivation, and a no-op reactivation releases nothing.
        if not result.get("_noop"):
            try:
                await release_reinstated_notices(user, user_id, request)
            except Exception:
                logger.exception("admin.user.reactivate: held assessment notices not looked at again")
        return result

