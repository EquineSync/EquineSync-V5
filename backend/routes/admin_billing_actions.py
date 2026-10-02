"""routes/admin_billing_actions.py — Platform-admin refund/void/credit authority.

Implements the platform-tier half of FD-OPS-024:

    "EquineSync administrators are authorized to issue refund for platform
    services, issue account credit to EquineSync subscription accounts
    (trial, free, and paying), or void services to any EquineSync user."

(The barn-tier half — Barn Owner / Barn Manager / trainer accounts issuing
refunds, credits, and voids against their own client invoices — lives in
routes/billing.py, next to the rest of that invoice-bookkeeping surface.)

Gated by the platform-role system (core.permissions.PLATFORM_ROLES), NOT the
barn-scoped `role` field and NOT the `admin:access` capability that guards
routes/admin_billing.py's read-only dashboard — refunding, crediting, or
voiding EquineSync's own Stripe revenue is platform-level authority, the same
bar already set for live Stripe Checkout in routes/subscriptions.py.

Real money movement goes through core/stripe_client.py's scoped client
(never the global `stripe` module, matching the rest of this codebase's
Stripe surface). A live key additionally requires the same "founder
readiness" pattern used for checkout/portal: a per-action kill switch
(STRIPE_LIVE_REFUND_ENABLED / STRIPE_LIVE_VOID_ENABLED /
STRIPE_LIVE_CREDIT_ENABLED) that defaults OFF. A test/dev key is never
gated — these actions must be provable end-to-end in test mode before any
live-money flag is ever flipped, same as checkout.

Every action is written to `billing_actions` (an append-only ledger,
independent of Stripe's own event log so it survives even if a webhook is
ever missed) AND to the core audit trail (core/audit.py).

This file also hosts the dunning-engine's manual tick endpoint
(``POST /admin/billing/dunning/tick``, see core/dunning.py) — a different
platform-tier billing action, gated the same way, that walks every
delinquent subscription's staged nonpayment clock forward. Its own $50
reinstatement-fee Stripe call is gated by STRIPE_LIVE_DUNNING_ENABLED,
same shape as the three flags above.

It also hosts the platform-tier half of provider-payment refund/void
authority (a second slice on top of routes/service_provider_payments.py's
G1 Stripe Connect work): the same platform billing roles above may
override a refund or void on ANY provider invoice, for dispute resolution,
alongside the provider-tier authority (a provider managing their own
invoices) that lives in routes/service_provider_payments.py itself. Gated
by STRIPE_LIVE_PROVIDER_PAYMENTS_ENABLED — the one flag that surface's
checkout already uses — rather than a new flag, since this is the same
money-moving surface, not a new one.

And it hosts fee-tier assignment (G1, the "self-serve tier-assignment UI"
gap flagged when the founder's fee policy shipped in PR #29): until now
nothing ever WROTE `provider_billing_tier` or
`provider_billing_fee_bps_override` on a user row, so every provider and
trainer paid the 1.5% standard rate in practice regardless of policy.
Assigning a tier changes what EquineSync earns on every future payment
that provider collects, so it is platform billing authority -- the same
roles as above -- not provider self-service. The policy math itself
(which tiers exist, the enterprise band, what clears what) lives in
core/provider_payments.py next to platform_fee_cents(), so the endpoint
can't drift from the rate the checkout actually charges.
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
import logging

import stripe
from pydantic import BaseModel, Field

from core import audit
from core import barn_platform_fee as barn_fee
from core import provider_kyc as kyc
from core import provider_payouts as payouts


def payouts_none() -> Dict[str, Any]:
    return {"count": 0, "counts_by_status": {}, "first": None, "last": None,
            "first_payout_failed": False, "any_failed": False}
from core import provider_payee as payee_rules
from core import provider_practices as practices
from core.dunning import run_dunning_tick
from core.store_subscriptions import is_store_subscription, manage_through_for
from core.permissions import has_platform_role
from core.provider_access import PROVIDER_ROLES
from core.provider_payments import (
    DEFAULT_TIER,
    effective_fee_bps,
    fee_schedule,
    normalize_fee_tier_assignment,
    refundable_cents,
    total_cents,
)
from core.stripe_client import stripe_client, stripe_key_mode, stripe_live_session_enabled
from routes.service_provider_payments import log_provider_billing_action

_LIVE_KEY_MODES = {"restricted_live", "secret_live"}

# FD-OPS-024 says "EquineSync administrators" — the platform tier, not the
# barn-scoped `role` field. `support_admin`/`read_only_auditor` are
# deliberately excluded: neither is a financial authority.
_BILLING_PLATFORM_ROLES = ("super_admin", "platform_admin", "billing_admin")

_VOIDED_STATUSES = {"canceled", "voided"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


logger = logging.getLogger("equinesync.admin_billing")


def _require_platform_billing_authority(user: Dict[str, Any]) -> None:
    if not has_platform_role(user, *_BILLING_PLATFORM_ROLES):
        raise HTTPException(
            403,
            "Platform billing authority required "
            f"({', '.join(_BILLING_PLATFORM_ROLES)}).",
        )


def _require_live_billing_action_guard(action_kind: str) -> bool:
    """Mirrors routes/subscriptions.py's _require_stripe_session_guard for the
    refund/void/credit actions. Returns True iff STRIPE_API_KEY is a live key
    (readiness-approved); False for a test/dev/missing key, which is never
    gated — it must be provable in test mode first."""
    mode = stripe_key_mode(os.environ.get("STRIPE_API_KEY"))
    if mode not in _LIVE_KEY_MODES:
        return False
    if not stripe_live_session_enabled(action_kind):
        raise HTTPException(
            503,
            f"Live {action_kind} requires founder readiness approval before it can be enabled.",
        )
    return True


def _require_live_provider_payments_guard() -> bool:
    """Same shape as _require_live_billing_action_guard above, but for the
    platform-tier override on provider invoices -- checked against
    STRIPE_LIVE_PROVIDER_PAYMENTS_ENABLED (the flag
    routes/service_provider_payments.py's checkout already uses) rather
    than STRIPE_LIVE_REFUND_ENABLED/_VOID_ENABLED, since a provider-invoice
    refund or void is the same money-moving surface as that checkout, not
    the platform's own subscription revenue."""
    mode = stripe_key_mode(os.environ.get("STRIPE_API_KEY"))
    if mode not in _LIVE_KEY_MODES:
        return False
    if not stripe_live_session_enabled("provider_payments"):
        raise HTTPException(
            503, "Live provider payments require founder readiness approval before they can be enabled.")
    return True


class ResyncBody(BaseModel):
    """FD-2026-09-24-33: one Stripe object, re-read and rewritten locally."""
    kind: str
    stripe_id: str


class PayoutBackfillBody(BaseModel):
    """FD-2026-10-02-41: record a connected account's past payouts, read from
    Stripe, for the period before any endpoint subscribed to payout events."""
    account_id: str = Field(..., min_length=6, max_length=64)
    limit: int = Field(100, ge=1, le=100)


class WebhookEventNoteBody(BaseModel):
    """An audited operator note on a webhook event row (never a deletion)."""
    note: str


class RefundBody(BaseModel):
    amount_cents: Optional[int] = Field(
        None, gt=0, description="Partial refund amount; omit for a full refund of the latest payment.")
    reason: str = Field(..., min_length=1, max_length=500)


class CreditBody(BaseModel):
    amount_cents: int = Field(..., gt=0)
    reason: str = Field(..., min_length=1, max_length=500)


class VoidBody(BaseModel):
    reason: str = Field(..., min_length=1, max_length=500)


class FeeTierBody(BaseModel):
    tier: str = Field(..., min_length=1, max_length=32,
                      description="free | payg | standard | pro | enterprise")
    override_bps: Optional[int] = Field(
        None, ge=0, le=10_000,
        description="Negotiated rate in basis points. Required for enterprise, forbidden otherwise.")
    reason: str = Field(..., min_length=1, max_length=500)


class KycReviewBody(BaseModel):
    """A recorded review of one account's KYC state (architecture §4.2)."""
    outcome: str = Field(..., pattern="^(cleared|needs_follow_up|escalate)$")
    note: str = Field(..., min_length=3, max_length=2000)


class KycOverrideBody(BaseModel):
    """Place or lift an admin hold. There is deliberately no verb that marks
    an account eligible: the override can only narrow, never widen."""
    action: str = Field(..., pattern="^(hold|lift)$")
    reason: str = Field(..., min_length=3, max_length=2000)
    expires_at: Optional[str] = None


class BarnPlatformFeeBody(BaseModel):
    """Per-barn platform-fee policy on barn-collected owner invoices.

    `default` follows the platform configuration (0.75% capped at $25);
    `override` is a negotiated rate/cap for one barn; `waived` is a $0 fee.
    `effective_from` may be in the future to schedule a change."""
    mode: str = Field(..., min_length=1, max_length=16, description="default | override | waived")
    bps: Optional[int] = Field(None, ge=0, le=10_000,
                               description="Negotiated rate in basis points; override only.")
    cap_cents: Optional[int] = Field(None, ge=0,
                                     description="Per-invoice cap in cents; override only (default cap if omitted).")
    effective_from: Optional[str] = Field(None, max_length=64, description="ISO-8601; defaults to now.")
    reason: str = Field(..., min_length=1, max_length=500)


# Amounts the admin preview is rendered for, so a policy change can be read
# as dollars before it is applied: $100, $500, $2,000, $5,000.
_BARN_FEE_PREVIEW_AMOUNTS_CENTS = (10_000, 50_000, 200_000, 500_000)


# Who can hold a fee tier: anyone who can collect money through Stripe
# Connect on this platform -- the service-provider roles and trainers (the
# fee policy's "Applies To" names both). Assigning a tier to any other role
# would be a silent no-op at checkout time, so it is refused instead.
_FEE_TIER_ELIGIBLE_ROLES = frozenset(PROVIDER_ROLES) | {"trainer"}


async def _log_action(db, *, action: str, user: Dict[str, Any], request: Request,
                       subscription_id: str, metadata: Dict[str, Any]) -> Dict[str, Any]:
    entry = {
        "id": f"billing_action_{uuid.uuid4().hex[:12]}",
        "action": action,
        "tier": "platform",
        "subscription_id": subscription_id,
        "performed_by": user.get("id"),
        "performed_by_platform_role": user.get("platform_role"),
        "created_at": _now_iso(),
        **metadata,
    }
    await db.billing_actions.insert_one(entry)
    await audit.record(
        action=f"admin.billing.{action}",
        user=user,
        request=request,
        resource_type="subscription",
        resource_id=subscription_id,
        outcome="success",
        status_code=200,
        metadata={k: v for k, v in metadata.items()
                  if k in ("amount_cents", "reason", "stripe_refund_id", "is_live")},
    )
    return entry


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["admin-billing-actions"])

    async def _load_subscription(subscription_id: str) -> Dict[str, Any]:
        sub = await db.subscriptions.find_one(
            {"stripe_subscription_id": subscription_id}, {"_id": 0})
        if not sub:
            # FD-2026-09-11-03: store rows have no Stripe id; they are
            # addressed by their own row id so the refusal below can name
            # the store instead of answering "not found".
            sub = await db.subscriptions.find_one({"id": subscription_id}, {"_id": 0})
        if not sub:
            raise HTTPException(404, "Subscription not found")
        return sub

    def _refuse_store_managed(sub: Dict[str, Any], action: str) -> None:
        """FD-2026-09-11-03: refund, void, and credit act on Stripe. A
        subscription sold through the App Store or Google Play is managed
        by that store; the platform never moves its money."""
        if not is_store_subscription(sub):
            return
        manage_through = manage_through_for(sub)
        raise HTTPException(409, {
            "code": "store_managed",
            "action": action,
            "manage_through": manage_through,
            "message": f"This subscription is managed through {manage_through}; {action} it there, not through Stripe.",
        })

    async def _latest_succeeded_payment(subscription_id: str) -> Optional[Dict[str, Any]]:
        rows = await db.payments.find(
            {"subscription_id": subscription_id, "status": "succeeded"}, {"_id": 0},
        ).sort([("processed_at", -1)]).to_list(length=1)
        return rows[0] if rows else None

    @router.post("/admin/billing/payouts/backfill")
    async def backfill_payouts(body: PayoutBackfillBody, request: Request, user=Depends(get_current_user)):
        """Operator backfill (FD-2026-10-02-41, F-25-10): payouts that happened
        before a Connect endpoint subscribed to ``payout.*`` have no delivery to
        resend. This lists the connected account's payouts from Stripe and
        records each through the webhook's own recorder. Reads Stripe, never
        writes to it; no money moves. Needs Payouts read on the platform key."""
        _require_platform_billing_authority(user)
        resolved = await kyc.resolve_account_target(db, {"id": body.account_id})
        if not resolved:
            raise HTTPException(404, "No provider, trainer, practice or barn carries that Connected Account")
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        try:
            listing = client.v1.payouts.list(params={"limit": body.limit}, options={"stripe_account": body.account_id})
        except stripe.StripeError as exc:
            logger.warning("payout backfill refused by Stripe: %s", type(exc).__name__)
            raise HTTPException(502, "Stripe refused the payout read. Check that the platform key holds Payouts read; nothing was recorded.")
        raw = listing.get("data") if isinstance(listing, dict) else getattr(listing, "data", None)
        recorded = []
        for item in raw or []:
            obj = item if isinstance(item, dict) else item.to_dict()
            status = obj.get("status") or "updated"
            event_type = {"paid": "payout.paid", "failed": "payout.failed", "canceled": "payout.canceled"}.get(status, "payout.updated")
            row = await payouts.record_payout_event(db, {
                "id": f"backfill:{obj.get('id')}:{status}", "type": event_type, "account": body.account_id,
                "data": {"object": obj},
            }, request=request)
            if row:
                recorded.append({"id": row.get("id"), "status": row.get("status"), "amount_cents": row.get("amount_cents"),
                                 "arrival_date": row.get("arrival_date")})
        target, owner, _ = resolved
        await audit.record(
            action="admin.billing.payouts_backfilled", user=user, request=request,
            resource_type="stripe_connect_account", resource_id=body.account_id,
            metadata={"owner_kind": target["kind"], "owner_id": owner.get("id"), "count": len(recorded)},
        )
        return {"account_id": body.account_id, "owner_kind": target["kind"], "owner_id": owner.get("id"),
                "count": len(recorded), "payouts": recorded}

    @router.post("/admin/billing/resync")
    async def resync_object(body: ResyncBody, request: Request, user=Depends(get_current_user)):
        """Generic operator resync (FD-2026-09-24-33): a subscription, invoice
        or payment intent re-read from Stripe and rewritten through its
        webhook handler, bypassing the event dedupe. Reads Stripe, never
        writes to it; no money moves; no flag."""
        _require_platform_billing_authority(user)
        from routes.subscriptions_webhook_handlers import RESYNC_KINDS, resync_from_stripe
        kind = (body.kind or "").strip().lower()
        if kind not in RESYNC_KINDS:
            raise HTTPException(422, f"kind must be one of {', '.join(RESYNC_KINDS)}.")
        stripe_id = (body.stripe_id or "").strip()
        if kind == "subscription":
            _refuse_store_managed(await _load_subscription(stripe_id), "resync")
        result = await resync_from_stripe(db, kind, stripe_id)
        entry = await _log_action(
            db, action="resync", user=user, request=request,
            subscription_id=result.get("subscription_id") or (stripe_id if kind == "subscription" else ""),
            metadata={"reason": f"operator resync of {kind} from Stripe", "kind": kind, "result": result},
        )
        return {"ok": True, "object": result, "action": entry}

    @router.post("/admin/billing/webhook-events/{admin_ref}/note")
    async def note_webhook_event(admin_ref: str, body: WebhookEventNoteBody, request: Request,
                                 user=Depends(get_current_user)):
        """An operator note on one webhook event row, shown on the Billing
        control center (FD-2026-09-24-33: the August rows are annotated,
        never cleared). Addressed by the same opaque admin_ref the portal
        shows; the row's Stripe ids stay unexposed."""
        _require_platform_billing_authority(user)
        from routes.admin_portal._helpers import _resolve_admin_ref
        note = (body.note or "").strip()
        if not note or len(note) > 500:
            raise HTTPException(422, "A note is 1 to 500 characters.")
        oid = _resolve_admin_ref("ae", admin_ref)
        now = _now_iso()
        res = await db.billing_events.update_one(
            {"_id": oid},
            {"$set": {"operator_note": note, "operator_note_at": now, "operator_note_by": user.get("id")}},
        )
        if not getattr(res, "matched_count", 0):
            raise HTTPException(404, "Not found.")
        await audit.record(
            action="admin.billing.webhook_event_note", user=user, request=request,
            resource_type="billing_event", resource_id=admin_ref, outcome="success", status_code=200,
            metadata={"note": note},
        )
        return {"ok": True, "admin_ref": admin_ref, "operator_note": note, "operator_note_at": now}

    @router.post("/admin/billing/subscriptions/{subscription_id}/resync")
    async def resync_subscription(subscription_id: str, request: Request,
                                  user=Depends(get_current_user)):
        """Re-read one subscription from Stripe and rewrite the local row
        through the webhook's own update handler (Directive 23 finding:
        Stripe's resend of an already-processed event is answered as
        handled, so a row a past handler mapped wrongly never heals on its
        own). Reads Stripe, never writes to it; no money moves; no flag."""
        _require_platform_billing_authority(user)
        _refuse_store_managed(await _load_subscription(subscription_id), "resync")
        from routes.subscriptions_webhook_handlers import resync_subscription_from_stripe
        result = await resync_subscription_from_stripe(db, subscription_id)
        entry = await _log_action(
            db, action="resync", user=user, request=request, subscription_id=subscription_id,
            metadata={"reason": "operator resync from Stripe", "result": result},
        )
        return {"ok": True, "subscription": result, "action": entry}

    @router.post("/admin/billing/subscriptions/{subscription_id}/refund")
    async def refund_subscription(subscription_id: str, body: RefundBody,
                                  request: Request, user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        _refuse_store_managed(await _load_subscription(subscription_id), "refund")

        payment = await _latest_succeeded_payment(subscription_id)
        if not payment or not payment.get("stripe_payment_intent_id"):
            raise HTTPException(409, "No successful payment found to refund for this subscription.")
        paid_cents = int(payment.get("amount_cents") or 0)
        already_refunded = int(payment.get("refunded_amount_cents") or 0)
        remaining = paid_cents - already_refunded
        amount_cents = body.amount_cents if body.amount_cents is not None else remaining
        if amount_cents <= 0 or amount_cents > remaining:
            raise HTTPException(
                422, f"Refund amount must be between 1 and the remaining refundable balance ({remaining} cents).")

        is_live = _require_live_billing_action_guard("refund")
        pi_id = payment["stripe_payment_intent_id"]
        stripe_refund_id = None
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        refund_params: Dict[str, Any] = {
            "payment_intent": pi_id,
            "amount": amount_cents,
            "reason": "requested_by_customer",
            "metadata": {
                "equinesync_reason": body.reason[:500],
                "equinesync_actor_user_id": str(user.get("id") or ""),
            },
        }
        refund = client.v1.refunds.create(params=refund_params)
        refund_obj = refund if isinstance(refund, dict) else refund.to_dict()
        stripe_refund_id = refund_obj.get("id")

        new_refunded = already_refunded + amount_cents
        await db.payments.update_one(
            {"stripe_payment_intent_id": pi_id},
            {"$set": {
                "refunded_amount_cents": new_refunded,
                "status": "refunded" if new_refunded >= paid_cents else "succeeded",
                "last_refunded_at": _now_iso(),
            }},
        )
        entry = await _log_action(
            db, action="refund", user=user, request=request, subscription_id=subscription_id,
            metadata={
                "amount_cents": amount_cents,
                "reason": body.reason,
                "stripe_refund_id": stripe_refund_id,
                "stripe_payment_intent_id": pi_id,
                "is_live": is_live,
            },
        )
        return {"ok": True, "stripe_refund_id": stripe_refund_id, "amount_cents": amount_cents, "action": entry}

    @router.post("/admin/billing/subscriptions/{subscription_id}/void")
    async def void_subscription(subscription_id: str, body: VoidBody,
                                request: Request, user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        sub = await _load_subscription(subscription_id)
        _refuse_store_managed(sub, "void")

        if sub.get("status") in _VOIDED_STATUSES:
            return {"ok": True, "noop": True, "status": sub.get("status")}

        is_live = _require_live_billing_action_guard("void")
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        canceled = client.v1.subscriptions.cancel(subscription_id, params={})
        canceled_obj = canceled if isinstance(canceled, dict) else canceled.to_dict()

        await db.subscriptions.update_one(
            {"stripe_subscription_id": subscription_id},
            {"$set": {
                "status": canceled_obj.get("status") or "canceled",
                "voided_at": _now_iso(),
                "voided_by": user.get("id"),
                "void_reason": body.reason,
            }},
        )
        entry = await _log_action(
            db, action="void", user=user, request=request, subscription_id=subscription_id,
            metadata={"reason": body.reason, "is_live": is_live},
        )
        return {"ok": True, "status": canceled_obj.get("status") or "canceled", "action": entry}

    @router.post("/admin/billing/subscriptions/{subscription_id}/credit")
    async def credit_subscription(subscription_id: str, body: CreditBody,
                                  request: Request, user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        sub = await _load_subscription(subscription_id)
        _refuse_store_managed(sub, "credit")
        customer_id = sub.get("stripe_customer_id")
        if not customer_id:
            raise HTTPException(409, "Subscription has no Stripe customer to credit.")

        is_live = _require_live_billing_action_guard("credit")
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        # A negative balance transaction amount is a credit — it reduces what
        # the customer owes on their next invoice (Stripe's own semantics).
        credit_params: Dict[str, Any] = {
            "amount": -abs(body.amount_cents),
            "currency": (sub.get("currency") or "usd"),
            "description": body.reason[:500],
        }
        txn = client.v1.customers.create_balance_transaction(customer_id, params=credit_params)
        txn_obj = txn if isinstance(txn, dict) else txn.to_dict()

        entry = await _log_action(
            db, action="credit", user=user, request=request, subscription_id=subscription_id,
            metadata={
                "amount_cents": body.amount_cents,
                "reason": body.reason,
                "stripe_customer_balance_transaction_id": txn_obj.get("id"),
                "is_live": is_live,
            },
        )
        return {"ok": True, "stripe_customer_balance_transaction_id": txn_obj.get("id"),
                "amount_cents": body.amount_cents, "action": entry}

    # =========================================================================
    # Provider-invoice refund/void — platform-tier override (FD-OPS-024's
    # shape, applied to routes/service_provider_payments.py's own real money
    # movement). The provider-tier authority (a provider acting on their own
    # invoice) lives on that surface itself; this is the platform's override
    # for dispute resolution, spanning any provider's invoice. Imported here
    # rather than duplicated so both tiers log to the exact same ledger.
    # =========================================================================
    async def _load_provider_invoice(invoice_id: str) -> Dict[str, Any]:
        invoice = await db.provider_invoices.find_one({"id": invoice_id}, {"_id": 0})
        if not invoice:
            raise HTTPException(404, "Invoice not found")
        return invoice

    @router.post("/admin/billing/provider-invoices/{invoice_id}/void")
    async def admin_void_provider_invoice(invoice_id: str, body: VoidBody,
                                          request: Request, user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        invoice = await _load_provider_invoice(invoice_id)
        if invoice.get("status") == "void":
            return {"ok": True, "noop": True, "status": "void"}
        if invoice.get("status") in ("paid", "refunded"):
            raise HTTPException(409, "A paid invoice cannot be voided; issue a refund instead.")

        await db.provider_invoices.update_one(
            {"id": invoice_id},
            {"$set": {
                "status": "void",
                "voided_at": _now_iso(),
                "voided_by": user.get("id"),
                "void_reason": body.reason,
            }},
        )
        entry = await log_provider_billing_action(
            db, tier="platform", action="void", user=user, request=request,
            invoice_id=invoice_id,
            metadata={"reason": body.reason, "performed_by_platform_role": user.get("platform_role")},
        )
        return {"ok": True, "status": "void", "action": entry}

    @router.post("/admin/billing/provider-invoices/{invoice_id}/refund")
    async def admin_refund_provider_invoice(invoice_id: str, body: RefundBody,
                                            request: Request, user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        invoice = await _load_provider_invoice(invoice_id)
        if invoice.get("status") not in ("paid", "refunded"):
            raise HTTPException(409, "Only a paid invoice can be refunded")
        if not invoice.get("stripe_payment_intent_id"):
            raise HTTPException(409, "This invoice has no recorded payment to refund.")

        paid_cents = total_cents(invoice.get("total") or 0)
        already_refunded = int(invoice.get("refunded_amount_cents") or 0)
        remaining = refundable_cents(paid_cents, already_refunded)
        amount_cents = body.amount_cents if body.amount_cents is not None else remaining
        if amount_cents <= 0 or amount_cents > remaining:
            raise HTTPException(
                422, f"Refund amount must be between 1 and the remaining refundable balance ({remaining} cents).")

        is_live = _require_live_provider_payments_guard()
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        refund = client.v1.refunds.create(params={
            "payment_intent": invoice["stripe_payment_intent_id"],
            "amount": amount_cents,
            "reverse_transfer": True,
            "refund_application_fee": True,
            "reason": "requested_by_customer",
            "metadata": {
                "equinesync_reason": body.reason[:500],
                "equinesync_actor_user_id": str(user.get("id") or ""),
                "provider_invoice_id": invoice_id,
                # KYC-3: the transfer is reversed from the stored payee.
                **payee_rules.refund_payee_metadata(invoice),
            },
        })
        refund_obj = refund if isinstance(refund, dict) else refund.to_dict()
        stripe_refund_id = refund_obj.get("id")

        new_refunded = already_refunded + amount_cents
        new_status = "refunded" if new_refunded >= paid_cents else "paid"
        await db.provider_invoices.update_one(
            {"id": invoice_id},
            {"$set": {
                "status": new_status,
                "refunded_amount_cents": new_refunded,
                "last_refunded_at": _now_iso(),
                "last_refund_reason": body.reason,
            }},
        )
        entry = await log_provider_billing_action(
            db, tier="platform", action="refund", user=user, request=request,
            invoice_id=invoice_id,
            metadata={
                "amount_cents": amount_cents,
                "reason": body.reason,
                "stripe_refund_id": stripe_refund_id,
                "is_live": is_live,
                "performed_by_platform_role": user.get("platform_role"),
                **payee_rules.refund_payee_metadata(invoice),
            },
        )
        return {"ok": True, "stripe_refund_id": stripe_refund_id, "amount_cents": amount_cents,
                "status": new_status, "action": entry}

    # KYC-3 (FD-2026-09-09-10): the per-invoice payee choice is visible to
    # admins. Platform billing authority; filter by payee kind, practice,
    # practitioner, or status.
    @router.get("/admin/billing/provider-invoices")
    async def list_provider_invoices_admin(payee_kind: Optional[str] = None, practice_id: Optional[str] = None,
                                           provider_user_id: Optional[str] = None, status: Optional[str] = None,
                                           user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        query: Dict[str, Any] = {}
        if payee_kind:
            if payee_kind not in payee_rules.PAYEE_KINDS:
                raise HTTPException(422, f"payee_kind must be one of: {', '.join(payee_rules.PAYEE_KINDS)}")
            if payee_kind == payee_rules.PAYEE_PRACTICE:
                query["payee_kind"] = payee_kind
            else:
                # Invoices from before KYC-3 carry no payee fields and are individual.
                query["$or"] = [{"payee_kind": payee_rules.PAYEE_INDIVIDUAL}, {"payee_kind": {"$exists": False}}]
        if practice_id:
            query["payee_kind"] = payee_rules.PAYEE_PRACTICE
            query["payee_id"] = practice_id
        if provider_user_id:
            query["provider_user_id"] = provider_user_id
        if status:
            query["status"] = status
        rows = await db.provider_invoices.find(query, {"_id": 0}).sort([("created_at", -1)]).to_list(length=500)
        items = [{**row, "payee": payee_rules.payee_summary(row)} for row in rows]
        counts: Dict[str, int] = {}
        for item in items:
            counts[item["payee"]["kind"]] = counts.get(item["payee"]["kind"], 0) + 1
        return {"items": items, "count": len(items), "counts_by_payee_kind": counts,
                "practice_accounts_enabled": practices.practice_accounts_enabled()}

    # =========================================================================
    # Dunning engine — manual tick (G1 staged nonpayment policy, core/dunning.py)
    # =========================================================================
    # Second slice: core/lifespan.py now also runs this automatically, on a
    # timer, via core.dunning.run_dunning_tick -- the same function this
    # endpoint calls. This endpoint stays for the on-demand/support case
    # (force a pass right now rather than waiting for the timer), the same
    # reason POST /admin/subscriptions/email-pass stays next to its own
    # automatic loop.
    @router.post("/admin/billing/dunning/tick")
    async def dunning_tick(user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        result = await run_dunning_tick(db)
        return {"ok": True, **result}

    # =========================================================================
    # Fee-tier assignment (G1) -- which commission rate a provider or trainer
    # pays on every payment they collect through Stripe Connect. Read by
    # routes/service_provider_payments.py's and routes/trainer_billing_packages.py's
    # checkout via platform_fee_cents(tier=..., override_bps=...); this is
    # the only writer of those two user-row fields.
    # =========================================================================
    _TIER_PROJECTION = {
        "_id": 0, "id": 1, "role": 1, "full_name": 1, "email": 1,
        "provider_billing_tier": 1, "provider_billing_fee_bps_override": 1,
        "provider_billing_tier_updated_at": 1, "provider_billing_tier_updated_by": 1,
        "provider_billing_tier_reason": 1,
    }

    def _assignment_view(row: Dict[str, Any]) -> Dict[str, Any]:
        tier = row.get("provider_billing_tier")
        override = row.get("provider_billing_fee_bps_override")
        return {
            "user_id": row.get("id"),
            "role": row.get("role"),
            "full_name": row.get("full_name"),
            "tier": tier or DEFAULT_TIER,
            "assigned": bool(tier),
            "override_bps": override,
            "effective_bps": effective_fee_bps(tier, override),
            "updated_at": row.get("provider_billing_tier_updated_at"),
            "updated_by": row.get("provider_billing_tier_updated_by"),
            "reason": row.get("provider_billing_tier_reason"),
        }

    async def _load_fee_tier_target(user_id: str) -> Dict[str, Any]:
        row = await db.users.find_one({"id": user_id}, _TIER_PROJECTION)
        if not row:
            raise HTTPException(404, "User not found")
        role = (row.get("role") or "").strip().lower()
        if role not in _FEE_TIER_ELIGIBLE_ROLES:
            raise HTTPException(
                409, f"Fee tiers apply to providers and trainers, not to the '{role or 'unknown'}' role.")
        return row

    @router.get("/admin/billing/fee-tiers")
    async def get_fee_schedule(user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        return fee_schedule()

    @router.get("/admin/billing/providers/{user_id}/fee-tier")
    async def get_provider_fee_tier(user_id: str, user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        return _assignment_view(await _load_fee_tier_target(user_id))

    async def _assign_fee_tier(target: Dict[str, Any], body: FeeTierBody, *, collection: str, target_id: str,
                               ledger_ident: Dict[str, Any], user: Dict[str, Any], request: Request
                               ) -> Dict[str, Any]:
        """One assignment rule for an individual (users row) and, under
        KYC-3, a practice (provider_practices row): the same two fields,
        the same ledger and audit shape, with the practice id carried
        where the provider user id would be."""
        tier, override_bps = normalize_fee_tier_assignment(body.tier, body.override_bps)

        previous = _assignment_view(target)
        if (target.get("provider_billing_tier") == tier
                and target.get("provider_billing_fee_bps_override") == override_bps):
            return {"ok": True, "noop": True, "previous": previous, "current": previous}

        now = _now_iso()
        await getattr(db, collection).update_one(
            {"id": target_id},
            {"$set": {
                "provider_billing_tier": tier,
                # Always written, so a non-enterprise assignment CLEARS a
                # stale negotiated override rather than leaving it to win
                # silently in effective_fee_bps.
                "provider_billing_fee_bps_override": override_bps,
                "provider_billing_tier_updated_at": now,
                "provider_billing_tier_updated_by": user.get("id"),
                "provider_billing_tier_reason": body.reason,
            }},
        )
        current = _assignment_view({
            **target,
            "provider_billing_tier": tier,
            "provider_billing_fee_bps_override": override_bps,
            "provider_billing_tier_updated_at": now,
            "provider_billing_tier_updated_by": user.get("id"),
            "provider_billing_tier_reason": body.reason,
        })

        entry = {
            "id": f"billing_action_{uuid.uuid4().hex[:12]}",
            "action": "fee_tier.assign",
            "tier": "platform",
            **ledger_ident,
            "previous_fee_tier": previous["tier"] if previous["assigned"] else None,
            "previous_override_bps": previous["override_bps"],
            "new_fee_tier": tier,
            "new_override_bps": override_bps,
            "effective_bps": current["effective_bps"],
            "reason": body.reason,
            "performed_by": user.get("id"),
            "performed_by_platform_role": user.get("platform_role"),
            "created_at": now,
        }
        await db.billing_actions.insert_one(entry)
        await audit.record(
            action="admin.billing.fee_tier.assign",
            user=user,
            request=request,
            resource_type="provider_fee_tier",
            resource_id=target_id,
            outcome="success",
            status_code=200,
            metadata={
                "previous_fee_tier": entry["previous_fee_tier"],
                "new_fee_tier": tier,
                "new_override_bps": override_bps,
                "effective_bps": current["effective_bps"],
                "reason": body.reason,
                **({"practice_id": ledger_ident["practice_id"]} if ledger_ident.get("practice_id") else {}),
            },
        )
        return {"ok": True, "previous": previous, "current": current, "action": entry}

    @router.put("/admin/billing/providers/{user_id}/fee-tier")
    async def assign_provider_fee_tier(user_id: str, body: FeeTierBody,
                                       request: Request, user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        target = await _load_fee_tier_target(user_id)
        return await _assign_fee_tier(
            target, body, collection="users", target_id=user_id,
            ledger_ident={"provider_user_id": user_id, "provider_role": target.get("role"), "practice_id": None},
            user=user, request=request)

    # KYC-3 (§3.5): a practice carries its own fee tier, assigned through the
    # same rule. 404 like every practice surface while the flag is off.
    _PRACTICE_TIER_PROJECTION = {
        "_id": 0, "id": 1, "name": 1, "legal_name": 1, "category": 1,
        "provider_billing_tier": 1, "provider_billing_fee_bps_override": 1,
        "provider_billing_tier_updated_at": 1, "provider_billing_tier_updated_by": 1,
        "provider_billing_tier_reason": 1,
    }

    async def _load_practice_fee_tier_target(practice_id: str) -> Dict[str, Any]:
        if not practices.practice_accounts_enabled():
            raise HTTPException(404, "Not found")
        row = await db.provider_practices.find_one({"id": practice_id}, _PRACTICE_TIER_PROJECTION)
        if not row:
            raise HTTPException(404, "Practice not found")
        return row

    def _practice_assignment_view(row: Dict[str, Any]) -> Dict[str, Any]:
        view = _assignment_view({**row, "role": None, "full_name": row.get("name")})
        view.pop("user_id", None)
        return {"practice_id": row.get("id"), "kind": "practice", "legal_name": row.get("legal_name"),
                "category": row.get("category"), **view}

    @router.get("/admin/billing/practices/{practice_id}/fee-tier")
    async def get_practice_fee_tier(practice_id: str, user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        return _practice_assignment_view(await _load_practice_fee_tier_target(practice_id))

    @router.put("/admin/billing/practices/{practice_id}/fee-tier")
    async def assign_practice_fee_tier(practice_id: str, body: FeeTierBody,
                                       request: Request, user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        target = await _load_practice_fee_tier_target(practice_id)
        result = await _assign_fee_tier(
            target, body, collection="provider_practices", target_id=practice_id,
            ledger_ident={"provider_user_id": None, "provider_role": None, "practice_id": practice_id},
            user=user, request=request)
        for key in ("previous", "current"):
            result[key] = {"practice_id": practice_id, "kind": "practice",
                           **{k: v for k, v in result[key].items() if k != "user_id"}}
        return result

    # ---------------- Provider KYC / payout eligibility (KYC-1, 8 Sep 2026 decision) ----------------
    # Platform billing authority only. Onboarding visibility, a recorded
    # review path, and an admin hold that can only narrow (hold / lift),
    # never widen: nothing here marks an account eligible when Stripe says
    # it is not. Every action writes the billing_actions ledger + audit.

    _KYC_ROSTER_ROLES = sorted(_FEE_TIER_ELIGIBLE_ROLES)
    _KYC_PROJECTION = {
        "_id": 0, "id": 1, "role": 1, "full_name": 1, "email": 1, "barn_id": 1,
        "stripe_connect_account_id": 1, "stripe_connect_status": 1, "stripe_connect_business_type": 1,
        "stripe_connect_created_at": 1, "stripe_connect_updated_at": 1, "payout_eligibility": 1,
    }
    _KYC_LEDGER_ACTIONS = ["kyc.review", "kyc.override.hold", "kyc.override.lift"]

    async def _load_kyc_individual(user_id: str) -> Dict[str, Any]:
        row = await db.users.find_one({"id": user_id}, _KYC_PROJECTION)
        if not row:
            raise HTTPException(404, "User not found")
        if (row.get("role") or "").strip().lower() not in _FEE_TIER_ELIGIBLE_ROLES:
            raise HTTPException(409, "Payout eligibility applies to providers and trainers.")
        return row

    async def _load_kyc_practice(practice_id: str) -> Dict[str, Any]:
        row = await db.provider_practices.find_one({"id": practice_id}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Practice not found")
        return row

    def _require_kind(kind: str) -> None:
        if kind == "individual":
            return
        # KYC-2: practice accounts exist only behind PROVIDER_PRACTICE_ACCOUNTS_ENABLED.
        if kind == "practice" and practices.practice_accounts_enabled():
            return
        raise HTTPException(404, "Unknown account kind")

    async def _load_kyc_target(kind: str, account_id: str) -> Dict[str, Any]:
        """One account of either kind, with the collection it lives in and
        the identity fields every ledger row, review, and audit entry about
        it carries."""
        _require_kind(kind)
        if kind == "individual":
            row = await _load_kyc_individual(account_id)
            return {
                "kind": kind, "row": row, "collection": "users", "view": kyc.admin_view(row),
                "ledger": {"provider_user_id": account_id, "provider_role": row.get("role"), "practice_id": None},
                "ledger_query": {"provider_user_id": account_id, "action": {"$in": _KYC_LEDGER_ACTIONS}},
                "review_query": {"user_id": account_id},
                "review_ident": {"user_id": account_id, "kind": "individual"},
                "audit_ident": {"user_id": account_id},
                "eligibility_view": kyc.eligibility_view,
            }
        row = await _load_kyc_practice(account_id)
        return {
            "kind": kind, "row": row, "collection": "provider_practices", "view": practices.admin_view(row),
            "ledger": {"provider_user_id": None, "provider_role": None, "practice_id": account_id},
            "ledger_query": {"practice_id": account_id, "action": {"$in": _KYC_LEDGER_ACTIONS}},
            "review_query": {"practice_id": account_id},
            "review_ident": {"user_id": None, "practice_id": account_id, "kind": "practice"},
            "audit_ident": {"practice_id": account_id},
            "eligibility_view": practices.eligibility_view,
        }

    @router.get("/admin/billing/kyc/accounts")
    async def list_kyc_accounts(status: Optional[str] = None, user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        rows = await db.users.find(
            {"role": {"$in": _KYC_ROSTER_ROLES}}, _KYC_PROJECTION,
        ).to_list(5000)
        now = datetime.now(timezone.utc)
        everything = [kyc.admin_view(r, now=now) for r in rows]
        if practices.practice_accounts_enabled():
            # KYC-2: practices sit on the same roster with kind "practice".
            practice_rows = await db.provider_practices.find({}, {"_id": 0}).to_list(5000)
            everything += [practices.admin_view(p, now=now) for p in practice_rows]
        items = [i for i in everything if i["status"] == status] if status else list(everything)
        # FD-2026-09-19-01: the first-payout summary per account, for the tripwire.
        account_by_owner = {r.get("id"): r.get("stripe_connect_account_id") for r in rows}
        if practices.practice_accounts_enabled():
            account_by_owner.update({p.get("id"): p.get("stripe_connect_account_id") for p in practice_rows})
        for item in items:
            acct = account_by_owner.get(item.get("id"))
            item["payouts"] = await payouts.payout_summary(db, acct) if acct else payouts_none()
        counts: Dict[str, int] = {}
        for item in everything:
            counts[item["status"]] = counts.get(item["status"], 0) + 1
        items.sort(key=lambda i: (i["status"] != kyc.RESTRICTED, i["status"] != kyc.ADMIN_HOLD,
                                  i["current_deadline"] or "9999", i["full_name"] or ""))
        return {"items": items, "count": len(items), "counts_by_status": counts,
                "statuses": list(kyc.STATUSES),
                "practice_accounts_enabled": practices.practice_accounts_enabled(),
                "external_notifications_enabled": kyc.external_notifications_enabled()}

    @router.get("/admin/billing/kyc/accounts/{kind}/{account_id}")
    async def get_kyc_account(kind: str, account_id: str, user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        target = await _load_kyc_target(kind, account_id)
        row = target["row"]
        elig = row.get("payout_eligibility") or {}
        reviews = await db.provider_kyc_reviews.find(
            target["review_query"], {"_id": 0},
        ).sort("created_at", -1).to_list(100)
        actions = await db.billing_actions.find(target["ledger_query"], {"_id": 0}).sort("created_at", -1).to_list(100)
        out = {
            **target["view"],
            "eligibility": {k: elig.get(k) for k in (
                "status", "stripe_status", "reasons", "currently_due", "past_due", "eventually_due",
                "pending_verification", "errors", "disabled_reason", "current_deadline", "charges_enabled",
                "payouts_enabled", "details_submitted", "stripe_snapshot_at", "admin_hold",
                "last_admin_action_id", "reminders_sent")},
            "history": list(elig.get("history") or []),
            "reviews": reviews,
            "actions": actions,
            "connect": {"created_at": row.get("stripe_connect_created_at"),
                        "updated_at": row.get("stripe_connect_updated_at")},
            # FD-2026-09-19-01: the payouts Stripe reported for this account and
            # the first-payout summary the tripwire reads.
            "payouts": await payouts.list_payouts(db, row.get("stripe_connect_account_id")),
            "payout_summary": await payouts.payout_summary(db, row.get("stripe_connect_account_id")),
        }
        if kind == "practice":
            memberships = await db.provider_practice_memberships.find(
                {"practice_id": account_id}, {"_id": 0}).to_list(500)
            members = []
            for m in memberships:
                u = await db.users.find_one({"id": m.get("user_id")},
                                            {"_id": 0, "id": 1, "full_name": 1, "email": 1, "role": 1})
                members.append(practices.membership_view(m, u, include_email=True))
            out["memberships"] = members
            out["authorized_representative"] = row.get("authorized_representative")
        return out

    @router.post("/admin/billing/kyc/accounts/{kind}/{account_id}/review")
    async def review_kyc_account(kind: str, account_id: str, body: KycReviewBody, request: Request,
                                 user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        target = await _load_kyc_target(kind, account_id)
        row = target["row"]
        now = _now_iso()
        status = target["view"]["status"]
        review = {
            "id": f"kyc_review_{uuid.uuid4().hex[:12]}",
            **target["review_ident"],
            "outcome": body.outcome, "note": body.note,
            "status_at_review": status,
            "reviewed_by": user.get("id"), "reviewed_by_platform_role": user.get("platform_role"),
            "created_at": now,
        }
        await db.provider_kyc_reviews.insert_one(review)
        entry = {
            "id": f"billing_action_{uuid.uuid4().hex[:12]}",
            "action": "kyc.review", "tier": "platform",
            **target["ledger"],
            "outcome": body.outcome, "status_at_review": status, "review_id": review["id"],
            "reason": body.note,
            "performed_by": user.get("id"), "performed_by_platform_role": user.get("platform_role"),
            "created_at": now,
        }
        await db.billing_actions.insert_one(entry)
        await db[target["collection"]].update_one(
            {"id": account_id}, {"$set": {"payout_eligibility.last_admin_action_id": entry["id"]}})
        await audit.record(
            action="admin.billing.kyc.review", user=user, request=request,
            resource_type="stripe_connect_account", resource_id=row.get("stripe_connect_account_id") or account_id,
            outcome="success", status_code=200,
            metadata={**target["audit_ident"], "kind": kind, "outcome": body.outcome, "status_at_review": status,
                      "review_id": review["id"]},
        )
        return {"ok": True, "review": review, "action": entry}

    @router.post("/admin/billing/kyc/accounts/{kind}/{account_id}/override")
    async def override_kyc_account(kind: str, account_id: str, body: KycOverrideBody, request: Request,
                                   user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        target = await _load_kyc_target(kind, account_id)
        row = target["row"]
        if not row.get("stripe_connect_account_id"):
            raise HTTPException(409, "This account has not started Connect onboarding; there is nothing to hold.")
        expires_at = None
        if body.expires_at:
            parsed = kyc.parse_iso(body.expires_at)
            if not parsed:
                raise HTTPException(422, "expires_at must be an ISO-8601 timestamp")
            if parsed <= datetime.now(timezone.utc):
                raise HTTPException(422, "expires_at must be in the future")
            expires_at = kyc.iso(parsed)
        now_dt = datetime.now(timezone.utc)
        elig = row.get("payout_eligibility") or kyc.build_eligibility(
            {"id": row.get("stripe_connect_account_id"), "details_submitted": False}, now=now_dt)
        before = kyc.effective_status(elig, now_dt)
        action_id = f"billing_action_{uuid.uuid4().hex[:12]}"
        if body.action == kyc.OVERRIDE_HOLD:
            if before == kyc.ADMIN_HOLD:
                return {"ok": True, "noop": True, "status": before}
            updated = kyc.place_hold(elig, reason=body.reason, actor_id=user.get("id"), action_id=action_id,
                                     expires_at=expires_at, now=now_dt)
        else:
            if before != kyc.ADMIN_HOLD:
                return {"ok": True, "noop": True, "status": before}
            updated = kyc.lift_hold(elig, reason=body.reason, actor_id=user.get("id"), action_id=action_id, now=now_dt)
        await db[target["collection"]].update_one({"id": account_id}, {"$set": {"payout_eligibility": updated}})
        after = kyc.effective_status(updated, now_dt)
        entry = {
            "id": action_id,
            "action": f"kyc.override.{body.action}", "tier": "platform",
            **target["ledger"],
            "previous_status": before, "new_status": after, "stripe_status": updated.get("stripe_status"),
            "expires_at": expires_at, "reason": body.reason,
            "performed_by": user.get("id"), "performed_by_platform_role": user.get("platform_role"),
            "created_at": kyc.iso(now_dt),
        }
        await db.billing_actions.insert_one(entry)
        await audit.record(
            action=f"admin.billing.kyc.override.{body.action}", user=user, request=request,
            resource_type="stripe_connect_account", resource_id=row.get("stripe_connect_account_id"),
            outcome="success", status_code=200,
            metadata={**target["audit_ident"], "kind": kind, "previous_status": before, "new_status": after,
                      "stripe_status": updated.get("stripe_status"), "expires_at": expires_at,
                      "reason": body.reason},
        )
        return {"ok": True, "previous_status": before, "status": after, "action": entry,
                "eligibility": target["eligibility_view"]({**row, "payout_eligibility": updated}, now=now_dt)}

    @router.post("/admin/billing/kyc/reminders/run")
    async def run_kyc_reminders(request: Request, user=Depends(get_current_user)):
        """Manual deadline-reminder pass (architecture §3.4). In-app always;
        email only under PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED."""
        _require_platform_billing_authority(user)
        result = await kyc.run_provider_kyc_reminder_tick(db)
        await audit.record(
            action="admin.billing.kyc.reminders.manual_run", user=user, request=request,
            resource_type="stripe_connect_account", resource_id="reminder_tick", metadata=result["stats"],
        )
        return result

    # ---------------- Barn-collected invoice platform fee (8 Sep 2026 policy) ----------------
    # Platform billing authority only: the fee is what EquineSync earns on
    # every invoice a barn collects, so setting a barn's override or waiver
    # is a platform decision, never barn self-service.

    def _barn_fee_view(barn: Dict[str, Any]) -> Dict[str, Any]:
        effective = barn_fee.resolve_barn_fee_policy(barn, datetime.now(timezone.utc))
        return {
            "barn_id": barn.get("id"),
            "barn_name": barn.get("name"),
            "stored": barn.get(barn_fee.POLICY_FIELD),
            "effective": effective,
            "preview": [barn_fee.fee_preview(amount, effective) for amount in _BARN_FEE_PREVIEW_AMOUNTS_CENTS],
            "history": list(barn.get(barn_fee.HISTORY_FIELD) or [])[-20:],
        }

    async def _load_barn_for_fee(barn_id: str) -> Dict[str, Any]:
        row = await db.barns.find_one({"id": barn_id}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Barn not found")
        return row

    @router.get("/admin/billing/barn-platform-fee")
    async def get_barn_platform_fee_defaults(user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        policy = {**barn_fee.default_policy(), "source": "platform_default"}
        return {
            "default": policy,
            "max_override_bps": barn_fee.MAX_OVERRIDE_BPS,
            "modes": list(barn_fee.MODES),
            "preview": [barn_fee.fee_preview(amount, policy) for amount in _BARN_FEE_PREVIEW_AMOUNTS_CENTS],
        }

    @router.get("/admin/billing/barn-platform-fee/revenue")
    async def get_barn_platform_fee_revenue(barn_id: Optional[str] = None,
                                            user=Depends(get_current_user)):
        """Reporting treatment for the barn fee (founder decision, 8 Sep 2026,
        expanded launch scope item 4): test-mode collections calculate,
        display, route, refund, and reverse exactly like production ones but
        are flagged non-live and excluded from revenue. This is the one
        place revenue is summed, so the exclusion lives here: `revenue_cents`
        is live net fees only; test-mode fees are reported in their own
        bucket and never added to it."""
        _require_platform_billing_authority(user)
        query: Dict[str, Any] = {"platform_fee_status": {"$in": [
            barn_fee.FEE_STATUS_COLLECTED, barn_fee.FEE_STATUS_PARTIALLY_REFUNDED, barn_fee.FEE_STATUS_REFUNDED,
        ]}}
        if barn_id:
            query["barn_id"] = barn_id
        rows = await db.invoices.find(query, {
            "_id": 0, "id": 1, "barn_id": 1, "platform_fee_is_live": 1, "platform_fee_status": 1,
            "platform_fee_collected_cents": 1, "platform_fee_refunded_cents": 1,
        }).to_list(10_000)

        def _bucket() -> Dict[str, int]:
            return {"invoices": 0, "collected_cents": 0, "refunded_cents": 0, "net_cents": 0}

        live, test_mode = _bucket(), _bucket()
        for row in rows:
            bucket = live if row.get("platform_fee_is_live") is True else test_mode
            collected = int(row.get("platform_fee_collected_cents") or 0)
            refunded = int(row.get("platform_fee_refunded_cents") or 0)
            bucket["invoices"] += 1
            bucket["collected_cents"] += collected
            bucket["refunded_cents"] += refunded
            bucket["net_cents"] += collected - refunded
        return {
            "barn_id": barn_id,
            "revenue_cents": live["net_cents"],
            "live": live,
            "test_mode": test_mode,
            "excluded_test_mode_cents": test_mode["net_cents"],
            "policy": "Test-mode barn fees mirror production but are flagged non-live and excluded from revenue.",
        }

    @router.get("/admin/billing/barns/{barn_id}/platform-fee")
    async def get_barn_platform_fee(barn_id: str, user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        return _barn_fee_view(await _load_barn_for_fee(barn_id))

    @router.put("/admin/billing/barns/{barn_id}/platform-fee")
    async def assign_barn_platform_fee(barn_id: str, body: BarnPlatformFeeBody,
                                       request: Request, user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        barn = await _load_barn_for_fee(barn_id)
        assignment = barn_fee.normalize_barn_fee_policy_assignment(
            body.mode, body.bps, body.cap_cents, body.effective_from)

        previous_view = _barn_fee_view(barn)
        stored = barn.get(barn_fee.POLICY_FIELD) or {}
        stored_mode = stored.get("mode") or barn_fee.MODE_DEFAULT
        same_terms = (
            stored_mode == assignment["mode"]
            and (stored.get("bps") if stored else None) == assignment["bps"]
            and (stored.get("cap_cents") if stored else None) == assignment["cap_cents"]
        )
        if same_terms and previous_view["effective"]["pending"] is None and body.effective_from is None:
            return {"ok": True, "noop": True, "previous": previous_view, "current": previous_view}

        now = _now_iso()
        new_policy = {
            **assignment,
            "reason": body.reason,
            "set_at": now,
            "set_by": user.get("id"),
            "set_by_platform_role": user.get("platform_role"),
        }
        history_entry = {
            "previous": stored or None,
            "new": new_policy,
            "changed_at": now,
            "changed_by": user.get("id"),
        }
        await db.barns.update_one(
            {"id": barn_id},
            {"$set": {barn_fee.POLICY_FIELD: new_policy},
             "$push": {barn_fee.HISTORY_FIELD: history_entry}},
        )
        current_view = _barn_fee_view({
            **barn,
            barn_fee.POLICY_FIELD: new_policy,
            barn_fee.HISTORY_FIELD: list(barn.get(barn_fee.HISTORY_FIELD) or []) + [history_entry],
        })

        entry = {
            "id": f"billing_action_{uuid.uuid4().hex[:12]}",
            "action": "barn_platform_fee.assign",
            "tier": "platform",
            "barn_id": barn_id,
            "previous_policy": stored or None,
            "new_policy": new_policy,
            "effective_bps": current_view["effective"]["bps"],
            "effective_cap_cents": current_view["effective"]["cap_cents"],
            "effective_mode": current_view["effective"]["mode"],
            "scheduled": current_view["effective"]["pending"] is not None,
            "reason": body.reason,
            "performed_by": user.get("id"),
            "performed_by_platform_role": user.get("platform_role"),
            "created_at": now,
        }
        await db.billing_actions.insert_one(entry)
        await audit.record(
            action="admin.billing.barn_platform_fee.assign",
            user=user,
            request=request,
            resource_type="barn_platform_fee",
            resource_id=barn_id,
            outcome="success",
            status_code=200,
            metadata={
                "previous_mode": stored_mode if stored else None,
                "new_mode": assignment["mode"],
                "new_bps": assignment["bps"],
                "new_cap_cents": assignment["cap_cents"],
                "effective_from": assignment["effective_from"],
                "reason": body.reason,
            },
        )
        return {"ok": True, "previous": previous_view, "current": current_view, "action": entry}

    return router
