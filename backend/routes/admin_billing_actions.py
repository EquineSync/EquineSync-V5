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

import asyncio
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Literal, Optional, Sequence

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
import logging

import stripe
from pydantic import BaseModel, EmailStr, Field, field_validator
from pymongo.errors import DuplicateKeyError

from core import admin_action_claims as claims
from core import audit
from core import finance_features
from core import platform_authority
from core import invoice_checkout_lookup as lookup
from core import operations as ops
from core.audit_route import AuditedRoute, remember_user
from core import barn_platform_fee as barn_fee
from core import comped_plans
from core import free_periods
from core import provider_kyc as kyc
from core import provider_payouts as payouts


def payouts_none() -> Dict[str, Any]:
    return {"count": 0, "counts_by_status": {}, "first": None, "last": None,
            "first_payout_failed": False, "any_failed": False}
from core import provider_payee as payee_rules
from core import provider_practices as practices
from core.dunning import run_dunning_tick
from core.store_subscriptions import is_store_subscription, manage_through_for, subscription_provider
from core import privileged_session
from core.logging_config import mark_platform_gated
from core.permissions import has_platform_role, platform_role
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

_LIVE_KEY_MODES = {"restricted_live", "secret_live"}
_VOIDABLE_PROVIDER_INVOICE_STATUSES = ("draft", "open", "overdue")

# FD-OPS-024 says "EquineSync administrators" — the platform tier, not the
# barn-scoped `role` field. `support_admin`/`read_only_auditor` are
# deliberately excluded: neither is a financial authority.
_BILLING_PLATFORM_ROLES = ("super_admin", "platform_admin", "billing_admin")

