"""routes/admin_portal/support.py — Phase Admin-7A.2b per-surface
split of the locked Admin-1..6 surface.

`portal.py::build_router` calls `register(router, ctx)`. The route map
preservation invariant from `test_admin_portal_admin7a.py` guarantees the
surface keeps registering under the same paths + methods.

The three ticket writes are fail-closed actions (G4): each runs under
core/admin_action_claims.py and needs an Idempotency-Key.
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
class _SupportStatusBody(BaseModel):
    status: str = Field(..., min_length=1, max_length=32)


class _SupportAssignBody(BaseModel):
    assignee_user_id: Optional[str] = Field(default=None, max_length=64)


class _SupportNoteBody(BaseModel):
    body: str = Field(..., min_length=1, max_length=4096)


# ----------------------------------------------------------------------
# Surface role + constant set — promoted to module scope in Admin-7A.2b
# round-2 so source-level drift guards can import them directly. Names
# preserved (leading `_`) to minimize behaviour-preserving diff.
# ----------------------------------------------------------------------
_SUPPORT_TAB_ROLES = {"super_admin", "platform_admin", "support_admin"}
# Codex round-1 fix: an assignee MUST hold one of the support-tab
# roles. billing_admin / read_only_auditor — even though they hold
# a platform_role — cannot own a ticket.
_SUPPORT_ASSIGNEE_ROLES = _SUPPORT_TAB_ROLES
_SUPPORT_VALID_STATUSES = ("new", "in_progress", "waiting", "resolved")
_SUPPORT_NOTE_MAX_LEN = 4096
_SUPPORT_SAFE_FIELDS = {
    "_id": 1, "id": 1,
    "barn_id": 1, "subject": 1, "description": 1, "channel": 1,
    "source": 1, "category": 1, "severity": 1, "page_url": 1,
    "device_context": 1, "preferred_contact": 1,
    "submitter_user_id": 1, "submitter_email": 1,
    "status": 1, "assignee_user_id": 1, "assignee_email": 1,
    "internal_notes": 1, "created_at": 1, "updated_at": 1,
    "resolved_at": 1,
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def notes_in_order(notes: Any) -> List[Any]:
    """A ticket's notes by the time each was written. They are stored in the order they were
    saved, and a note held up on its way can be saved after a later one."""
    return sorted(notes or [], key=lambda n: str(n.get("ts") or "") if isinstance(n, dict) else "")


async def check_support_change(db, action: str, data: Dict[str, Any]) -> Optional[str]:
    """Refuse a status or an assignee the ticket cannot take, and return the assignee's
    email. The editor command asks this too, before it stores its receipt: a refusal after
    that would leave the receipt unconfirmed and the ticket's controls locked."""
    if action == "status" and data.get("status") not in _SUPPORT_VALID_STATUSES:
        raise HTTPException(400, "Invalid status.")
    if action != "assign" or not data.get("assignee_user_id"):
        return None
    assignee = await db.users.find_one({"id": data["assignee_user_id"]}, {"_id": 0, "platform_role": 1, "email": 1})
    if not assignee:
        raise HTTPException(400, "Assignee user not found.")
    # Codex round-1 fix: restrict to support-capable roles only.
    # billing_admin / read_only_auditor cannot own tickets.
    if assignee.get("platform_role") not in _SUPPORT_ASSIGNEE_ROLES:
        raise HTTPException(400, "Assignee must be a support-capable platform admin.")
    return assignee.get("email")


