"""routes/provider_client_requests.py — provider-initiated client access
requests (FD-2026-09-28-38 item 3, Phase A). See core/provider_client_requests.py.

Provider side (gated by the ``client_invites`` capability of the Provider plan):
  POST /service-provider/client-requests            {email, message?}
  GET  /service-provider/client-requests
  POST /service-provider/client-requests/{id}/cancel

Owner side (any signed-in user; requests addressed to them by user id):
  GET  /me/client-requests                          pending requests + the owner's horses
  POST /me/client-requests/{id}/approve             {horse_ids}
  POST /me/client-requests/{id}/decline
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field

from core import audit
from core import provider_client_requests as pcr
from core.provider_access import is_provider_user
from core.provider_entitlements import require_provider_capability
from core.minor_communication import resolve_delivery_recipients
from core.provider_kyc import notify_inbox
from mailer import send as mailer_send


class ClientRequestIn(BaseModel):
    email: EmailStr
    message: Optional[str] = Field(None, max_length=500)


class ApproveIn(BaseModel):
    horse_ids: List[str] = Field(..., min_length=1, max_length=50)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-client-requests"])

    async def _gate(user, request: Request, resource_id: Optional[str] = None):
        if not is_provider_user(user):
            raise HTTPException(403, "Service provider account required")
        await require_provider_capability(db, user, pcr.CAPABILITY, request=request,
                                          resource_type="provider_client_request", resource_id=resource_id)

    @router.post("/service-provider/client-requests")
    async def create_request(body: ClientRequestIn, request: Request, user=Depends(get_current_user)):
        await _gate(user, request)
        email = body.email.strip().lower()
        if email == (user.get("email") or "").strip().lower():
            raise HTTPException(422, "That is your own address.")
        owner = await db.users.find_one({"email": email}, {"_id": 0, "id": 1, "email": 1, "full_name": 1, "role": 1})
        dup_query = {"provider_user_id": user["id"], "status": pcr.STATUS_PENDING}
        dup_query.update({"owner_user_id": owner["id"]} if owner else {"owner_email": email, "owner_user_id": None})
        dup = await db[pcr.COLLECTION].find_one(dup_query, {"_id": 0, "id": 1, "expires_at": 1})
        if dup and not pcr.is_expired(dup):
            raise HTTPException(409, "You already have a pending request with this client.")
        now = pcr.now_utc()
        # Phase B (FD-2026-09-28-38 item 3): a client not yet on EquineSync gets a
        # request that waits for them and an email with a signup link; the request
        # attaches to their account when they sign up with this email.
        row = pcr.new_request(provider=user, owner=owner or {"email": email}, message=body.message, now=now)
        from core.provider_editor_commands import stamp
        stamp(row)
        await db[pcr.COLLECTION].insert_one(dict(row))

        category_label = {"vet": "veterinarian", "farrier": "farrier"}.get(row["provider_category"], "care provider")
        base_url = (os.environ.get("APP_BASE_URL") or "http://localhost:3000").rstrip("/")
        # Mail is a courtesy; the inbox row (known owner) or the waiting request
        # (unknown address) is the record, and mail never blocks the request.
        mail: Dict[str, Any] = {"status": "not_sent", "deliveries": 0, "held": 0}
        try:
            if owner:
                await notify_inbox(
                    db, owner["id"], event_type="provider_client_request.received", category="provider_access",
                    title=f"{row['provider_name']} asked to see your horses' records",
                    summary=(f"{row['provider_name']} ({category_label}) asked to be added as your provider. "
                             f"Review the request and choose which horses to share; nothing is shared until you approve."),
                    resource_id=row["id"], now=now,
                )
                # A known owner goes through the minor-safety chokepoint
                # (FD-2026-09-20-03): a minor's guardian is copied or written to
                # instead, and a held recipient gets nothing on this channel.
                resolved = await resolve_delivery_recipients(
                    db, channel="email", recipient_user_ids=[owner["id"]],
                    source={"kind": "provider_client_request", "id": row["id"]}, template=None,
                    actor_user=user, request=request,
                )
                mail["held"] = len(resolved.get("held") or [])
                mail["delivery_recipient_policy"] = resolved.get("policy")
                for d in resolved.get("deliveries") or []:
                    sent = await mailer_send(
                        d["address"],
                        f"{row['provider_name']} would like to see your horse's records on EquineSync",
                        template="provider_client_request",
                        variables={
                            "owner_name": owner.get("full_name") or "there",
                            "provider_name": row["provider_name"],
                            "category_label": category_label,
                            "message_block": (f"Their note: {row['message']}" if row.get("message") else ""),
                            "review_url": f"{base_url}/owner-portal",
                            "ttl_days": pcr.TTL_DAYS,
                        },
                    )
                    mail["deliveries"] += 1
                    mail["status"] = (sent or {}).get("status") or "sent"
            else:
                # Phase B: no account, so no user to resolve. A signup notice to
                # an address, the same class as onboarding_invite; its template is
                # on NOTICE_TEMPLATE_ALLOWLIST for that reason.
                sent = await mailer_send(
                    email,
                    f"{row['provider_name']} invited you to EquineSync",
                    template="provider_client_request_signup",
                    variables={
                        "provider_name": row["provider_name"],
                        "category_label": category_label,
                        "message_block": (f"Their note: {row['message']}" if row.get("message") else ""),
                        "signup_url": f"{base_url}/signup?role=horse_owner&email={quote(email)}&client_request=1",
                        "ttl_days": pcr.TTL_DAYS,
                    },
                )
                mail["deliveries"] = 1
                mail["status"] = (sent or {}).get("status") or "sent"
        except Exception as ex:
            mail.update({"status": "error", "error_class": type(ex).__name__})
        await db[pcr.COLLECTION].update_one({"id": row["id"]}, {"$set": {"mail": mail}})
        await audit.record(
            action="provider_client_request.created", user=user, request=request,
            resource_type="provider_client_request", resource_id=row["id"],
            metadata={"owner_user_id": (owner or {}).get("id"), "awaiting_signup": row["awaiting_signup"],
                      "provider_category": row["provider_category"], "mail_status": (mail or {}).get("status")},
        )
        return pcr.view(row)

    @router.get("/service-provider/client-requests")
    async def list_requests(request: Request, user=Depends(get_current_user)):
        await _gate(user, request)
        rows = await db[pcr.COLLECTION].find({"provider_user_id": user["id"]}, {"_id": 0}).sort([("created_at", -1)]).to_list(length=200)
        return [pcr.view(r) for r in rows]

    @router.post("/service-provider/client-requests/{request_id}/cancel")
    async def cancel_request(request_id: str, request: Request, user=Depends(get_current_user)):
        await _gate(user, request, request_id)
        row = await db[pcr.COLLECTION].find_one({"id": request_id, "provider_user_id": user["id"]}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Request not found")
        if row.get("status") != pcr.STATUS_PENDING:
            raise HTTPException(409, f"This request is {row.get('status')}.")
        ts = pcr.iso(pcr.now_utc())
        await db[pcr.COLLECTION].update_one({"id": request_id}, {"$set": {"status": pcr.STATUS_CANCELLED, "cancelled_at": ts, "updated_at": ts}})
        await audit.record(action="provider_client_request.cancelled", user=user, request=request,
                           resource_type="provider_client_request", resource_id=request_id)
        return pcr.view({**row, "status": pcr.STATUS_CANCELLED, "cancelled_at": ts})

    # ---------------- owner side ----------------

    @router.get("/me/client-requests")
    async def my_requests(user=Depends(get_current_user)):
        rows = await db[pcr.COLLECTION].find({"owner_user_id": user["id"]}, {"_id": 0}).sort([("created_at", -1)]).to_list(length=100)
        horses = await pcr.owner_horses(db, user)
        return {
            "requests": [pcr.view(r) for r in rows],
            "horses": [{"id": h.get("id"), "name": h.get("name"), "barn_id": h.get("barn_id")} for h in horses],
        }

    async def _owner_pending(user, request_id: str):
        row = await db[pcr.COLLECTION].find_one({"id": request_id, "owner_user_id": user["id"]}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Request not found")
        if row.get("status") != pcr.STATUS_PENDING:
            raise HTTPException(409, f"This request is {row.get('status')}.")
        if pcr.is_expired(row):
            raise HTTPException(409, "This request has expired; ask the provider to send it again.")
        return row

    @router.post("/me/client-requests/{request_id}/approve")
    async def approve_request(request_id: str, body: ApproveIn, request: Request, user=Depends(get_current_user)):
        row = await _owner_pending(user, request_id)
        try:
            updated = await pcr.approve(db, row=row, owner=user, horse_ids=list(dict.fromkeys(body.horse_ids)), request=request)
        except ValueError as ex:
            raise HTTPException(403, str(ex))
        now = pcr.now_utc()
        await notify_inbox(
            db, row["provider_user_id"], event_type="provider_client_request.approved", category="provider_access",
            title=f"{user.get('full_name') or 'A client'} approved your request",
            summary=f"You now have access to {len(updated['grant_ids'])} horse{'s' if len(updated['grant_ids']) != 1 else ''}. They appear in your operating center.",
            resource_id=request_id, now=now,
        )
        await audit.record(action="provider_client_request.approved", user=user, request=request,
                           resource_type="provider_client_request", resource_id=request_id,
                           metadata={"horse_ids": updated["horse_ids"], "grant_ids": updated["grant_ids"]})
        return pcr.view(updated)

    @router.post("/me/client-requests/{request_id}/decline")
    async def decline_request(request_id: str, request: Request, user=Depends(get_current_user)):
        row = await _owner_pending(user, request_id)
        ts = pcr.iso(pcr.now_utc())
        await db[pcr.COLLECTION].update_one({"id": request_id}, {"$set": {"status": pcr.STATUS_DECLINED, "decided_at": ts, "updated_at": ts}})
        await notify_inbox(
            db, row["provider_user_id"], event_type="provider_client_request.declined", category="provider_access",
            title="A client request was declined",
            summary=f"{user.get('full_name') or 'The client'} declined your request to see their horses' records.",
            resource_id=request_id, now=pcr.now_utc(),
        )
        await audit.record(action="provider_client_request.declined", user=user, request=request,
                           resource_type="provider_client_request", resource_id=request_id)
        return pcr.view({**row, "status": pcr.STATUS_DECLINED, "decided_at": ts})

    from core.provider_editor_commands import register_create
    register_create(router,db,get_current_user,"provider_client_editor",ClientRequestIn,create_request)
    return router