_VOIDED_STATUSES = {"canceled", "voided"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


logger = logging.getLogger("equinesync.admin_billing")


def _require_platform_billing_authority(user: Dict[str, Any],
                                        roles: Sequence[str] = _BILLING_PLATFORM_ROLES) -> None:
    """``roles`` is the platform billing set unless a route the switch decides (an
    H1 read or an H3 action) passes the APG-01 matrix's (``platform_authority.roles``,
    FF-42-R001)."""
    if not has_platform_role(user, *roles):
        raise HTTPException(
            403,
            "Platform billing authority required "
            f"({', '.join(roles)}).",
        )
    mark_platform_gated()  # role passed: this request's unnamed audit rows, refusals too, go to the platform
    # P01-D (D-03): the role alone is not a privileged session.
    privileged_session.enforce(user)
    privileged_session.touch_activity(user)


def _require_billing_read(user: Dict[str, Any], key: str) -> None:
    """A billing read H1 enforces (FF-42-R001): the platform billing set while
    ``IDENTITY_FEATURES=platform_role_matrix`` is off, the APG-01 matrix's roles
    (the billing section's, with the auditor) while it is on."""
    _require_platform_billing_authority(user, platform_authority.roles(key, _BILLING_PLATFORM_ROLES))


def _require_billing_action(user: Dict[str, Any], key: str) -> None:
    """A billing action H3 enforces (FF-42-R001): the platform billing set while
    ``IDENTITY_FEATURES=platform_role_matrix`` is off, the APG-01 matrix's
    ``execute`` set while it is on. That is the founder alone on the money
    actions, the financial repairs, the policy changes and the batches, and SA BA
    on the KYC review and reminders. A role the row records only as eligible for
    a later D-04 delegation (BA on the money actions, PA BA on ten repairs)
    runs nothing."""
    _require_platform_billing_authority(user, platform_authority.roles(key, _BILLING_PLATFORM_ROLES))


async def _held_state(collection, invoice_id: str, projection: Dict[str, int], state, action_id: str) -> Dict[str, Any]:
    """A checkout settle held on Stripe's record: the invoice as it is now, for its audit note and words, or `not_read`
    when it cannot be read. The refusal stands either way, and this call wrote nothing (CodeRabbit on #1783)."""
    try:
        return state(await collection.find_one({"id": invoice_id}, projection) or {})
    except Exception:
        logger.exception("checkout settle %s: the invoice could not be read for its held answer", action_id)
        return {"status": "not_read", "settlement_status": "not_read"} if "settlement_status" in projection else {
            "status": "not_read", "command_state": "not_read"}


async def _hold_now(collection, invoice_id: str, state, action_id: str, receipts=None,
                    claim_id: Optional[str] = None) -> Dict[str, Any]:
    """A checkout release or lookup refused because the invoice changed while Stripe was read: the invoice's hold as it
    is now, with its claim's receipt (from `receipts`, by `claim_id`) where it has one, for its audit note (`state`),
    each field `not_read` when either cannot be read. The refusal stands either way, and this call wrote nothing
    (CodeRabbit round 2 on #1928, and its review; the lookups in its follow-up)."""
    try:
        invoice = await collection.find_one({"id": invoice_id}, {"_id": 0}) or {}
        receipt = await receipts.find_one({"_id": claim_id}) if receipts is not None and claim_id else None
        return state(invoice, receipt)
    except Exception:
        logger.exception("checkout release or lookup %s: the invoice could not be read for its refused outcome",
                         action_id)
        return dict.fromkeys(state({}, None), "not_read")


def _require_comp_authority(user: Dict[str, Any]) -> None:
    """Comping a plan gives away a paid plan: a financial-policy change, super_admin
    only (APG-01 matrix, financial_policy), with a privileged session."""
    if not has_platform_role(user, "super_admin"):
        raise HTTPException(403, "Comping a plan is super_admin authority.")
    mark_platform_gated()  # role passed: this request's unnamed audit rows, refusals too, go to the platform
    privileged_session.enforce(user)
    privileged_session.touch_activity(user)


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


_OPERATION_ID_FIELD = Field(
    ..., min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$",
    description="P01-E (D-08, R-420-01): the caller's identity for this logical operation, chosen once per "
                "intended effect and reused unchanged on any retry. The same id with the same intent is the same "
                "operation: a succeeded one replays its receipt, an uncertain one is refused until reconciled.")


class RefundBody(BaseModel):
    amount_cents: Optional[int] = Field(
        None, gt=0, description="Partial refund amount; omit for a full refund of the latest payment.")
    reason: str = Field(..., min_length=1, max_length=500)
    operation_id: str = _OPERATION_ID_FIELD


class CreditBody(BaseModel):
    amount_cents: int = Field(..., gt=0)
    reason: str = Field(..., min_length=1, max_length=500)
    operation_id: str = _OPERATION_ID_FIELD


class VoidBody(BaseModel):
    reason: str = Field(..., min_length=1, max_length=500)
    operation_id: str = _OPERATION_ID_FIELD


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


class BarnCreditGiveBackBody(BaseModel):
    reason: str = Field(..., min_length=3, max_length=2000)
    evidence_reference: str = Field(..., min_length=3, max_length=500)


class KycResyncBody(BaseModel):
    reason: str = Field(..., min_length=3, max_length=2000)


class CheckoutLookupBody(BaseModel):
    reason: str = Field(..., min_length=3, max_length=2000)

    @field_validator("reason")
    @classmethod
    def _reason_said(cls, value: str) -> str:
        """A reason of spaces is no reason: the lookups and settles record it trimmed, three characters at least
        (CodeRabbit on #1783)."""
        value = value.strip()
        if len(value) < 3:
            raise ValueError("a reason of at least 3 characters is required")
        return value


class KycOverrideBody(BaseModel):
    """Place or lift an admin hold. There is deliberately no verb that marks
    an account eligible: the override can only narrow, never widen."""
    action: str = Field(..., pattern="^(hold|lift)$")
    reason: str = Field(..., min_length=3, max_length=2000)
    expires_at: Optional[str] = None


class CompGrantBody(BaseModel):
    """A paid plan given free of charge (core/comped_plans.py). A person's plan
    (owner, trainer, provider Premium) names ``user_id``; a barn, enterprise or
    community plan names ``barn_id``."""
    plan_tier_code: str = Field(..., min_length=1, max_length=40)
    user_id: Optional[str] = Field(None, min_length=1, max_length=120)
    barn_id: Optional[str] = Field(None, min_length=1, max_length=120)
    reason: str = Field(..., min_length=10, max_length=500)


class CompEndBody(BaseModel):
    reason: str = Field(..., min_length=10, max_length=500)


class FreePeriodGrantBody(BaseModel):
    """A barn plan or a trainer plan given free of charge until ``ends_at`` (core/free_periods.py). A barn plan names
    ``barn_id``, or ``user_id`` for a barn owner with no barn yet; a trainer plan names ``user_id``. ``ends_at`` is a
    UTC instant: a date, a time and a zone."""
    plan_tier_code: str = Field(..., min_length=1, max_length=40)
    user_id: Optional[str] = Field(None, min_length=1, max_length=120)
    barn_id: Optional[str] = Field(None, min_length=1, max_length=120)
    ends_at: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(..., min_length=10, max_length=500)


class FreePeriodSetUpBody(BaseModel):
    """An account set up with a free period (free-period slice 2): a facility as a barn owner on a barn plan, or a
    trainer on a trainer plan. ``ends_at`` is a UTC instant, as the grant takes it."""
    full_name: str = Field(..., min_length=1, max_length=120)
    email: EmailStr
    kind: Literal["facility", "trainer"]
    plan_tier_code: str = Field(..., min_length=1, max_length=40)
    ends_at: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(..., min_length=10, max_length=500)


class FreePeriodEndDateBody(BaseModel):
    ends_at: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(..., min_length=10, max_length=500)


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
                       subscription_id: str, metadata: Dict[str, Any],
                       audit_handle: Optional[audit.ActionHandle] = None) -> Dict[str, Any]:
    """Ledger row plus audit row. With ``audit_handle`` (P01-E, D-08) the
    ledger row carries the action's stable ``audit_action_id`` and the audit
    row is the handle's linked outcome instead of a separate fail-open write."""
    operation_id = audit_handle.operation_id if audit_handle is not None else None
    entry = {
        # R-420-D04/D07: one ledger row per operation, by key — a second insert for the
        # same operation is a duplicate-key error, not a second row — and the stored
        # copy keeps its BSON id to itself.
        "id": f"billing_action_op_{operation_id}" if operation_id else f"billing_action_{uuid.uuid4().hex[:12]}",
        "action": action,
        "tier": "platform",
        "subscription_id": subscription_id,
        "performed_by": user.get("id"),
        "performed_by_platform_role": user.get("platform_role"),
        "created_at": _now_iso(),
        **metadata,
    }
    if audit_handle is not None:
        entry["audit_action_id"] = audit_handle.action_id
        if operation_id:
            entry["operation_id"] = operation_id
    stored = dict(entry)
    if operation_id:
        stored["_id"] = f"billing_action_op_{operation_id}"
    try:
        await db.billing_actions.insert_one(stored)
    except DuplicateKeyError:
        existing = await db.billing_actions.find_one({"operation_id": operation_id}, {"_id": 0})
        if existing:
            entry = existing
    if audit_handle is not None:
        audit_handle.note(billing_action_id=entry["id"], **{k: v for k, v in metadata.items()
                          if k in ("amount_cents", "reason", "stripe_refund_id", "is_live")})
        return entry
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
    # P01-E (D-08, F-06-4): 403s leave an awaited permission.denied row.
    get_current_user = remember_user(get_current_user)
    router = APIRouter(tags=["admin-billing-actions"], route_class=AuditedRoute)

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
        if subscription_provider(sub) == comped_plans.PROVIDER:
            # A comp was never charged: nothing to refund, void or credit in Stripe.
            raise HTTPException(409, {
                "code": "comped_plan",
                "action": action,
                "message": f"This is a comped plan; there is no Stripe subscription to {action}. "
                           "End it at /api/admin/billing/comps/{id}/end.",
            })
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

    # ------------------------------------------------------------------
    # P01-E (D-08, R-420-01): the local side of each money effect, written
    # once here and reused by reconciliation so a lost reply or a failed
    # ledger write can be completed without a second provider call.
    # ------------------------------------------------------------------
    def _reconcile_path(operation_id: str) -> str:
        return f"/api/admin/billing/operations/{operation_id}/reconcile"

    # Each local financial effect is bound to the operation by a marker written
    # in the same update as the change (R-420-D04): applied at most once, and a
    # later reconciliation can neither replay it nor rewind a later refund.
    async def _derive_status(collection, key: Dict[str, Any], paid_of, statuses, attempts: int = 5) -> Optional[str]:
        """R-420-D04: the status follows the row's *current* total. The write is
        conditioned on the total it was derived from, so a stale derivation
        matches nothing and is retried against the fresh total; it can never
        downgrade a status another refund already earned."""
        for _ in range(attempts):
            row = await collection.find_one(key, {"_id": 0, "amount_cents": 1, "total": 1, "refunded_amount_cents": 1})
            if row is None:
                return None
            refunded = int(row.get("refunded_amount_cents") or 0)
            status = statuses[0] if refunded >= paid_of(row) else statuses[1]
            result = await collection.update_one({**key, "refunded_amount_cents": refunded}, {"$set": {"status": status}})
            if getattr(result, "matched_count", 1):
                return status
        logger.error("status derivation for %s did not settle in %d attempts", key, attempts)
        return None

    async def _apply_refund_locally(operation_id: str, pi_id: str, amount_cents: int) -> bool:
        now = _now_iso()
        result = await db.payments.update_one(
            {"stripe_payment_intent_id": pi_id, f"refund_operations.{operation_id}": {"$exists": False}},
            {"$inc": {"refunded_amount_cents": amount_cents},
             "$set": {f"refund_operations.{operation_id}": {"amount_cents": amount_cents, "at": now},
                      "last_refunded_at": now}},
        )
        applied = bool(getattr(result, "matched_count", 1))
        await _derive_status(db.payments, {"stripe_payment_intent_id": pi_id},
                             lambda r: int(r.get("amount_cents") or 0), ("refunded", "succeeded"))
        return applied

    async def _apply_void_locally(operation_id: str, subscription_id: str, status: str, user: Dict[str, Any],
                                  reason: str) -> bool:
        result = await db.subscriptions.update_one(
            {"stripe_subscription_id": subscription_id, f"void_operations.{operation_id}": {"$exists": False}},
            {"$set": {"status": status, "voided_at": _now_iso(), "voided_by": user.get("id"), "void_reason": reason,
                      f"void_operations.{operation_id}": {"at": _now_iso()}}},
        )
        return bool(getattr(result, "matched_count", 1))

    async def _provider_void_recorded(invoice_id: str, operation_id: str) -> Optional[bool]:
        """Only this operation's atomic marker proves its void. None means the invoice is absent."""
        invoice = await db.provider_invoices.find_one({"id": invoice_id}, {"_id": 0, "void_operations": 1})
        if invoice is None:
            return None
        return bool((invoice.get("void_operations") or {}).get(operation_id))

    async def _apply_provider_void_locally(operation_id: str, invoice_id: str, user: Dict[str, Any],
                                           reason: str) -> Optional[bool]:
        result = await db.provider_invoices.update_one(
            {"id": invoice_id, "status": {"$in": _VOIDABLE_PROVIDER_INVOICE_STATUSES},
             f"void_operations.{operation_id}": {"$exists": False}},
            {"$set": {"status": "void", "voided_at": _now_iso(), "voided_by": user.get("id"), "void_reason": reason,
                      f"void_operations.{operation_id}": {"at": _now_iso()}}},
        )
        if result.matched_count:
            return True
        return await _provider_void_recorded(invoice_id, operation_id)

    async def _apply_provider_refund_locally(operation_id: str, invoice_id: str, amount_cents: int) -> str:
        now = _now_iso()
        await db.provider_invoices.update_one(
            {"id": invoice_id, f"refund_operations.{operation_id}": {"$exists": False}},
            {"$inc": {"refunded_amount_cents": amount_cents},
             "$set": {f"refund_operations.{operation_id}": {"amount_cents": amount_cents, "at": now},
                      "last_refunded_at": now}},
        )
        return await _derive_status(db.provider_invoices, {"id": invoice_id},
                                    lambda r: total_cents(r.get("total") or 0), ("refunded", "paid")) or "paid"

    # The ledger row of an operation is looked up by its operation_id before it is
    # written, so an insert that landed but lost its acknowledgement is found,
    # not duplicated (R-420-D04).
    async def _ensure_subscription_ledger(operation_id: str, *, action: str, user: Dict[str, Any], request: Request,
                                          subscription_id: str, metadata: Dict[str, Any],
                                          audit_handle: Optional[audit.ActionHandle]) -> Dict[str, Any]:
        existing = await db.billing_actions.find_one({"operation_id": operation_id}, {"_id": 0})
        if existing:
            if audit_handle is not None:
                audit_handle.note(billing_action_id=existing.get("id"), ledger_already_recorded=True)
            return existing
        return await _log_action(db, action=action, user=user, request=request, subscription_id=subscription_id,
                                 metadata=metadata, audit_handle=audit_handle)

    async def _ensure_provider_ledger(operation_id: str, *, action: str, user: Dict[str, Any], request: Request,
                                      invoice_id: str, metadata: Dict[str, Any]) -> Dict[str, Any]:
        """One provider-ledger row per operation, by key (R-420-D04): the row has the
        same shape as log_provider_billing_action's, with a deterministic _id so a
        concurrent completer gets a duplicate-key error, not a second row. The
        audit row that helper would also write is this action's outcome row."""
        existing = await db.provider_billing_actions.find_one({"operation_id": operation_id}, {"_id": 0})
        if existing:
            return existing
        entry = {
            "id": f"provider_billing_action_op_{operation_id}", "action": action, "tier": "platform",
            "invoice_id": invoice_id, "performed_by": user.get("id"), "created_at": _now_iso(),
            **metadata, "operation_id": operation_id,
        }
        try:
            await db.provider_billing_actions.insert_one({**entry, "_id": f"provider_billing_action_op_{operation_id}"})
        except DuplicateKeyError:
            existing = await db.provider_billing_actions.find_one({"operation_id": operation_id}, {"_id": 0})
            return existing or entry
        return entry

    def _obj(value: Any) -> Dict[str, Any]:
        return value if isinstance(value, dict) else value.to_dict()

    def _page(value: Any):
        if isinstance(value, dict):
            return list(value.get("data") or []), bool(value.get("has_more"))
        return list(getattr(value, "data", None) or []), bool(getattr(value, "has_more", False))

    _MAX_PAGES = 50
    _REFUND_SETTLED = ("succeeded",)
    _REFUND_IN_FLIGHT = ("pending", "requires_action")
    _REFUND_FAILED = ("failed", "canceled")

    def _credit_verdict(o: Dict[str, Any], expected_amount: Optional[int], expected_customer: Optional[str],
                        expected_currency: Optional[str] = None) -> Dict[str, Any]:
        """What a matching balance transaction proves: the right customer, amount and
        currency (R-420-D02, D03): the currency is part of the monetary result."""
        ref = {"kind": "customer_balance_transaction", "id": o.get("id"), "amount": o.get("amount"),
               "currency": o.get("currency"), "customer": o.get("customer"), "attributed_by": "metadata"}
        if o.get("customer") is None or o.get("amount") is None or o.get("currency") is None:
            return {"kind": "insufficient", "reason": "missing_fields", "provider_ref": ref}
        if o.get("customer") != expected_customer:
            return {"kind": "insufficient", "reason": "target_mismatch", "provider_ref": ref}
        if o.get("amount") != -abs(int(expected_amount)):
            return {"kind": "insufficient", "reason": "amount_mismatch", "provider_ref": ref}
        if expected_currency and str(o.get("currency")).lower() != str(expected_currency).lower():
            return {"kind": "insufficient", "reason": "currency_mismatch", "provider_ref": ref}
        return {"kind": "effected", "provider_ref": ref}

    def _defer_for_verdict(op: ops.Operation, act: audit.ActionHandle, verdict: Dict[str, Any]) -> None:
        """A direct provider result that is not a success ends the attempt in the matching
        state, with the matching audit outcome, instead of a recorded success (R-420-D02)."""
        kind = verdict["kind"]
        act.status_override = 202 if kind == "in_flight" else 409 if kind == "provider_failed" else 502
        if kind == "in_flight":
            act.outcome_override = "pending"
            op.defer(ops.STATE_UNCERTAIN, cause="provider_pending", evidence={"kind": kind})
        elif kind == "provider_failed":
            act.outcome_override = "failed"
            op.defer(ops.STATE_PROVIDER_FAILED, cause="provider_failed", evidence={"kind": kind})
        else:
            act.outcome_override = "uncertain"
            op.defer(ops.STATE_UNCERTAIN, cause=f"direct_{kind}", evidence={"kind": kind, "verdict_reason": verdict.get("reason")})
        act.note(verdict=kind, reason=verdict.get("reason"), provider_ref=verdict.get("provider_ref"))

    def _replay(op: ops.Operation) -> Dict[str, Any]:
        """The stored receipt plus the audit identities the row holds (R-420-D08):
        a reconciled operation's receipt was written by the reconciler, so its
        audit summary lives beside it, not inside it."""
        extra = {k: op.row.get(k) for k in ("audit", "reconcile_audit") if op.row.get(k) is not None}
        return {**op.receipt, **extra, "replayed": True}

    async def _not_effected_response(op: ops.Operation, act: audit.ActionHandle, verdict: Dict[str, Any]) -> JSONResponse:
        kind = verdict["kind"]
        await op.set_audit_summary(act.summary())
        # not a stored receipt: JSON-safe only (the verdict "reason" is a code, not free text)
        body = ops.json_safe({
            "ok": False, "state": "in_flight" if kind == "in_flight" else op.deferred_state, "verdict": kind,
            "reason": verdict.get("reason"), "provider_ref": verdict.get("provider_ref"),
            "message": ("The provider is still processing this refund; nothing is applied locally yet. Reconcile "
                        "later with the same operation_id; do not repeat it." if kind == "in_flight" else
                        "The provider recorded a failed effect; nothing was applied locally. A new operation_id is "
                        "required for a new attempt." if kind == "provider_failed" else
                        "The provider's reply did not match this operation's binding; nothing was applied locally. "
                        "Reconcile before any retry."),
            "reconcile": op.reconcile_path, **act.summary(), **op.summary(),
        })
        return JSONResponse(status_code=202 if kind == "in_flight" else 409 if kind == "provider_failed" else 502, content=body)

    def _refund_verdict(o: Dict[str, Any], expected_amount: Optional[int], expected_pi: Optional[str]) -> Dict[str, Any]:
        """What a matching refund object proves. Existence is not success (R-420-D02)."""
        ref = {"kind": "refund", "id": o.get("id"), "status": o.get("status"), "amount": o.get("amount"),
               "attributed_by": "metadata"}
        # a field the provider always returns but this object lacks is not evidence of anything
        if o.get("payment_intent") is None or o.get("amount") is None or o.get("status") is None:
            return {"kind": "insufficient", "reason": "missing_fields", "provider_ref": ref}
        if o.get("payment_intent") != expected_pi:
            return {"kind": "insufficient", "reason": "target_mismatch", "provider_ref": ref}
        if o.get("amount") != expected_amount:
            return {"kind": "insufficient", "reason": "amount_mismatch", "provider_ref": ref}
        status = o.get("status")
        if status in _REFUND_SETTLED:
            return {"kind": "effected", "provider_ref": ref}
        if status in _REFUND_IN_FLIGHT:
            return {"kind": "in_flight", "provider_ref": ref}
        if status in _REFUND_FAILED:
            return {"kind": "provider_failed", "provider_ref": ref}
        return {"kind": "insufficient", "reason": f"unknown_status:{status}", "provider_ref": ref}

    async def _evidence(row: Dict[str, Any]) -> Dict[str, Any]:
        """What the provider (or, for a local-only void, the local record) shows for
        this operation. Returns a verdict: effected | in_flight | provider_failed |
        not_effected | insufficient (with a reason). Reads only; never an effect.
        Missing context, a lookup failure, a page cap or an unmatched page with
        more pages are *insufficient*, never not_effected (R-420-D02)."""
        action, ctx, marker = row["action"], row.get("context") or {}, row["_id"]
        ref = row.get("provider_ref") or {}
        try:
            if action == "admin.billing.provider_invoice.void":
                invoice_id = ctx.get("invoice_id")
                if not invoice_id:
                    return {"kind": "insufficient", "reason": "missing_context"}
                recorded = await _provider_void_recorded(invoice_id, marker)
                if recorded is None:
                    return {"kind": "insufficient", "reason": "invoice_not_found"}
                if recorded:
                    return {"kind": "effected", "provider_ref": {"kind": "provider_invoice", "id": invoice_id, "attributed_by": "local_state"}}
                return {"kind": "not_effected"}
            client = stripe_client(os.environ.get("STRIPE_API_KEY"))
            if action in ("admin.billing.refund", "admin.billing.provider_invoice.refund"):
                expected_amount = ctx.get("amount_cents")
                pi = ctx.get("stripe_payment_intent_id")
                if not pi or expected_amount is None:
                    return {"kind": "insufficient", "reason": "missing_context"}
                if ref.get("id"):
                    o = _obj(client.v1.refunds.retrieve(ref["id"]))
                    return _refund_verdict(o, expected_amount, pi)
                params: Dict[str, Any] = {"payment_intent": pi, "limit": 100}
                for _ in range(_MAX_PAGES):
                    items, has_more = _page(client.v1.refunds.list(params=params))
                    for item in items:
                        o = _obj(item)
                        if (o.get("metadata") or {}).get("equinesync_operation_id") == marker:
                            return _refund_verdict(o, expected_amount, pi)
                    if not has_more or not items:
                        return {"kind": "not_effected"}
                    params = {**params, "starting_after": _obj(items[-1]).get("id")}
                return {"kind": "insufficient", "reason": "page_cap"}
            if action == "admin.billing.credit":
                customer = ctx.get("stripe_customer_id")
                expected_amount = ctx.get("amount_cents")
                if not customer or expected_amount is None:
                    return {"kind": "insufficient", "reason": "missing_context"}
                if ref.get("id"):
                    # a stored reference is re-read and validated, never trusted as success (R-420-D02)
                    o = _obj(client.v1.customers.balance_transactions.retrieve(customer, ref["id"]))
                    return _credit_verdict(o, int(expected_amount), customer, ctx.get("currency"))
                params = {"limit": 100}
                for _ in range(_MAX_PAGES):
                    items, has_more = _page(client.v1.customers.balance_transactions.list(customer, params=params))
                    for item in items:
                        o = _obj(item)
                        if (o.get("metadata") or {}).get("equinesync_operation_id") == marker:
                            return _credit_verdict(o, int(expected_amount), customer, ctx.get("currency"))
                    if not has_more or not items:
                        return {"kind": "not_effected"}
                    params = {**params, "starting_after": _obj(items[-1]).get("id")}
                return {"kind": "insufficient", "reason": "page_cap"}
            if action == "admin.billing.void":
                sub_id = ctx.get("stripe_subscription_id")
                if not sub_id:
                    return {"kind": "insufficient", "reason": "missing_context"}
                o = _obj(client.v1.subscriptions.retrieve(sub_id))
                if o.get("status") in _VOIDED_STATUSES:
                    # a cancellation carries no marker: attributed by state, and said so
                    return {"kind": "effected", "provider_ref": {"kind": "subscription", "id": sub_id,
                                                                   "status": o.get("status"), "attributed_by": "status"}}
                return {"kind": "not_effected"}
        except Exception as exc:
            logger.exception("operation %s: provider lookup failed", marker)
            return {"kind": "insufficient", "reason": f"lookup_failed:{type(exc).__name__}"}
        return {"kind": "insufficient", "reason": "unsupported_action"}

    async def _complete_locally(row: Dict[str, Any], user: Dict[str, Any]) -> None:
        """Complete remaining effects. A provider void's atomic marker already proves its local write."""
        action, ctx, marker = row["action"], row.get("context") or {}, row["_id"]
        if action == "admin.billing.refund":
            await _apply_refund_locally(marker, ctx["stripe_payment_intent_id"], int(ctx["amount_cents"]))
        elif action == "admin.billing.void":
            await _apply_void_locally(marker, ctx["stripe_subscription_id"], "canceled", user, ctx.get("reason") or "")
        elif action == "admin.billing.provider_invoice.refund":
            await _apply_provider_refund_locally(marker, ctx["invoice_id"], int(ctx["amount_cents"]))

    async def _ensure_ledger(row: Dict[str, Any], provider_ref: Dict[str, Any], user: Dict[str, Any],
                             request: Request, act: audit.ActionHandle) -> Any:
        action, ctx = row["action"], row.get("context") or {}
        short = action.rsplit(".", 1)[-1]
        base = {"amount_cents": ctx.get("amount_cents"), "reason": ctx.get("reason"), "reconciled": True}
        if action in ("admin.billing.refund", "admin.billing.void", "admin.billing.credit"):
            return await _ensure_subscription_ledger(
                row["_id"], action=short, user=user, request=request, subscription_id=ctx.get("subscription_id") or "",
                metadata={**base, "stripe_refund_id": provider_ref.get("id") if short == "refund" else None,
                          "stripe_customer_balance_transaction_id": provider_ref.get("id") if short == "credit" else None},
                audit_handle=act)
        return await _ensure_provider_ledger(
            row["_id"], action=short, user=user, request=request, invoice_id=ctx.get("invoice_id") or "",
            metadata={**base, "stripe_refund_id": provider_ref.get("id") if short == "refund" else None,
                      "performed_by_platform_role": user.get("platform_role"), "audit_action_id": act.action_id})

    @router.post("/admin/billing/operations/{operation_id}/reconcile")
    async def reconcile_operation(operation_id: str, request: Request, user=Depends(get_current_user)):
        """Resolve an unresolved money operation without a new provider effect.

        Ownership is taken by an acknowledged compare-and-set on the lease version
        (an active attempt or another reconciler is refused, a stale one is taken
        over and thereby fenced). The provider is read, never written; the verdict
        is one of: ``succeeded`` (effect proven: a matching object whose target,
        amount and status are right; the local side and ledger completed,
        idempotently), ``in_flight`` (the provider is still processing; stays
        uncertain), ``provider_failed`` (a failed effect under this key; a new
        operation id is needed), ``not_effected`` (a complete negative inventory;
        a retry with the same id is allowed), ``insufficient_evidence`` (missing
        context, a lookup failure, a page cap, a mismatch; stays uncertain, no
        retry). Every write of the result carries the owner token: an expired
        owner's result is dropped (409 ``operation_ownership_lost``).
        """
        _require_billing_action(user, "POST /api/admin/billing/operations/{operation_id}/reconcile")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        row = await ops.load(db, operation_id)
        if not row:
            raise HTTPException(404, {"code": "operation_unknown", "operation_id": operation_id})
        state = row.get("state")
        if state == ops.STATE_SUCCEEDED:
            return {**ops.receipt_view(row, replayed=True), "reconciled": "already_succeeded"}
        if state in ops.RETRYABLE_STATES:
            return {**ops.receipt_view(row, replayed=False), "reconciled": "no_effect",
                    "retry": "allowed with the same operation_id"}
        if state in ops.TERMINAL_NO_RETRY:
            return {**ops.receipt_view(row, replayed=False), "reconciled": "provider_failed",
                    "retry": "a new operation_id is required"}
        owned = await ops.claim_reconcile(db, operation_id)
        if owned is None:
            fresh = await ops.load(db, operation_id) or row
            raise HTTPException(409, ops.json_safe({"code": "operation_in_progress", "operation_id": operation_id,
                                                    "state": fresh.get("state"), "started_at": fresh.get("started_at"),
                                                    "reconcile_started_at": fresh.get("reconcile_started_at"),
                                                    "message": "An attempt or another reconciliation owns this operation; "
                                                               "try again after it finishes or goes stale."}))
        row = owned
        token = row["owner_token"]
        outcome: Dict[str, Any] = {}
        async with audit.required_action(
            action=f"{row['action']}.reconcile", user=user, request=request,
            resource_type=row.get("resource_type"), resource_id=row.get("resource_id"),
            metadata={"operation_id": operation_id, "prior_state": row.get("reconciled_from_state")},
            operation_id=operation_id,
        ) as act:
            # R-420-D08 (second round): this reconciliation's exact audit identity is on
            # the row before any evidence is read; if it cannot be, nothing is read,
            # ownership is released and the caller retries.
            if not await ops.declare_reconcile_audit(db, operation_id, token, act.action_id):
                await ops.finish_reconcile(db, operation_id, token, ops.STATE_UNCERTAIN,
                                           evidence={"kind": "not_started", "verdict_reason": "audit_identity_not_durable"})
                raise ops.OperationNotDurable(operation_id, "reconciliation audit identity")
            verdict = await _evidence(row)
            kind = verdict["kind"]
            if kind == "effected":
                ref = verdict["provider_ref"]
                act.effect_started()  # the local completion below is a committing write
                await _complete_locally(row, user)
                entry = await _ensure_ledger(row, ref, user, request, act)
                ledger_id = entry.get("id") if isinstance(entry, dict) else None
                receipt = ops.scrub_receipt({"ok": True, "reconciled": True, "provider_ref": ref, "action": entry,
                                             "operation_id": operation_id})
                applied = await ops.finish_reconcile(db, operation_id, token, ops.STATE_SUCCEEDED, provider_ref=ref,
                                                     receipt=receipt, ledger_entry_id=ledger_id, completed_at=_now_iso(),
                                                     evidence={"kind": kind})
                act.note(result="succeeded", provider_ref=ref, applied=applied)
                outcome = {"reconciled": "succeeded", "applied": applied, "receipt": receipt}
            elif kind == "not_effected":
                applied = await ops.finish_reconcile(db, operation_id, token, ops.STATE_NOT_EFFECTED, evidence={"kind": kind})
                act.note(result="not_effected", applied=applied)
                outcome = {"reconciled": "not_effected", "applied": applied, "retry": "allowed with the same operation_id"}
            elif kind == "provider_failed":
                ref = verdict.get("provider_ref")
                applied = await ops.finish_reconcile(db, operation_id, token, ops.STATE_PROVIDER_FAILED, provider_ref=ref,
                                                     evidence={"kind": kind})
                act.note(result="provider_failed", provider_ref=ref, applied=applied)
                outcome = {"reconciled": "provider_failed", "applied": applied, "retry": "a new operation_id is required"}
            else:
                # in_flight or insufficient: ownership released, uncertainty kept, no retry
                ref = verdict.get("provider_ref")
                applied = await ops.finish_reconcile(db, operation_id, token, ops.STATE_UNCERTAIN,
                                                     **({"provider_ref": ref} if ref else {}),
                                                     evidence={"kind": kind, "verdict_reason": verdict.get("reason")})
                act.note(result=kind, reason=verdict.get("reason"), provider_ref=ref, applied=applied)
                outcome = {"reconciled": "in_flight" if kind == "in_flight" else "insufficient_evidence",
                           "applied": applied, "reason": verdict.get("reason"), "retry": "not allowed until reconciled"}
        # R-420-D08: the audit identity and verification status are known only now
        summary = act.summary()
        await ops.set_reconcile_audit(db, operation_id, token, summary)
        if not outcome.get("applied"):
            raise HTTPException(409, ops.json_safe({"code": "operation_ownership_lost", "operation_id": operation_id,
                                                    "verdict": outcome.get("reconciled"),
                                                    "message": "This reconciliation's result was not applied: another "
                                                               "owner took the operation over. Read the receipt.",
                                                    **summary}))
        fresh = await ops.load(db, operation_id)
        receipt = outcome.pop("receipt", {})
        return {**receipt, **ops.receipt_view(fresh, replayed=False), **outcome, **summary}

    @router.get("/admin/billing/operations/{operation_id}")
    async def get_operation(operation_id: str, user=Depends(get_current_user)):
        """The receipt of a money operation: its state, attempts, provider reference,
        audit identity and verification status (re-read when it was unknown), and the
        stored response; identifiers, amounts and states, no free text, no BSON."""
        _require_billing_read(user, "GET /api/admin/billing/operations/{operation_id}")  # FF-42-R001 H1
        row = await ops.load(db, operation_id)
        if not row:
            raise HTTPException(404, {"code": "operation_unknown", "operation_id": operation_id})
        # R-420-D08 (second round): a summary whose verification is unknown is re-read
        # by the exact audit action id the attempt or reconciliation declared, never
        # by a broader match; the repair is written only over the identity and lease
        # version this read observed, so a newer summary is never overwritten. When
        # the comparison fails the current row is shown instead, unrepaired.
        # FF-42-R001 H1: an auditor mutates nothing (FD-2026-09-25-35) and reaches this
        # read only with the switch on, so it is shown the repair and nothing is written
        # to the operation. The roles that read it today (_BILLING_PLATFORM_ROLES) still
        # write it. The gate above has already enforced the privileged session.
        may_write = has_platform_role(user, *_BILLING_PLATFORM_ROLES) and privileged_session.ok(user)
        for field in ("audit", "reconcile_audit"):
            saved = row.get(field)
            if not (isinstance(saved, dict) and saved.get("audit_action_id") and "audit_outcome_recorded" in saved
                    and saved.get("audit_outcome_recorded") is None):
                continue
            fresh = await audit.outcome_status(saved["audit_action_id"])
            # R-420-D08 (fourth round): only a *found* outcome row settles the question.
            # An unreadable store (None) or a row that is absent right now (False) leaves
            # the verification unknown and re-readable: the declared identity is written
            # before the action or reconciliation finishes, so the row may still arrive.
            # A confirmed loss is asserted only by the action's own handle, which knows
            # its write failed, and reaches the row through its summary save.
            if fresh.get("audit_outcome_recorded") is not True:
                continue
            merged = ops.json_safe({**saved, **fresh})
            if not may_write:
                row[field] = merged  # shown, not written; a billing role's read of the unrepaired row writes it
                continue
            try:
                result = await db[ops.COLLECTION].update_one(
                    {"_id": operation_id, "lease_version": row.get("lease_version"),
                     f"{field}.audit_action_id": saved["audit_action_id"], f"{field}.audit_outcome_recorded": None},
                    {"$set": {field: merged}})
            except Exception:
                # the repair could not be written: what the audit store just confirmed is
                # still what this read shows; the next read repairs again
                logger.exception("operation %s: %s repair not persisted", operation_id, field)
                row[field] = merged
                continue
            if ops._acknowledged(result):
                row[field] = merged
            else:
                row = await ops.load(db, operation_id) or row
        return ops.receipt_view(row, replayed=False)

    @router.post("/admin/billing/payouts/backfill")
    async def backfill_payouts(body: PayoutBackfillBody, request: Request, user=Depends(get_current_user)):
        """Operator backfill (FD-2026-10-02-41, F-25-10): payouts that happened
        before a Connect endpoint subscribed to ``payout.*`` have no delivery to
        resend. This lists the connected account's payouts from Stripe and
        records each through the webhook's own recorder. Reads Stripe, never
        writes to it; no money moves. Needs Payouts read on the platform key."""
        _require_billing_action(user, "POST /api/admin/billing/payouts/backfill")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up

        # D-08a: a financial reconciliation, fail-closed, under a durable identity
        # (core/admin_action_claims.py). It writes many rows, so no one record proves it:
        # what was recorded is saved on the action, and every answer is built from that.
        async def prepare() -> Dict[str, Any]:
            resolved = await kyc.resolve_account_target(db, {"id": body.account_id})
            if not resolved:
                raise HTTPException(404, "No provider, trainer, practice or barn carries that Connected Account")
            target, owner, _ = resolved
            return {"intent": {"owner_kind": target["kind"], "owner_id": owner.get("id")}}

        async def effect(attempt) -> Dict[str, Any]:
            client = stripe_client(os.environ.get("STRIPE_API_KEY"))
            try:
                listing = client.v1.payouts.list(params={"limit": body.limit},
                                                 options={"stripe_account": body.account_id})
            except stripe.StripeError as exc:
                logger.warning("payout backfill refused by Stripe: %s", type(exc).__name__)
                raise HTTPException(502, "Stripe refused the payout read. Check that the platform key holds Payouts read; nothing was recorded.")
            found = payouts.payouts_from_listing(listing)
            await attempt.begin()
            return {"payouts": await payouts.record_listed_payouts(db, body.account_id, found, request=request)}

        async def receipt(attempt) -> Dict[str, Any]:
            recorded = attempt.result["payouts"]
            return {"account_id": body.account_id, **attempt.plan["intent"], "count": len(recorded), "payouts": recorded}

        async def complete(attempt) -> Dict[str, Any]:
            answer = await receipt(attempt)
            attempt.note(**attempt.plan["intent"], count=answer["count"])
            return answer

        return await claims.run(
            db, request=request, user=user, action="admin.billing.payouts_backfilled",
            resource_type="stripe_connect_account", resource_id=body.account_id, payload=body.model_dump(),
            prepare=prepare, effect=effect, complete=complete, receipt=receipt, landed=None)

    async def _run_resync(request: Request, user: Dict[str, Any], *, route: str, kind: str, stripe_id: str,
                          answer_key: str, entry_fields: Dict[str, Any], read: Any) -> Dict[str, Any]:
        """D-08a: a financial reconciliation, fail-closed, under a durable identity
        (core/admin_action_claims.py). The webhook's handler can write several records, and can
        cancel a deleted owner's plan at Stripe, so no one record proves it: once the handler has
        started, a failure leaves the action held, and a finished resync answers from its saved result."""
        async def prepare() -> Dict[str, Any]:
            if kind == "subscription":
                _refuse_store_managed(await _load_subscription(stripe_id), "resync")
            return {"intent": {"kind": kind}, "now": _now_iso()}

        async def effect(attempt) -> Dict[str, Any]:
            return await read(attempt.begin)

        async def receipt(attempt) -> Dict[str, Any]:
            result = attempt.result
            return {"ok": True, answer_key: result, "action": {
                "id": attempt.entry_id("billing_action"), "action": "resync", "tier": "platform",
                "subscription_id": result.get("subscription_id") or (stripe_id if kind == "subscription" else ""),
                "performed_by": attempt.actor.get("id"),
                "performed_by_platform_role": attempt.actor.get("platform_role"),
                "created_at": attempt.plan["now"], **entry_fields, "result": result,
                "audit_action_id": attempt.action_id,
            }}

        async def complete(attempt) -> Dict[str, Any]:
            answer = await receipt(attempt)
            entry = answer["action"]
            await claims.insert_once(db.billing_actions, {**entry, "_id": entry["id"]})
            # The subscription's own activity list finds an invoice's or a payment's resync by this.
            attempt.note(kind=kind, reason=entry["reason"], billing_action_id=entry["id"],
                         subscription_id=entry["subscription_id"])
            return answer

        # The two routes answer in different shapes, so a key used on one is refused on the other.
        return await claims.run(
            db, request=request, user=user, action="admin.billing.resync", resource_type=kind,
            resource_id=stripe_id, payload={"route": route, "kind": kind, "stripe_id": stripe_id},
            prepare=prepare, effect=effect, complete=complete, receipt=receipt, landed=None)

    @router.post("/admin/billing/resync")
    async def resync_object(body: ResyncBody, request: Request, user=Depends(get_current_user)):
        """Generic operator resync (FD-2026-09-24-33): a subscription, invoice
        or payment intent re-read from Stripe and rewritten through its
        webhook handler, bypassing the event dedupe. No money moves; no flag.
        Stripe is only read, with one exception: a subscription whose owner
        deleted their account is cancelled there, as its webhook does."""
        _require_billing_action(user, "POST /api/admin/billing/resync")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        from routes.subscriptions_webhook_handlers import RESYNC_KINDS, resync_from_stripe
        kind = (body.kind or "").strip().lower()
        if kind not in RESYNC_KINDS:
            raise HTTPException(422, f"kind must be one of {', '.join(RESYNC_KINDS)}.")
        stripe_id = (body.stripe_id or "").strip()
        return await _run_resync(
            request, user, route="resync", kind=kind, stripe_id=stripe_id, answer_key="object",
            entry_fields={"reason": f"operator resync of {kind} from Stripe", "kind": kind},
            read=lambda started: resync_from_stripe(db, kind, stripe_id, started=started))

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
        # D-08a: an administrative mutation, fail-closed, under a durable identity
        # (core/admin_action_claims.py). The note's text stays out of the audit row and
        # off the action record; every note saved here is kept on the event itself, in
        # operator_notes, when a later one replaces operator_note. (A note saved before
        # operator_notes existed is only in its own audit row once it is replaced.)

        async def prepare() -> Dict[str, Any]:
            row = await db.billing_events.find_one({"_id": oid}, {"_id": 1, "operator_note": 1})
            if row is None:
                raise HTTPException(404, "Not found.")
            return {"intent": {"note_present": True, "note_length": len(note),
                               "replaces_note": bool(row.get("operator_note"))}, "at": _now_iso()}

        async def effect(attempt) -> Optional[bool]:
            at, by = attempt.plan["at"], attempt.actor.get("id")
            return claims.matched(await db.billing_events.update_one(
                {"_id": oid, **attempt.absent()},
                attempt.stamp({
                    "$set": {"operator_note": note, "operator_note_at": at, "operator_note_by": by},
                    "$push": {"operator_notes": {"note": note, "at": at, "by": by, "action_id": attempt.action_id}},
                })))

        async def receipt(attempt) -> Dict[str, Any]:
            # The note is this request's own input (the claim pins it); it is not stored on the claim.
            return {"ok": True, "admin_ref": admin_ref, "operator_note": note if attempt.same_input else None,
                    "operator_note_at": attempt.plan["at"]}

        async def complete(attempt) -> Dict[str, Any]:
            attempt.note(**(attempt.plan.get("intent") or {}))
            return await receipt(attempt)

        return await claims.run(
            db, request=request, user=user, action="admin.billing.webhook_event_note",
            resource_type="billing_event", resource_id=admin_ref, payload={"admin_ref": admin_ref, "note": note},
            prepare=prepare, effect=effect, complete=complete, receipt=receipt,
            landed=lambda attempt: claims.landed_on(db.billing_events, {"_id": oid}, attempt))

    @router.post("/admin/billing/subscriptions/{subscription_id}/resync")
    async def resync_subscription(subscription_id: str, request: Request,
                                  user=Depends(get_current_user)):
        """Re-read one subscription from Stripe and rewrite the local row
        through the webhook's own update handler (Directive 23 finding:
        Stripe's resend of an already-processed event is answered as
        handled, so a row a past handler mapped wrongly never heals on its
        own). No money moves; no flag. Stripe is only read, with one
        exception: a plan whose owner deleted their account is cancelled
        there, as its webhook does."""
        _require_billing_action(user, "POST /api/admin/billing/subscriptions/{subscription_id}/resync")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        from routes.subscriptions_webhook_handlers import resync_subscription_from_stripe
        return await _run_resync(
            request, user, route="subscription_resync", kind="subscription", stripe_id=subscription_id,
            answer_key="subscription", entry_fields={"reason": "operator resync from Stripe"},
            read=lambda started: resync_subscription_from_stripe(db, subscription_id, started=started))

    @router.post("/admin/billing/subscriptions/{subscription_id}/refund")
    async def refund_subscription(subscription_id: str, body: RefundBody,
                                  request: Request, user=Depends(get_current_user)):
        _require_billing_action(user, "POST /api/admin/billing/subscriptions/{subscription_id}/refund")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        _refuse_store_managed(await _load_subscription(subscription_id), "refund")

        # P01-E (D-08, R-420-01): the logical operation is claimed first, so a
        # retry of a succeeded refund replays its receipt instead of being
        # refused by the "remaining balance" check below, and a retry of an
        # uncertain one is refused until reconciled.
        async with ops.operation(
            db, operation_id=body.operation_id, action="admin.billing.refund", user=user,
            resource_type="subscription", resource_id=subscription_id,
            params={"amount_cents": body.amount_cents, "reason": body.reason},
            reconcile_path=_reconcile_path(body.operation_id),
        ) as op:
            if op.replay:
                return _replay(op)
            # R-420-D03: the binding (which payment, how much) is pinned by the first
            # attempt; a retry refunds that payment for that amount or is refused.
            if op.pinned:
                ctx = op.context
                pi_id, amount_cents = ctx["stripe_payment_intent_id"], int(ctx["amount_cents"])
                payment = await db.payments.find_one({"stripe_payment_intent_id": pi_id}, {"_id": 0})
                if not payment:
                    raise HTTPException(409, {"code": "operation_binding_changed", "operation_id": op.id,
                                              "message": "The payment this operation was bound to no longer exists."})
                remaining = int(payment.get("amount_cents") or 0) - int(payment.get("refunded_amount_cents") or 0)
                if amount_cents > remaining:
                    raise HTTPException(409, {"code": "operation_binding_changed", "operation_id": op.id,
                                              "message": f"The pinned amount ({amount_cents} cents) exceeds the payment's "
                                                         f"remaining refundable balance ({remaining} cents). Use a new "
                                                         "operation_id for a different refund."})
            else:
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
                pi_id = payment["stripe_payment_intent_id"]
                await op.pin_context(subscription_id=subscription_id, stripe_payment_intent_id=pi_id,
                                     amount_cents=amount_cents, reason=body.reason)
            stripe_refund_id = None
            verdict: Dict[str, Any] = {}
            # Intent acknowledged before Stripe is called; the outcome row is linked
            # by action_id; an uncertain outcome is recorded as such.
            async with audit.required_action(
                action="admin.billing.refund", user=user, request=request, resource_type="subscription",
                resource_id=subscription_id, metadata={"amount_cents": amount_cents, "stripe_payment_intent_id": pi_id},
                operation_id=op.id,
            ) as act:
                await op.bind_audit(act.action_id)
                is_live = _require_live_billing_action_guard("refund")
                client = stripe_client(os.environ.get("STRIPE_API_KEY"))
                # The provider request is pinned on the first attempt and replayed
                # unchanged under the same key (R-420-D03): the correlation id in
                # its metadata is the first attempt's, by design.
                refund_params = await op.pin_provider_request({
                    "payment_intent": pi_id,
                    "amount": amount_cents,
                    "reason": "requested_by_customer",
                    "metadata": {
                        "equinesync_reason": body.reason[:500],
                        "equinesync_actor_user_id": str(user.get("id") or ""),
                        "equinesync_audit_action_id": act.action_id,
                        "equinesync_operation_id": op.id,
                    },
                })
                act.effect_started()
                op.effect_started()
                refund = client.v1.refunds.create(params=refund_params, options={"idempotency_key": op.idempotency_key})
                refund_obj = _obj(refund)
                stripe_refund_id = refund_obj.get("id")
                await op.provider_effect("refund", stripe_refund_id, status=refund_obj.get("status"),
                                         amount=refund_obj.get("amount"), payment_intent=refund_obj.get("payment_intent"))
                # R-420-D02: the direct result is judged like any other evidence
                verdict = _refund_verdict(refund_obj, amount_cents, pi_id)
                if verdict["kind"] == "effected":
                    await _apply_refund_locally(op.id, pi_id, amount_cents)
                    entry = await _ensure_subscription_ledger(
                        op.id, action="refund", user=user, request=request, subscription_id=subscription_id,
                        metadata={
                            "amount_cents": amount_cents,
                            "reason": body.reason,
                            "stripe_refund_id": stripe_refund_id,
                            "stripe_payment_intent_id": pi_id,
                            "is_live": is_live,
                        },
                        audit_handle=act,
                    )
                    await op.set_ledger_entry(entry["id"])
                else:
                    entry = None
                    _defer_for_verdict(op, act, verdict)
            if verdict["kind"] != "effected":
                return await _not_effected_response(op, act, verdict)
            resp = ops.scrub_receipt({"ok": True, "stripe_refund_id": stripe_refund_id, "amount_cents": amount_cents,
                                      "action": entry, **act.summary(), **op.summary()})
            await op.set_audit_summary(act.summary())
            op.set_receipt(resp)
        return resp

    @router.post("/admin/billing/subscriptions/{subscription_id}/void")
    async def void_subscription(subscription_id: str, body: VoidBody,
                                request: Request, user=Depends(get_current_user)):
        _require_billing_action(user, "POST /api/admin/billing/subscriptions/{subscription_id}/void")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        sub = await _load_subscription(subscription_id)
        _refuse_store_managed(sub, "void")

        async with ops.operation(
            db, operation_id=body.operation_id, action="admin.billing.void", user=user,
            resource_type="subscription", resource_id=subscription_id, params={"reason": body.reason},
            reconcile_path=_reconcile_path(body.operation_id),
        ) as op:
            if op.replay:
                return _replay(op)
            if sub.get("status") in _VOIDED_STATUSES:
                # no effect, but the operation keeps its identity and its receipt (R-420-D05)
                resp = {"ok": True, "noop": True, "status": sub.get("status"), **op.summary()}
                op.set_receipt(resp)
                return resp
            await op.pin_context(subscription_id=subscription_id, stripe_subscription_id=subscription_id,
                                 reason=body.reason)
            async with audit.required_action(
                action="admin.billing.void", user=user, request=request, resource_type="subscription",
                resource_id=subscription_id, metadata={}, operation_id=op.id,
            ) as act:
                await op.bind_audit(act.action_id)
                is_live = _require_live_billing_action_guard("void")
                client = stripe_client(os.environ.get("STRIPE_API_KEY"))
                cancel_params = await op.pin_provider_request({})
                act.effect_started()
                op.effect_started()
                canceled = client.v1.subscriptions.cancel(
                    subscription_id, params=cancel_params, options={"idempotency_key": op.idempotency_key})
                canceled_obj = canceled if isinstance(canceled, dict) else canceled.to_dict()
                await op.provider_effect("subscription", subscription_id, status=canceled_obj.get("status"))

                await _apply_void_locally(op.id, subscription_id, canceled_obj.get("status") or "canceled", user, body.reason)
                entry = await _ensure_subscription_ledger(
                    op.id, action="void", user=user, request=request, subscription_id=subscription_id,
                    metadata={"reason": body.reason, "is_live": is_live}, audit_handle=act,
                )
                await op.set_ledger_entry(entry["id"])
            resp = ops.scrub_receipt({"ok": True, "status": canceled_obj.get("status") or "canceled", "action": entry,
                                      **act.summary(), **op.summary()})
            await op.set_audit_summary(act.summary())
            op.set_receipt(resp)
        return resp

    @router.post("/admin/billing/subscriptions/{subscription_id}/credit")
    async def credit_subscription(subscription_id: str, body: CreditBody,
                                  request: Request, user=Depends(get_current_user)):
        _require_billing_action(user, "POST /api/admin/billing/subscriptions/{subscription_id}/credit")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        sub = await _load_subscription(subscription_id)
        _refuse_store_managed(sub, "credit")
        customer_id = sub.get("stripe_customer_id")
        if not customer_id:
            raise HTTPException(409, "Subscription has no Stripe customer to credit.")

        async with ops.operation(
            db, operation_id=body.operation_id, action="admin.billing.credit", user=user,
            resource_type="subscription", resource_id=subscription_id,
            params={"amount_cents": body.amount_cents, "reason": body.reason},
            reconcile_path=_reconcile_path(body.operation_id),
        ) as op:
            if op.replay:
                return _replay(op)
            ctx = await op.pin_context(subscription_id=subscription_id, stripe_customer_id=customer_id,
                                       amount_cents=body.amount_cents, currency=(sub.get("currency") or "usd"),
                                       reason=body.reason)
            customer_id = ctx["stripe_customer_id"]
            verdict = {}
            async with audit.required_action(
                action="admin.billing.credit", user=user, request=request, resource_type="subscription",
                resource_id=subscription_id, metadata={"amount_cents": body.amount_cents}, operation_id=op.id,
            ) as act:
                await op.bind_audit(act.action_id)
                is_live = _require_live_billing_action_guard("credit")
                client = stripe_client(os.environ.get("STRIPE_API_KEY"))
                # A negative balance transaction amount is a credit — it reduces what
                # the customer owes on their next invoice (Stripe's own semantics).
                # R-420-D03 (second round): the request is built from the pinned binding,
                # never from the subscription's current values
                credit_params = await op.pin_provider_request({
                    "amount": -abs(int(ctx["amount_cents"])),
                    "currency": ctx["currency"],
                    "description": body.reason[:500],
                    "metadata": {
                        "equinesync_actor_user_id": str(user.get("id") or ""),
                        "equinesync_audit_action_id": act.action_id,
                        "equinesync_operation_id": op.id,
                    },
                })
                act.effect_started()
                op.effect_started()
                # F-P01E-1: the client exposes customer balance transactions as a
                # sub-service (``customers.balance_transactions.create``); the former
                # ``customers.create_balance_transaction`` does not exist on stripe-python 15.
                txn = client.v1.customers.balance_transactions.create(
                    customer_id, params=credit_params, options={"idempotency_key": op.idempotency_key})
                txn_obj = _obj(txn)
                await op.provider_effect("customer_balance_transaction", txn_obj.get("id"), amount=txn_obj.get("amount"),
                                         customer=txn_obj.get("customer"))
                verdict = _credit_verdict(txn_obj, int(ctx["amount_cents"]), customer_id, ctx.get("currency"))
                if verdict["kind"] == "effected":
                    entry = await _ensure_subscription_ledger(
                        op.id, action="credit", user=user, request=request, subscription_id=subscription_id,
                        metadata={
                            "amount_cents": body.amount_cents,
                            "reason": body.reason,
                            "stripe_customer_balance_transaction_id": txn_obj.get("id"),
                            "is_live": is_live,
                        },
                        audit_handle=act,
                    )
                    await op.set_ledger_entry(entry["id"])
                else:
                    entry = None
                    _defer_for_verdict(op, act, verdict)
            if verdict["kind"] != "effected":
                return await _not_effected_response(op, act, verdict)
            resp = ops.scrub_receipt({"ok": True, "stripe_customer_balance_transaction_id": txn_obj.get("id"),
                                      "amount_cents": body.amount_cents, "action": entry, **act.summary(), **op.summary()})
            await op.set_audit_summary(act.summary())
            op.set_receipt(resp)
        return resp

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
        _require_billing_action(user, "POST /api/admin/billing/provider-invoices/{invoice_id}/void")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        invoice = await _load_provider_invoice(invoice_id)
        async with ops.operation(
            db, operation_id=body.operation_id, action="admin.billing.provider_invoice.void", user=user,
            resource_type="provider_invoice", resource_id=invoice_id, params={"reason": body.reason},
            reconcile_path=_reconcile_path(body.operation_id),
        ) as op:
            if op.replay:
                return _replay(op)
            if invoice.get("status") == "void":
                resp = {"ok": True, "noop": True, "status": "void", **op.summary()}
                op.set_receipt(resp)
                return resp
            if invoice.get("status") in ("paid", "partially_refunded", "refunded"):
                raise HTTPException(409, "A paid invoice cannot be voided; issue a refund instead.")
            if invoice.get("status") not in _VOIDABLE_PROVIDER_INVOICE_STATUSES:
                raise HTTPException(409, "This invoice cannot be voided in its current state.")
            await op.pin_context(invoice_id=invoice_id, reason=body.reason)
            async with audit.required_action(
                action="admin.billing.provider_invoice.void", user=user, request=request,
                resource_type="provider_invoice", resource_id=invoice_id, metadata={}, operation_id=op.id,
            ) as act:
                await op.bind_audit(act.action_id)
                # R-420-02: the local write can commit even when its acknowledgement is lost
                act.effect_started()
                op.effect_started()
                recorded = await _apply_provider_void_locally(op.id, invoice_id, user, body.reason)
                if recorded:
                    entry = await _ensure_provider_ledger(
                        op.id, action="void", user=user, request=request, invoice_id=invoice_id,
                        metadata={"reason": body.reason, "performed_by_platform_role": user.get("platform_role"),
                                  "audit_action_id": act.action_id},
                    )
                    ledger_id = entry.get("id") if isinstance(entry, dict) else None
                    act.note(ledger_entry_id=ledger_id)
                    await op.set_ledger_entry(ledger_id)
                else:
                    refusal_status = 404 if recorded is None else 409
                    act.outcome_override = "refused"
                    act.status_override = refusal_status
                    op.defer(ops.STATE_NOT_EFFECTED, cause="invoice_not_found" if recorded is None else "invoice_changed")
            await op.set_audit_summary(act.summary())
            if not recorded:
                detail = "Invoice not found" if recorded is None else "This operation did not void the invoice. Refresh it before retrying."
                return JSONResponse(status_code=refusal_status,
                                    content={"ok": False, "detail": detail,
                                             **act.summary(), **op.summary()})
            resp = ops.scrub_receipt({"ok": True, "status": "void", "action": entry, **act.summary(), **op.summary()})
            op.set_receipt(resp)
        return resp

    @router.post("/admin/billing/provider-invoices/{invoice_id}/refund")
    async def admin_refund_provider_invoice(invoice_id: str, body: RefundBody,
                                            request: Request, user=Depends(get_current_user)):
        _require_billing_action(user, "POST /api/admin/billing/provider-invoices/{invoice_id}/refund")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        invoice = await _load_provider_invoice(invoice_id)
        # R-420-D05: the operation is resolved before the mutable balance checks,
        # so a retry of a completed full refund returns its receipt instead of 422.
        async with ops.operation(
            db, operation_id=body.operation_id, action="admin.billing.provider_invoice.refund", user=user,
            resource_type="provider_invoice", resource_id=invoice_id,
            params={"amount_cents": body.amount_cents, "reason": body.reason},
            reconcile_path=_reconcile_path(body.operation_id),
        ) as op:
            if op.replay:
                return _replay(op)
            if invoice.get("status") not in ("paid", "refunded"):
                raise HTTPException(409, "Only a paid invoice can be refunded")
            if not invoice.get("stripe_payment_intent_id"):
                raise HTTPException(409, "This invoice has no recorded payment to refund.")
            paid_cents = total_cents(invoice.get("total") or 0)
            already_refunded = int(invoice.get("refunded_amount_cents") or 0)
            remaining = refundable_cents(paid_cents, already_refunded)
            if op.pinned:
                # R-420-D03: the pinned amount, or a refusal; never a re-resolved "full" amount
                ctx = op.context
                amount_cents = int(ctx["amount_cents"])
                if ctx.get("stripe_payment_intent_id") != invoice["stripe_payment_intent_id"] or amount_cents > remaining:
                    raise HTTPException(409, {"code": "operation_binding_changed", "operation_id": op.id,
                                              "message": "The invoice's payment or remaining balance no longer matches "
                                                         "this operation's pinned binding. Use a new operation_id."})
            else:
                amount_cents = body.amount_cents if body.amount_cents is not None else remaining
                if amount_cents <= 0 or amount_cents > remaining:
                    raise HTTPException(
                        422, f"Refund amount must be between 1 and the remaining refundable balance ({remaining} cents).")
                await op.pin_context(invoice_id=invoice_id, stripe_payment_intent_id=invoice["stripe_payment_intent_id"],
                                     amount_cents=amount_cents, reason=body.reason)
            verdict = {}
            async with audit.required_action(
                action="admin.billing.provider_invoice.refund", user=user, request=request,
                resource_type="provider_invoice", resource_id=invoice_id, metadata={"amount_cents": amount_cents},
                operation_id=op.id,
            ) as act:
                await op.bind_audit(act.action_id)
                is_live = _require_live_provider_payments_guard()
                client = stripe_client(os.environ.get("STRIPE_API_KEY"))
                refund_params = await op.pin_provider_request({
                    "payment_intent": invoice["stripe_payment_intent_id"],
                    "amount": amount_cents,
                    "reverse_transfer": True,
                    "refund_application_fee": True,
                    "reason": "requested_by_customer",
                    "metadata": {
                        "equinesync_reason": body.reason[:500],
                        "equinesync_actor_user_id": str(user.get("id") or ""),
                        "provider_invoice_id": invoice_id,
                        "equinesync_audit_action_id": act.action_id,
                        "equinesync_operation_id": op.id,
                        # KYC-3: the transfer is reversed from the stored payee.
                        **payee_rules.refund_payee_metadata(invoice),
                    },
                })
                act.effect_started()
                op.effect_started()
                refund = client.v1.refunds.create(params=refund_params, options={"idempotency_key": op.idempotency_key})
                refund_obj = _obj(refund)
                stripe_refund_id = refund_obj.get("id")
                await op.provider_effect("refund", stripe_refund_id, status=refund_obj.get("status"),
                                         amount=refund_obj.get("amount"), payment_intent=refund_obj.get("payment_intent"))
                verdict = _refund_verdict(refund_obj, amount_cents, invoice["stripe_payment_intent_id"])
                if verdict["kind"] == "effected":
                    new_status = await _apply_provider_refund_locally(op.id, invoice_id, amount_cents)
                    entry = await _ensure_provider_ledger(
                        op.id, action="refund", user=user, request=request, invoice_id=invoice_id,
                        metadata={
                            "amount_cents": amount_cents,
                            "reason": body.reason,
                            "stripe_refund_id": stripe_refund_id,
                            "is_live": is_live,
                            "performed_by_platform_role": user.get("platform_role"),
                            "audit_action_id": act.action_id,
                            **payee_rules.refund_payee_metadata(invoice),
                        },
                    )
                    act.note(stripe_refund_id=stripe_refund_id, amount_cents=amount_cents, is_live=is_live)
                    await op.set_ledger_entry(entry.get("id") if isinstance(entry, dict) else None)
                else:
                    entry, new_status = None, invoice.get("status")
                    _defer_for_verdict(op, act, verdict)
            if verdict["kind"] != "effected":
                return await _not_effected_response(op, act, verdict)
            resp = ops.scrub_receipt({"ok": True, "stripe_refund_id": stripe_refund_id, "amount_cents": amount_cents,
                                      "status": new_status, "action": entry, **act.summary(), **op.summary()})
            await op.set_audit_summary(act.summary())
            op.set_receipt(resp)
        return resp

    # KYC-3 (FD-2026-09-09-10): the per-invoice payee choice is visible to
    # admins. Platform billing authority; filter by payee kind, practice,
    # practitioner, or status.
    @router.get("/admin/billing/provider-invoices")
    async def list_provider_invoices_admin(payee_kind: Optional[str] = None, practice_id: Optional[str] = None,
                                           provider_user_id: Optional[str] = None, status: Optional[str] = None,
                                           user=Depends(get_current_user)):
        _require_billing_read(user, "GET /api/admin/billing/provider-invoices")  # FF-42-R001 H1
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
    async def dunning_tick(request: Request, user=Depends(get_current_user)):
        _require_billing_action(user, "POST /api/admin/billing/dunning/tick")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        # P01-E (D-08, F-06-1): the tick can charge a reinstatement fee and stage
        # customer mail. Intent before the pass; the outcome carries its stats.
        async with audit.required_action(
            action="admin.billing.dunning.tick", user=user, request=request,
            resource_type="subscription", resource_id="dunning_tick", metadata={"trigger": "operator"},
        ) as act:
            act.external_started()
            result = await run_dunning_tick(db)
            act.note(stats=result.get("stats") if isinstance(result, dict) else None)
        return {"ok": True, **result, **act.summary()}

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
        _require_billing_read(user, "GET /api/admin/billing/fee-tiers")  # FF-42-R001 H1
        return fee_schedule()

    @router.get("/admin/billing/providers/{user_id}/fee-tier")
    async def get_provider_fee_tier(user_id: str, user=Depends(get_current_user)):
        _require_billing_read(user, "GET /api/admin/billing/providers/{user_id}/fee-tier")  # FF-42-R001 H1
        return _assignment_view(await _load_fee_tier_target(user_id))

    _FEE_TERMS = ("tier", "assigned", "override_bps", "effective_bps", "updated_at", "updated_by", "reason")

    async def _assign_fee_tier(body: FeeTierBody, *, collection: str, target_id: str, load,
                               ledger_ident, user: Dict[str, Any], request: Request) -> Dict[str, Any]:
        """One assignment rule for an individual (users row) and, under
        KYC-3, a practice (provider_practices row): the same two fields,
        the same ledger and audit shape, with the practice id carried
        where the provider user id would be.

        D-08a: a financial-configuration change, fail-closed, under a durable
        identity (core/admin_action_claims.py). The terms replaced and the terms
        put in force, rate included, are fixed when the action is planned: the
        ledger row, the answer and every replay state those, whatever was
        assigned since. The write lands only on the terms it was planned over,
        so the ledger's previous terms are the ones it really replaced."""
        tier, override_bps = normalize_fee_tier_assignment(body.tier, body.override_bps)
        rows = getattr(db, collection)

        def terms(row: Dict[str, Any]) -> Dict[str, Any]:
            view = _assignment_view(row)
            return {k: view[k] for k in _FEE_TERMS}

        async def prepare() -> Dict[str, Any]:
            row = await load(target_id)
            previous = _assignment_view(row)
            if (row.get("provider_billing_tier") == tier
                    and row.get("provider_billing_fee_bps_override") == override_bps):
                raise claims.NoEffect({"ok": True, "noop": True, "previous": previous, "current": previous})
            change = {
                "provider_billing_tier": tier,
                # Always written, so a non-enterprise assignment CLEARS a
                # stale negotiated override rather than leaving it to win
                # silently in effective_fee_bps.
                "provider_billing_fee_bps_override": override_bps,
                "provider_billing_tier_updated_at": _now_iso(),
                "provider_billing_tier_updated_by": user.get("id"),
                "provider_billing_tier_reason": body.reason,
            }
            ident, current = ledger_ident(row), terms({**row, **change})
            return {
                "intent": {
                    "previous_fee_tier": previous["tier"] if previous["assigned"] else None,
                    "previous_override_bps": previous["override_bps"],
                    "new_fee_tier": tier, "new_override_bps": override_bps,
                    "effective_bps": current["effective_bps"], "reason": body.reason,
                    **({"practice_id": ident["practice_id"]} if ident.get("practice_id") else {}),
                },
                "found": {k: row.get(k) for k in ("provider_billing_tier", "provider_billing_fee_bps_override",
                                                  "provider_billing_tier_updated_at")},
                "change": change, "ledger": ident, "previous": terms(row), "current": current,
            }

        async def effect(attempt) -> Optional[bool]:
            return claims.matched(await rows.update_one(
                {"id": target_id, **attempt.plan["found"], **attempt.absent()},
                attempt.stamp({"$set": attempt.plan["change"]})))

        async def receipt(attempt) -> Dict[str, Any]:
            # Only who the target is comes from the record as it stands now; a name is not stored on the claim.
            who = _assignment_view(await rows.find_one({"id": target_id}, _TIER_PROJECTION) or {"id": target_id})
            plan, intent = attempt.plan, attempt.plan["intent"]
            return {
                "ok": True, "previous": {**who, **plan["previous"]}, "current": {**who, **plan["current"]},
                "action": {
                    "id": attempt.entry_id("billing_action"),
                    "action": "fee_tier.assign",
                    "tier": "platform",
                    **plan["ledger"],
                    "previous_fee_tier": intent["previous_fee_tier"],
                    "previous_override_bps": intent["previous_override_bps"],
                    "new_fee_tier": intent["new_fee_tier"],
                    "new_override_bps": intent["new_override_bps"],
                    "effective_bps": intent["effective_bps"],
                    "reason": intent["reason"],
                    "performed_by": attempt.actor.get("id"),
                    "performed_by_platform_role": attempt.actor.get("platform_role"),
                    "audit_action_id": attempt.action_id,
                    "created_at": plan["current"]["updated_at"],
                },
            }

        async def complete(attempt) -> Dict[str, Any]:
            answer = await receipt(attempt)
            entry = answer["action"]
            await claims.insert_once(db.billing_actions, {**entry, "_id": entry["id"]})
            attempt.note(**attempt.plan["intent"], billing_action_id=entry["id"])
            return answer

        return await claims.run(
            db, request=request, user=user, action="admin.billing.fee_tier.assign",
            resource_type="provider_fee_tier", resource_id=target_id,
            payload={"collection": collection, "target_id": target_id, **body.model_dump(mode="json")},
            prepare=prepare, effect=effect, complete=complete, receipt=receipt,
            landed=lambda attempt: claims.landed_on(rows, {"id": target_id}, attempt))

    @router.put("/admin/billing/providers/{user_id}/fee-tier")
    async def assign_provider_fee_tier(user_id: str, body: FeeTierBody,
                                       request: Request, user=Depends(get_current_user)):
        _require_billing_action(user, "PUT /api/admin/billing/providers/{user_id}/fee-tier")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        return await _assign_fee_tier(
            body, collection="users", target_id=user_id, load=_load_fee_tier_target,
            ledger_ident=lambda row: {"provider_user_id": user_id, "provider_role": row.get("role"),
                                      "practice_id": None},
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
        _require_billing_read(user, "GET /api/admin/billing/practices/{practice_id}/fee-tier")  # FF-42-R001 H1
        return _practice_assignment_view(await _load_practice_fee_tier_target(practice_id))

    @router.put("/admin/billing/practices/{practice_id}/fee-tier")
    async def assign_practice_fee_tier(practice_id: str, body: FeeTierBody,
                                       request: Request, user=Depends(get_current_user)):
        _require_billing_action(user, "PUT /api/admin/billing/practices/{practice_id}/fee-tier")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        if not practices.practice_accounts_enabled():
            raise HTTPException(404, "Not found")  # a replay too: no practice surface answers while the flag is off
        result = await _assign_fee_tier(
            body, collection="provider_practices", target_id=practice_id, load=_load_practice_fee_tier_target,
            ledger_ident=lambda _row: {"provider_user_id": None, "provider_role": None, "practice_id": practice_id},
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
    _KYC_COLLECTIONS = {"individual": "users", "practice": "provider_practices"}
    _KYC_LEDGER_ACTIONS = ["kyc.review", "kyc.override.hold", "kyc.override.lift", "kyc.resync"]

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
        # The view shows the representative as current now (FF-26-R007); writes use the stored row.
        current = await practices.with_current_representative(db, row)
        return {
            "kind": kind, "row": row, "collection": "provider_practices", "view": practices.admin_view(current),
            "ledger": {"provider_user_id": None, "provider_role": None, "practice_id": account_id},
            "ledger_query": {"practice_id": account_id, "action": {"$in": _KYC_LEDGER_ACTIONS}},
            "review_query": {"practice_id": account_id},
            "review_ident": {"user_id": None, "practice_id": account_id, "kind": "practice"},
            "audit_ident": {"practice_id": account_id},
            "eligibility_view": practices.eligibility_view,
        }

    @router.get("/admin/billing/kyc/accounts")
    async def list_kyc_accounts(status: Optional[str] = None, user=Depends(get_current_user)):
        _require_billing_read(user, "GET /api/admin/billing/kyc/accounts")  # FF-42-R001 H1
        rows = await db.users.find(
            {"role": {"$in": _KYC_ROSTER_ROLES}}, _KYC_PROJECTION,
        ).to_list(5000)
        now = datetime.now(timezone.utc)
        everything = [kyc.admin_view(r, now=now) for r in rows]
        if practices.practice_accounts_enabled():
            # KYC-2: practices sit on the same roster with kind "practice".
            practice_rows = await db.provider_practices.find({}, {"_id": 0}).to_list(5000)
            everything += [practices.admin_view(await practices.with_current_representative(db, p), now=now)
                           for p in practice_rows]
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
        _require_billing_read(user, "GET /api/admin/billing/kyc/accounts/{kind}/{account_id}")  # FF-42-R001 H1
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
            # The billing page offers "Read this account again from Stripe" on this flag, so it is true only while
            # the resync is on and the reader passes the resync's own gate (FF-42-R001 H3): with
            # IDENTITY_FEATURES=platform_role_matrix off, every reader of this detail; with it on, the founder.
            "resync_enabled": finance_features.enabled(finance_features.CONNECT_RESYNC) and platform_role(user) in
            platform_authority.roles("POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/resync",
                                     _BILLING_PLATFORM_ROLES),
            # The same for "Hold on new payments": true only for a reader who passes the override's own gate.
            "override_enabled": platform_role(user) in platform_authority.roles(
                "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/override", _BILLING_PLATFORM_ROLES),
            # And for "Record a review": the review's own gate, which more roles pass than the override's.
            "review_enabled": platform_role(user) in platform_authority.roles(
                "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/review", _BILLING_PLATFORM_ROLES),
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
        _require_billing_action(user, "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/review")  # FF-42-R001 H3
        _require_kind(kind)

        # D-08a: an administrative mutation, fail-closed, under a durable identity
        # (core/admin_action_claims.py). The review row is the record of what was filed and its id
        # is the action's, so a retry finds it instead of filing a second one. The note is kept
        # there and in the ledger, never on the claim.
        async def prepare() -> Dict[str, Any]:
            target = await _load_kyc_target(kind, account_id)
            row = target["row"]
            return {
                "intent": {**target["audit_ident"], "kind": kind, "outcome": body.outcome,
                           "status_at_review": target["view"]["status"],
                           "stripe_account_id": row.get("stripe_connect_account_id")},
                "now": _now_iso(), "ledger": target["ledger"], "review_ident": target["review_ident"],
                # The account names its last admin action. It moves only from the one it named when this
                # review was planned, so a hold or lift since then stays named, and so does a review the account names.
                "previous_action_id": (row.get("payout_eligibility") or {}).get("last_admin_action_id"),
            }

        async def effect(attempt) -> Optional[bool]:
            plan, review_id = attempt.plan, attempt.entry_id("kyc_review")
            return await claims.insert_once(db.provider_kyc_reviews, {
                "_id": review_id, "id": review_id, **plan["review_ident"],
                "outcome": body.outcome, "note": body.note,
                "status_at_review": plan["intent"]["status_at_review"],
                "reviewed_by": attempt.actor.get("id"),
                "reviewed_by_platform_role": attempt.actor.get("platform_role"),
                "created_at": plan["now"],
            })

        async def receipt(attempt) -> Dict[str, Any]:
            plan = attempt.plan
            review = await db.provider_kyc_reviews.find_one({"id": attempt.entry_id("kyc_review")}, {"_id": 0})
            return {"ok": True, "review": review, "action": {
                "id": attempt.entry_id("billing_action"),
                "action": "kyc.review", "tier": "platform",
                **plan["ledger"],
                "outcome": review["outcome"], "status_at_review": review["status_at_review"],
                "review_id": review["id"], "reason": review["note"],
                "performed_by": attempt.actor.get("id"),
                "performed_by_platform_role": attempt.actor.get("platform_role"),
                "audit_action_id": attempt.action_id,
                "created_at": plan["now"],
            }}

        async def complete(attempt) -> Dict[str, Any]:
            answer = await receipt(attempt)
            entry, rows = answer["action"], getattr(db, _KYC_COLLECTIONS[kind])
            await claims.insert_once(db.billing_actions, {**entry, "_id": entry["id"]})
            previous = attempt.plan["previous_action_id"]
            # An account with no eligibility yet (an older row: null, or no field) is given none here, so it names no
            # review: its payee reads "onboarding" only while it has none. The review and its ledger entry are kept.
            await rows.update_one(
                {"id": account_id, "payout_eligibility": {"$ne": None},
                 "payout_eligibility.last_admin_action_id": previous},
                {"$set": {"payout_eligibility.last_admin_action_id": entry["id"]}})
            attempt.note(**attempt.plan["intent"], review_id=entry["review_id"], billing_action_id=entry["id"])
            return answer

        return await claims.run(
            db, request=request, user=user, action="admin.billing.kyc.review",
            resource_type=f"{kind}_payout_account", resource_id=account_id, payload=body.model_dump(),
            prepare=prepare, effect=effect, complete=complete, receipt=receipt,
            landed=lambda attempt: claims.exists(db.provider_kyc_reviews, {"_id": attempt.entry_id("kyc_review")}))

    @router.post("/admin/billing/kyc/accounts/{kind}/{account_id}/override")
    async def override_kyc_account(kind: str, account_id: str, body: KycOverrideBody, request: Request,
                                   user=Depends(get_current_user)):
        _require_billing_action(user, "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/override")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        _require_kind(kind)
        expires_at = None
        if body.expires_at:
            parsed = kyc.parse_iso(body.expires_at)
            if not parsed:
                raise HTTPException(422, "expires_at must be an ISO-8601 timestamp")
            expires_at = kyc.iso(parsed)

        # D-08a: an eligibility override, fail-closed, under a durable identity. Only the fields an
        # override owns are written, so a Stripe update since the read keeps what it wrote. Either
        # verb lands only while the hold it found is still the account's latest; a lift also only
        # while Stripe's own status is the one it would restore. Both share one order on the account.
        async def prepare() -> Dict[str, Any]:
            # Asked here, so an action that landed is still confirmed after its hold has expired.
            if expires_at and kyc.parse_iso(expires_at) <= datetime.now(timezone.utc):
                raise HTTPException(422, "expires_at must be in the future")
            target = await _load_kyc_target(kind, account_id)
            row = target["row"]
            if not row.get("stripe_connect_account_id"):
                raise HTTPException(409, "This account has not started Connect onboarding; there is nothing to hold.")
            now_dt = datetime.now(timezone.utc)
            elig = row.get("payout_eligibility") or kyc.build_eligibility(
                {"id": row.get("stripe_connect_account_id"), "details_submitted": False}, now=now_dt)
            before = kyc.effective_status(elig, now_dt)
            if (before == kyc.ADMIN_HOLD) == (body.action == kyc.OVERRIDE_HOLD):
                raise claims.NoEffect({"ok": True, "noop": True, "status": before})
            action_id = f"billing_action_{uuid.uuid4().hex[:12]}"
            if body.action == kyc.OVERRIDE_HOLD:
                updated = kyc.place_hold(elig, reason=body.reason, actor_id=user.get("id"), action_id=action_id,
                                         expires_at=expires_at, now=now_dt)
            else:
                updated = kyc.lift_hold(elig, reason=body.reason, actor_id=user.get("id"), action_id=action_id,
                                        now=now_dt)
            hold = elig.get("admin_hold") or {}
            return {
                "intent": {**target["audit_ident"], "kind": kind, "previous_status": before,
                           "new_status": kyc.effective_status(updated, now_dt),
                           "stripe_status": elig.get("stripe_status"), "expires_at": expires_at,
                           "reason": body.reason, "stripe_account_id": row.get("stripe_connect_account_id")},
                "now": kyc.iso(now_dt), "ledger": target["ledger"], "verb": body.action,
                "found": {"action_id": hold.get("action_id"), "lift_action_id": hold.get("lift_action_id")},
                "change": kyc.override_change(updated),
                # The whole object, only for an account that has none yet.
                "first": None if row.get("payout_eligibility") else updated,
            }

        async def effect(attempt) -> Optional[bool]:
            rows, plan = getattr(db, _KYC_COLLECTIONS[kind]), attempt.plan
            if plan["first"]:
                landed = claims.matched(await rows.update_one(
                    {"id": account_id, "payout_eligibility": None, **attempt.absent()},
                    attempt.stamp({"$set": {"payout_eligibility": plan["first"]}})))
                if landed is not False:
                    return landed
            still = {"payout_eligibility": {"$ne": None},
                     **{f"payout_eligibility.admin_hold.{k}": v for k, v in plan["found"].items()}}
            if body.action == kyc.OVERRIDE_LIFT:
                still["payout_eligibility.stripe_status"] = plan["intent"]["stripe_status"]
            return claims.matched(await rows.update_one(
                {"id": account_id, **still, **attempt.absent()},
                attempt.stamp(kyc.override_update(plan["change"]))))

        async def receipt(attempt) -> Dict[str, Any]:
            plan, intent = attempt.plan, attempt.plan["intent"]
            # ``eligibility`` is the account as it stands; the rest is what this action did, from its own plan: a
            # lift can settle a hold whose answer was lost, and a hold a lift.
            row = await getattr(db, _KYC_COLLECTIONS[kind]).find_one({"id": account_id}, {"_id": 0}) or {}
            view = kyc.eligibility_view if kind == "individual" else practices.eligibility_view
            return {
                "ok": True, "previous_status": intent["previous_status"], "status": intent["new_status"],
                "action": {
                    "id": plan["change"]["last_admin_action_id"],
                    "action": f"kyc.override.{plan['verb']}", "tier": "platform",
                    **plan["ledger"],
                    **{k: intent[k] for k in ("previous_status", "new_status", "stripe_status", "expires_at", "reason")},
                    "performed_by": attempt.actor.get("id"),
                    "performed_by_platform_role": attempt.actor.get("platform_role"),
                    "audit_action_id": attempt.action_id,
                    "created_at": plan["now"],
                },
                "eligibility": view(row),
            }

        async def complete(attempt) -> Dict[str, Any]:
            answer = await receipt(attempt)
            entry = answer["action"]
            await claims.insert_once(db.billing_actions, {**entry, "_id": entry["id"]})
            attempt.note(**attempt.plan["intent"], billing_action_id=entry["id"])
            return answer

        return await claims.run(
            db, request=request, user=user, action=f"admin.billing.kyc.override.{body.action}",
            resource_type=f"{kind}_payout_account", resource_id=account_id, payload=body.model_dump(),
            prepare=prepare, effect=effect, complete=complete, receipt=receipt, order_group="payout_hold",
            settles=tuple(f"admin.billing.kyc.override.{verb}" for verb in (kyc.OVERRIDE_HOLD, kyc.OVERRIDE_LIFT)),
            landed=lambda attempt: claims.landed_on(
                getattr(db, _KYC_COLLECTIONS[kind]), {"id": account_id}, attempt))

    @router.post("/admin/billing/kyc/accounts/{kind}/{account_id}/resync")
    async def resync_kyc_account(kind: str, account_id: str, body: KycResyncBody, request: Request,
                                 user=Depends(get_current_user)):
        """Re-read one Connected Account from Stripe and write it through the
        account.updated handler (FF-33-R004, lead's follow-up after the 29 Oct
        staging proof): Stripe's resend of an event already answered as handled
        never heals a row, and an account whose webhook was lost or rejected
        otherwise stays stale. Reads Stripe, never writes to it; no money moves.
        A webhook that lands while Stripe is being read wins: nothing is written.
        Behind FINANCE_FEATURES=connect_resync."""
        _require_billing_action(user, "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/resync")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): a financial repair, as the other resyncs
        if not finance_features.enabled(finance_features.CONNECT_RESYNC):
            raise HTTPException(404, "Not found")
        _require_kind(kind)  # an unknown kind is refused before the runner holds a key for it
        # D-08a, decision 3 of the 17 Dec 2026 plan: a financial reconciliation, fail-closed, under a durable
        # identity (core/admin_action_claims.py). It reads Stripe and writes the account through the webhook's own
        # handler, which may tell the payee and audit a status move, so no one record proves it: once that write
        # has begun, a failure leaves the action held, and a finished resync answers from its saved result.
        async def prepare() -> Dict[str, Any]:
            target = await _load_kyc_target(kind, account_id)
            if not target["row"].get("stripe_connect_account_id"):
                raise HTTPException(409, "This account has not started Connect onboarding; there is nothing to read.")
            return {"intent": {**target["audit_ident"], "kind": kind, "reason": body.reason,
                               "stripe_account_id": target["row"]["stripe_connect_account_id"]}, "now": _now_iso()}

        async def effect(attempt) -> Any:
            target = await _load_kyc_target(kind, account_id)
            row = target["row"]
            acct = row.get("stripe_connect_account_id")
            if not acct:
                raise HTTPException(409, "This account has not started Connect onboarding; there is nothing to read.")
            if acct != attempt.plan["intent"]["stripe_account_id"]:  # the intent names the account to be read
                raise HTTPException(409, "This account's Connected Account changed after the action was recorded; "
                                         "nothing was changed. Send it again as a new action.")
            seen = row.get("stripe_connect_updated_at")
            client = stripe_client(os.environ.get("STRIPE_API_KEY"))
            try:
                account = await asyncio.to_thread(client.v1.accounts.retrieve, acct)
            except stripe.InvalidRequestError as exc:
                logger.warning("connect resync: Stripe has no such account (%s)", type(exc).__name__)
                raise HTTPException(409, "Stripe has no account with this id for the platform key; nothing was changed.")
            except stripe.StripeError as exc:
                logger.warning("connect resync refused by Stripe: %s", type(exc).__name__)
                raise HTTPException(502, "Stripe could not be read; nothing was changed. Try again.")
            snapshot = account.to_dict()
            if snapshot.get("id") != acct:
                raise HTTPException(502, "Stripe answered with another account; nothing was changed.")
            owner = await kyc.resolve_account_target(db, snapshot)
            gone = ("No record carries this Connected Account any more; nothing was changed. "
                    "Open the account again to see the latest.")
            if not owner:
                raise HTTPException(409, gone)
            if owner[0]["collection"] != target["collection"] or owner[1].get("id") != row.get("id"):
                raise HTTPException(409, "Another record carries this Connected Account; nothing was changed.")
            now_dt = datetime.now(timezone.utc)
            # The status as it stands now, after Stripe answered (an admin hold may have moved meanwhile).
            standing = owner[1].get("payout_eligibility") or {}
            before = kyc.effective_status(standing, now_dt)
            await attempt.begin()
            try:
                # Written only while the row still carries what it had before Stripe was read, and the admin action
                # read just now: a webhook since Stripe was read, or a hold, lift or review the account names since
                # this read, wins.
                elig = await kyc.apply_account_update(db, snapshot, now=now_dt, request=request, source="stripe.resync",
                                                      expected_updated_at=seen,
                                                      expected_admin_action_id=standing.get("last_admin_action_id"))
            except kyc.StaleSnapshot:  # its one compare-and-set was acknowledged and matched nothing
                attempt.unapplied = ("This account changed while Stripe was being read (a Stripe update, or a hold, lift "
                                     "or review); nothing was changed. Open it again to see the latest.")
                return False
            if elig is None:  # it found no record with this Connected Account, so it wrote nothing
                attempt.unapplied = gone
                return False
            return {"previous_status": before, "status": kyc.effective_status(elig, now_dt),
                    "stripe_status": elig.get("stripe_status"), "stripe_account_id": acct, "ledger": target["ledger"],
                    "eligibility": target["eligibility_view"]({**row, "payout_eligibility": elig}, now=now_dt)}

        async def receipt(attempt) -> Dict[str, Any]:
            result = attempt.result
            entry = {
                "id": attempt.entry_id("billing_action"), "action": "kyc.resync", "tier": "platform",
                **result["ledger"],
                "previous_status": result["previous_status"], "new_status": result["status"],
                "stripe_status": result["stripe_status"], "reason": body.reason,
                "performed_by": attempt.actor.get("id"),
                "performed_by_platform_role": attempt.actor.get("platform_role"),
                "created_at": attempt.plan["now"], "audit_action_id": attempt.action_id,
            }
            return {"ok": True, "previous_status": result["previous_status"], "status": result["status"],
                    "changed": result["previous_status"] != result["status"], "action": entry,
                    "eligibility": result["eligibility"]}

        async def complete(attempt) -> Dict[str, Any]:
            answer = await receipt(attempt)
            entry = answer["action"]
            await claims.insert_once(db.billing_actions, {**entry, "_id": entry["id"]})
            attempt.note(**attempt.plan["intent"], previous_status=entry["previous_status"],  # reason, account
                         new_status=entry["new_status"], stripe_status=entry["stripe_status"],
                         billing_action_id=entry["id"])
            return answer

        return await claims.run(
            db, request=request, user=user, action="admin.billing.kyc.resync",
            resource_type=f"{kind}_payout_account", resource_id=account_id, payload=body.model_dump(),
            prepare=prepare, effect=effect, complete=complete, receipt=receipt, landed=None,
            words=claims.Words(
                blocked="The account's status wasn't refreshed from Stripe, because we couldn't record the action. "
                        "Nothing was changed.",
                done="The account's status was refreshed from Stripe."))

    @router.post("/admin/billing/invoices/{invoice_id}/checkout-lookup")
    async def look_up_lost_invoice_checkout(invoice_id: str, body: CheckoutLookupBody, request: Request,
                                            user=Depends(get_current_user)):
        """FF-33-R001: find the Checkout Session of a barn-invoice checkout whose
        Stripe reply was lost, and bind it when exactly one matches the attempt
        (rules in core/invoice_checkout_lookup.py), so its own webhooks finish it.
        Reads Stripe, never writes to it; no money moves. Every answer but a bind
        leaves the invoice held: no match, more than one, a match that differs,
        a list not read to its end, a changed quote, or a session Stripe expired
        more than 30 days ago.
        Behind FINANCE_FEATURES=checkout_lookup."""
        _require_billing_action(user, "POST /api/admin/billing/invoices/{invoice_id}/checkout-lookup")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): a financial repair, as the resyncs
        if not finance_features.enabled(finance_features.CHECKOUT_LOOKUP):
            raise HTTPException(404, "Not found")
        from core.billing_projection import enrich_invoices
        from routes.billing import _barn_fee_preview, checkout_session_record
        invoice = await db.invoices.find_one({"id": invoice_id}, {"_id": 0})
        if not invoice:
            raise HTTPException(404, "Invoice not found")
        refused = lookup.refusal(invoice)
        if refused:
            earlier = await lookup.earlier_bind(db, invoice)
            if earlier is None:
                raise HTTPException(409, refused)
            # An earlier lookup bound this checkout and its answer may have been lost: answer again from
            # its row, with the deliveries to resend. Stripe is not read and nothing is written.
            try:
                resend = await lookup.events_to_resend(db, earlier["session_id"], before=lookup.now_iso())
            except Exception:
                logger.exception("invoice checkout lookup: the webhook record could not be read for %s", invoice_id)
                resend = None
            raise HTTPException(409, lookup.already_bound(earlier, resend))
        command = invoice["financial_command"]
        young = lookup.too_recent(command["started_at"], datetime.now(timezone.utc))
        if young:
            raise HTTPException(409, young)
        receipt = await db[lookup.commands.COLLECTION].find_one({"_id": command["id"]})
        if not receipt or receipt.get("state") != "processing" or receipt.get("invoice_id") != invoice_id:
            raise HTTPException(409, "This checkout's claim receipt is missing or has moved on; nothing was looked up.")
        elsewhere = await lookup.recorded_elsewhere(db, invoice_id, command["id"])
        half = lookup.half_written(invoice, elsewhere)
        if half:
            raise HTTPException(409, half)
        details = receipt.get("details") or {}
        gte, lte = lookup.window(command["started_at"])
        try:
            client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        except ValueError:  # no key configured: answered, never an unhandled error
            raise HTTPException(503, lookup.STRIPE_NOT_CONFIGURED)
        try:
            sessions, complete = await asyncio.to_thread(lookup.list_sessions, client, gte=gte, lte=lte)
        except stripe.StripeError as exc:
            logger.warning("invoice checkout lookup: Stripe could not be read (%s)", type(exc).__name__)
            raise HTTPException(502, "Stripe could not be read; nothing was changed. Try again.")
        verdict, session, listed = lookup.classify(sessions, invoice_id=invoice_id, details=details, gte=gte, lte=lte,
                                                   recorded_elsewhere=elsewhere)
        if not complete:
            verdict, session = lookup.INCOMPLETE, None
        try:
            too_old = verdict == lookup.BOUND and lookup.expired_past_resend(session, now=datetime.now(timezone.utc))
        except lookup.UnreadableExpiry:
            raise HTTPException(502, lookup.UNREADABLE_EXPIRY)
        if too_old:
            verdict, session = lookup.EXPIRED_PAST_RESEND, None  # Q32: left processing, for the release
        record, projection = None, None
        if verdict == lookup.BOUND:
            projection = (await enrich_invoices(db, [{**invoice, "financial_command": None}]))[0]["financial_projection"]
            quote = lookup.claimed_quote(projection, details)
            if quote is None:
                verdict, session = lookup.QUOTE_CHANGED, None
            else:
                record = checkout_session_record(
                    invoice, session_id=session["id"], connect_account_id=details["destination_account_id"],
                    fee_view=_barn_fee_preview(invoice, {}, proceeds_cents=details["proceeds_cents"]),
                    pricing=quote["pricing"], charge=quote["charge"], rail=details["payment_rail"],
                    is_live=bool(session.get("livemode")))
        now = lookup.now_iso()
        candidate = session["id"] if record is not None else None
        before = {"command_state": command.get("state"), "session_id": None}
        sessions_seen = [s["id"] for s in listed]
        bound, resend, entry, refused_detail = False, [], None, None
        # Stripe has been read; from here the lookup is audited fail-closed: a durable intent row
        # before anything is written, and an outcome row after ("uncertain" if the bind's transaction
        # cannot be confirmed). The intent's id is the lookup's identity and keys its row.
        async with audit.required_action(
            action=lookup.AUDIT_ACTION, user=user, request=request, resource_type="invoice", resource_id=invoice_id,
            metadata={"command_id": command["id"], "verdict": verdict, "session_id": candidate,
                      "sessions_seen": sessions_seen, "window": {"gte": gte, "lte": lte},
                      "reason": body.reason, "before": before},
        ) as act:
            row = lookup.ledger_entry(
                lookup_id=act.action_id, invoice=invoice, command_id=command["id"], verdict=verdict,
                session_id=candidate, sessions_seen=sessions_seen, window={"gte": gte, "lte": lte},
                reason=body.reason, user=user, now=now)
            act.effect_started()  # every branch below writes
            # Every answer is recorded in one transaction that finds the invoice and its receipt as read before
            # Stripe was asked; otherwise the lookup is refused (limits in core/invoice_checkout_lookup.py).
            if record is None:
                try:
                    entry = await lookup.record_unbound(db, invoice, row, audit_fields={"user": user, "request": request})
                except Exception:
                    logger.exception("invoice checkout lookup %s: its record could not be confirmed", act.action_id)
                    raise HTTPException(500, lookup.UNRECORDED)
            else:
                try:
                    # The session's status and expiry go on the bind's row: a lookup again is answered from it
                    # and names when an expired session's 30 days to resend end.
                    bound_row = {**row, "session_status": session.get("status"),
                                 "session_payment_status": session.get("payment_status"),
                                 "session_expires_at": session.get("expires_at")}
                    entry = await lookup.bind_and_record(db, invoice, session_id=candidate, record=record,
                                                         row=bound_row, now_iso=now)
                except Exception:
                    logger.exception("invoice checkout lookup %s: the bind's transaction could not be confirmed",
                                     act.action_id)
                    raise HTTPException(500, lookup.UNCONFIRMED)
            if entry is None:
                refused_detail = ("This invoice changed while Stripe was being read; nothing was bound. "
                                  "Open it again to see the latest.")
                entry = await lookup.insert_row(db, {**row, "verdict": lookup.CHANGED_DURING_READ, "session_id": None})
                act.outcome_override, act.status_override = "refused", 409
                # `after` is the hold as it is now, with its claim's receipt, as the release records it (CodeRabbit
                # round 2 on #1928).
                from core import checkout_release as release
                act.note(verdict=lookup.CHANGED_DURING_READ, session_id=None, billing_action_id=entry["id"],
                         before=before,
                         after=await _hold_now(db.invoices, invoice_id, release.barn_hold, act.action_id,
                                               receipts=db[lookup.commands.COLLECTION], claim_id=command["id"]))
            elif record is None:
                act.note(verdict=verdict, session_id=None, billing_action_id=entry["id"], before=before, after=before)
            else:
                bound = True
                try:
                    resend = await lookup.events_to_resend(db, candidate, before=lookup.now_iso())
                except Exception:
                    logger.exception("invoice checkout lookup %s: the webhook record could not be read", act.action_id)
                    resend = None
                act.note(verdict=verdict, session_id=candidate, billing_action_id=entry["id"], before=before,
                         after={"command_state": "provider_pending", "session_id": candidate})
        if refused_detail is not None:
            raise HTTPException(409, refused_detail)
        summary = act.summary()
        # The lookup's effect and row stand; keeping the outcome row's fate on the row is a note, and
        # a failure to write it is reported, not raised.
        try:
            await lookup.note_audit(db, act.action_id, summary["audit_outcome_recorded"])
            entry, status_stored = {**entry, "audit_outcome_recorded": summary["audit_outcome_recorded"]}, True
        except Exception:
            logger.exception("invoice checkout lookup %s: the audit outcome status was not stored on its row",
                             act.action_id)
            status_stored = False
        return {
            "audit": summary, "audit_status_stored": status_stored,
            "verdict": verdict, "bound": bound, "invoice_id": invoice_id, "command_id": command["id"],
            "sessions": listed,
            "bound_session": lookup.shown(session, details) if bound else None,
            "events_to_resend": resend,
            "next_step": (lookup.bound_next_step(session, resend, now=datetime.now(timezone.utc)) if bound
                          else lookup.next_step(verdict, projection)),
            "action": entry,
        }

    @router.post("/admin/billing/invoices/{invoice_id}/checkout-settle")
    async def settle_bound_invoice_checkout(invoice_id: str, body: CheckoutLookupBody, request: Request,
                                            user=Depends(get_current_user)):
        """FF-33-R001, Q33 on #1670: settle a barn invoice whose checkout the lookup bound, once Stripe shows its session
        paid, with the payment webhook's own function (rules in core/checkout_settle.py). Reads the session and its
        PaymentIntent fresh; never writes to Stripe, and no money moves. Anything but a succeeded PaymentIntent of the
        bound session, for the claim's amount, currency and destination, leaves the invoice as it was.
        Behind FINANCE_FEATURES=checkout_lookup."""
        _require_billing_action(user, "POST /api/admin/billing/invoices/{invoice_id}/checkout-settle")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): a financial repair, as the lookup
        if not finance_features.enabled(finance_features.CHECKOUT_LOOKUP):
            raise HTTPException(404, "Not found")
        from core import checkout_settle as settle
        from core import platform_service_fee as psf
        from routes import barn_invoice_payments as barn_hooks
        invoice = await db.invoices.find_one({"id": invoice_id}, {"_id": 0})
        if not invoice:
            raise HTTPException(404, "Invoice not found")
        paid_statuses = {"paid", "refunded", "partially_refunded"}
        bind = await lookup.earlier_bind(db, invoice)
        command = invoice.get("financial_command") or {}
        # A settle (or payment event) whose write landed but whose claim release failed leaves the invoice paid with its
        # bound claim still held, so nothing else can act on it. Run again, the step releases the claim through the
        # webhook function's already-paid branch and changes nothing else (the second review of the settle PR).
        finishing = (invoice.get("status") in paid_statuses and bind is not None
                     and command.get("state") == "provider_pending")
        if invoice.get("status") in paid_statuses and not finishing:
            raise HTTPException(409, settle.already(invoice.get("stripe_payment_intent_id")))
        if not finishing and invoice.get("status") not in {"open", "overdue"}:
            raise HTTPException(409, f"This invoice is {invoice.get('status')}, so it is not settled here; nothing was "
                                     "read or changed.")
        receipt = (await db[lookup.commands.COLLECTION].find_one({"_id": command["id"]})) if bind else None
        if bind is None and await db.billing_actions.find_one(
                {"action": lookup.LEDGER_ACTION, "invoice_id": invoice_id, "verdict": lookup.BOUND}, {"_id": 1}):
            raise HTTPException(409, settle.RELEASED)  # bound once, then released by its own expiry or return
        if bind is None:
            raise HTTPException(409, settle.NOT_BOUND)
        active_session = invoice.get("stripe_checkout_session_id") == bind["session_id"]
        expired_session = invoice.get("last_expired_checkout_session_id") == bind["session_id"]
        matching_receipt = (receipt is not None and receipt.get("session_id") == bind["session_id"]
                            and receipt.get("bound_by_lookup") == bind["lookup_id"])
        receipt_state = (receipt or {}).get("state")
        ended = receipt_state in {"expired", "returned"}
        # An expiry clears the active session and records its ID on the invoice before releasing the claim.
        # Only its own matching terminal receipt can use that marker for the local report below.
        own_expiry = receipt_state == "expired" and expired_session
        if (expired_session or invoice.get("settlement_status") == "returned") and not (
                matching_receipt and (own_expiry or (active_session and receipt_state == "returned"))):
            raise HTTPException(409, settle.RELEASING + lookup.RESEND_LIMIT + lookup.RELEASING_PAST_LIMIT)
        if not matching_receipt or not (active_session or own_expiry):
            raise HTTPException(409, settle.NOT_BOUND)
        if ended or (receipt_state == "settled" and not finishing):
            if receipt.get("invoice_id") != invoice_id:
                raise HTTPException(409, settle.NOT_BOUND)
            # A terminal receipt can advance after admission. This path only reports the observed state.
            receipt_note = f"The receipt for the original checkout now records {receipt_state}. "
            try:
                latest = await db.invoices.find_one({"id": invoice_id}, {
                    "_id": 0, "status": 1, "financial_command": 1, "stripe_payment_intent_id": 1})
            except Exception:
                logger.exception("invoice checkout settle: advanced receipt invoice %s could not be read", invoice_id)
                latest = None
            if not latest or not latest.get("status"):
                raise HTTPException(500, {"verdict": settle.UNKNOWN, "next_step": receipt_note + (
                    "The invoice and original claim could not be confirmed. Check the invoice. This run changed nothing.")})
            if latest["status"] in paid_statuses:
                observed = settle.already(latest.get("stripe_payment_intent_id"))
            else:
                observed = f"The invoice currently shows {latest['status']}. This run changed nothing."
            if (latest.get("financial_command") or {}).get("id") != command["id"]:
                claim = " The original checkout claim is no longer held."
            elif ended:
                claim = " " + settle.RELEASING + lookup.RESEND_LIMIT + lookup.RELEASING_PAST_LIMIT
            else:
                claim = " The original checkout claim is still held." + settle.RETRY_PAYMENT_CONDITION
            raise HTTPException(409, receipt_note + observed + claim)
        if receipt_state not in {"provider_pending", "settled"}:
            raise HTTPException(409, settle.NOT_BOUND)
        details, session_id = receipt.get("details") or {}, bind["session_id"]
        try:
            client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        except ValueError:  # no key configured: answered, never an unhandled error
            raise HTTPException(503, settle.STRIPE_NOT_CONFIGURED)
        try:
            session = lookup.plain(await asyncio.to_thread(client.v1.checkout.sessions.retrieve, session_id))
            intent_ref = settle.intent_id(session)
            intent = (lookup.plain(await asyncio.to_thread(client.v1.payment_intents.retrieve, intent_ref,
                                                          params={"expand": ["latest_charge"]}))
                      if intent_ref else None)
            checkout = settle.OperatorCheckout(
                session=session, binding=bind, invoice_key="equinesync_invoice_id", invoice_id=invoice_id,
                amount_cents=details.get("amount_cents"), currency=details.get("currency"),
                destination=details.get("destination_account_id"))
            differs = checkout.differences(intent)
        except (stripe.StripeError, settle.UnreadableCharge) as exc:
            logger.warning("invoice checkout settle: Stripe could not be read (%s)", type(exc).__name__)
            raise HTTPException(502, settle.STRIPE_UNREADABLE)
        before = {"status": invoice.get("status"), "command_state": command.get("state")}
        now = lookup.now_iso()
        entry, refused_detail, verdict = None, None, settle.SETTLED
        unconfirmed_release_detail = None
        held_after, stripe_failed = before, False
        read_back = {"_id": 0, "status": 1, "financial_command": 1, "stripe_payment_intent_id": 1}
        # Stripe has been read; from here the settle is audited fail-closed: a durable intent row before the webhook's
        # function can write, and an outcome row after ("uncertain" if its write cannot be confirmed).
        written: Dict[str, Any] = {}
        async with audit.required_action(
            action=settle.BARN_AUDIT_ACTION, user=user, request=request, resource_type="invoice", resource_id=invoice_id,
            metadata={"command_id": command.get("id"), "lookup_id": bind["lookup_id"], "session_id": session_id,
                      "payment_intent_id": intent_ref, "differs": differs, "reason": body.reason, "before": before},
        ) as act, settle.settlement_row(
            db, act, written, action=settle.BARN_LEDGER_ACTION, invoice=invoice, session_id=session_id,
            payment_intent_id=intent_ref, reason=body.reason, user=user, now=now,
        ) as record_settlement:
            current = (await db.invoices.find_one({"id": invoice_id}, read_back) or {}) if not differs else {}
            if differs:  # held on Stripe's record: the note and words say the invoice as now (CodeRabbit)
                held_after = await _held_state(db.invoices, invoice_id, read_back, settle.barn_state, act.action_id)
            paid_then = current.get("status") in paid_statuses
            if paid_then and current.get("stripe_payment_intent_id") != intent_ref:
                # Paid, but not by this session's PaymentIntent: the step does not act on it, whatever its claim (the
                # seventh review of the settle PR). A payment event that left its claim held releases it on its retry.
                differs, held_after = [settle.unmatched_payment(current)], settle.barn_state(current)
            elif paid_then and not current.get("financial_command"):
                # Its own event, or another run, settled it and released its claim while Stripe was read. One that
                # left its claim held is finished below by the function's already-paid branch (the fourth review).
                refused_detail = settle.ALREADY_RELEASED_BARN if finishing else settle.ALREADY_DURING_READ_BARN
                act.outcome_override, act.status_override = "refused", 409
                act.note(verdict=settle.ALREADY_SETTLED, payment_intent_id=intent_ref)
            elif not differs:
                act.effect_started()  # the webhook's function writes the invoice, its receipt and its fee
                status = summary = None
                try:
                    status, summary, _ = await barn_hooks.mark_invoice_paid(
                        db, invoice_id, {**session, "payment_intent": intent_ref},
                        settled=details.get("payment_rail") == psf.RAIL_BANK_TRANSFER,
                        event_evidence=settle.evidence(session, intent, now=now), outcome=written,
                        operator_checkout=checkout, operator_claim=command)
                    failed = False
                except settle.HeldPayment as held:
                    differs, failed = held.differences, False
                except (stripe.StripeError, settle.UnreadableCharge) as exc:
                    # The destination and charge check (Q37/Q38) precedes the payment write.
                    logger.warning("invoice checkout settle %s: Stripe could not be read for the webhook's check (%s)",
                                   act.action_id, type(exc).__name__)
                    failed, stripe_failed = False, True
                except Exception:
                    logger.exception("invoice checkout settle %s: its write could not be confirmed", act.action_id)
                    failed = True
                # The function says what this call did: its own write (`wrote`) and its own release of the claim
                # (`released`). Nothing is inferred from the invoice, which another writer may change meanwhile (the
                # fourth review of the settle PR).
                wrote, released = bool(written.get("wrote")), bool(written.get("released"))
                release_before = written.get("release_before")
                release_attribution = released
                release_guidance = settle.CLAIM_RELEASE_UNREAD
                after = {"status": "paid", "command_state": None}
                if release_before is not None and (failed or not wrote or not released):
                    # The release changes only the claim. Read the actual status for claim-only recovery.
                    # Seeing the claim gone after a lost reply does not establish who released it.
                    try:
                        observed = await db.invoices.find_one({"id": invoice_id}, read_back)
                    except Exception:
                        logger.exception("invoice checkout settle %s: release state could not be read", act.action_id)
                        observed = None
                    after = settle.barn_state(observed) if observed else settle.NOT_READ
                    if failed:
                        release_attribution = None
                        if observed:
                            if (observed.get("financial_command") or {}).get("id") == command["id"]:
                                release_attribution = False
                                release_guidance = settle.CLAIM_UNRELEASED
                            else:
                                release_guidance = settle.CLAIM_NO_LONGER_HELD
                if stripe_failed:
                    act.outcome_override, act.status_override = "refused", 502
                    act.note(verdict=settle.STRIPE_FAILED, payment_intent_id=intent_ref)
                elif differs:
                    held_after = await _held_state(db.invoices, invoice_id, read_back, settle.barn_state, act.action_id)
                elif wrote or released:
                    verdict = settle.SETTLED if wrote else settle.CLAIM_RELEASED
                    # After its write the function raises only from its release (`fe.record_audit` swallows its own
                    # errors), and a release that moved nothing without an error found no claim of this checkout's left
                    # to release (its event's already-paid branch got there first) (the sixth and eighth reviews of the
                    # settle PR).
                    release_unconfirmed = wrote and not released and failed
                    try:
                        entry = await record_settlement(verdict=verdict, claim_released=release_attribution)
                    except Exception:
                        logger.exception("invoice checkout settle %s: its row could not be written", act.action_id)
                        entry = None
                    act.note(verdict=(settle.SETTLED_CLAIM_UNRELEASED
                                      if release_unconfirmed and release_attribution is False else verdict),
                             payment_intent_id=intent_ref, billing_action_id=(entry or {}).get("id"),
                             row_recorded=entry is not None,
                             before=before if wrote else release_before, after=after, claim_released=release_attribution)
                    if release_unconfirmed:
                        # Finish this action's uncertain audit before annotating its confirmed payment row.
                        act.outcome_override, act.status_override = "uncertain", 500
                        unconfirmed_release_detail = release_guidance
                        if entry is None:
                            unconfirmed_release_detail += settle.row_unrecorded(act.action_id)
                elif failed:
                    # Nothing this call did is known. A run again is safe in every state: it settles only once, and
                    # releases a claim left held.
                    if release_before is not None:
                        act.note(before=release_before, after=after, claim_released=release_attribution)
                    act.note(verdict=settle.UNKNOWN, payment_intent_id=intent_ref)
                    raise HTTPException(500, release_guidance if finishing or release_before is not None
                                        else settle.UNCONFIRMED_BARN)
                else:
                    # Nothing for this call to do: its event or another settle got there first (the function answered
                    # the invoice paid), or the function refused. An invoice now paid by this PaymentIntent is answered
                    # as already settled, whatever the function said (another claim may have been taken on it since,
                    # the fifth review); one paid by another PaymentIntent is held, and says so (the sixth review).
                    try:
                        now_row = await db.invoices.find_one({"id": invoice_id}, read_back) or {}
                    except Exception:
                        logger.exception("invoice checkout settle %s: the invoice could not be read again", act.action_id)
                        if status == barn_hooks.ledger.STATUS_OK:
                            # Already paid, by which payment is not known, so nothing is assumed (the seventh review).
                            act.note(verdict=settle.UNKNOWN, payment_intent_id=intent_ref, after=settle.NOT_READ)
                            raise HTTPException(500, settle.PAID_UNREAD)
                        now_row = None  # it refused, so this call wrote nothing: the refusal is the answer (the eighth)
                        held_after = settle.NOT_READ
                    paid_now = (now_row or {}).get("status") in paid_statuses
                    by_this = (now_row or {}).get("stripe_payment_intent_id") == intent_ref
                    # The original claim can still be held whether the invoice was paid at admission or later.
                    held_now = ((now_row or {}).get("financial_command") or {}).get("id")
                    still_held = held_now == command["id"]
                    if now_row is not None:
                        held_after = settle.barn_state(now_row)
                    if paid_now and by_this and not still_held:
                        refused_detail = settle.ALREADY_RELEASED_BARN if finishing else settle.ALREADY_DURING_READ_BARN
                        act.outcome_override, act.status_override = "refused", 409
                        act.note(verdict=settle.ALREADY_SETTLED, payment_intent_id=intent_ref,
                                 refusal=None if status == barn_hooks.ledger.STATUS_OK else settle.refusal_code(summary))
                    elif paid_now and not by_this:
                        differs = [settle.unmatched_payment(now_row)]
                        if status != barn_hooks.ledger.STATUS_OK:
                            act.note(refusal=settle.refusal_code(summary))
                    else:
                        differs = [settle.refusal_code(summary)]
            if differs:
                refused_detail = {"verdict": settle.HELD, "settled": False, "invoice_id": invoice_id,
                                  "session_id": session_id, "payment_intent_id": intent_ref, "differs": differs,
                                  "next_step": settle.held_step(differs, invoice_paid=(
                                      held_after.get("status") in paid_statuses
                                      or any(reason in (settle.ANOTHER_PAYMENT, settle.UNKNOWN_PAYMENT) for reason in differs)))}
                act.outcome_override, act.status_override = "refused", 409
                act.note(verdict=settle.HELD, differs=differs, payment_intent_id=intent_ref, before=before,
                         after=held_after)
        if stripe_failed:
            raise HTTPException(502, settle.STRIPE_UNREADABLE)
        if refused_detail is not None:
            raise HTTPException(409, refused_detail)
        summary = act.summary()
        status_stored = False
        if entry is not None:
            try:
                await settle.note_audit(db, act.action_id, summary["audit_outcome_recorded"])
                entry, status_stored = {**entry, "audit_outcome_recorded": summary["audit_outcome_recorded"]}, True
            except Exception:
                logger.exception("invoice checkout settle %s: the audit outcome status was not stored on its row",
                                 act.action_id)
        if unconfirmed_release_detail is not None:
            raise HTTPException(500, unconfirmed_release_detail)
        return {"audit": summary, "audit_status_stored": status_stored, "verdict": verdict, "settled": True,
                "invoice_id": invoice_id, "session_id": session_id, "payment_intent_id": intent_ref, "differs": [],
                "next_step": ((settle.CLAIM_RELEASED_STEP if verdict == settle.CLAIM_RELEASED else settle.SETTLED_STEP)
                              + (settle.row_unrecorded(act.action_id) if entry is None else "")),
                "action": entry, "row_recorded": entry is not None}

    @router.post("/admin/billing/provider-invoices/{invoice_id}/checkout-lookup")
    async def look_up_lost_provider_invoice_checkout(invoice_id: str, body: CheckoutLookupBody, request: Request,
                                                     user=Depends(get_current_user)):
        """FF-33-R001 PR 3: the checkout lookup for a provider invoice whose Stripe reply was lost (rules in
        core/provider_checkout_lookup.py): bind the one session that matches the attempt, so its own webhooks
        finish it (a payment, or an expiry, which releases a provider invoice behind the same switch, FF-33-R001
        PR 4). Reads Stripe, never writes to it; no money moves. Every answer but a bind leaves the invoice held.
        Behind its own switch, FINANCE_FEATURES=provider_checkout_lookup (Q36 on #1714); the barn lookup's
        checkout_lookup does not open it.
        Its gate is H3's, born matching its matrix row: the billing set while IDENTITY_FEATURES=platform_role_matrix
        is off, the founder alone while it is on (PA BA eligible only under a D-04 delegation, so they run nothing)."""
        _require_billing_action(user, "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-lookup")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): a financial repair, as the resyncs
        if not finance_features.enabled(finance_features.PROVIDER_CHECKOUT_LOOKUP):
            raise HTTPException(404, "Not found")
        from core import provider_checkout_lookup as plookup
        from core import provider_payee
        from core.billing_projection import project_provider_invoice
        from routes.service_provider_payments import provider_checkout_record
        invoice = await db.provider_invoices.find_one({"id": invoice_id}, {"_id": 0})
        if not invoice:
            raise HTTPException(404, "Invoice not found")
        refused = plookup.refusal(invoice)
        if refused:
            earlier = await plookup.earlier_bind(db, invoice)
            if earlier is None:
                raise HTTPException(409, refused)
            # An earlier lookup bound this checkout and its answer may have been lost: answer again from
            # its row, with the deliveries to resend. Stripe is not read and nothing is written.
            try:  # with whether its expiry is recorded as ignored (the first review of FF-33-R001 PR 4)
                resend, ignored = await plookup.deliveries(db, earlier["session_id"])
            except Exception:
                logger.exception("provider checkout lookup: the webhook record could not be read for %s", invoice_id)
                resend = ignored = None
            raise HTTPException(409, plookup.already_bound(earlier, resend, ignored=ignored))
        effect = invoice["financial_effect"]
        young = lookup.too_recent(effect["started_at"], datetime.now(timezone.utc))
        if young:
            raise HTTPException(409, young)
        gte, lte = lookup.window(effect["started_at"])
        try:
            client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        except ValueError:  # no key configured: answered, never an unhandled error
            raise HTTPException(503, lookup.STRIPE_NOT_CONFIGURED)
        try:
            sessions, complete = await asyncio.to_thread(lookup.list_sessions, client, gte=gte, lte=lte)
        except stripe.StripeError as exc:
            logger.warning("provider checkout lookup: Stripe could not be read (%s)", type(exc).__name__)
            raise HTTPException(502, "Stripe could not be read; nothing was changed. Try again.")
        ours = plookup.candidates(sessions, invoice_id=invoice_id, gte=gte, lte=lte,
                                  elsewhere=plookup.recorded_elsewhere(invoice))
        listed = [plookup.shown(s, None) for s in ours]  # compared below only when it is the one
        verdict = lookup.NOT_FOUND if not ours else (lookup.AMBIGUOUS if len(ours) > 1 else lookup.BOUND)
        session = ours[0] if verdict == lookup.BOUND else None
        if not complete:
            verdict, session = lookup.INCOMPLETE, None
        try:
            too_old = verdict == lookup.BOUND and lookup.expired_past_resend(session, now=datetime.now(timezone.utc))
        except lookup.UnreadableExpiry:
            raise HTTPException(502, lookup.UNREADABLE_EXPIRY)
        if too_old:
            verdict, session = lookup.EXPIRED_PAST_RESEND, None  # Q32: left held, for the release
        if verdict == lookup.BOUND and session.get("status") == "expired":
            # Q32's reason holds for an expiry recorded as ignored, whose resend is a duplicate: not bound, and left
            # held for the release (the second review of FF-33-R001 PR 4). Unread, nothing is bound or written.
            try:
                ignored_before = await plookup.expiry_ignored(db, session["id"])
            except Exception:
                logger.exception("provider checkout lookup: the webhook record could not be read for %s", invoice_id)
                raise HTTPException(503, plookup.RECORD_UNREADABLE)
            if ignored_before:
                verdict, session = plookup.EXPIRY_IGNORED, None
        record, projection, basis = None, None, None
        if verdict == lookup.BOUND:
            projection = project_provider_invoice({**invoice, "financial_effect": None})
            if not projection.get("collectable") or not projection.get("quote"):
                verdict, session, projection = lookup.QUOTE_CHANGED, None, plookup.no_quote(projection, invoice)
            else:
                rail = plookup.rail_of(session)
                charge = plookup.charge_on(projection, rail)
                payee_row, payee_kind = await provider_payee.load_payee_row(db, invoice)
                account = (payee_row or {}).get("stripe_connect_account_id")
                intent_ref = session.get("payment_intent")
                intent_id = intent_ref.get("id") if isinstance(intent_ref, dict) else intent_ref
                intent = None
                if intent_id:  # a session that has a PaymentIntent shows where its money went
                    try:
                        intent = await asyncio.to_thread(plookup.read_intent, client, intent_id)
                    except stripe.StripeError as exc:
                        logger.warning("provider checkout lookup: the PaymentIntent could not be read (%s)",
                                       type(exc).__name__)
                        raise HTTPException(502, "Stripe could not show this session's payment; nothing was changed. "
                                                 "Try again.")
                # Where its money goes (Q34 on #1670): Stripe's record, the session's own metadata, or an inference
                # from stored facts.
                moved, recorded, basis = plookup.destination(
                    session, account=account, stored_account=invoice.get("payee_connect_account_id"), intent=intent,
                    account_since=await plookup.account_since(db, invoice, payee_kind),
                    claimed_at=effect["started_at"])
                found = plookup.differs(session, charge=charge, intent=intent) + moved
                listed = [plookup.shown(session, found)]
                if found:
                    verdict, session, basis = lookup.MISMATCH, None, None
                else:
                    record = provider_checkout_record(
                        session_id=session["id"], pricing=projection["quote"], charge=charge, rail=rail,
                        payee_kind=payee_kind, connect_account_id=recorded,
                        payer=plookup.checkout_payer(session, effect))
        now = lookup.now_iso()
        candidate = session["id"] if record is not None else None
        before = {"claim_state": effect.get("state"), "session_id": None}
        sessions_seen = [s["id"] for s in listed]
        bound, resend, ignored, entry, refused_detail = False, [], False, None, None
        # Stripe has been read; from here the lookup is audited fail-closed: a durable intent row before
        # anything is written, and an outcome row after ("uncertain" if its transaction cannot be confirmed).
        async with audit.required_action(
            action=plookup.AUDIT_ACTION, user=user, request=request, resource_type="provider_invoice",
            resource_id=invoice_id,
            metadata={"claim_id": effect["id"], "verdict": verdict, "session_id": candidate,
                      "sessions_seen": sessions_seen, "window": {"gte": gte, "lte": lte},
                      "reason": body.reason, "before": before},
        ) as act:
            row = {**lookup.ledger_entry(
                lookup_id=act.action_id, invoice=invoice, command_id=effect["id"], verdict=verdict,
                session_id=candidate, sessions_seen=sessions_seen, window={"gte": gte, "lte": lte},
                reason=body.reason, user=user, now=now), "action": plookup.LEDGER_ACTION}
            act.effect_started()  # every branch below writes
            if record is None:
                try:
                    entry = await plookup.record_unbound(db, invoice, row)
                except Exception:
                    logger.exception("provider checkout lookup %s: its record could not be confirmed", act.action_id)
                    raise HTTPException(500, lookup.UNRECORDED)
            else:
                try:
                    # The session's status and expiry go on the bind's row: a lookup again is answered from it.
                    # How its destination is known goes on the row and the invoice (Q34 on #1670, point 3).
                    bound_row = {**row, "session_status": session.get("status"),
                                 "session_payment_status": session.get("payment_status"),
                                 "session_expires_at": session.get("expires_at"), "destination_basis": basis}
                    entry = await plookup.bind_and_record(db, invoice, session_id=candidate, record=record,
                                                          row=bound_row, now_iso=now, basis=basis)
                except Exception:
                    logger.exception("provider checkout lookup %s: the bind's transaction could not be confirmed",
                                     act.action_id)
                    raise HTTPException(500, lookup.UNCONFIRMED)
            if entry is None:
                refused_detail = ("This invoice changed while Stripe was being read; nothing was bound. "
                                  "Open it again to see the latest.")
                entry = await lookup.insert_row(db, {**row, "verdict": lookup.CHANGED_DURING_READ, "session_id": None})
                act.outcome_override, act.status_override = "refused", 409
                # `after` is the hold as it is now, as the release records it (CodeRabbit round 2 on #1928).
                from core import checkout_release as release
                act.note(verdict=lookup.CHANGED_DURING_READ, session_id=None, billing_action_id=entry["id"],
                         before=before,
                         after=await _hold_now(db.provider_invoices, invoice_id, release.provider_hold, act.action_id))
            elif record is None:
                act.note(verdict=verdict, session_id=None, billing_action_id=entry["id"], before=before, after=before)
            else:
                bound = True
                try:  # with whether its expiry is recorded as ignored (the first review of FF-33-R001 PR 4)
                    resend, ignored = await plookup.deliveries(db, candidate)
                except Exception:
                    logger.exception("provider checkout lookup %s: the webhook record could not be read",
                                     act.action_id)
                    resend = ignored = None
                act.note(verdict=verdict, session_id=candidate, billing_action_id=entry["id"], before=before,
                         after={"claim_state": "completed", "session_id": candidate})
        if refused_detail is not None:
            raise HTTPException(409, refused_detail)
        summary = act.summary()
        try:
            await lookup.note_audit(db, act.action_id, summary["audit_outcome_recorded"], action=plookup.LEDGER_ACTION)
            entry, status_stored = {**entry, "audit_outcome_recorded": summary["audit_outcome_recorded"]}, True
        except Exception:
            logger.exception("provider checkout lookup %s: the audit outcome status was not stored on its row",
                             act.action_id)
            status_stored = False
        return {
            "audit": summary, "audit_status_stored": status_stored,
            "verdict": verdict, "bound": bound, "invoice_id": invoice_id, "command_id": effect["id"],
            "sessions": listed,
            "bound_session": plookup.shown(session, []) if bound else None,
            "events_to_resend": resend,
            "next_step": (plookup.bound_next_step(session, resend, now=datetime.now(timezone.utc), basis=basis,
                                                  ignored=ignored) if bound
                          else plookup.next_step(verdict, projection)),
            "action": entry,
        }

    @router.post("/admin/billing/provider-invoices/{invoice_id}/checkout-settle")
    async def settle_bound_provider_invoice_checkout(invoice_id: str, body: CheckoutLookupBody, request: Request,
                                                     user=Depends(get_current_user)):
        """FF-33-R001, Q33 on #1670: settle a provider invoice whose checkout the lookup bound, once Stripe shows its
        session paid, with the payment webhook's own function (rules in core/checkout_settle.py), which confirms the
        destination against the recorded account first (Q34 point 3, Q35). Reads the session and its PaymentIntent
        fresh; never writes to Stripe, and no money moves. Behind its own switch, FINANCE_FEATURES=provider_checkout_lookup
        (Q36 on #1714); the barn lookup's checkout_lookup does not open it."""
        _require_billing_action(user, "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-settle")  # H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): a financial repair, as the lookup
        if not finance_features.enabled(finance_features.PROVIDER_CHECKOUT_LOOKUP):
            raise HTTPException(404, "Not found")
        from core import checkout_settle as settle
        from core import platform_service_fee as psf
        from routes import service_provider_payments as provider_hooks
        invoice = await db.provider_invoices.find_one({"id": invoice_id}, {"_id": 0})
        if not invoice:
            raise HTTPException(404, "Provider invoice not found")
        settle_paid = {"paid", "refunded", "partially_refunded"}
        if invoice.get("status") in settle_paid:
            raise HTTPException(409, settle.already(invoice.get("stripe_payment_intent_id")))
        bind, session_id = invoice.get("checkout_lookup_bind") or {}, invoice.get("stripe_checkout_session_id")
        not_here = (f"This invoice is {invoice.get('status')}, so it is not settled here; nothing was read or "
                    "changed.")
        if bind.get("session_id") and bind["session_id"] != session_id:
            # Bound once, then released by its own expiry, the only write that clears a provider invoice's session
            # (FF-33-R001 PR 4), perhaps with a later checkout's session recorded since: as the barn answers it (the
            # second review of PR 4), an invoice no longer open or overdue by its status first (the fourth). A later
            # checkout whose reply was lost holds its claim with no session, and its own events cannot settle it, so
            # it is answered as the claim it is (the third review of PR 4).
            if invoice.get("status") not in {"open", "overdue"}:
                raise HTTPException(409, not_here)
            if invoice.get("financial_effect"):
                raise HTTPException(409, settle.other_claim((invoice.get("financial_effect") or {}).get("kind")))
            raise HTTPException(409, settle.RELEASED_BY_EXPIRY)
        if not bind or not session_id or bind.get("session_id") != session_id:
            raise HTTPException(409, settle.NOT_BOUND)
        if invoice.get("financial_effect"):  # bound, and another claim holds it now (the eleventh review)
            raise HTTPException(409, settle.other_claim((invoice.get("financial_effect") or {}).get("kind")))
        if invoice.get("status") not in {"open", "overdue"}:
            raise HTTPException(409, not_here)
        try:
            client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        except ValueError:  # no key configured: answered, never an unhandled error
            raise HTTPException(503, settle.STRIPE_NOT_CONFIGURED)
        try:
            session = lookup.plain(await asyncio.to_thread(client.v1.checkout.sessions.retrieve, session_id))
            intent_ref = settle.intent_id(session)
            intent = (lookup.plain(await asyncio.to_thread(client.v1.payment_intents.retrieve, intent_ref,
                                                          params={"expand": ["latest_charge"]}))
                      if intent_ref else None)
            checkout = settle.OperatorCheckout(
                session=session, binding=bind, invoice_key="provider_invoice_id", invoice_id=invoice_id,
                amount_cents=invoice.get("amount_charged_cents"), currency=invoice.get("currency") or "USD",
                destination=invoice.get("payee_connect_account_id"))
            differs = checkout.differences(intent)
        except (stripe.StripeError, settle.UnreadableCharge) as exc:
            logger.warning("provider checkout settle: Stripe could not be read (%s)", type(exc).__name__)
            raise HTTPException(502, settle.STRIPE_UNREADABLE)
        before = {"status": invoice.get("status"), "settlement_status": invoice.get("settlement_status")}
        now = lookup.now_iso()
        entry, refused_detail, held_after, stripe_failed = None, None, before, False
        written: Dict[str, Any] = {}
        async with audit.required_action(
            action=settle.PROVIDER_AUDIT_ACTION, user=user, request=request, resource_type="provider_invoice",
            resource_id=invoice_id,
            metadata={"lookup_id": bind.get("lookup_id"), "destination_basis": bind.get("destination_basis"),
                      "session_id": session_id, "payment_intent_id": intent_ref, "differs": differs,
                      "reason": body.reason, "before": before},
        ) as act, settle.settlement_row(
            db, act, written, action=settle.PROVIDER_LEDGER_ACTION, invoice=invoice, session_id=session_id,
            payment_intent_id=intent_ref, reason=body.reason, user=user, now=now,
        ) as record_settlement:
            current = ((await db.provider_invoices.find_one(
                {"id": invoice_id}, {"_id": 0, "status": 1, "settlement_status": 1, "stripe_payment_intent_id": 1})
                        or {}) if not differs else {})
            if differs:  # held on Stripe's record: the note and words say the invoice as now (CodeRabbit)
                held_after = await _held_state(
                    db.provider_invoices, invoice_id, {"_id": 0, "status": 1, "settlement_status": 1},
                    lambda row: {k: row.get(k) for k in ("status", "settlement_status")}, act.action_id)
            paid_then = current.get("status") in {"paid", "refunded", "partially_refunded"}
            if paid_then and current.get("stripe_payment_intent_id") != intent_ref:
                # Paid, but not by this session's PaymentIntent: the step does not act on it (the seventh review of
                # the settle PR).
                differs = [settle.unmatched_payment(current)]
                held_after = {"status": current.get("status"), "settlement_status": current.get("settlement_status")}
            elif paid_then:
                # Its own event settled it while Stripe was read. (The webhook's function answers an invoice already
                # paid by this PaymentIntent as it answers its own settle, so this read is what tells them apart.)
                refused_detail = settle.ALREADY_DURING_READ
                act.outcome_override, act.status_override = "refused", 409
                act.note(verdict=settle.ALREADY_SETTLED, payment_intent_id=intent_ref)
            elif not differs:
                act.effect_started()  # the webhook's function writes the invoice
                try:
                    status, summary, _ = await provider_hooks.mark_provider_invoice_paid(
                        db, invoice_id, {**session, "payment_intent": intent_ref},
                        settled=invoice.get("payment_rail") == psf.RAIL_BANK_TRANSFER,
                        outcome=written, operator_checkout=checkout)
                except settle.HeldPayment as held:
                    differs = held.differences
                    status = summary = None
                except (stripe.StripeError, settle.UnreadableCharge) as exc:
                    # The destination and charge check (Q34/Q38) precedes the payment write.
                    logger.warning("provider checkout settle %s: Stripe could not be read for the webhook's check (%s)",
                                   act.action_id, type(exc).__name__)
                    status = summary = None
                    stripe_failed = True
                except Exception:
                    logger.exception("provider checkout settle %s: its write could not be confirmed", act.action_id)
                    raise HTTPException(500, settle.UNCONFIRMED)
                try:
                    after = ({} if stripe_failed else
                             await db.provider_invoices.find_one({"id": invoice_id}, {"_id": 0}) or {})
                except Exception:  # only the outcome's note reads it: the settle is decided on `written`
                    logger.exception("provider checkout settle %s: the invoice could not be read again", act.action_id)
                    after = {}
                paid_after = after.get("status") in settle_paid
                by_this = after.get("stripe_payment_intent_id") == intent_ref
                if stripe_failed:
                    act.outcome_override, act.status_override = "refused", 502
                    act.note(verdict=settle.STRIPE_FAILED, payment_intent_id=intent_ref)
                elif differs:
                    held_after = ({k: after.get(k) for k in ("status", "settlement_status")} if after else
                                  {"status": "not_read", "settlement_status": "not_read"})
                elif not written.get("wrote") and ((status == provider_hooks.ledger.STATUS_OK and not paid_after)
                                                   or (paid_after and by_this)):
                    # Paid, but not by this call: its event or another settle landed while this one ran. The function
                    # answers that as it answers its own settle, so only `written` tells them apart; it refuses an
                    # invoice refunded since, which this payment paid all the same (the eighth review).
                    refused_detail = settle.ALREADY_DURING_READ
                    act.outcome_override, act.status_override = "refused", 409
                    refusal = None if status == provider_hooks.ledger.STATUS_OK else settle.refusal_code(summary)
                    act.note(verdict=settle.ALREADY_SETTLED, payment_intent_id=intent_ref, refusal=refusal)
                elif not written.get("wrote"):
                    # Paid by another payment, named as such, or the function's refusal; noted as last read (the
                    # eighth review).
                    if paid_after:
                        differs = [settle.unmatched_payment(after)]
                        if status != provider_hooks.ledger.STATUS_OK:
                            act.note(refusal=settle.refusal_code(summary))
                    else:
                        differs = [settle.refusal_code(summary)]
                    held_after = ({k: after.get(k) for k in ("status", "settlement_status")} if after else
                                  {"status": "not_read", "settlement_status": "not_read"})
                else:
                    try:
                        entry = await record_settlement()
                    except Exception:  # the settle stands; its answer says the row is missing (the fifth review)
                        logger.exception("provider checkout settle %s: its row could not be written", act.action_id)
                        entry = None
                    act.note(verdict=settle.SETTLED, payment_intent_id=intent_ref,
                             billing_action_id=(entry or {}).get("id"), row_recorded=entry is not None,
                             before=before,
                             # An invoice that could not be read again is noted so, never as a status of None (the
                             # whole-PR review of the settle PR).
                             after=({"status": after.get("status"), "settlement_status": after.get("settlement_status")}
                                    if after else {"status": "paid", "settlement_status": "not_read"}))
            if differs:
                refused_detail = {"verdict": settle.HELD, "settled": False, "invoice_id": invoice_id,
                                  "session_id": session_id, "payment_intent_id": intent_ref, "differs": differs,
                                  "next_step": settle.held_step(
                                      differs, invoice_paid=held_after.get("status") in settle_paid)}
                act.outcome_override, act.status_override = "refused", 409
                act.note(verdict=settle.HELD, differs=differs, payment_intent_id=intent_ref, before=before,
                         after=held_after)
        if stripe_failed:
            raise HTTPException(502, settle.STRIPE_UNREADABLE)
        if refused_detail is not None:
            raise HTTPException(409, refused_detail)
        summary = act.summary()
        status_stored = False
        if entry is not None:
            try:
                await settle.note_audit(db, act.action_id, summary["audit_outcome_recorded"])
                entry, status_stored = {**entry, "audit_outcome_recorded": summary["audit_outcome_recorded"]}, True
            except Exception:
                logger.exception("provider checkout settle %s: the audit outcome status was not stored on its row",
                                 act.action_id)
        return {"audit": summary, "audit_status_stored": status_stored, "verdict": settle.SETTLED, "settled": True,
                "invoice_id": invoice_id, "session_id": session_id, "payment_intent_id": intent_ref, "differs": [],
                "next_step": settle.SETTLED_STEP + (settle.row_unrecorded(act.action_id) if entry is None else ""),
                "action": entry, "row_recorded": entry is not None}

    async def _released(release, *, audit_action: str, ledger_action: str, resource_type: str,
                        invoice: Dict[str, Any], hold: str, claim_key: str, claim_id: Optional[str],
                        session_id: Optional[str], listed: list, window: Optional[Dict[str, int]], reason: str,
                        user: Dict[str, Any], request: Request, write, before: Dict[str, Any],
                        after: Dict[str, Any], collection, hold_now, receipts=None,
                        extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """The checkout release step's audited write and answer, once Stripe's negative answer is in (FF-33-R001 PR 5):
        a durable intent row before anything is written, the release and its row in one transaction (`write`), and an
        outcome row after ("uncertain" if the transaction cannot be confirmed; "refused" if the invoice moved while
        Stripe was read, when nothing is written, with the invoice's hold as it is now, read from `collection` and its
        claim's receipt from `receipts` by `hold_now`, CodeRabbit round 2 on #1928)."""
        sessions_seen = [s["id"] for s in listed]
        refused_detail = None
        async with audit.required_action(
            action=audit_action, user=user, request=request, resource_type=resource_type, resource_id=invoice["id"],
            metadata={"hold": hold, claim_key: claim_id, "session_id": session_id, "sessions_seen": sessions_seen,
                      "window": window, "reason": reason, "before": before},
        ) as act:
            row = release.ledger_entry(
                action=ledger_action, release_id=act.action_id, invoice=invoice, hold=hold, claim_key=claim_key,
                claim_id=claim_id, session_id=session_id, sessions_seen=sessions_seen, window=window, reason=reason,
                user=user, now=lookup.now_iso(), extra=extra)
            act.effect_started()
            try:
                entry = await write(row)
            except Exception:
                logger.exception("checkout release %s: its transaction could not be confirmed", act.action_id)
                raise HTTPException(500, release.unconfirmed(act.action_id))
            if entry is None:
                act.outcome_override, act.status_override = "refused", 409
                act.note(verdict=release.CHANGED_DURING_READ, billing_action_id=None, before=before,
                         after=await _hold_now(collection, invoice["id"], hold_now, act.action_id,
                                               receipts=receipts, claim_id=claim_id))
                refused_detail = release.held(release.CHANGED_DURING_READ, hold=hold, sessions=listed,
                                              text=release.CHANGED)
            else:
                act.note(verdict=release.RELEASED, billing_action_id=entry["id"], before=before, after=after)
        if refused_detail is not None:
            raise HTTPException(409, refused_detail)
        summary = act.summary()
        try:
            await release.note_audit(db, act.action_id, summary["audit_outcome_recorded"], action=ledger_action)
            entry, status_stored = {**entry, "audit_outcome_recorded": summary["audit_outcome_recorded"]}, True
        except Exception:
            logger.exception("checkout release %s: the audit outcome status was not stored on its row", act.action_id)
            status_stored = False
        return {"audit": summary, "audit_status_stored": status_stored, "verdict": release.RELEASED, "released": True,
                "hold": hold, "invoice_id": invoice["id"], "session_id": session_id, "sessions": listed,
                "next_step": release.RELEASED_STEP[hold], "action": entry}

    async def _read_session(release, client, session_id: str) -> Dict[str, Any]:
        """The recorded session, read fresh from Stripe; 502 when Stripe cannot be read, before anything is written."""
        try:
            return lookup.plain(await asyncio.to_thread(client.v1.checkout.sessions.retrieve, session_id))
        except stripe.StripeError as exc:
            logger.warning("checkout release: Stripe could not be read (%s)", type(exc).__name__)
            raise HTTPException(502, release.STRIPE_UNREADABLE)

    async def _list_window(release, client, started_at: str):
        """Every session Stripe created in the attempt's window and whether the list was read to its end; 502 when
        Stripe cannot be read, before anything is written."""
        gte, lte = lookup.window(started_at)
        try:
            sessions, complete = await asyncio.to_thread(lookup.list_sessions, client, gte=gte, lte=lte)
        except stripe.StripeError as exc:
            logger.warning("checkout release: Stripe could not be read (%s)", type(exc).__name__)
            raise HTTPException(502, release.STRIPE_UNREADABLE)
        return sessions, complete, {"gte": gte, "lte": lte}

    async def _deliveries_settled(release, collection: str, session_id: str, hold: str, listed: list) -> None:
        """409 when a delivery of the session's events is still being processed (an unknown state, D-04); 503 when the
        webhook record cannot be read. Nothing is written either way."""
        try:
            busy = await release.delivery_processing(db, collection, session_id)
        except Exception:
            logger.exception("checkout release: the webhook record could not be read for %s", session_id)
            raise HTTPException(503, release.RECORD_UNREADABLE)
        if busy:
            raise HTTPException(409, release.held(release.DELIVERY_PROCESSING, hold=hold, sessions=listed))

    def _stripe_client_or_503():
        try:
            return stripe_client(os.environ.get("STRIPE_API_KEY"))
        except ValueError:  # no key configured: answered, never an unhandled error
            raise HTTPException(503, lookup.STRIPE_NOT_CONFIGURED)

    @router.post("/admin/billing/invoices/{invoice_id}/checkout-release")
    async def release_held_invoice_checkout(invoice_id: str, body: CheckoutLookupBody, request: Request,
                                            user=Depends(get_current_user)):
        """FF-33-R001 PR 5 (Q4 on #1670): release a barn invoice's checkout hold on a complete negative answer from
        Stripe (rules in core/checkout_release.py): a lost reply's claim when every session Stripe holds for the
        attempt's window was expired unpaid, or a recorded session Stripe reports expired unpaid, as its expiry
        releases it. Reads Stripe, never writes to it; no money moves. Anything else leaves the invoice held.
        Behind FINANCE_FEATURES=checkout_lookup; the gate is the lookup's (H3, a financial repair)."""
        _require_billing_action(user, "POST /api/admin/billing/invoices/{invoice_id}/checkout-release")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): a financial repair, as the lookup
        if not finance_features.enabled(finance_features.CHECKOUT_LOOKUP):
            raise HTTPException(404, "Not found")
        from core import checkout_release as release
        from routes import barn_invoice_payments as barn_hooks
        invoice = await db.invoices.find_one({"id": invoice_id}, {"_id": 0})
        if not invoice:
            raise HTTPException(404, "Invoice not found")
        refused = release.barn_refusal(invoice)
        if refused:
            raise HTTPException(409, refused)
        command = invoice.get("financial_command")
        details = {}
        if command:  # a session recorded with no claim has no receipt (CodeRabbit on #1928)
            receipt = await db[lookup.commands.COLLECTION].find_one({"_id": command["id"]})
            if not release.barn_receipt_matches(receipt, invoice):
                raise HTTPException(409, release.RECEIPT_MOVED)
            details = receipt.get("details") or {}
        common = dict(audit_action=release.BARN_AUDIT_ACTION, ledger_action=release.BARN_LEDGER_ACTION,
                      resource_type="invoice", invoice=invoice, claim_key="command_id",
                      claim_id=(command or {}).get("id"), reason=body.reason, user=user, request=request,
                      collection=db.invoices, hold_now=release.barn_hold,
                      receipts=db[lookup.commands.COLLECTION], extra={"barn_id": invoice.get("barn_id")})
        if command and not command.get("session_id"):  # a lost reply's claim
            early = release.window_open(command["started_at"], release.now())
            if early:
                raise HTTPException(409, early)
            elsewhere = await lookup.recorded_elsewhere(db, invoice_id, command["id"])
            half = lookup.half_written(invoice, elsewhere, step="The checkout release step")
            if half:
                raise HTTPException(409, release.held(release.HALF_WRITTEN, hold=release.CLAIM,
                                                      text=half + release.NOTHING_RELEASED))
            sessions, complete, window = await _list_window(release, _stripe_client_or_503(), command["started_at"])
            _, _, listed = lookup.classify(sessions, invoice_id=invoice_id, details=details, gte=window["gte"],
                                           lte=window["lte"], recorded_elsewhere=elsewhere)
            reason = release.LIST_INCOMPLETE if not complete else release.answer(listed)
            if reason:
                raise HTTPException(409, release.held(reason, hold=release.CLAIM, sessions=listed))
            return await _released(
                release, **common, hold=release.CLAIM, session_id=None, listed=listed, window=window,
                write=lambda row: release.release_barn_claim(db, invoice, row, now=row["created_at"]),
                before={"command_state": "processing", "session_id": None},
                after={"command_state": None, "receipt_state": "released"})
        session_id = command["session_id"] if command else invoice["stripe_checkout_session_id"]  # a recorded session
        session = await _read_session(release, _stripe_client_or_503(), session_id)
        listed = [{**lookup.shown(session, details),
                   **({} if command else {"differs": []})}]  # with no claim, no attempt was frozen to compare
        reason = release.answer([session])
        if reason:
            raise HTTPException(409, release.held(reason, hold=release.SESSION, sessions=listed))
        await _deliveries_settled(release, lookup.EVENTS, session_id, release.SESSION, listed)
        if not barn_hooks.expiry_applies(invoice, session):  # the webhook's own rule for this expiry
            raise HTTPException(409, release.held(release.NOT_RELEASABLE, hold=release.SESSION, sessions=listed))
        fields = barn_hooks.expiry_fields(session)
        return await _released(
            release, **common, hold=release.SESSION, session_id=session_id, listed=listed, window=None,
            write=lambda row: release.release_barn_session(db, invoice, row, fields=fields, now=row["created_at"]),
            before={"command_state": (command or {}).get("state"), "session_id": session_id},
            after={"command_state": None, "session_id": None, "receipt_state": "expired" if command else None})

    @router.post("/admin/billing/provider-invoices/{invoice_id}/checkout-release")
    async def release_held_provider_invoice_checkout(invoice_id: str, body: CheckoutLookupBody, request: Request,
                                                     user=Depends(get_current_user)):
        """FF-33-R001 PR 5 (Q4 on #1670): the checkout release step for a provider invoice (rules in
        core/checkout_release.py): a lost reply's pending claim, or a recorded session Stripe reports expired unpaid,
        as its expiry releases it. Reads Stripe, never writes to it; no money moves. Anything else leaves the invoice
        held. Behind its lookup's switch, FINANCE_FEATURES=provider_checkout_lookup (Q36 on #1714); the gate is the
        lookup's (H3, a financial repair)."""
        _require_billing_action(user, "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-release")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): a financial repair, as the lookup
        if not finance_features.enabled(finance_features.PROVIDER_CHECKOUT_LOOKUP):
            raise HTTPException(404, "Not found")
        from core import checkout_release as release
        from core import provider_checkout_lookup as plookup
        from routes import service_provider_payments as provider_hooks
        invoice = await db.provider_invoices.find_one({"id": invoice_id}, {"_id": 0})
        if not invoice:
            raise HTTPException(404, "Invoice not found")
        refused = release.provider_refusal(invoice)
        if refused:
            raise HTTPException(409, refused)
        effect = invoice.get("financial_effect")
        common = dict(audit_action=release.PROVIDER_AUDIT_ACTION, ledger_action=release.PROVIDER_LEDGER_ACTION,
                      resource_type="provider_invoice", invoice=invoice, claim_key="effect_id",
                      claim_id=(effect or {}).get("id"), reason=body.reason, user=user, request=request,
                      collection=db.provider_invoices, hold_now=release.provider_hold)
        if effect:  # a lost reply's pending claim
            if invoice.get("stripe_checkout_session_id"):
                raise HTTPException(409, release.held(release.HALF_WRITTEN, hold=release.CLAIM, text=(
                    "This invoice records a Stripe session beside its held checkout, so its state is not known; it "
                    "needs manual reconciliation." + release.NOTHING_RELEASED)))
            early = release.window_open(effect["started_at"], release.now())
            if early:
                raise HTTPException(409, early)
            sessions, complete, window = await _list_window(release, _stripe_client_or_503(), effect["started_at"])
            listed = [plookup.shown(s, None) for s in plookup.candidates(
                sessions, invoice_id=invoice_id, gte=window["gte"], lte=window["lte"],
                elsewhere=plookup.recorded_elsewhere(invoice))]
            reason = release.LIST_INCOMPLETE if not complete else release.answer(listed)
            if reason:
                raise HTTPException(409, release.held(reason, hold=release.CLAIM, sessions=listed))
            return await _released(
                release, **common, hold=release.CLAIM, session_id=None, listed=listed, window=window,
                write=lambda row: release.release_provider_claim(db, invoice, row, now=row["created_at"]),
                before={"claim_state": "pending", "session_id": None}, after={"claim_state": release.RELEASED})
        session_id = invoice["stripe_checkout_session_id"]  # a recorded session
        session = await _read_session(release, _stripe_client_or_503(), session_id)
        listed = [plookup.shown(session, None)]
        reason = release.answer([session])
        if reason:
            raise HTTPException(409, release.held(reason, hold=release.SESSION, sessions=listed))
        await _deliveries_settled(release, plookup.EVENTS, session_id, release.SESSION, listed)
        if not provider_hooks.provider_expiry_applies(invoice, session):  # the webhook's own rule for this expiry
            raise HTTPException(409, release.held(release.NOT_RELEASABLE, hold=release.SESSION, sessions=listed))
        update = provider_hooks.provider_expiry_update(session)
        return await _released(
            release, **common, hold=release.SESSION, session_id=session_id, listed=listed, window=None,
            write=lambda row: release.release_provider_session(db, invoice, row, update=update),
            before={"session_id": session_id, "settlement_status": invoice.get("settlement_status")},
            after={"session_id": None, "settlement_status": None})

    @router.post("/admin/billing/barn-credit/applications/{entry_id}/give-back")
    async def give_back_abandoned_barn_credit(entry_id: str, body: BarnCreditGiveBackBody, request: Request,
                                              user=Depends(get_current_user)):
        """Give back the credit of a barn-credit application its maker can no longer finish (FU-FIN-05, lead
        9 Nov): its journal entry was never written nor given back, and only the maker's same request could do
        either. Refused while the maker still has a current account with billing authority at the invoice's
        barn, naming them. Never by the payer. Behind FINANCE_FEATURES=barn_credit."""
        _require_billing_action(user, "POST /api/admin/billing/barn-credit/applications/{entry_id}/give-back")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): it restores money owed to a payer
        from core import barn_credit_ledger as credit
        if not credit.enabled():
            raise HTTPException(404, "Not found")
        from core import financial_disclosure as disclosure

        async def maker_can_repeat(applied, invoice):
            maker = await db.users.find_one({"id": applied.get("actor_id")}, {"_id": 0})
            if not maker:
                return None
            from core.active_barn import apply_active_barn
            acting = dict(maker)
            try:  # as a request of theirs would run: in the invoice's barn, with that membership's role
                await apply_active_barn(db, acting, invoice.get("barn_id"))
                # The apply route's own check; it refuses a suspended, deleted or disabled account too.
                await disclosure.require_issuer(db, acting, invoice)
            except HTTPException:
                return None
            return maker.get("full_name") or maker.get("email") or maker.get("id")

        result = await credit.give_back_abandoned(db, user, entry_id, body.model_dump(mode="json"),
                                                  maker_can_repeat=maker_can_repeat)
        if not result.pop("changed"):
            return result  # a replay: audited when it was done
        await audit.record(
            action="admin.billing.barn_credit.application_given_back", user=user, request=request,
            resource_type="invoice", resource_id=result["invoice_id"], outcome="success", status_code=200,
            metadata={"application_entry_id": entry_id, "credit_entry_id": result["credit"]["id"],
                      "amount_cents": result["credit"]["amount_cents"], "reason": body.reason,
                      "evidence_reference": body.evidence_reference},
        )
        return result

    @router.post("/admin/billing/kyc/reminders/run")
    async def run_kyc_reminders(request: Request, user=Depends(get_current_user)):
        """Manual deadline-reminder pass (architecture §3.4). In-app always;
        email only under PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED."""
        _require_billing_action(user, "POST /api/admin/billing/kyc/reminders/run")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        # P01-E (D-08): messaging. Intent before the pass; outcome carries the stats.
        async with audit.required_action(
            action="admin.billing.kyc.reminders.manual_run", user=user, request=request,
            resource_type="stripe_connect_account", resource_id="reminder_tick", metadata={},
        ) as act:
            act.external_started()
            result = await kyc.run_provider_kyc_reminder_tick(db)
            act.note(**(result.get("stats") or {}))
        return {**result, **act.summary()}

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
        _require_billing_read(user, "GET /api/admin/billing/barn-platform-fee")  # FF-42-R001 H1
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
        _require_billing_read(user, "GET /api/admin/billing/barn-platform-fee/revenue")  # FF-42-R001 H1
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
        _require_billing_read(user, "GET /api/admin/billing/barns/{barn_id}/platform-fee")  # FF-42-R001 H1
        return _barn_fee_view(await _load_barn_for_fee(barn_id))

    @router.put("/admin/billing/barns/{barn_id}/platform-fee")
    async def assign_barn_platform_fee(barn_id: str, body: BarnPlatformFeeBody,
                                       request: Request, user=Depends(get_current_user)):
        _require_billing_action(user, "PUT /api/admin/billing/barns/{barn_id}/platform-fee")  # FF-42-R001 H3
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        assignment = barn_fee.normalize_barn_fee_policy_assignment(
            body.mode, body.bps, body.cap_cents, body.effective_from)

        # D-08a: a financial-configuration change, fail-closed, under a durable identity
        # (core/admin_action_claims.py). The policy replaced, the new one and the terms each put in
        # force (the platform default included) are fixed when the action is planned: the ledger row,
        # the answer and every replay state those, and never read the configuration or the clock
        # again. The write lands only on the policy it was planned over.

        async def prepare() -> Dict[str, Any]:
            barn = await _load_barn_for_fee(barn_id)
            previous_view = _barn_fee_view(barn)
            stored = barn.get(barn_fee.POLICY_FIELD) or {}
            stored_mode = stored.get("mode") or barn_fee.MODE_DEFAULT
            same_terms = (
                stored_mode == assignment["mode"]
                and (stored.get("bps") if stored else None) == assignment["bps"]
                and (stored.get("cap_cents") if stored else None) == assignment["cap_cents"]
            )
            if same_terms and previous_view["effective"]["pending"] is None and body.effective_from is None:
                raise claims.NoEffect({"ok": True, "noop": True, "previous": previous_view, "current": previous_view})
            now = _now_iso()
            new_policy = {
                **assignment,
                "reason": body.reason,
                "set_at": now,
                "set_by": user.get("id"),
                "set_by_platform_role": user.get("platform_role"),
            }
            return {
                "intent": {
                    "previous_mode": stored_mode if stored else None,
                    "new_mode": assignment["mode"],
                    "new_bps": assignment["bps"],
                    "new_cap_cents": assignment["cap_cents"],
                    "effective_from": assignment["effective_from"],
                    "reason": body.reason,
                },
                "found": {k: stored.get(k) for k in ("mode", "bps", "cap_cents", "set_at")},
                "stored": stored or None, "new_policy": new_policy,
                "previous_effective": previous_view["effective"],
                "effective": _barn_fee_view({barn_fee.POLICY_FIELD: new_policy})["effective"],
            }

        async def effect(attempt) -> Optional[bool]:
            plan = attempt.plan
            return claims.matched(await db.barns.update_one(
                {"id": barn_id, **{f"{barn_fee.POLICY_FIELD}.{k}": v for k, v in plan["found"].items()},
                 **attempt.absent()},
                attempt.stamp({
                    "$set": {barn_fee.POLICY_FIELD: plan["new_policy"]},
                    "$push": {barn_fee.HISTORY_FIELD: {
                        "previous": plan["stored"], "new": plan["new_policy"],
                        "changed_at": plan["new_policy"]["set_at"], "changed_by": attempt.actor.get("id"),
                        "action_id": attempt.action_id}}})))

        async def receipt(attempt) -> Dict[str, Any]:
            plan = attempt.plan
            barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "name": 1, barn_fee.HISTORY_FIELD: 1}) or {}
            # The history only grows, so the list as this action left it ends at its own entry.
            history = list(barn.get(barn_fee.HISTORY_FIELD) or [])
            own = next((i for i, row in enumerate(history) if row.get("action_id") == attempt.action_id), len(history))

            def view(stored, effective, rows) -> Dict[str, Any]:
                return {"barn_id": barn_id, "barn_name": barn.get("name"), "stored": stored, "effective": effective,
                        "preview": [barn_fee.fee_preview(amount, effective)
                                    for amount in _BARN_FEE_PREVIEW_AMOUNTS_CENTS],
                        "history": rows[-20:]}

            return {
                "ok": True,
                "previous": view(plan["stored"], plan["previous_effective"], history[:own]),
                "current": view(plan["new_policy"], plan["effective"], history[:own + 1]),
                "action": {
                    "id": attempt.entry_id("billing_action"),
                    "action": "barn_platform_fee.assign",
                    "tier": "platform",
                    "barn_id": barn_id,
                    "previous_policy": plan["stored"],
                    "new_policy": plan["new_policy"],
                    "effective_bps": plan["effective"]["bps"],
                    "effective_cap_cents": plan["effective"]["cap_cents"],
                    "effective_mode": plan["effective"]["mode"],
                    "scheduled": plan["effective"]["pending"] is not None,
                    "reason": plan["new_policy"]["reason"],
                    "performed_by": attempt.actor.get("id"),
                    "performed_by_platform_role": attempt.actor.get("platform_role"),
                    "audit_action_id": attempt.action_id,
                    "created_at": plan["new_policy"]["set_at"],
                },
            }

        async def complete(attempt) -> Dict[str, Any]:
            answer = await receipt(attempt)
            entry = answer["action"]
            await claims.insert_once(db.billing_actions, {**entry, "_id": entry["id"]})
            attempt.note(**attempt.plan["intent"], billing_action_id=entry["id"])
            return answer

        return await claims.run(
            db, request=request, user=user, action="admin.billing.barn_platform_fee.assign",
            resource_type="barn_platform_fee", resource_id=barn_id,
            payload={"barn_id": barn_id, **body.model_dump(mode="json")},
            prepare=prepare, effect=effect, complete=complete, receipt=receipt,
            landed=lambda attempt: claims.landed_on(db.barns, {"id": barn_id}, attempt))

    def _comp_view(row: Dict[str, Any]) -> Dict[str, Any]:
        return {k: row.get(k) for k in ("id", "barn_id", "owner_user_id", "plan_tier_code", "status", "billing_provider",
                                         "amount_cents", "comped_by", "comped_at", "comp_reason", "canceled_at",
                                         "comp_ended_by", "comp_end_reason")}

    @router.post("/admin/billing/comps")
    async def grant_comp(body: CompGrantBody, request: Request, user=Depends(get_current_user)):
        """Give a workspace a paid plan free of charge (core/comped_plans.py)."""
        _require_comp_authority(user)
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        tier = body.plan_tier_code.strip().lower()
        target = await comped_plans.workspace_for(db, tier=tier, user_id=body.user_id, barn_id=body.barn_id)
        paid = await comped_plans.current_paid_source(db, target["barn_id"], target["barn"], tier=tier)
        if paid:
            raise HTTPException(409, {
                "code": "comp_would_replace_paid_plan",
                "message": f"This workspace pays for {paid.get('plan_tier_code')} through "
                           f"{manage_through_for(paid)} (status {paid.get('status')}); end that plan before comping one.",
            })
        current = await db.subscriptions.find_one({"id": comped_plans.comp_id(target["barn_id"])}, {"_id": 0})
        if current and current.get("barn_id") != target["barn_id"]:
            # A comp row's id is made from its account. One found under this account's id but filed on another
            # account must never be written back here: that account would lose its plan, and both would point at
            # one row. A comped plan that moves to a barn takes the barn's id (core.barn_plan), so this is a
            # backstop for a row that did not.
            raise HTTPException(409, {
                "code": "comp_record_on_another_account",
                "message": "The comp record under this workspace's id is filed on another account, so a comp "
                           "cannot be granted here without taking that account's plan. Nothing was changed. "
                           "The record has to be repaired before a comp can be granted here: report this to "
                           "engineering with the workspace's id.",
            })
        if current and current.get("status") == "active" and free_periods.is_free_period(current):
            # A free period not ended is the workspace's plan until its end: a comp written over it would drop the end
            # and make it open-ended (core/free_periods.py). End it first; one that has ended may be comped over.
            # Switched off, the free-period routes answer 404, and this comp route's /end ends any comp row.
            ends_by = ("free-periods" if finance_features.enabled(finance_features.FREE_PERIOD) else "comps")
            raise HTTPException(409, {
                "code": "comp_would_replace_free_period",
                "message": f"This workspace has a free period ({current.get('plan_tier_code')}, ending "
                           f"{current.get(free_periods.FIELD)}). End it first, with "
                           f"POST /api/admin/billing/{ends_by}/{current['id']}/end, then comp the plan.",
            })
        if (current and current.get("status") == "active" and current.get("plan_tier_code") == tier
                and (target["barn"] or {}).get("subscription_id") == current["id"]):
            return {"ok": True, "noop": True, "comp": _comp_view(current)}

        now = _now_iso()
        row = comped_plans.comp_row(barn_id=target["barn_id"], owner_user_id=target["owner_user_id"], tier=tier,
                                    snapshot=await comped_plans._plan_snapshot(db, tier), admin=user,
                                    reason=body.reason, now=now)
        async with audit.required_action(
            action="admin.billing.comp.grant", user=user, request=request, resource_type="subscription",
            resource_id=row["id"],
            metadata={"plan_tier_code": tier, "barn_id": target["barn_id"], "owner_user_id": target["owner_user_id"],
                      "previous_plan": (current or {}).get("plan_tier_code") if (current or {}).get("status") == "active" else None,
                      "reason": body.reason},
        ) as act:
            act.effect_started()  # R-420-02: the writes below are the effect
            entry = {
                "id": f"billing_action_{uuid.uuid4().hex[:12]}", "action": "comp.grant", "tier": "platform",
                "subscription_id": row["id"], "barn_id": target["barn_id"], "owner_user_id": target["owner_user_id"],
                "plan_tier_code": tier, "previous_plan": (current or {}).get("plan_tier_code") if (current or {}).get("status") == "active" else None,
                "reason": body.reason, "audit_action_id": act.action_id,
                "performed_by": user.get("id"), "performed_by_platform_role": user.get("platform_role"), "created_at": now,
            }

            async def grant_and_record(session):
                # One transaction (PR D): the row, the pointer, the account records and the ledger row, or none.
                await comped_plans.apply_grant(db, target=target, row=row, session=session, expected=current)
                await db.billing_actions.insert_one(dict(entry), session=session)

            try:
                await comped_plans.run_recorded(db, grant_and_record, ledger_id=entry["id"], act=act)
            except comped_plans.WriteUnconfirmed:
                raise comped_plans.unconfirmed_answer()
            except comped_plans.PointerMoved:
                # The barn's plan or this record changed between the checks and the write (a checkout landed, the
                # plan moved to the barn its holder created, or the record was ended and given another plan): nothing
                # was pointed or written; refused, not uncertain.
                act.outcome_override, act.status_override = "refused", 409
                act.note(reason_code="comp_pointer_moved")
                return JSONResponse(status_code=409, content={"detail": {
                    "code": "comp_pointer_moved",
                    "message": "This workspace's plan changed while the comp was being granted; check it and try again."}})
            act.note(plan_tier_code=tier, barn_id=target["barn_id"])
        return {"ok": True, "comp": _comp_view(row), "action": entry, **act.summary()}

    @router.post("/admin/billing/comps/{subscription_id}/end")
    async def end_comp(subscription_id: str, body: CompEndBody, request: Request, user=Depends(get_current_user)):
        """End a comped plan: the row is cancelled and the workspace drops to free if it still points at it."""
        _require_comp_authority(user)
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        row = await db.subscriptions.find_one({"id": subscription_id, "billing_provider": comped_plans.PROVIDER}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Comped plan not found")
        if row.get("status") != "active":
            return {"ok": True, "noop": True, "comp": _comp_view(row)}
        now = _now_iso()
        async with audit.required_action(
            action="admin.billing.comp.end", user=user, request=request, resource_type="subscription",
            resource_id=subscription_id,
            metadata={"plan_tier_code": row.get("plan_tier_code"), "barn_id": row.get("barn_id"), "reason": body.reason},
        ) as act:
            act.effect_started()
            entry = {
                "id": f"billing_action_{uuid.uuid4().hex[:12]}", "action": "comp.end", "tier": "platform",
                "subscription_id": subscription_id, "barn_id": row.get("barn_id"), "plan_tier_code": row.get("plan_tier_code"),
                "reason": body.reason, "audit_action_id": act.action_id,
                "performed_by": user.get("id"), "performed_by_platform_role": user.get("platform_role"), "created_at": now,
            }

            async def end_and_record(session):
                # One transaction (PR D): the cancel, the release, the account records and the ledger row, or none.
                # Only the plan that was read is ended: a new grant on the same record (its id is the workspace's)
                # landed meanwhile keeps its plan and its pointer.
                ended = await comped_plans.apply_end(db, row=row, admin=user, reason=body.reason, now=now,
                                                     only_if_unchanged=True, session=session)
                if ended is not None:
                    await db.billing_actions.insert_one(dict(entry), session=session)
                return ended

            try:
                ended = await comped_plans.run_recorded(db, end_and_record, ledger_id=entry["id"], act=act,
                                                        wrote_nothing=lambda result: result is None)
            except comped_plans.WriteUnconfirmed:
                raise comped_plans.unconfirmed_answer()
            if ended is None:
                # As the free period's end (slice 1): ended, moved, or ended and followed by another plan, between the
                # read and the write: nothing was written. Read again, an ended comp is answered noop.
                act.outcome_override, act.status_override = "refused", 409
                act.note(reason_code="comp_changed")
                return JSONResponse(status_code=409, content={"detail": {
                    "code": "comp_changed",
                    "message": "This comp changed while it was being ended; read it again and retry."}})
        return {"ok": True, "comp": _comp_view(ended), "action": entry, **act.summary()}

    # ---- a free period: a comp with an end (core/free_periods.py), behind FINANCE_FEATURES=free_period -------------
    # Each route checks the switch first, so while it is off every caller gets the same 404 (the lead, accepting
    # #1981); then its authority and (a write) the step-up. The switch decides only whether the routes exist; the gate
    # reads a row's end whatever it says.

    _FREE_PERIOD_ACTIONS = ("free_period.grant", "free_period.extend", "free_period.shorten", "free_period.reopen",
                            "free_period.end", "free_period.set_up", "free_period.set_up_link")
    # POST /comps/{id}/end ends any comp row, a free period's included, and records comp.end: its history shows it.
    _FREE_PERIOD_HISTORY = _FREE_PERIOD_ACTIONS + ("comp.end",)
    _FREE_PERIOD_HISTORY_SHOWN = 500

    def _free_period_switch() -> None:
        if not finance_features.enabled(finance_features.FREE_PERIOD):
            raise HTTPException(404, "Not found")

    def _refuse(status: int, code: str, message: str) -> None:
        raise HTTPException(status, {"code": code, "message": message})

    def _free_period_view(row: Dict[str, Any], at: datetime) -> Dict[str, Any]:
        view = {k: row.get(k) for k in ("id", "barn_id", "owner_user_id", "plan_tier_code", "status")}
        view.update({"ends_at": row.get(free_periods.FIELD), "state": free_periods.state(row, at)})
        view.update({k: row.get(k) for k in ("comped_by", "comped_at", "comp_reason", "canceled_at", "comp_ended_by",
                                             "comp_end_reason")})
        return view

    _COVERAGE_UNREAD = object()

    async def _free_period_answer(row: Dict[str, Any], at: datetime, covers: Any = _COVERAGE_UNREAD) -> Dict[str, Any]:
        """The view, and whether the payment gate covers the workspace (slice 1b, the lead, 15 Dec 2026): a workspace
        it does not cover, or one money was once collected for, is not made read-only when its free period ends, so the
        admin is told nothing will change. ``covers`` is given when the list has read it for its whole page."""
        from core import paywall_gate
        view = _free_period_view(row, at)
        if covers is _COVERAGE_UNREAD:
            try:
                covers = await paywall_gate.workspace_covered(db, row.get("barn_id"), row.get("owner_user_id"))
            except Exception:
                # The read can follow a change already made (a grant, a new end, an end): a failed read must not answer
                # 500 for it (the retry would be refused as a free period that exists). Unknown, and logged.
                logger.exception("free period %s: whether the payment gate covers it could not be read", row.get("id"))
                covers = None
        view.update({"payment_gate_covers": covers,
                     "payment_gate_note": paywall_gate.NOT_COVERED_NOTE if covers is False else None})
        return view

    async def _free_period_answers(rows: Sequence[Dict[str, Any]], at: datetime) -> list:
        """The list's page: the coverage of all its rows read together (paywall_gate.workspaces_covered), each row's by
        its own workspace and holder, so the list answers as one free period's read does."""
        from core import paywall_gate
        items = [paywall_gate.coverage_item(r.get("barn_id"), r.get("owner_user_id")) for r in rows]
        try:
            covered = await paywall_gate.workspaces_covered(db, items)
        except Exception:
            logger.exception("free periods: whether the payment gate covers them could not be read")
            covered = {}
        return [await _free_period_answer(r, at, covered.get(item)) for r, item in zip(rows, items)]

    def _checked_end(text: str, at: datetime) -> datetime:
        """The end a request asks for: an instant after ``at``, and at most 36 months after it."""
        end = free_periods.parse_end(text)
        if end is None:
            _refuse(422, "free_period_ends_at",
                    "The end is an instant: a date, a time and a zone, such as 2027-03-01T17:00:00Z.")
        if end <= at:
            _refuse(422, "free_period_end_not_future", "The end must be after now.")
        latest = free_periods.latest_end(at)
        if end > latest:
            _refuse(422, "free_period_end_too_far",
                    f"The end can be at most 36 months from now: {free_periods.stored(latest)} at the latest. "
                    "Check the year.")
        return end

    async def _free_period_target(tier: str, user_id: Optional[str], barn_id: Optional[str]) -> Dict[str, Any]:
        """Where the plan goes, read only (as comped_plans.workspace_for answers it). A trainer plan goes on the
        trainer's own workspace; a barn plan on the named barn, or, given ``user_id``, on the workspace of a barn owner
        with no barn yet, where their own checkout would bill it and from where core/barn_plan.py moves it to the barn
        they create."""
        if tier not in free_periods.BARN_PLANS or not user_id:
            target = await comped_plans.workspace_for(db, tier=tier, user_id=user_id, barn_id=barn_id)
            from core.billing_workspace import is_personal_row
            if tier in free_periods.BARN_PLANS and is_personal_row({"id": target["barn_id"], **(target["barn"] or {})}):
                # A person's own account takes a barn plan only by user_id, under the rules below.
                _refuse(422, "free_period_target",
                        "barn_id names a person's own account, not a barn. A barn plan goes to a person only by "
                        "user_id, while they are a barn owner with no barn yet.")
            from core.paywall_gate import ROLE_PLANS, checkout_refuses_tier
            role = ((target.get("person") or {}).get("role") or "").strip().lower()
            if tier in free_periods.TRAINER_PLANS and target.get("person") and tier not in ROLE_PLANS.get(role, ()):
                # The lead, accepting #1981: a free period is for a facility or a trainer of any type, so a trainer
                # plan goes only to a trainer, by the paywall gate's own families (paywall_gate.ROLE_PLANS), whether
                # or not PAYWALL_GATE_ROLES names the role.
                _refuse(422, "free_period_target",
                        f"A trainer plan goes to a trainer's own account. This account's role is {role or 'not set'}, "
                        "so it is not given one.")
            if target.get("person") and checkout_refuses_tier(target["person"], tier):
                # As Checkout refuses it: an account the paywall gate covers is sold only its own family's plans, and
                # any paid plan in force counts as paid there. The lead's second condition, kept as a backstop: today
                # a trainer's own Checkout always sells a trainer plan, so the role check above decides first.
                _refuse(422, "free_period_target",
                        "A trainer plan goes to an account whose own Checkout would sell it. The paywall gate covers "
                        "this account on its own family's plans, so a trainer plan would count as paid for it.")
            return target
        from core.billing_access import is_minor_account
        from core.billing_workspace import personal_workspace_id
        if barn_id:
            _refuse(422, "comp_target", "A barn plan names barn_id, or user_id for a barn owner with no barn yet; "
                                        "not both.")
        person = await db.users.find_one({"id": user_id}, {"_id": 0, "password_hash": 0})
        if not person:
            _refuse(404, "comp_target_missing", "User not found.")
        if is_minor_account(person):
            _refuse(422, "comp_target_minor", "A plan is never comped to a minor's account.")
        workspace = personal_workspace_id(person)
        if ((person.get("role") or "").strip().lower() != "barn_owner" or person.get("workspace") != "private"
                or person.get("barn_id") != workspace):
            _refuse(422, "free_period_target",
                    "A barn plan goes to a person only while they are a barn owner with no barn yet, in their own "
                    "workspace. For a barn, give its barn_id.")
        barn = await db.barns.find_one({"id": workspace}, {"_id": 0})
        return {"barn_id": workspace, "barn": barn, "person": person, "owner_user_id": person["id"]}

    async def _free_period_row(subscription_id: str) -> Dict[str, Any]:
        row = await db.subscriptions.find_one(
            {"id": subscription_id, "billing_provider": comped_plans.PROVIDER, free_periods.FIELD: {"$ne": None}},
            {"_id": 0})
        if not row:
            _refuse(404, "free_period_not_found", "Free period not found.")
        return row

    def _paid_refusal(paid: Dict[str, Any]) -> None:
        _refuse(409, "comp_would_replace_paid_plan",
                f"This workspace pays for {paid.get('plan_tier_code')} through {manage_through_for(paid)} "
                f"(status {paid.get('status')}); a free period never replaces a plan someone pays for.")

    def _ledger(action: str, row: Dict[str, Any], *, previous: Optional[str], ends_at: Optional[str], reason: str,
                act, user: Dict[str, Any], now: str) -> Dict[str, Any]:
        return {
            "id": f"billing_action_{uuid.uuid4().hex[:12]}", "action": action, "tier": "platform",
            "subscription_id": row["id"], "barn_id": row.get("barn_id"), "owner_user_id": row.get("owner_user_id"),
            "plan_tier_code": row.get("plan_tier_code"), "previous_ends_at": previous, "ends_at": ends_at,
            "reason": reason, "audit_action_id": act.action_id,
            "performed_by": user.get("id"), "performed_by_platform_role": user.get("platform_role"), "created_at": now,
        }

    @router.post("/admin/billing/free-periods")
    async def grant_free_period(body: FreePeriodGrantBody, request: Request, user=Depends(get_current_user)):
        """Give a workspace a barn plan or a trainer plan free of charge until an instant (core/free_periods.py).
        Never over a plan someone pays for, an open-ended comp, or a free period not ended. Behind
        FINANCE_FEATURES=free_period."""
        _free_period_switch()
        _require_comp_authority(user)
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        at = free_periods.now()
        tier = body.plan_tier_code.strip().lower()
        if tier not in free_periods.PLANS:
            _refuse(422, "free_period_plan",
                    "A free period is a barn plan (" + ", ".join(sorted(free_periods.BARN_PLANS)) + ") or a trainer "
                    "plan (" + ", ".join(sorted(free_periods.TRAINER_PLANS)) + ").")
        end = _checked_end(body.ends_at, at)
        target = await _free_period_target(tier, body.user_id, body.barn_id)
        paid = await comped_plans.current_paid_source(db, target["barn_id"], target["barn"], tier=tier)
        if paid:
            _paid_refusal(paid)
        current = await db.subscriptions.find_one({"id": comped_plans.comp_id(target["barn_id"])}, {"_id": 0})
        if current and current.get("barn_id") != target["barn_id"]:
            # As grant_comp: a row under this account's id filed on another account is never written back here.
            _refuse(409, "comp_record_on_another_account",
                    "The comp record under this workspace's id is filed on another account, so a free period cannot "
                    "be given here without taking that account's plan. Nothing was changed. Report this to "
                    "engineering with the workspace's id.")
        if current and current.get("status") == "active":
            if (free_periods.is_free_period(current) and current.get("plan_tier_code") == tier
                    and current.get(free_periods.FIELD) == free_periods.stored(end)
                    and (target["barn"] or {}).get("subscription_id") == current["id"]):
                # The same free period, given: a grant whose answer was lost, sent again, is answered so, as the comp
                # grant answers the same plan (the independent review of PR D).
                return {"ok": True, "noop": True, "free_period": await _free_period_answer(current, at)}
            if free_periods.is_free_period(current):
                _refuse(409, "free_period_exists",
                        f"This workspace already has a free period, ending {current.get(free_periods.FIELD)}. Move "
                        f"its end with POST /api/admin/billing/free-periods/{current['id']}/end-date, or end it with "
                        f"POST /api/admin/billing/free-periods/{current['id']}/end and give a new one.")
            _refuse(409, "free_period_would_replace_comp",
                    f"This workspace has an open-ended comp ({current.get('plan_tier_code')}). End the comp first, "
                    f"with POST /api/admin/billing/comps/{current['id']}/end, then give the free period.")
        now = _now_iso()
        ends_at = free_periods.stored(end)
        row = comped_plans.comp_row(barn_id=target["barn_id"], owner_user_id=target["owner_user_id"], tier=tier,
                                    snapshot=await comped_plans._plan_snapshot(db, tier), admin=user,
                                    reason=body.reason, now=now)
        row.update({free_periods.FIELD: ends_at, "current_period_end": ends_at})
        if current and not free_periods.is_free_period(current):
            # An open-ended comp on this record, ended: it counts as money once collected (R6), and this free period
            # keeps that for this account (core/free_periods.OPEN_ENDED_COMP). A later free period keeps it too:
            # nothing unsets it.
            row[free_periods.OPEN_ENDED_COMP] = free_periods.open_ended_comp(
                target["barn_id"], current.get("comped_at") or current.get("created_at") or now)
        async with audit.required_action(
            action="admin.billing.free_period.grant", user=user, request=request, resource_type="subscription",
            resource_id=row["id"],
            metadata={"plan_tier_code": tier, "barn_id": target["barn_id"], "owner_user_id": target["owner_user_id"],
                      "ends_at": ends_at, "reason": body.reason},
        ) as act:
            act.effect_started()  # R-420-02: the writes below are the effect
            entry = _ledger("free_period.grant", row, previous=None, ends_at=ends_at, reason=body.reason, act=act,
                            user=user, now=now)

            async def grant_and_record(session):
                # One transaction (PR D): the row, the pointer, the account records and the ledger row, or none.
                await comped_plans.apply_grant(db, target=target, row=row, session=session, expected=current)
                await db.billing_actions.insert_one(dict(entry), session=session)

            try:
                await comped_plans.run_recorded(db, grant_and_record, ledger_id=entry["id"], act=act)
            except comped_plans.WriteUnconfirmed:
                raise comped_plans.unconfirmed_answer()
            except comped_plans.PointerMoved:
                act.outcome_override, act.status_override = "refused", 409
                act.note(reason_code="comp_pointer_moved")
                return JSONResponse(status_code=409, content={"detail": {
                    "code": "comp_pointer_moved",
                    "message": "This workspace's plan changed while the free period was being given; check it and "
                               "try again."}})
            act.note(plan_tier_code=tier, barn_id=target["barn_id"], ends_at=ends_at)
        return {"ok": True, "free_period": await _free_period_answer(row, at), "action": entry, **act.summary()}

    class _AddressTaken(Exception):
        """Raised inside the set-up's transaction: an account with the address was made meanwhile."""

    def _address_taken() -> None:
        _refuse(409, "free_period_set_up_account_exists",
                "An account already uses this address. Give it a free period with POST "
                "/api/admin/billing/free-periods instead.")

    @router.post("/admin/billing/free-periods/set-up")
    async def set_up_free_period(body: FreePeriodSetUpBody, request: Request, user=Depends(get_current_user)):
        """Set up an account with a free period (free-period slice 2; the design on #1928 and the lead's answers):
        a facility as a barn owner on a barn plan, a trainer on a trainer plan, with no usable password, recorded as
        a sign-up the paywall gate reads (``signup_source: "admin_setup"``). The free period goes on the account's own
        workspace, and a link to set its password is mailed to it (core/admin_setup.py). Behind
        FINANCE_FEATURES=free_period."""
        _free_period_switch()
        _require_comp_authority(user)
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        from core import admin_setup, outbound_invites
        from core.barn_joining import signup_workspace_fields
        from core.entitlements import plan_by_code
        at = free_periods.now()
        tier = body.plan_tier_code.strip().lower()
        if tier not in free_periods.PLANS:
            _refuse(422, "free_period_plan",
                    "A free period is a barn plan (" + ", ".join(sorted(free_periods.BARN_PLANS)) + ") or a trainer "
                    "plan (" + ", ".join(sorted(free_periods.TRAINER_PLANS)) + ").")
        family = free_periods.BARN_PLANS if body.kind == "facility" else free_periods.TRAINER_PLANS
        if tier not in family:
            _refuse(422, "free_period_set_up_plan",
                    f"A {body.kind} is set up on a {'barn' if body.kind == 'facility' else 'trainer'} plan ("
                    + ", ".join(sorted(family)) + ").")
        end = _checked_end(body.ends_at, at)
        email = body.email.strip().lower()
        if await db.users.find_one({"email": email}, {"_id": 0, "id": 1}):
            _address_taken()
        now = _now_iso()
        person = {
            "id": str(uuid.uuid4()), "email": email, "full_name": body.full_name.strip(),
            "role": "barn_owner" if body.kind == "facility" else "trainer", "role_status": "active",
            # No usable password: the hash itself says so (core/admin_setup.py).
            "password_hash": admin_setup.marker_hash(), "email_verified": False,
            "membership_tier": tier, "subscription_plan_code": tier,
            "subscription_customer_type": body.kind, "subscription_status": "pending_payment",
            "trial_used": False, "signup_source": admin_setup.SIGNUP_SOURCE, "created_at": now,
            "set_up_by": user.get("id"),
        }
        person.update(signup_workspace_fields(person))   # its own workspace, as sign-up gives
        target = {"barn_id": person["barn_id"], "barn": None, "person": {k: v for k, v in person.items()
                                                                          if k != "password_hash"},
                  "owner_user_id": person["id"]}
        ends_at = free_periods.stored(end)
        row = comped_plans.comp_row(barn_id=target["barn_id"], owner_user_id=person["id"], tier=tier,
                                    snapshot=await comped_plans._plan_snapshot(db, tier), admin=user,
                                    reason=body.reason, now=now)
        row.update({free_periods.FIELD: ends_at, "current_period_end": ends_at})
        await admin_setup.ensure_address_keys(db)
        # Before anything is written, and after every read that can fail, so the budget's claim is given back in the
        # finally below: a refused send writes and sends nothing (the lead, point 6).
        claim = await outbound_invites.spend(db, actor=user, barn_id=None, address=email,
                                             kind=admin_setup.INVITE_KIND)
        link_sent = False
        try:
            async with audit.required_action(
                action="admin.billing.free_period.set_up", user=user, request=request, resource_type="subscription",
                resource_id=row["id"],
                metadata={"plan_tier_code": tier, "kind": body.kind, "barn_id": target["barn_id"],
                          "owner_user_id": person["id"], "ends_at": ends_at, "reason": body.reason},
            ) as act:
                act.effect_started()  # R-420-02: the writes below are the effect
                entry = _ledger("free_period.set_up", row, previous=None, ends_at=ends_at, reason=body.reason,
                                act=act, user=user, now=now)

                async def set_up_and_record(session):
                    # One transaction: the account, its free period, the account records and the ledger row, or none.
                    # The address's key first: a set-up for it at the same moment conflicts here and is tried again,
                    # and then finds this account.
                    try:
                        await admin_setup.claim_address(db, email, person["id"], now, session=session)
                    except DuplicateKeyError:
                        raise _AddressTaken() from None
                    if await db.users.find_one({"email": email}, {"_id": 1}, session=session):
                        raise _AddressTaken()
                    await db.users.insert_one(dict(person), session=session)
                    await comped_plans.apply_grant(db, target=target, row=row, session=session, expected=None)
                    await db.billing_actions.insert_one(dict(entry), session=session)

                try:
                    await comped_plans.run_recorded(db, set_up_and_record, ledger_id=entry["id"], act=act)
                except comped_plans.WriteUnconfirmed:
                    raise comped_plans.unconfirmed_answer()
                except _AddressTaken:
                    act.outcome_override, act.status_override = "refused", 409
                    act.note(reason_code="free_period_set_up_account_exists")
                    _address_taken()
                except comped_plans.PointerMoved:
                    act.outcome_override, act.status_override = "refused", 409
                    act.note(reason_code="comp_pointer_moved")
                    return JSONResponse(status_code=409, content={"detail": {
                        "code": "comp_pointer_moved",
                        "message": "The new account's workspace changed while it was being set up; check it and "
                                   "try again."}})
                link_sent = await admin_setup.send_link(
                    db, person, plan_name=plan_by_code(tier)["name"], ends_at=end) is not None
                act.note(plan_tier_code=tier, owner_user_id=person["id"], ends_at=ends_at, link_sent=link_sent)
        finally:
            if not link_sent:
                await outbound_invites.release(db, claim)   # nothing was mailed: a failure never counts
        return {"ok": True, "free_period": await _free_period_answer(row, at),
                "account": {"id": person["id"], "email": email, "link_sent": link_sent},
                "action": entry, **act.summary()}

    @router.post("/admin/billing/free-periods/{subscription_id}/set-up-link")
    async def send_set_up_link_again(subscription_id: str, request: Request, user=Depends(get_current_user)):
        """Mail a new set-password link to a free period's holder that was set up here and has not set a password
        (core/admin_setup.link_pending), while the free period is in force. The older link stops working. Once a
        password is set, 409: the sign-in page's "Forgot your password?" serves them as anyone. Behind
        FINANCE_FEATURES=free_period."""
        _free_period_switch()
        _require_comp_authority(user)
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        from core import admin_setup, outbound_invites
        from core.entitlements import plan_by_code
        row = await _free_period_row(subscription_id)
        person = await db.users.find_one({"id": row.get("owner_user_id")}, {"_id": 0}) if row.get(
            "owner_user_id") else None
        if not admin_setup.link_pending(person):
            _refuse(409, "free_period_set_up_link_not_needed",
                    "No set-up link is needed: this free period's holder was not set up here, or has already set a "
                    "password. They can choose \"Forgot your password?\" on the sign-in page.")
        # The email says the plan is free until this free period's end, so it is sent only while that is so: not once
        # the free period was ended, or its end has passed.
        end = free_periods.parse_end(row.get(free_periods.FIELD))
        if row.get("status") != "active" or end is None or end <= free_periods.now():
            _refuse(409, "free_period_set_up_link_not_in_force",
                    "This free period is not in force, and the set-up email names its end, so no link is sent. The "
                    "holder can choose \"Forgot your password?\" on the sign-in page.")
        now = _now_iso()
        claim = await outbound_invites.spend(db, actor=user, barn_id=None, address=person["email"],
                                             kind=admin_setup.INVITE_KIND)
        link_sent, entry = False, None
        try:
            async with audit.required_action(
                action="admin.billing.free_period.set_up_link", user=user, request=request,
                resource_type="subscription", resource_id=row["id"],
                metadata={"owner_user_id": person["id"], "barn_id": row.get("barn_id")},
            ) as act:
                act.effect_started()
                older = await admin_setup.unused_links(db, person["id"])   # read before this send issues its own
                kept = await admin_setup.send_link(db, person, plan_name=plan_by_code(row["plan_tier_code"])[
                    "name"], ends_at=end)
                link_sent = kept is not None
                act.note(owner_user_id=person["id"], link_sent=link_sent)
                if link_sent:
                    # Only now that a new link went out does the older one stop working, and is the step recorded.
                    await admin_setup.void_links(db, person["id"], tokens=older)
                    entry = _ledger("free_period.set_up_link", row, previous=row.get(free_periods.FIELD),
                                    ends_at=row.get(free_periods.FIELD), reason="Set-up link sent again", act=act,
                                    user=user, now=now)
                    await db.billing_actions.insert_one(dict(entry))
                else:
                    act.outcome_override = "failed"   # nothing reached the holder; the older link still works
        finally:
            if not link_sent:
                await outbound_invites.release(db, claim)
        return {"ok": True, "account": {"id": person["id"], "email": person["email"], "link_sent": link_sent},
                "action": entry, **act.summary()}

    @router.post("/admin/billing/free-periods/{subscription_id}/end-date")
    async def move_free_period_end(subscription_id: str, body: FreePeriodEndDateBody, request: Request,
                                   user=Depends(get_current_user)):
        """Move a free period's end: later (extend), sooner (shorten), or, once its end has passed, to a new end
        (reopen). One ended with /end is not reopened. Behind FINANCE_FEATURES=free_period."""
        _free_period_switch()
        _require_comp_authority(user)
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        at = free_periods.now()
        row = await _free_period_row(subscription_id)
        if row.get("status") != "active":
            _refuse(409, "free_period_ended",
                    f"This free period was ended ({row.get('canceled_at')}) and is not reopened. Give a new one with "
                    "POST /api/admin/billing/free-periods.")
        end = _checked_end(body.ends_at, at)
        previous, ends_at = row[free_periods.FIELD], free_periods.stored(end)
        if ends_at == previous:
            return {"ok": True, "noop": True, "free_period": await _free_period_answer(row, at)}
        old_end = free_periods.parse_end(previous)
        change = "reopen" if old_end is None or old_end <= at else "extend" if end > old_end else "shorten"
        not_the_workspaces_plan = ("This workspace's plan is no longer this free period, so its end is not moved. End "
                                   f"it with POST /api/admin/billing/free-periods/{row['id']}/end and give a new one.")
        if change != "shorten":
            barn = await db.barns.find_one({"id": row.get("barn_id")}, {"_id": 0})
            paid = await comped_plans.current_paid_source(db, row.get("barn_id"), barn,
                                                          tier=row.get("plan_tier_code"))
            if paid:
                _paid_refusal(paid)
            if (barn or {}).get("subscription_id") != row["id"]:
                _refuse(409, "free_period_not_the_workspaces_plan", not_the_workspaces_plan)
        now = _now_iso()
        async with audit.required_action(
            action=f"admin.billing.free_period.{change}", user=user, request=request, resource_type="subscription",
            resource_id=subscription_id,
            metadata={"plan_tier_code": row.get("plan_tier_code"), "barn_id": row.get("barn_id"),
                      "previous_ends_at": previous, "ends_at": ends_at, "reason": body.reason},
        ) as act:
            act.effect_started()
            updated = {**row, free_periods.FIELD: ends_at, "current_period_end": ends_at, "updated_at": now,
                       "last_event_at": now}
            entry = _ledger(f"free_period.{change}", row, previous=previous, ends_at=ends_at, reason=body.reason,
                            act=act, user=user, now=now)

            async def move_and_record(session):
                # One transaction (PR D): the new end, the account records and the ledger row, or none.
                from core.subscription_records import sync_account_subscription_records
                moved = await db.subscriptions.update_one(
                    {"id": row["id"], "billing_provider": comped_plans.PROVIDER, "status": "active",
                     "comped_at": row.get("comped_at"), free_periods.FIELD: previous},
                    {"$set": {free_periods.FIELD: ends_at, "current_period_end": ends_at, "updated_at": now,
                              "last_event_at": now}}, session=session)
                if not moved.matched_count:
                    return False
                if change != "shorten":
                    # The check above, kept in the transaction: the workspace's pointer is written only while it names
                    # this free period, so a checkout that re-points it meanwhile conflicts with the move (the second
                    # independent review of PR D: a read alone does not conflict).
                    held = await db.barns.update_one({"id": row.get("barn_id"), "subscription_id": row["id"]},
                                                     {"$set": {"subscription_updated_at": now}}, session=session)
                    if not held.matched_count:
                        raise comped_plans.PointerMoved(row["id"])
                await sync_account_subscription_records(db, updated, session=session)
                await db.billing_actions.insert_one(dict(entry), session=session)
                return True

            try:
                moved = await comped_plans.run_recorded(db, move_and_record, ledger_id=entry["id"], act=act,
                                                        wrote_nothing=lambda result: result is False)
            except comped_plans.WriteUnconfirmed:
                raise comped_plans.unconfirmed_answer()
            except comped_plans.PointerMoved:
                act.outcome_override, act.status_override = "refused", 409
                act.note(reason_code="free_period_not_the_workspaces_plan")
                return JSONResponse(status_code=409, content={"detail": {
                    "code": "free_period_not_the_workspaces_plan", "message": not_the_workspaces_plan}})
            if not moved:
                # Ended, its end moved, or ended and followed by another free period on the same record, between
                # the read and the write: nothing was written.
                act.outcome_override, act.status_override = "refused", 409
                act.note(reason_code="free_period_changed")
                return JSONResponse(status_code=409, content={"detail": {
                    "code": "free_period_changed",
                    "message": "This free period changed while its end was being moved; read it again and retry."}})
            act.note(change=change, ends_at=ends_at)
        return {"ok": True, "change": change, "free_period": await _free_period_answer(updated, at), "action": entry,
                **act.summary()}

    @router.post("/admin/billing/free-periods/{subscription_id}/end")
    async def end_free_period(subscription_id: str, body: CompEndBody, request: Request,
                              user=Depends(get_current_user)):
        """End a free period now, as a comp is ended: the row is cancelled and the workspace drops to free if it still
        points at it. Behind FINANCE_FEATURES=free_period."""
        _free_period_switch()
        _require_comp_authority(user)
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        at = free_periods.now()
        row = await _free_period_row(subscription_id)
        if row.get("status") != "active":
            return {"ok": True, "noop": True, "free_period": await _free_period_answer(row, at)}
        now = _now_iso()
        async with audit.required_action(
            action="admin.billing.free_period.end", user=user, request=request, resource_type="subscription",
            resource_id=subscription_id,
            metadata={"plan_tier_code": row.get("plan_tier_code"), "barn_id": row.get("barn_id"),
                      "ends_at": row.get(free_periods.FIELD), "reason": body.reason},
        ) as act:
            act.effect_started()
            entry = _ledger("free_period.end", row, previous=row.get(free_periods.FIELD),
                            ends_at=row.get(free_periods.FIELD), reason=body.reason, act=act, user=user, now=now)

            async def end_and_record(session):
                # One transaction (PR D): the cancel, the release, the account records and the ledger row, or none.
                ended = await comped_plans.apply_end(db, row=row, admin=user, reason=body.reason, now=now,
                                                     only_if_unchanged=True, session=session)
                if ended is not None:
                    await db.billing_actions.insert_one(dict(entry), session=session)
                return ended

            try:
                ended = await comped_plans.run_recorded(db, end_and_record, ledger_id=entry["id"], act=act,
                                                        wrote_nothing=lambda result: result is None)
            except comped_plans.WriteUnconfirmed:
                raise comped_plans.unconfirmed_answer()
            if ended is None:
                # Ended, moved to its holder's new barn under a new id, or ended and followed by another plan on
                # the same record, between the read and the write: nothing was written.
                act.outcome_override, act.status_override = "refused", 409
                act.note(reason_code="free_period_changed")
                return JSONResponse(status_code=409, content={"detail": {
                    "code": "free_period_changed",
                    "message": "This free period changed while it was being ended; read it again and retry."}})
        return {"ok": True, "free_period": await _free_period_answer(ended, at), "action": entry, **act.summary()}

    @router.get("/admin/billing/free-periods/{subscription_id}")
    async def read_free_period(subscription_id: str, user=Depends(get_current_user)):
        """One free period and its history, oldest first: what was given, each move of its end, and its end. A free
        period that moved to the barn its holder created keeps the history it had under its old id. The history starts
        at its own grant: an earlier comp's or free period's on the same record is not in it."""
        _free_period_switch()
        _require_billing_read(user, "GET /api/admin/billing/free-periods/{subscription_id}")  # FF-42-R001 H1
        at = free_periods.now()
        row = await _free_period_row(subscription_id)
        mine = [{"subscription_id": row["id"]}]
        if row.get("moved_from_row_id") and row.get("moved_at"):
            # Its old id may be given to another comp on that account after the move: only what came before it.
            mine.append({"subscription_id": row["moved_from_row_id"], "created_at": {"$lte": row["moved_at"]}})
        query: Dict[str, Any] = {"action": {"$in": list(_FREE_PERIOD_HISTORY)}, "$or": mine}
        if row.get("comped_at"):
            query["created_at"] = {"$gte": row["comped_at"]}   # its grant's own row is written at comped_at
        # The first 500, and whether that is all of it: one more is read to tell (CodeRabbit on #1981; its end, the
        # last action, could otherwise be the one left out without a word).
        history = await db.billing_actions.find(query, {"_id": 0}).sort(
            [("created_at", 1), ("_id", 1)]).to_list(_FREE_PERIOD_HISTORY_SHOWN + 1)
        from core import admin_setup
        holder = await db.users.find_one(
            {"id": row["owner_user_id"]}, {"_id": 0, "signup_source": 1, "password_hash": 1, "account_status": 1,
                                           "deleted_at": 1, "disabled": 1}) if row.get("owner_user_id") else None
        return {"free_period": await _free_period_answer(row, at), "history": history[:_FREE_PERIOD_HISTORY_SHOWN],
                "history_complete": len(history) <= _FREE_PERIOD_HISTORY_SHOWN,
                # Whether its holder was set up here and has still to set a password: the screen offers the link
                # again only then (only the answer is sent, never the hash).
                "set_up_link_pending": admin_setup.link_pending(holder)}

    @router.get("/admin/billing/free-periods")
    async def list_free_periods(state: Optional[str] = None, cursor: Optional[str] = None,
                                limit: int = Query(50, ge=1, le=200), user=Depends(get_current_user)):
        """Free periods, newest end first, ``limit`` at a time; ``next_cursor`` names where the next page starts (an
        end and an id). ``state`` keeps those in force (active, end still ahead) or those ended (ended with /end, or
        the end reached)."""
        _free_period_switch()
        _require_billing_read(user, "GET /api/admin/billing/free-periods")  # FF-42-R001 H1
        if state not in (None, free_periods.IN_FORCE, free_periods.ENDED):
            _refuse(422, "free_period_state", "state is in_force or ended.")
        instant = free_periods.now()
        at = free_periods.stored(instant)
        # Only ends of the shape the routes store (free_periods.stored): they compare and sort as text in time order,
        # which the filter and the cursor rely on. A row changed outside the routes is left out (CodeRabbit on #1981);
        # it is still read by its id, as ended, and the gate logs it.
        clauses: list = [{"billing_provider": comped_plans.PROVIDER,
                          free_periods.FIELD: {"$regex": free_periods.STORED_SHAPE}}]
        if state == free_periods.IN_FORCE:
            clauses.append({"status": "active", free_periods.FIELD: {"$gt": at}})
        elif state == free_periods.ENDED:
            clauses.append({"$or": [{"status": {"$ne": "active"}}, {free_periods.FIELD: {"$lte": at}}]})
        if cursor is not None:
            cursor_end, _, after_id = cursor.partition("|")
            after = free_periods.parse_end(cursor_end)
            if not after_id or after is None:
                _refuse(422, "free_period_cursor", "cursor is the next_cursor of the page before.")
            after_end = free_periods.stored(after)   # compared as stored ends compare: as text, in time order
            clauses.append({"$or": [{free_periods.FIELD: {"$lt": after_end}},
                                    {free_periods.FIELD: after_end, "id": {"$lt": after_id}}]})
        rows = await db.subscriptions.find({"$and": clauses}, {"_id": 0}).sort(
            [(free_periods.FIELD, -1), ("id", -1)]).limit(limit + 1).to_list(limit + 1)
        page = rows[:limit]
        more = len(rows) > limit
        # The end in the cursor is written with Z, not +00:00: a "+" in a query string not encoded reads as a space.
        last = page[-1][free_periods.FIELD] if more else ""
        last = last[:-len("+00:00")] + "Z" if last.endswith("+00:00") else last
        return {"items": await _free_period_answers(page, instant),
                "next_cursor": f"{last}|{page[-1]['id']}" if more else None}

    return router
