"""routes/membership.py — legacy marketplace membership + Stripe webhook shim.

Public marketplace tier selection and checkout are sunset in favor of the
Phase 15 subscription billing system. The remaining legacy webhook shim uses
the official Stripe SDK so production deploys do not depend on the retired
Emergent-only integration package.

Tiers (USD/month):
  - free            → $0      (no checkout, immediate "free" status)
  - owner_rider     → $15     (horse owners + riders)
  - trainer_provider→ $49     (trainers + service providers)  ★ most popular
  - barn_facility   → $149    (barns / facilities)
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
import stripe

from core.stripe_client import construct_webhook_event
from core.stripe_client import stripe_value as _stripe_value

logger = logging.getLogger(__name__)


LEGACY_CHECKOUT_COMPLETED_EVENT = "checkout.session.completed"
LEGACY_CHECKOUT_EXPIRED_EVENT = "checkout.session.expired"
LEGACY_CHECKOUT_EVENT_TYPES = frozenset(
    {
        LEGACY_CHECKOUT_COMPLETED_EVENT,
        LEGACY_CHECKOUT_EXPIRED_EVENT,
    }
)


# ---------- Server-authoritative tier catalog ----------
# Amounts are FLOATS in USD per the playbook (Stripe rejects ints).
TIERS = {
    "free": {
        "amount": 0.0,
        "label": "Free",
        "blurb": "Create your profile and explore the network.",
    },
    "owner_rider": {
        "amount": 15.0,
        "label": "Horse Owner / Rider",
        "blurb": "For independent owners and riders.",
    },
    "trainer_provider": {
        "amount": 49.0,
        "label": "Trainer / Service Provider",
        "blurb": "For trainers, vets, farriers and equine pros.",
    },
    "barn_facility": {
        "amount": 149.0,
        "label": "Barn / Facility",
        "blurb": "For full barn operations and lesson programs.",
    },
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class CheckoutRequestBody(BaseModel):
    tier: str
    origin_url: str  # frontend window.location.origin for success/cancel URLs


def _normalize_legacy_event_type(value: Any) -> str:
    return str(value or "").strip().lower()


def _bounded_event_type_for_log(event_type: str) -> str:
    return event_type[:128] if event_type else "<missing>"


class _LegacyCheckoutEvent:
    def __init__(self, *, event_type: str, session: Any):
        self.event_type = event_type
        self.session_id = _stripe_value(session, "id")
        self.payment_status = _stripe_value(session, "payment_status")
        self.status = _stripe_value(session, "status")


async def _parse_legacy_checkout_event(request: Request) -> _LegacyCheckoutEvent:
    api_key = os.environ.get("STRIPE_API_KEY")
    if not api_key:
        raise HTTPException(500, "Stripe is not configured on this server.")
    stripe.api_key = api_key
    body = await request.body()
    secret = (os.environ.get("STRIPE_WEBHOOK_SECRET") or "").strip()
    if not secret:
        logger.error(
            "legacy stripe webhook rejected",
            extra={"reason": "webhook_secret_missing"},
        )
        raise HTTPException(500, "Stripe webhook signing is not configured.")
    sig_header = request.headers.get("Stripe-Signature")
    if not sig_header:
        logger.warning(
            "legacy stripe webhook rejected",
            extra={"reason": "signature_header_missing"},
        )
        raise HTTPException(400, "Invalid webhook signature.")
    try:
        # Shared constructor (core/stripe_client.py), the same one every other
        # webhook router uses, so this legacy shim cannot drift from them and
        # its security tests can exercise the failure path.
        event = construct_webhook_event(
            payload=body,
            sig_header=sig_header,
            secret=secret,
            api_key=api_key,
        )
    except Exception as ex:
        logger.warning(
            "legacy stripe webhook rejected",
            extra={
                "reason": "signature_or_payload_invalid",
                "stripe_exception_type": type(ex).__name__,
            },
        )
        raise HTTPException(400, "Invalid webhook signature.") from ex
    data = _stripe_value(event, "data", {}) or {}
    session = _stripe_value(data, "object", {}) or {}
    return _LegacyCheckoutEvent(
        event_type=_stripe_value(event, "type", ""),
        session=session,
    )


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["membership"])

    @router.get("/membership/tiers")
    async def get_tiers():
        """The legacy Phase 14 catalogue, kept for old clients; no screen calls it. Only "free" is still offered:
        sign-up refuses the three paid tiers (422 plan_retired; a public horse owner meets the paywall gate's
        plan_required first, for "free" too) and their checkout is gone (410). Each entry says
        whether it is offered; the others name the current plans' public catalogue, GET /api/billing/plans-public."""
        return [
            {"id": k, "amount": v["amount"], "label": v["label"], "blurb": v["blurb"],
             "offered": k == "free", **({} if k == "free" else {"successor": "/api/billing/plans-public"})}
            for k, v in TIERS.items()
        ]

    @router.post("/membership/checkout")
    async def create_checkout_gone(body: CheckoutRequestBody, request: Request,
                                   user=Depends(get_current_user)):
        """Phase 15.G — Legacy membership checkout is sunset.

        The marketplace-tier `/membership/checkout` flow has been superseded
        by the Phase 15 facility-tier subscription billing system. Calls now
        return HTTP 410 Gone with a clear, non-sensitive pointer to the new
        endpoint. The legacy Stripe one-time-checkout webhook is retained
        until Phase 16 reconciliation; start-trial and cancel are retired as
        well (410).
        """
        raise HTTPException(
            status_code=410,
            detail={
                "code": "membership_checkout_sunset",
                "message": (
                    "/api/membership/checkout is no longer available. "
                    "Use POST /api/subscriptions/checkout with "
                    "{plan_tier_code, billing_cycle, origin_url}."
                ),
                "successor": "/api/subscriptions/checkout",
            },
        )

    @router.get("/membership/checkout/status/{session_id}")
    async def checkout_status_gone(session_id: str, request: Request,
                                   user=Depends(get_current_user)):
        """Phase 15.G — Legacy status polling is sunset alongside the
        legacy create endpoint. Returns HTTP 410 with the same structured
        sunset payload as `/membership/checkout`. New paid flows return
        the user to `/billing/success`, where the Phase 15 webhook
        pipeline finalizes the subscription idempotently — no client
        polling required.
        """
        raise HTTPException(
            status_code=410,
            detail={
                "code": "membership_checkout_status_sunset",
                "message": (
                    "/api/membership/checkout/status/{session_id} is no longer "
                    "available. Paid subscription state is finalized via the "
                    "Phase 15 webhook (POST /api/webhook/stripe-subscriptions) "
                    "and exposed by GET /api/subscriptions/me."
                ),
                "successor": "/api/subscriptions/me",
            },
        )

    @router.post("/membership/cancel")
    async def cancel_membership_gone(user=Depends(get_current_user)):
        """Retired (lead, 13 Nov 2026): answers 410 and writes nothing.

        It set the user row to "cancelled" and "free" and touched nothing at Stripe. It served the Phase 14 legacy
        tiers, whose one-time checkout is gone (410); no screen called it. Every paid plan now lives in
        ``subscriptions`` (Stripe or the app stores), so for a Stripe subscriber it only made the app say "cancelled"
        while Stripe kept charging. Plans are managed from Billing: its "Manage" button opens Stripe's customer
        portal (POST /api/subscriptions/customer-portal, which lets in only the roles it names); a store
        subscription is cancelled in the store.
        """
        raise HTTPException(
            status_code=410,
            detail={
                "code": "membership_cancel_retired",
                "message": (
                    "/api/membership/cancel is no longer available. "
                    "Plans are managed from Billing."
                ),
                "successor": "/api/subscriptions/customer-portal",
            },
        )

    @router.post("/membership/start-trial")
    async def start_trial_gone(user=Depends(get_current_user)):
        """Retired (lead, 12 Nov 2026): answers 410 like /membership/checkout.

        It set ``subscription_status="trialing"`` on the user row with no card and no Stripe, and nothing ever ended
        that trial. The tier it wrote was a legacy one, but every reader prefers ``subscription_plan_code``, so the
        plan the account signed up for read as trialing: a Premium provider sign-up awaiting Checkout became Premium
        (core/provider_entitlements.py), an owner plan read as paid (core/ai_horse_week.py), and a limited trial was
        lifted for good (core/limited_trial.py). No screen called it. Paid plans start through
        /subscriptions/checkout, where Stripe owns the trial. The request body is not read, so every call answers 410.
        """
        raise HTTPException(
            status_code=410,
            detail={
                "code": "membership_start_trial_retired",
                "message": (
                    "/api/membership/start-trial is no longer available. "
                    "Start a plan with POST /api/subscriptions/checkout; "
                    "its trial begins when Stripe Checkout completes."
                ),
                "successor": "/api/subscriptions/checkout",
            },
        )

    @router.post("/webhook/stripe")
    async def stripe_webhook(request: Request):
        """Legacy Stripe webhook receiver — verifies signature via Stripe SDK
        and finalizes payment_transactions + user.subscription_status.

        MVP billing lifecycle (NOT true subscriptions): handles
        checkout.session.completed (→ paid) and checkout.session.expired
        (→ session timed out before payment). Recurring subscription events
        like customer.subscription.updated/deleted are deferred to a future
        phase that would require migrating off one-time Checkout.
        """
        evt = await _parse_legacy_checkout_event(request)
        evt_type = _normalize_legacy_event_type(getattr(evt, "event_type", ""))
        if evt_type not in LEGACY_CHECKOUT_EVENT_TYPES:
            logger.info(
                "legacy stripe webhook event ignored",
                extra={
                    "reason": "unsupported_event_type",
                    "stripe_event_type": _bounded_event_type_for_log(evt_type),
                },
            )
            return {"received": True}

        session_id = evt.session_id
        if not session_id:
            return {"received": True}
        tx = await db.payment_transactions.find_one({"session_id": session_id})
        if not tx:
            return {"received": True}

        payment_status = getattr(evt, "payment_status", None)
        # checkout.session.expired — close the local row without touching user.
        if evt_type == LEGACY_CHECKOUT_EXPIRED_EVENT:
            if tx.get("status") != "expired":
                await db.payment_transactions.update_one(
                    {"session_id": session_id},
                    {"$set": {
                        "status": "expired",
                        "payment_status": payment_status or "expired",
                        "updated_at": _now_iso(),
                    }},
                )
            return {"received": True}

        # checkout.session.completed → mark paid + flip user (idempotent).
        if (
            evt_type == LEGACY_CHECKOUT_COMPLETED_EVENT
            and payment_status == "paid"
            and tx.get("payment_status") != "paid"
        ):
            await db.users.update_one(
                {"id": tx["user_id"]},
                {"$set": {
                    "membership_tier": tx.get("tier"),
                    "subscription_status": "active",
                    "subscription_updated_at": _now_iso(),
                    "trial_expires_at": None,  # paid → trial is irrelevant
                }},
            )
            await db.payment_transactions.update_one(
                {"session_id": session_id},
                {"$set": {
                    "payment_status": "paid",
                    "status": "complete",
                    "updated_at": _now_iso(),
                }},
            )
        return {"received": True}

    return router
