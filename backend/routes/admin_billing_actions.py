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
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core.dunning import STAGE_NONE, sync_dunning_state
from core.permissions import has_platform_role
from core.stripe_client import stripe_client, stripe_key_mode, stripe_live_session_enabled

_LIVE_KEY_MODES = {"restricted_live", "secret_live"}

# FD-OPS-024 says "EquineSync administrators" — the platform tier, not the
# barn-scoped `role` field. `support_admin`/`read_only_auditor` are
# deliberately excluded: neither is a financial authority.
_BILLING_PLATFORM_ROLES = ("super_admin", "platform_admin", "billing_admin")

_VOIDED_STATUSES = {"canceled", "voided"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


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


class RefundBody(BaseModel):
    amount_cents: Optional[int] = Field(
        None, gt=0, description="Partial refund amount; omit for a full refund of the latest payment.")
    reason: str = Field(..., min_length=1, max_length=500)


class CreditBody(BaseModel):
    amount_cents: int = Field(..., gt=0)
    reason: str = Field(..., min_length=1, max_length=500)


class VoidBody(BaseModel):
    reason: str = Field(..., min_length=1, max_length=500)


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
            raise HTTPException(404, "Subscription not found")
        return sub

    async def _latest_succeeded_payment(subscription_id: str) -> Optional[Dict[str, Any]]:
        rows = await db.payments.find(
            {"subscription_id": subscription_id, "status": "succeeded"}, {"_id": 0},
        ).sort([("processed_at", -1)]).to_list(length=1)
        return rows[0] if rows else None

    @router.post("/admin/billing/subscriptions/{subscription_id}/refund")
    async def refund_subscription(subscription_id: str, body: RefundBody,
                                  request: Request, user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        await _load_subscription(subscription_id)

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
    # Dunning engine — manual tick (G1 staged nonpayment policy, core/dunning.py)
    # =========================================================================
    # This codebase has no cron/worker infrastructure yet (the subscription
    # email dispatcher — routes/subscription_emails.py — is manually
    # triggered for the same reason), so stage advancement through the
    # calendar (day 31/45/60) is driven by this endpoint rather than a
    # background job. A Render cron hitting this on a schedule is the
    # intended production wiring; that's a deploy-config change, not a code
    # one, and is out of scope here.
    @router.post("/admin/billing/dunning/tick")
    async def dunning_tick(user=Depends(get_current_user)):
        _require_platform_billing_authority(user)
        cursor = db.subscriptions.find(
            {"$or": [{"status": "past_due"}, {"dunning_stage": {"$exists": True, "$ne": STAGE_NONE}}]},
            {"_id": 0, "stripe_subscription_id": 1, "status": 1},
        )
        subs = await cursor.to_list(length=10_000)
        stats = {"scanned": 0, "advanced": 0}
        transitions = []
        for sub in subs:
            sub_id = sub.get("stripe_subscription_id")
            if not sub_id:
                continue
            stats["scanned"] += 1
            result = await sync_dunning_state(db, subscription_id=sub_id, status=sub.get("status") or "past_due")
            if result["changed"]:
                stats["advanced"] += 1
                transitions.append({"subscription_id": sub_id, **result})
        return {"ok": True, "stats": stats, "transitions": transitions}

    return router
