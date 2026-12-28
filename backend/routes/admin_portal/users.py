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

from core import audit
from core import platform_authority, privileged_session
from core import admin_action_claims as claims
from core.admin_action_claims import matched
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


# What each action that writes ``account_status`` answers for a deleted account. Either one would take the account out of
# the purge and the hourly deletion steps, which look for "deleted".
_DELETED_REFUSAL = {
    "suspend": "This account was deleted, so it can't be suspended.",
    "reactivate": "This account was deleted, so it can't be reactivated.",
}


def _is_deleted(user_doc: Dict[str, Any]) -> bool:
    return str(user_doc.get("account_status") or "").strip().lower() == "deleted"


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
        if action in _DELETED_REFUSAL and _is_deleted(target):
            raise HTTPException(409, _DELETED_REFUSAL[action])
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

    # FF-42-R002 (2), the Care and Safety ruling on #1672 (8136587341): approve, reject and request-info run under the
    # shared runner (core/admin_action_claims.py), as suspend and reactivate do (G6), with no switch: one request gets
    # the outcome it got before, and only crossing requests and resends change, each refusing a second write. Approve
    # and reject share one order group, so of two crossing decisions the one that lands second is refused, and each
    # lands only over the role_status its intent read. Request-info changes no role_status but its guard includes it:
    # one read before a decision lands is refused once the decision has landed, and a decision crossing a request-info
    # lands over the state it read. The portal sends all three through admin_user_action_editor, whose receipt id is
    # the action's identity (core/admin_editor_commands.ALIAS_MAP); a direct call needs an Idempotency-Key.
    _REVIEW_ORDER = "user_review_decision"

    async def _review_change(*, user_id: str, action: str, actor: Dict[str, Any], request: Request, changes,
                             note: Optional[str] = None, noop_status: Optional[str] = None,
                             order_group: Optional[str] = None) -> Dict[str, Any]:
        """One review action under the runner. ``changes(now)`` gives the fields it sets (it may refuse, as approve's
        barn check does); ``noop_status``: the role_status that leaves nothing to do (the no-op body, no audit row)."""
        common = {"note_present": bool(note)}

        async def prepare() -> Dict[str, Any]:
            before = await _fetch_target_user(user_id)
            _check_user_mutation_allowed(actor, before, action)
            if noop_status is not None and before.get("role_status") == noop_status:
                raise claims.NoEffect({**before, "_noop": True}, status=before.get("role_status"))
            set_doc = await changes(datetime.now(timezone.utc).isoformat())
            if note is not None:
                set_doc["review_note"] = note
            masked = (before.get("email") or "").split("@")[0][:3] + "…"
            return {"intent": {"before": _user_status_snapshot(before), **common, "target_email_masked": masked},
                    "found": {"role_status": before.get("role_status")}, "set": set_doc}

        async def effect(attempt) -> Optional[bool]:
            applied = matched(await db.users.update_one(
                {"id": user_id, **attempt.plan["found"], **attempt.absent()},
                attempt.stamp({"$set": attempt.plan["set"]})))
            if applied is False:
                # Nothing was written; a fresh read says why. Gone: 404. Anything else: the account changed.
                try:
                    await _fetch_target_user(user_id)
                except HTTPException:
                    raise
                except Exception:
                    logger.exception("admin.user.%s: the account could not be read after its write matched nothing",
                                     action)
            return applied

        async def receipt(attempt) -> Dict[str, Any]:
            after = await db.users.find_one({"id": user_id}, _USER_SAFE_FIELDS) or {"id": user_id}
            if attempt.no_change:
                return {**after, "role_status": attempt.no_change_status, "_noop": True}
            return after

        async def complete(attempt) -> Dict[str, Any]:
            answer = await receipt(attempt)
            attempt.note(**attempt.plan["intent"], after=_user_status_snapshot(answer))
            return answer

        return await claims.run(
            db, request=request, user=actor, action=f"admin.user.{action.replace('-', '_')}", resource_type="user",
            resource_id=user_id, payload={"user_id": user_id}, prepare=prepare, effect=effect,
            complete=complete, receipt=receipt, order_group=order_group,
            landed=lambda attempt: claims.landed_on(db.users, {"id": user_id}, attempt))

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

        # Recent audit entries that reference this user: what was done, not who looked.
        # Reads that were served (the portal's and Assist's) are left out inside the query,
        # so the ten are the newest rows that are kept; the Audit Logs trail shows the reads.
        # The rows by this user are matched by their email only when there is one: an
        # {"actor_email": None} arm would match every row that has no actor email.
        about_user = [{"resource_id": user_id, "resource_type": "user"}]
        target_email = target.get("email")
        if isinstance(target_email, str) and target_email.strip():
            about_user.append({"actor_email": target_email})
        try:
            recent_audit = await db.audit_log.find(
                {"$and": [{"$or": about_user}, audit.not_a_served_read()]},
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

        async def changes(now: str) -> Dict[str, Any]:
            set_doc: Dict[str, Any] = {"role_status": "active", "review_decided_at": now,
                                       "review_decided_by": user["id"]}
            if body.barn_id:
                # Validate barn exists before assignment.
                exists = await db.barns.find_one({"id": body.barn_id}, {"_id": 0, "id": 1})
                if not exists:
                    raise HTTPException(404, "Barn not found.")
                set_doc["barn_id"] = body.barn_id
            return set_doc
        return await _review_change(user_id=user_id, action="approve", actor=user, request=request, changes=changes,
                                    noop_status="active", order_group=_REVIEW_ORDER)

    @router.post("/admin/portal/users/{user_id}/reject")
    async def reject_user(user_id: str, body: _NoteBody, request: Request,
                          user=Depends(get_current_user)):
        require_platform_role(user, *platform_authority.roles("POST /api/admin/portal/users/{user_id}/reject"))  # FF-42-R001 H2
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        note = _normalise_note(body.review_note)

        async def changes(now: str) -> Dict[str, Any]:
            return {"role_status": "rejected", "review_decided_at": now, "review_decided_by": user["id"]}
        return await _review_change(user_id=user_id, action="reject", actor=user, request=request, changes=changes,
                                    note=note, noop_status="rejected", order_group=_REVIEW_ORDER)

    @router.post("/admin/portal/users/{user_id}/request-info")
    async def request_info(user_id: str, body: _NoteBody, request: Request,
                           user=Depends(get_current_user)):
        require_platform_role(user)
        note = _normalise_note(body.review_note)

        async def changes(now: str) -> Dict[str, Any]:
            # request-info DOES NOT change role_status — target stays pending.
            return {"info_requested_at": now, "info_requested_by": user["id"]}
        return await _review_change(user_id=user_id, action="request-info", actor=user, request=request,
                                    changes=changes, note=note)

    # Suspend and reactivate both write account_status: of the two, one that lands after a later one is
    # refused (core/admin_action_claims.py, "Order between different keys").
    _STATUS_ORDER = "user_account_status"

    async def _status_change(*, user_id: str, action: str, actor: Dict[str, Any], request: Request,
                             to_status: str, at_field: str, by_field: str, follow_up) -> Dict[str, Any]:
        """G6: suspend and reactivate under the shared runner (core/admin_action_claims.py), with a durable
        identity: a lost answer is confirmed by sending the same Idempotency-Key again, and the editor command
        closes a refused one. Each lands only over the account_status its intent read, in one order group.
        Its answers are as before: 404, the deleted-account 409 (also when the deletion lands after the read),
        the no-op body with ``_noop`` (an account already in that state: nothing written, no audit row), and
        the account's safe fields, with the runner's audit summary. ``follow_up(attempt)`` runs in
        ``complete``, so a settled resend runs it again."""
        common = {"note_present": False}

        async def prepare() -> Dict[str, Any]:
            before = await _fetch_target_user(user_id)
            _check_user_mutation_allowed(actor, before, action)
            if before.get("account_status") == to_status:
                raise claims.NoEffect({**before, "_noop": True}, status=before.get("account_status"))
            masked = (before.get("email") or "").split("@")[0][:3] + "…"
            return {"intent": {"before": _user_status_snapshot(before), **common, "target_email_masked": masked},
                    "found": {"account_status": before.get("account_status")},
                    "now": datetime.now(timezone.utc).isoformat()}

        async def effect(attempt) -> Optional[bool]:
            applied = matched(await db.users.update_one(
                {"id": user_id, **attempt.plan["found"], **attempt.absent()},
                attempt.stamp({"$set": {"account_status": to_status, at_field: attempt.plan["now"],
                                        by_field: attempt.actor.get("id")}})))
            if applied is False:
                # The store said nothing was written; a fresh read says why (#2058). Gone: 404. Deleted: its own
                # words, and the account stays where the purge finds it. Anything else, or a read that fails:
                # the account changed, and nothing was written either way.
                try:
                    now = await _fetch_target_user(user_id)
                except HTTPException:
                    raise
                except Exception:
                    logger.exception("admin.user.%s: the account could not be read after its write matched nothing",
                                     action)
                    return False
                if _is_deleted(now):
                    raise HTTPException(409, _DELETED_REFUSAL[action])
            return applied

        async def receipt(attempt) -> Dict[str, Any]:
            after = await db.users.find_one({"id": user_id}, _USER_SAFE_FIELDS) or {"id": user_id}
            if attempt.no_change:
                # A replayed no-op says what the action found, never today's account as its finding.
                return {**after, "account_status": attempt.no_change_status, "_noop": True}
            return after

        async def complete(attempt) -> Dict[str, Any]:
            await follow_up(attempt)
            answer = await receipt(attempt)
            attempt.note(**attempt.plan["intent"], after=_user_status_snapshot(answer))
            return answer

        return await claims.run(
            db, request=request, user=actor, action=f"admin.user.{action}", resource_type="user",
            resource_id=user_id, payload={"user_id": user_id}, prepare=prepare, effect=effect,
            complete=complete, receipt=receipt, order_group=_STATUS_ORDER,
            landed=lambda attempt: claims.landed_on(db.users, {"id": user_id}, attempt))

    @router.post("/admin/portal/users/{user_id}/suspend")
    async def suspend_user(user_id: str, request: Request, user=Depends(get_current_user)):
        require_platform_role(user, *platform_authority.roles("POST /api/admin/portal/users/{user_id}/suspend"))  # FF-42-R001 H2
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up

        async def end_sessions(attempt) -> None:
            # Suspension is real, not cosmetic. Every privileged session of the account is revoked; if that
            # write fails the action fails (uncertain), and the same key sent again settles it and revokes again.
            await privileged_session.revoke_all(db, user_id, "admin.user.suspend")
            # Admin-3: refresh tokens too, best-effort as before. A suspended account is refused on refresh and on
            # every request whatever this write did (the PR names both lines).
            try:
                await db.refresh_tokens.update_many(
                    {"user_id": user_id, "revoked": {"$ne": True}},
                    {"$set": {"revoked": True,
                              "revoked_at": datetime.now(timezone.utc).isoformat(),
                              "revoked_reason": "admin.user.suspend"}},
                )
            except Exception:
                logger.exception("admin.user.suspend: refresh-token revoke failed")

        # P01-E (D-08): a critical user-state action, fail-closed.
        return await _status_change(user_id=user_id, action="suspend", actor=user, request=request,
                                    to_status="suspended", at_field="suspended_at", by_field="suspended_by",
                                    follow_up=end_sessions)

    @router.post("/admin/portal/users/{user_id}/reactivate")
    async def reactivate_user(user_id: str, request: Request, user=Depends(get_current_user)):
        require_platform_role(user, *platform_authority.roles("POST /api/admin/portal/users/{user_id}/reactivate"))  # FF-42-R001 H2
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up

        async def look_again(attempt) -> None:
            # Reinstatement (lead, 2 Nov): a guardian's held and parked rider-assessment notices are looked at
            # again once their account is active. Best-effort, never fails the reactivation; idempotent, so a
            # settled resend sends nothing new.
            try:
                await release_reinstated_notices(user, user_id, request)
            except Exception:
                logger.exception("admin.user.reactivate: held assessment notices not looked at again")

        # D-08a (G6): an access change, fail-closed.
        return await _status_change(user_id=user_id, action="reactivate", actor=user, request=request,
                                    to_status="active", at_field="reactivated_at", by_field="reactivated_by",
                                    follow_up=look_again)

