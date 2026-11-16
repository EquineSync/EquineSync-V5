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

With ``PROVIDER_FEATURES=client_decision_guard`` the three decisions run
through core/provider_client_decision_policy.py (FF-26-R008): current
principals, current horse ownership at commit, one terminal winner, and an
optional ``operation_id`` that makes a retry return the first outcome.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field
from pymongo.errors import DuplicateKeyError

from core import audit
from core import outbound_invites
from core import provider_client_requests as pcr
from core import provider_features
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
    operation_id: Optional[str] = None


class DecisionIn(BaseModel):
    operation_id: Optional[str] = None


logger = logging.getLogger(__name__)

# R1: the shared outbound-invite limiter's kind for a provider's client request (core/outbound_invites.KINDS).
KIND = "provider_client_request"

# Deliveries started by a create and not yet finished. A reference is held so a running delivery is not collected.
_PENDING: set = set()


def _finished(task: "asyncio.Task") -> None:
    _PENDING.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.warning("provider client request delivery failed",
                       extra={"error_class": type(task.exception()).__name__})


async def after_response(work) -> None:
    """Run a new request's delivery after the provider is answered (P2, lead 12 Nov 2026). Shutdown drains the
    deliveries already started, for up to 10 seconds (core/lifespan.py). The request row is the record; a delivery
    still lost (a hard kill, or one past that bound) leaves it in place with no ``mail`` result, as a failed send did
    before, and the provider can cancel and send again."""
    task = asyncio.get_running_loop().create_task(work)
    _PENDING.add(task)
    task.add_done_callback(_finished)


async def drain_deliveries() -> None:
    """Wait for every delivery started so far (tests, and an orderly shutdown)."""
    while _PENDING:
        await asyncio.gather(*list(_PENDING), return_exceptions=True)