def register(router, ctx) -> None:
    """Register this surface's routes onto `router` with the
    shared `ctx` (db, get_current_user, plus any cross-surface
    helpers needed by this surface)."""
    db = ctx.db
    get_current_user = ctx.get_current_user
    _facility_label_map = ctx.facility_label_map

    # --- Support Inbox ------------------------------------------------
    # Locked decision 1a — implement the 3 mutations now.
    # Locked decision 2a — admin-side only; no public ingestion.
    # Surface role + constant sets live at MODULE scope (above) so
    # source-level drift guards can import them.

    def _require_support_access(u: Dict[str, Any]) -> None:
        if platform_role(u) not in _SUPPORT_TAB_ROLES:
            raise HTTPException(403, "Your platform role cannot view support tickets.")

    async def _ticket(oid, *fields: str) -> Dict[str, Any]:
        row = await db.support_tickets.find_one({"_id": oid}, {"_id": 0, "id": 1, **{f: 1 for f in fields}})
        if not row:
            raise HTTPException(404, "Ticket not found.")
        return row

    async def _run(request, user, oid, action: str, payload: Dict[str, Any], prepare, effect, receipt,
                   ordered: bool = True) -> Dict[str, Any]:
        """One ticket write through the shared runner; the ticket carries its proof."""
        async def complete(attempt) -> Dict[str, Any]:
            attempt.note(**attempt.plan["intent"])
            return await receipt(attempt)

        return await claims.run(
            db, request=request, user=user, action=f"admin.portal.support.{action}",
            resource_type="support_ticket", resource_id=(await _ticket(oid))["id"], payload=payload,
            prepare=prepare, effect=effect, complete=complete, receipt=receipt, ordered=ordered,
            landed=lambda attempt: claims.landed_on(db.support_tickets, {"_id": oid}, attempt))

    @router.get("/admin/portal/support")
    async def list_support_tickets(
        request: Request,
        status: Optional[str] = Query(default=None, max_length=32),
        assignee_user_id: Optional[str] = Query(default=None, max_length=64),
        barn_id: Optional[str] = Query(default=None, max_length=64),
        q: Optional[str] = Query(default=None, max_length=200),
        limit: int = Query(default=25, ge=1, le=100),
        cursor: int = Query(default=0, ge=0),
        user=Depends(get_current_user),
    ):
        require_platform_role(user)
        _require_support_access(user)
        mongo_q: Dict[str, Any] = {}
        if status:
            mongo_q["status"] = status
        if assignee_user_id:
            mongo_q["assignee_user_id"] = assignee_user_id
        if barn_id:
            mongo_q["barn_id"] = barn_id
        if q:
            safe = _re_module.escape(q)
            mongo_q["$or"] = [
                {"subject": {"$regex": safe, "$options": "i"}},
                {"submitter_email": {"$regex": safe, "$options": "i"}},
            ]
        total = await db.support_tickets.count_documents(mongo_q)
        # Roster view — pure inclusion projection (Mongo doesn't allow
        # mixed include/exclude). `internal_notes` and `description`
        # are intentionally OMITTED here; they only surface in detail.
        _ROSTER_FIELDS = {
            "_id": 1, "id": 1, "barn_id": 1, "subject": 1, "channel": 1,
            "source": 1, "category": 1, "severity": 1,
            "submitter_user_id": 1, "submitter_email": 1,
            "status": 1, "assignee_user_id": 1, "assignee_email": 1,
            "created_at": 1, "updated_at": 1, "resolved_at": 1,
        }
        rows = await db.support_tickets.find(
            mongo_q, _ROSTER_FIELDS,
        ).sort("updated_at", -1).skip(cursor).limit(limit).to_list(length=limit)
        labels = await _facility_label_map([r.get("barn_id") for r in rows])
        for row in rows:
            row["facility_name"] = labels.get(row.get("barn_id"))
            # Scrub free-text on the roster surface too — subject can
            # contain Stripe IDs or sensitive substrings.
            if row.get("subject"):
                row["subject"] = _scrub_text(row["subject"])
        rows = [_attach_admin_ref("st", r) for r in rows]
        next_cursor = cursor + len(rows) if (cursor + len(rows)) < total else None
        await audit.record(
            action="admin.portal.read.support",
            user=user, request=request,
            resource_type="admin_portal", resource_id="support",
            outcome="success", status_code=200,
            metadata={"limit": limit, "cursor": cursor, "count": len(rows)},
        )
        return {"items": rows, "total": total, "limit": limit,
                "cursor": cursor, "next_cursor": next_cursor}

    @router.get("/admin/portal/support/{ticket_ref}")
    async def get_support_ticket(ticket_ref: str, request: Request,
                                 user=Depends(get_current_user)):
        require_platform_role(user)
        _require_support_access(user)
        oid = _resolve_admin_ref("st", ticket_ref)
        ticket = await db.support_tickets.find_one({"_id": oid}, _SUPPORT_SAFE_FIELDS)
        if not ticket:
            raise HTTPException(404, "Ticket not found.")
        local_id = ticket.get("id")
        # Codex round-1 fix: scrub free-text fields before they cross
        # the API boundary. A note body or description could carry a
        # Stripe id or other sensitive substring; redact it without
        # touching the underlying ticket record.
        if ticket.get("description"):
            ticket["description"] = _scrub_text(ticket["description"])
        if ticket.get("internal_notes"):
            ticket["internal_notes"] = notes_in_order(ticket["internal_notes"])
            for n in ticket["internal_notes"]:
                if isinstance(n, dict) and n.get("body"):
                    n["body"] = _scrub_text(n["body"])
        if ticket.get("subject"):
            ticket["subject"] = _scrub_text(ticket["subject"])
        # Recent activity for this ticket — audit_log only (decision 7a).
        # What was done to the ticket, not who opened it: served reads are left out inside
        # the query, so the twenty are the newest rows that are kept (G1a-2).
        recent_audit = await db.audit_log.find(
            {"$and": [{"resource_id": local_id, "resource_type": "support_ticket"},
                      audit.not_a_served_read()]},
            {"_id": 0, "id": 1, "ts": 1, "action": 1, "actor_email": 1,
             "outcome": 1, "metadata": 1},
        ).sort("ts", -1).limit(20).to_list(length=20)
        for r in recent_audit:
            r["metadata"] = _scrub_metadata(r.get("metadata"))
        ticket = _attach_admin_ref("st", ticket)
        await audit.record(
            action="admin.portal.read.support_detail",
            user=user, request=request,
            resource_type="support_ticket", resource_id=local_id,
            outcome="success", status_code=200,
        )
        return {"ticket": ticket, "recent_activity": recent_audit}

    @router.post("/admin/portal/support/{ticket_ref}/status")
    async def support_change_status(ticket_ref: str, body: _SupportStatusBody,
                                    request: Request,
                                    user=Depends(get_current_user)):
        require_platform_role(user)
        _require_support_access(user)
        oid = _resolve_admin_ref("st", ticket_ref)

        # D-08a: an administrative mutation, fail-closed, under a durable identity
        # (core/admin_action_claims.py), as are the assignment and the note below.
        async def prepare() -> Dict[str, Any]:
            await check_support_change(db, "status", body.model_dump())
            found = await _ticket(oid, "status")
            return {"intent": {"before": found.get("status"), "after": body.status},
                    "found": {"status": found.get("status")}}

        async def effect(attempt) -> Optional[bool]:
            # Written over the status the intent row names, or not at all. $max, here and below: two
            # writes of different kinds can land in either order, and updated_at never goes back.
            now = _now_iso()
            change = {"status": body.status, **({"resolved_at": now} if body.status == "resolved" else {})}
            return claims.matched(await db.support_tickets.update_one(
                {"_id": oid, **attempt.plan["found"], **attempt.absent()}, attempt.stamp({"$set": change, "$max": {"updated_at": now}})))

        async def receipt(attempt) -> Dict[str, Any]:
            return {"ok": True, "status": attempt.plan["intent"]["after"]}

        return await _run(request, user, oid, "status_change", {"ticket_ref": ticket_ref, "status": body.status},
                          prepare, effect, receipt)

    @router.post("/admin/portal/support/{ticket_ref}/assign")
    async def support_assign(ticket_ref: str, body: _SupportAssignBody,
                             request: Request,
                             user=Depends(get_current_user)):
        require_platform_role(user)
        _require_support_access(user)
        oid = _resolve_admin_ref("st", ticket_ref)
        assignee: Dict[str, Optional[str]] = {}

        async def prepare() -> Dict[str, Any]:
            # The email is written to the ticket and kept off the action record.
            assignee["email"] = await check_support_change(db, "assign", body.model_dump())
            found = await _ticket(oid, "assignee_user_id")
            return {"intent": {"before_user_id": found.get("assignee_user_id"),
                               "after_user_id": body.assignee_user_id},
                    "found": {"assignee_user_id": found.get("assignee_user_id")}}

        async def effect(attempt) -> Optional[bool]:
            return claims.matched(await db.support_tickets.update_one(
                {"_id": oid, **attempt.plan["found"], **attempt.absent()},
                attempt.stamp({"$set": {"assignee_user_id": body.assignee_user_id,
                                        "assignee_email": assignee["email"]},
                               "$max": {"updated_at": _now_iso()}})))

        async def receipt(attempt) -> Dict[str, Any]:
            return {"ok": True, "assignee_user_id": attempt.plan["intent"]["after_user_id"]}

        return await _run(request, user, oid, "assign",
                          {"ticket_ref": ticket_ref, "assignee_user_id": body.assignee_user_id},
                          prepare, effect, receipt)

    @router.post("/admin/portal/support/{ticket_ref}/notes")
    async def support_add_note(ticket_ref: str, body: _SupportNoteBody,
                               request: Request,
                               user=Depends(get_current_user)):
        require_platform_role(user)
        _require_support_access(user)
        oid = _resolve_admin_ref("st", ticket_ref)

        # CRITICAL: the note body MUST NEVER reach audit metadata. Only
        # `note_present: true` is logged (founder-locked guardrail), and the
        # action record keeps the note's time, never its text.
        async def prepare() -> Dict[str, Any]:
            return {"intent": {"note_present": True}, "ts": _now_iso()}

        async def effect(attempt) -> Optional[bool]:
            note = {"id": attempt.entry_id("note"), "author_user_id": user.get("id"),
                    "author_email": user.get("email"), "ts": attempt.plan["ts"], "body": body.body}
            return claims.matched(await db.support_tickets.update_one(
                {"_id": oid, **attempt.absent()},
                attempt.stamp({"$push": {"internal_notes": note}, "$max": {"updated_at": _now_iso()}})))

        async def receipt(attempt) -> Dict[str, Any]:
            return {"ok": True, "note_id": attempt.entry_id("note")}

        # A note replaces nothing, so a newer note never refuses an older one.
        return await _run(request, user, oid, "add_note", {"ticket_ref": ticket_ref, "body": body.body},
                          prepare, effect, receipt, ordered=False)
