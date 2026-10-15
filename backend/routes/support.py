"""Authenticated support intake for pilot testers.

This is intentionally not an anonymous public helpdesk endpoint. Signed-in
users can file a support ticket that lands in the existing Admin Portal
support inbox, while audit metadata records only non-sensitive routing facts.
"""
from __future__ import annotations

import uuid
import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator
from pymongo.errors import DuplicateKeyError

from core import audit
from core.tenancy import resolve_barn_id


SUPPORT_CATEGORIES = {
    "bug",
    "access",
    "billing",
    "data",
    "workflow",
    "feedback",
    "other",
}
SUPPORT_SEVERITIES = {"low", "medium", "high", "urgent"}
DEFAULT_STATUS = "new"
logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean_text(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Input should be a valid string")
    cleaned = value.strip()
    return cleaned or None


class SupportTicketCreate(BaseModel):
    request_id: Optional[str] = Field(default=None, min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    category: str = Field(default="bug", max_length=32)
    severity: str = Field(default="medium", max_length=32)
    subject: str = Field(..., min_length=3, max_length=140)
    message: str = Field(..., min_length=10, max_length=4000)
    page_url: Optional[str] = Field(default=None, max_length=500)
    device_context: Optional[str] = Field(default=None, max_length=500)
    preferred_contact: Optional[str] = Field(default="app", max_length=40)

    @field_validator(
        "category",
        "severity",
        "subject",
        "message",
        "page_url",
        "device_context",
        "preferred_contact",
        mode="before",
    )
    @classmethod
    def trim_text(cls, value):  # noqa: N805
        return _clean_text(value)

    @field_validator("category")
    @classmethod
    def valid_category(cls, value):  # noqa: N805
        normalized = (value or "bug").strip().lower()
        if normalized not in SUPPORT_CATEGORIES:
            raise ValueError("Invalid support category")
        return normalized

    @field_validator("severity")
    @classmethod
    def valid_severity(cls, value):  # noqa: N805
        normalized = (value or "medium").strip().lower()
        if normalized not in SUPPORT_SEVERITIES:
            raise ValueError("Invalid support severity")
        return normalized


def _safe_user_context(user: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "role": user.get("role"),
        "platform_role": user.get("platform_role"),
        "barn_id": resolve_barn_id(user),
        "barn_name": user.get("barn_name"),
        "account_type": user.get("account_type"),
        "customer_type": user.get("customer_type"),
        "membership_status": user.get("membership_status"),
    }


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(prefix="/support", tags=["support"])

    def command_hash(user, request_id):
        return hashlib.sha256(json.dumps([user.get("id"), resolve_barn_id(user), request_id], separators=(",", ":")).encode()).hexdigest()

    def receipt_projection(ticket):
        return {"ok": True, "ticket": {"id": ticket["id"], "admin_ref": f"st_{ticket['_id']}",
                **{key: ticket.get(key) for key in ("status", "category", "severity", "created_at")}}}

    async def receipt(user, request_id):
        identity = command_hash(user, request_id)
        return await db.support_tickets.find_one({"_id": ObjectId(identity[:24]),
            "create_command_hash": identity, "submitter_user_id": user.get("id"), "barn_id": resolve_barn_id(user)})

    @router.get("/tickets/create-receipts/{request_id}")
    async def get_create_receipt(request_id: str, response: Response, user=Depends(get_current_user)):
        response.headers["Cache-Control"] = "no-store, private"
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,100}", request_id):
            raise HTTPException(422, "Invalid support request identifier")
        ticket = await receipt(user, request_id)
        if not ticket:
            raise HTTPException(404, "Support receipt is unavailable. Keep this request for reconciliation.")
        return receipt_projection(ticket)

    @router.post("/tickets", status_code=201)
    async def create_support_ticket(
        body: SupportTicketCreate,
        request: Request,
        user=Depends(get_current_user),
    ):
        fingerprint = hashlib.sha256(json.dumps(body.model_dump(exclude={"request_id"}), sort_keys=True, separators=(",", ":")).encode()).hexdigest()

        def replay(existing):
            if existing.get("create_request_sha256") != fingerprint:
                raise HTTPException(409, "This support request identifier belongs to different input. Check its receipt before sending again.")
            return receipt_projection(existing)

        if body.request_id:
            existing = await receipt(user, body.request_id)
            if existing:
                return replay(existing)
        ticket_id = f"ticket_{uuid.uuid4()}"
        now = _now_iso()
        barn_id = resolve_barn_id(user)
        ticket = {
            "_id": ObjectId(),
            "id": ticket_id,
            "barn_id": barn_id,
            "subject": body.subject,
            "description": body.message,
            "channel": "in_app_pilot",
            "source": "pilot_support_form",
            "category": body.category,
            "severity": body.severity,
            "page_url": body.page_url,
            "device_context": body.device_context,
            "preferred_contact": body.preferred_contact,
            "submitter_user_id": user.get("id"),
            "submitter_email": user.get("email"),
            "submitter_name": user.get("full_name"),
            "submitter_context": _safe_user_context(user),
            "status": DEFAULT_STATUS,
            "assignee_user_id": None,
            "assignee_email": None,
            "internal_notes": [],
            "created_at": now,
            "updated_at": now,
            "resolved_at": None,
        }
        if body.request_id:
            identity = command_hash(user, body.request_id)
            ticket.update({"_id": ObjectId(identity[:24]), "create_command_hash": identity,
                           "create_request_sha256": fingerprint})
        try:
            await db.support_tickets.insert_one(ticket)
        except DuplicateKeyError:
            existing = await receipt(user, body.request_id) if body.request_id else None
            if existing is None:
                raise HTTPException(503, "Support receipt is unavailable. Keep this request for reconciliation.")
            return replay(existing)
        try:
            await audit.record(
            action="support.ticket.create",
            user=user,
            request=request,
            resource_type="support_ticket",
            resource_id=ticket_id,
            outcome="success",
            status_code=201,
            metadata={
                "category": body.category,
                "severity": body.severity,
                "channel": ticket["channel"],
                "message_present": True,
                "page_url_present": bool(body.page_url),
                "device_context_present": bool(body.device_context),
            },
            )
        except Exception as exc:
            # The ticket row is already durable; do not turn an auxiliary
            # audit failure into a misleading invitation to send it twice.
            logger.warning("Support auxiliary audit unavailable (%s)", type(exc).__name__)
        return receipt_projection(ticket)

    @router.get("/tickets/{ticket_id}")
    async def get_own_support_ticket(ticket_id: str, user=Depends(get_current_user)):
        if not ticket_id.startswith("ticket_"):
            raise HTTPException(404, "Ticket not found.")
        ticket = await db.support_tickets.find_one(
            {"id": ticket_id, "submitter_user_id": user.get("id")},
            {
                "_id": 0,
                "id": 1,
                "subject": 1,
                "status": 1,
                "category": 1,
                "severity": 1,
                "created_at": 1,
                "updated_at": 1,
                "resolved_at": 1,
            },
        )
        if not ticket:
            raise HTTPException(404, "Ticket not found.")
        return {"ticket": ticket}

    return router