def _guard_on() -> bool:
    return provider_features.enabled(provider_features.CLIENT_DECISION_GUARD)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-client-requests"])

    async def _gate(user, request: Request, resource_id: Optional[str] = None):
        if not is_provider_user(user):
            raise HTTPException(403, "Service provider account required")
        await require_provider_capability(db, user, pcr.CAPABILITY, request=request,
                                          resource_type="provider_client_request", resource_id=resource_id)

    async def _deliver(row: Dict[str, Any], owner: Optional[Dict[str, Any]], user, request: Request, now) -> None:
        """The inbox row and the mail for a new request. Mail is a courtesy; the inbox row (known owner) or the
        waiting request (unknown address) is the record, and the result is kept on the row for the owner side and
        platform staff, never shown to the provider (core/provider_client_requests.provider_view).

        R1: the request's counted mail is never given back here. A held recipient (a minor's address) tries no mail,
        so giving back a mail the provider refused would count a known or unknown address differently from a held
        one whenever the mail provider refuses (its own rate limit, a bad key), and the count would tell the provider
        which address was a minor's. The request row is written whatever the mail does: the count is per request."""
        category_label = {"vet": "veterinarian", "farrier": "farrier"}.get(row["provider_category"], "care provider")
        base_url = (os.environ.get("APP_BASE_URL") or "http://localhost:3000").rstrip("/")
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
                    # A minor's address leaves a delivery_resolved audit row; filed with the platform, not the
                    # provider's workspace, so the provider's staff can't tell a minor's account from the audit log.
                    audit_barn_id=audit.PLATFORM_AUDIT_BARN_ID,
                )
                mail["held"] = len(resolved.get("held") or [])
                mail["delivery_recipient_policy"] = resolved.get("policy")
                for d in resolved.get("deliveries") or []:
                    sent = await mailer_send(
                        d["address"],
                        f"{row['provider_name']} would like to see your horse's records on EquineSync",
                        template="provider_client_request",
                        preserve_ambiguity=True,   # a timeout after the provider took it is "unknown", never "error"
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
                    row["owner_email"],
                    f"{row['provider_name']} invited you to EquineSync",
                    template="provider_client_request_signup",
                    preserve_ambiguity=True,   # a timeout after the provider took it is "unknown", never "error"
                    variables={
                        "provider_name": row["provider_name"],
                        "category_label": category_label,
                        "message_block": (f"Their note: {row['message']}" if row.get("message") else ""),
                        "signup_url": f"{base_url}/signup?role=horse_owner&email={quote(row['owner_email'])}&client_request=1",
                        "ttl_days": pcr.TTL_DAYS,
                    },
                )
                mail["deliveries"] = 1
                mail["status"] = (sent or {}).get("status") or "sent"
        except Exception as ex:
            mail.update({"status": "error", "error_class": type(ex).__name__})
        await db[pcr.COLLECTION].update_one({"id": row["id"]}, {"$set": {"mail": mail}})

    @router.post("/service-provider/client-requests")
    async def create_request(body: ClientRequestIn, request: Request, user=Depends(get_current_user)):
        now = pcr.now_utc()
        try:
            await _gate(user, request)
            # P2 (lead, 12 Nov 2026): every refusal reads only this provider's own rows, so it is the same for an
            # address with an account and one without.
            email = await pcr.check_can_send(db, user, body.email, now)
        except HTTPException as refusal:
            # Before the mail is counted and before anything is written: marked so the editor can say nothing was saved.
            raise pcr.RefusedBeforeWrite(refusal.status_code, refusal.detail, headers=refusal.headers) from refusal
        # R1 (lead, 13 Nov 2026): the request's mail is counted before anything is written, against this provider's
        # own budgets (no barn: per provider and address, and per provider), before the address is looked up, so a
        # refusal is the same for an address with an account and one without. Given back only when the request is
        # known not to have been written: a failure before the insert, or an insert refused as a duplicate key. Any
        # other insert failure may have written the row, so it stays counted; never for the mail's outcome (_deliver).
        claim = await outbound_invites.spend(db, actor=user, barn_id=None, address=email, kind=KIND)
        try:
            owner = await db.users.find_one({"email": email}, {"_id": 0, "id": 1, "email": 1, "full_name": 1, "role": 1,
                                                               "email_verified": 1})
            from core.config import inbox_proven
            if owner and not inbox_proven(owner):
                owner = None   # an account that hasn't verified this email: the request waits for whoever verifies it
            if owner:
                owner.pop("email_verified", None)
            # Phase B (FD-2026-09-28-38 item 3): a client not yet on EquineSync gets a
            # request that waits for them and an email with a signup link; the request
            # attaches to their account when they sign up with this email.
            row = pcr.new_request(provider=user, owner=owner or {"email": email}, message=body.message, now=now)
            from core.provider_editor_commands import stamp
            stamp(row)
        except BaseException:
            await outbound_invites.release(db, claim)
            raise
        try:
            await db[pcr.COLLECTION].insert_one(dict(row))
        except DuplicateKeyError as taken:
            # Known not written: the id is taken. (Since command_id carries the resolved barn, a replay under another
            # barn no longer reaches this; it stays as the guard.)
            await outbound_invites.release(db, claim)
            raise pcr.RequestNotWritten() from taken
        await audit.record(
            action="provider_client_request.created", user=user, request=request,
            resource_type="provider_client_request", resource_id=row["id"],
            metadata={"owner_user_id": (owner or {}).get("id"), "awaiting_signup": row["awaiting_signup"],
                      "provider_category": row["provider_category"]},
        )
        # The inbox row and the mail go after the answer, so how long the provider waits does not depend on whether
        # the address has an account (or a guardian, or a held recipient).
        await after_response(_deliver(row, owner, user, request, now))
        return pcr.provider_view(row)

    @router.get("/service-provider/client-requests")
    async def list_requests(request: Request, user=Depends(get_current_user)):
        await _gate(user, request)
        rows = await db[pcr.COLLECTION].find({"provider_user_id": user["id"]}, {"_id": 0}).sort([("created_at", -1)]).to_list(length=200)
        return [pcr.provider_view(r) for r in rows]

    @router.post("/service-provider/client-requests/{request_id}/cancel")
    async def cancel_request(request_id: str, request: Request, body: Optional[DecisionIn] = None,
                             user=Depends(get_current_user)):
        await _gate(user, request, request_id)
        if _guard_on():
            return await _guarded_terminal("cancel", request_id, request, body, user, shape=pcr.provider_view)
        row = await db[pcr.COLLECTION].find_one({"id": request_id, "provider_user_id": user["id"]}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Request not found")
        if row.get("status") != pcr.STATUS_PENDING:
            raise HTTPException(409, f"This request is {row.get('status')}.")
        ts = pcr.iso(pcr.now_utc())
        await db[pcr.COLLECTION].update_one({"id": request_id}, {"$set": {"status": pcr.STATUS_CANCELLED, "cancelled_at": ts, "updated_at": ts}})
        await audit.record(action="provider_client_request.cancelled", user=user, request=request,
                           resource_type="provider_client_request", resource_id=request_id)
        return pcr.provider_view({**row, "status": pcr.STATUS_CANCELLED, "cancelled_at": ts})

    # ---------------- owner side ----------------

    @router.get("/me/client-requests")
    async def my_requests(user=Depends(get_current_user)):
        rows = await db[pcr.COLLECTION].find({"owner_user_id": user["id"]}, {"_id": 0}).sort([("created_at", -1)]).to_list(length=100)
        horses = await pcr.owner_horses(db, user)
        views = [pcr.view(r) for r in rows]
        from core import provider_credentials as credentials
        if credentials.enabled():
            # FF-27-R002: the owner deciding a request sees the provider's
            # credential status: verified, pending (self-reported only),
            # expired or unknown. Never the number or the evidence.
            for item in views:
                item["provider_credentials"] = await credentials.summary_for(db, item.get("provider_user_id"))
        return {
            "requests": views,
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

    async def _guarded(call, request_id: str, request: Request, user, shape=pcr.view):
        """Run a guarded decision, then its notice and audit effects once.

        Effects follow the decision that actually committed on the row. A
        refusal from the actor who did commit (a retry with a fresh operation
        after a lost response) still completes any effects left unrun.
        """
        from core import provider_client_decision_policy as policy
        try:
            row, _ = await call(policy)
        except HTTPException as error:
            if error.status_code == 409:
                current = await db[pcr.COLLECTION].find_one({"id": request_id}, {"_id": 0})
                decided = policy.committed_decision(current)
                if decided and decided["actor_id"] == user.get("id"):
                    await _decision_effects(policy, current, request, user)
            raise
        await _decision_effects(policy, row, request, user)
        return shape(row)

    async def _decision_effects(policy, row, request: Request, user) -> None:
        now = pcr.now_utc()
        decided = await policy.claim_effects(db, row=row, now=now)
        if decided is None:
            return
        action, op, request_id = decided["action"], decided["operation_id"], row["id"]
        effects = {"notice": "not_requested"}
        if action == "approve":
            count = len(row.get("grant_ids") or [])
            proof = row.get("pcl01_approval_proof") or {}
            created = [e["grant_id"] for e in proof.get("grants") or [] if e.get("created")]
            effects["notice"] = await _provider_notice(
                policy, row["provider_user_id"], event_type="provider_client_request.approved",
                title=f"{user.get('full_name') or 'A client'} approved your request",
                summary=f"You now have access to {count} horse{'s' if count != 1 else ''}. They appear in your operating center.",
                request_id=request_id, now=now)
            effects["audit"] = await policy.required_audit(
                action="provider_client_request.approved", user=user, request=request,
                resource_type="provider_client_request", resource_id=request_id,
                metadata={"horse_ids": row.get("horse_ids"), "grant_ids": row.get("grant_ids"),
                          "created_grant_ids": created, "operation_id": op, "contract": policy.CONTRACT_ID})
            for grant_id in created:
                if await policy.required_audit(
                        action="ledger_grant.created", user=user, request=request,
                        resource_type="horse_access_grant", resource_id=grant_id,
                        metadata={"category": "provider", "grantee_user_id": row["provider_user_id"],
                                  "granted_by_role": "owner", "client_request_id": request_id}) != "recorded":
                    effects["audit"] = "failed"
        else:
            if action == "decline":
                effects["notice"] = await _provider_notice(
                    policy, row["provider_user_id"], event_type="provider_client_request.declined",
                    title="A client request was declined",
                    summary=pcr.declined_summary(row), request_id=request_id, now=now)
            effects["audit"] = await policy.required_audit(
                action=f"provider_client_request.{'declined' if action == 'decline' else 'cancelled'}",
                user=user, request=request, resource_type="provider_client_request", resource_id=request_id,
                metadata={"operation_id": op, "contract": policy.CONTRACT_ID})
        await policy.record_effects(db, request_id=request_id, op=op, effects=effects)

    async def _provider_notice(policy, provider_id, *, event_type, title, summary, request_id, now) -> str:
        # A past decision grants no new delivery authority: only a provider who
        # is still a current principal is told.
        if not await policy.provider_is_current(db, provider_id):
            return "skipped_recipient_not_current"
        try:
            await notify_inbox(db, provider_id, event_type=event_type, category="provider_access",
                               title=title, summary=summary, resource_id=request_id, now=now)
            return "recorded"
        except Exception:
            return "failed"

    def _guarded_terminal(action: str, request_id: str, request: Request, body, user, shape=pcr.view):
        async def call(policy):
            op = policy.operation_id((body or DecisionIn()).operation_id)
            return await policy.terminal(db, action=action, user=user, request_id=request_id, op=op)
        return _guarded(call, request_id, request, user, shape)

    def _guarded_approve(request_id: str, body: ApproveIn, request: Request, user):
        async def call(policy):
            op = policy.operation_id(body.operation_id)
            return await policy.approve(db, user=user, request_id=request_id,
                                        horse_ids=list(dict.fromkeys(body.horse_ids)), op=op)
        return _guarded(call, request_id, request, user)

    async def _refuse_a_minor_owner(user, request_id: str, horse_ids) -> None:
        """FF-07-R001: approving issues the owner's own ledger grant, which a
        known minor owner does not do. A request is addressed to the minor, so
        their guardian can't answer it here yet.
        Only for a request addressed to this person: anyone else's request id
        stays the ordinary 404."""
        from core import leasee_grants as fd08
        if not await db[pcr.COLLECTION].find_one({"id": request_id, "owner_user_id": user.get("id")},
                                                 {"_id": 0, "id": 1}):
            return
        for horse_id in dict.fromkeys(horse_ids):
            horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
            if horse and fd08.is_owner_of(user, horse) and not await fd08.acts_as_owner(db, user, horse):
                raise HTTPException(403, fd08.MINOR_OWNER_MESSAGE)

    async def _record_guarded_approval(request_id: str, owner) -> None:
        """Founder 21m: the guarded approval inserts its grants itself (core/provider_client_decisions), not through
        horse_ledger_grants.grant, so after it commits each grant it created is recorded here as a client request.
        Recorded only (core/provider_brought_in); best effort, once per grant."""
        from core import provider_brought_in
        from core import provider_client_decisions as pcd
        try:
            row = await db[pcr.COLLECTION].find_one({"id": request_id}, {"_id": 0, "status": 1,
                                                                         "provider_user_id": 1, pcd.PROOF: 1})
        except Exception:  # noqa: BLE001 - best effort: the approval is committed
            return
        proof = (row or {}).get(pcd.PROOF) or {}
        if (row or {}).get("status") != "approved":
            return
        for effect in proof.get("grants") or []:
            if effect.get("created"):
                await provider_brought_in.record(
                    db, provider_user_id=row.get("provider_user_id"), by_user_id=owner.get("id"),
                    via=provider_brought_in.VIA_CLIENT_REQUEST, grant_id=effect.get("grant_id"),
                    at=proof.get("decision_checked_at") or pcr.now_utc().isoformat())

    @router.post("/me/client-requests/{request_id}/approve")
    async def approve_request(request_id: str, body: ApproveIn, request: Request, user=Depends(get_current_user)):
        await _refuse_a_minor_owner(user, request_id, body.horse_ids)  # before either path writes anything
        if _guard_on():
            result = await _guarded_approve(request_id, body, request, user)
            await _record_guarded_approval(request_id, user)
            return result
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
    async def decline_request(request_id: str, request: Request, body: Optional[DecisionIn] = None,
                              user=Depends(get_current_user)):
        from core import leasee_grants as fd08
        if await db[pcr.COLLECTION].find_one({"id": request_id, "owner_user_id": user.get("id")}, {"_id": 0, "id": 1}):
            await fd08.refuse_a_minor(db, user, None)   # before either path writes anything
        if _guard_on():
            return await _guarded_terminal("decline", request_id, request, body, user)
        row = await _owner_pending(user, request_id)
        ts = pcr.iso(pcr.now_utc())
        await db[pcr.COLLECTION].update_one({"id": request_id}, {"$set": {"status": pcr.STATUS_DECLINED, "decided_at": ts, "updated_at": ts}})
        await notify_inbox(
            db, row["provider_user_id"], event_type="provider_client_request.declined", category="provider_access",
            title="A client request was declined",
            summary=pcr.declined_summary(row), resource_id=request_id, now=pcr.now_utc(),
        )
        await audit.record(action="provider_client_request.declined", user=user, request=request,
                           resource_type="provider_client_request", resource_id=request_id)
        return pcr.view({**row, "status": pcr.STATUS_DECLINED, "decided_at": ts})

    from core.provider_editor_commands import register_create
    register_create(router,db,get_current_user,"provider_client_editor",ClientRequestIn,create_request)
    return router
