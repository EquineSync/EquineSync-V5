"""routes/service_provider_payments.py — provider invoicing, collection, and
payout (G1, Stripe Connect).

Founder decision (6 Sep): provider payments move real money through Stripe
Connect — a provider (vet/farrier/service_provider) onboards a Connected
Account, invoices a horse owner for a visit, and gets paid out by Stripe on
that account's own payout schedule. EquineSync is the merchant of record on
the Checkout Session and takes a platform fee via `application_fee_amount`
(the standard Stripe Connect "destination charge" pattern) — Stripe itself
handles the actual transfer and payout timing once the charge succeeds, so
this file never move money to a bank account directly.

Founder decisions D1-D4 (adopted from the formal Provider Payments and
Platform Fee Policy, and the Provider Onboarding, Connected Accounts, and
KYC Policy): commission rate is now set (`platform_fee_cents()` in
core/provider_payments.py — 1.5% standard, $40 cap, tier lookup, see that
module's docstring), Stripe's payout-schedule default is kept as-is (D2 —
left at each Connected Account's own dashboard-configured cadence rather
than forced from code), Stripe remains the 1099-K filer (D3 — no
EquineSync-side tax-reporting surface needed), and Connect account
creation now asks whether the payee is an individual or a business entity
(D4's Legal-Payee Principle) instead of hardcoding "individual".

Still deliberately scoped out of this slice (flagged, not guessed at —
see the KYC policy's richer requirements for what these would need):
practice-level shared Connected Accounts across multiple practitioners in
one legal entity, an Authorized Representative concept, the policy's full
multi-state payout-eligibility model (this codebase still uses the
original 4-value CONNECT_STATUS_* enum), and elevated-verification/
step-up-auth workflows for changing payout banking details. Those are a
real architecture change, not a slice of this one.

Mixed-auth router: the Stripe webhook is anonymous (signature-verified
instead); everything else requires a logged-in provider or horse owner.
Uses the *_optional_auth facility dependency in server.py, same as
routes/subscriptions.py and routes/membership.py, so the webhook is never
blocked by a disabled/restricted facility.
"""
from __future__ import annotations

import logging
import os
import stripe
import uuid
from datetime import datetime, timezone, timedelta, date
from typing import Any, Dict, List, Literal, Optional

from core.finance_editor_commands import stamp_creation, proven_update, assert_source_record
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from core import audit
from core.billing_access import require_not_minor
from core import checkout_settle
from core import platform_authority
from core import privileged_session
from core.logging_config import mark_platform_gated
from core.permissions import has_platform_role
from core import connect_webhook_ledger as ledger
from core import finance_features
from core import platform_service_fee as psf
from core import provider_recurring_invoices as prec
from core import dispute_cases
from core import provider_payer_designation as ppd
from core import service_plan_invoices
from pymongo.errors import DuplicateKeyError
from core import provider_branding as branding
from core.minor_communication import resolve_delivery_recipients
from core.provider_entitlements import require_provider_capability, capability_granted, resolve_provider_entitlements
from mailer import send as mailer_send
from core import provider_kyc as kyc
from core import provider_payouts as payouts
from core import provider_payee as payee_rules
from core.provider_checkout_lookup import METADATA_KEY as DESTINATION_METADATA_KEY  # the lookup's own key (Q35 on #1670)
from core.provider_access import (
    is_provider_user,
    provider_service_provider_ids,
    require_provider_horse_access,
)
from core.provider_payments import (
    CONNECT_STATUS_NOT_STARTED,
    PROVIDER_INVOICE_STATUSES,
    compute_provider_invoice_money,
    platform_fee_cents,
    refundable_cents,
    total_cents,
)
from core.stripe_client import (
    construct_webhook_event,
    construct_webhook_event_any,
    stripe_client,
    stripe_key_mode,
    stripe_live_session_enabled,
)
from core.tenancy import barn_filter, stamp_barn

logger = logging.getLogger("equinesync.provider_payments")

_LIVE_KEY_MODES = {"restricted_live", "secret_live"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _is_production() -> bool:
    return (os.environ.get("ENVIRONMENT") or os.environ.get("ENV") or "").strip().lower() in {
        "production", "prod",
    }


def _require_provider(user: Dict[str, Any]) -> None:
    require_not_minor(user)  # Financial routes only; provider care permissions are unchanged.
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")


def _require_live_provider_payments_guard() -> bool:
    """Same founder-readiness shape as checkout/refund/void/credit/dunning:
    a test/dev key is never gated (provable end-to-end first); a live key
    needs STRIPE_LIVE_PROVIDER_PAYMENTS_ENABLED on top of the mode check."""
    mode = stripe_key_mode(os.environ.get("STRIPE_API_KEY"))
    if mode not in _LIVE_KEY_MODES:
        return False
    if not stripe_live_session_enabled("provider_payments"):
        raise HTTPException(
            503, "Live provider payments require founder readiness approval before they can be enabled.")
    return True


class ConnectOnboardingIn(BaseModel):
    """D4 (Provider Onboarding, Connected Accounts, and KYC Policy):
    the Legal-Payee Principle (§3) means the payout recipient should be
    whoever is legally entitled to the money -- an incorporated practice
    onboards as the entity, not the individual practitioner who happens to
    create invoices (§4); a true sole proprietor onboards individually
    (§5). Only asked at Connect account *creation*; changing it afterward
    is a material legal-entity change (§25-26) this endpoint deliberately
    does not handle -- that needs its own reviewed flow, not a silent
    PATCH.
    """
    business_type: Literal["individual", "company"] = "individual"


class LineItemIn(BaseModel):
    model_config = ConfigDict(extra="allow")
    description: Optional[str] = None
    quantity: Optional[FiniteFloat] = None
    unit_amount: Optional[FiniteFloat] = None
    amount: Optional[FiniteFloat] = None


class ProviderInvoiceCheckoutIn(BaseModel):
    """FD-2026-09-28-39: the rail is chosen in EquineSync's own UI before the
    Checkout Session exists, because the amount and the application fee differ
    by rail and are fixed at Session creation."""
    payment_rail: Literal["card", "bank_transfer"] = "card"
    # FF-27-R010 (PROVIDER_FEATURES=payer_designation): the payer the person reviewed
    # (``payer_access.basis_ref``); checkout refuses with 409 if who pays has changed since.
    expected_basis_ref: Optional[str] = Field(None, max_length=200)


class PayeeIn(BaseModel):
    """KYC-3 (FD-2026-09-09-10): who bills this invoice. Omit it and §3.5
    decides (the individual, or the provider's only eligible practice)."""
    kind: Literal["individual", "practice"]
    practice_id: Optional[str] = Field(None, min_length=1, max_length=128)


class ProviderInvoiceIn(BaseModel):
    horse_id: str
    items: List[LineItemIn]
    # FF-46-R008 (PROVIDER_FEATURES=service_closure): the provider's own visit this invoice bills.
    visit_id: Optional[str] = Field(None, min_length=1, max_length=64)
    due_date: Optional[str] = None
    notes: Optional[str] = None
    discount: FiniteFloat = 0.0
    tax_rate: FiniteFloat = 0.0
    payee: Optional[PayeeIn] = None


class ProviderInvoiceVoidBody(BaseModel):
    reason: str = Field(..., min_length=1, max_length=500)


class ProviderInvoiceRefundBody(BaseModel):
    amount_cents: Optional[int] = Field(
        None, gt=0, description="Partial refund amount; omit for a full refund of the remaining balance.")
    reason: str = Field(..., min_length=1, max_length=500)
    # #1758: the caller's key for this refund, by the editor-command path's rule. Sent again, the same request is
    # answered from its first result and Stripe is not asked twice; with none, each call is a new refund.
    request_id: Optional[str] = Field(
        None, min_length=6, max_length=128, pattern=r"^[A-Za-z0-9_-]+$",
        description="Your key for this refund. Send the same one again to get the first answer back, not a second refund.")


def _line_amount(li: LineItemIn) -> float:
    for name, val in (("quantity", li.quantity), ("unit_amount", li.unit_amount), ("amount", li.amount)):
        if val is not None and float(val) < 0:
            raise HTTPException(422, f"Line item {name} cannot be negative")
    if li.amount is not None:
        return round(float(li.amount), 2)
    if li.quantity is not None and li.unit_amount is not None:
        return round(float(li.quantity) * float(li.unit_amount), 2)
    raise HTTPException(422, "Each line item needs 'amount', or both 'quantity' and 'unit_amount'")


def _normalize_line(li: LineItemIn) -> dict:
    d = li.model_dump(exclude_none=True)
    d["amount"] = _line_amount(li)
    return d


def _safe_invoice(row: Dict[str, Any]) -> Dict[str, Any]:
    from core.billing_projection import project_provider_invoice
    return {**{k: v for k, v in row.items() if k != "_id"}, "financial_projection": project_provider_invoice(row)}


async def log_provider_billing_action(
    db, *, tier: str, action: str, user: Dict[str, Any], request: Request,
    invoice_id: str, metadata: Dict[str, Any],
) -> Dict[str, Any]:
    """Append-only ledger for this surface's own refund/void authority,
    parallel to routes/admin_billing_actions.py's `billing_actions` for
    subscriptions -- kept as its own collection rather than shared, same
    reasoning as this surface already keeping its own webhook secret and
    its own billing-events collection. `tier` is "provider" (the invoice's
    own issuer acting on it) or "platform" (a platform-admin override,
    logged from routes/admin_billing_actions.py) so one collection answers
    "who did what to this invoice" across both authorities.
    """
    entry = {
        "id": f"provider_billing_action_{uuid.uuid4().hex[:12]}",
        "action": action,
        "tier": tier,
        "invoice_id": invoice_id,
        "performed_by": user.get("id"),
        "created_at": _iso(_now()),
        **metadata,
    }
    await db.provider_billing_actions.insert_one(dict(entry))  # #1756: a copy, so the row answered has no ObjectId _id
    await audit.record(
        action=f"provider_invoice.{action}", user=user, request=request,
        resource_type="provider_invoice", resource_id=invoice_id,
        metadata={k: v for k, v in metadata.items()
                  if k in ("amount_cents", "reason", "stripe_refund_id", "is_live")},
    )
    return entry


class RecurringIn(BaseModel):
    horse_id: str
    description: Optional[str] = Field(None, max_length=120)
    items: List[LineItemIn]
    discount: FiniteFloat = 0
    tax_rate: FiniteFloat = 0
    cadence: Literal["monthly", "weekly"] = "monthly"
    day_of_month: int = Field(1, ge=1, le=28)
    weekday: Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"] = "monday"
    start_date: str
    end_date: Optional[str] = None
    due_days: int = Field(14, ge=0, le=90)
    notes: Optional[str] = None
    payee: Optional[PayeeIn] = None


class BrandingIn(BaseModel):
    business_name: Optional[str] = Field(None, max_length=120)
    tagline: Optional[str] = Field(None, max_length=160)
    footer: Optional[str] = Field(None, max_length=400)


class LogoIntentIn(BaseModel):
    request_id: Optional[str] = Field(None, min_length=8, max_length=128)
    filename: str = Field(..., min_length=1, max_length=120)
    mime_type: str
    byte_size: int = Field(..., gt=0)


class LogoConfirmIn(BaseModel):
    storage_key: Optional[str] = Field(None, max_length=2000)
    byte_size: Optional[int] = None


def provider_checkout_record(*, session_id: str, pricing: Dict[str, Any], charge: Dict[str, Any], rail: str,
                             payee_kind: str, connect_account_id: Optional[str],
                             payer: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """What the checkout records on the invoice once Stripe answers with a session. The checkout lookup
    (core/provider_checkout_lookup.py, FF-33-R001) records the same for a session whose reply was lost."""
    return {
        "stripe_checkout_session_id": session_id,
        "platform_fee_cents": charge["application_fee_cents"],
        "platform_service_fee_cents": charge["application_fee_cents"],
        "platform_service_fee_bps": pricing["platform_service_fee_bps"],
        "buyer_price_cents": pricing["buyer_price_cents"],
        "discount_cents": charge["discount_cents"],
        "amount_charged_cents": charge["amount_cents"],
        "payment_rail": rail,
        "settlement_status": "awaiting_authorization" if rail == psf.RAIL_BANK_TRANSFER else None,
        "pricing_version": psf.PRICING_VERSION,
        # The account the money actually went to, for the refund path.
        "payee_kind": payee_kind,
        "payee_connect_account_id": connect_account_id,
        # FF-27-R010: who opened this payment, so a returned transfer reaches them.
        **({"checkout_payer": payer} if payer else {}),
    }


# =========================================================================
# The paid event's settle, outside the router so the checkout settle step calls the same function
# (FF-33-R001, Q33 on #1670). The webhook below calls it through `_mark_provider_invoice_paid`.
# =========================================================================

def _provider_session_matches(row, obj):
    return bool(row and not row.get('financial_effect') and row.get('stripe_checkout_session_id')
        and row['stripe_checkout_session_id'] == obj.get('id')
        and isinstance(obj.get('amount_total'), int) and not isinstance(obj.get('amount_total'), bool)
        and row.get('amount_charged_cents') == obj['amount_total']
        and str(obj.get('currency') or '').upper() == str(row.get('currency') or 'USD').upper())

def _provider_event_scope(row):
    return {'id': row['id'], **{key: row[key] if key in row else {'$exists': False} for key in
        ('status', 'financial_effect', 'stripe_checkout_session_id', 'stripe_payment_intent_id', 'amount_charged_cents', 'settlement_status')}}

# A lookup-bound settle waits for Stripe between its read and its write; a write that lands meanwhile (a bank
# transfer's authorisation) is met by reading the invoice again, up to this many times (CodeRabbit on #1714).
LOOKUP_SETTLE_ATTEMPTS = 3

async def mark_provider_invoice_paid(db, invoice_id: str, obj: Dict[str, Any], *, settled: bool = False,
                                     outcome: Optional[Dict[str, Any]] = None,
                                     operator_checkout: Optional[checkout_settle.OperatorCheckout] = None):
    """Settle a provider invoice from its paid Checkout Session `obj`, as the payment webhook does. The one settle
    path: the webhook calls it for each paid event, and the checkout settle step (FF-33-R001, Q33 on #1670) calls it
    with a session read fresh from Stripe. Returns (ledger status, summary, invoice id); a second call changes
    nothing. It answers an invoice already paid by this PaymentIntent as it answers its own settle, so `outcome`, when
    given, gets `wrote` True once this call's own write lands: the settle step records a settle only then (the
    webhook passes none)."""
    paid_to, confirmed = None, False  # the PaymentIntent's destination, read from Stripe once per delivery
    for _attempt in range(LOOKUP_SETTLE_ATTEMPTS):
        existing = await db.provider_invoices.find_one({"id": invoice_id}, {"_id": 0})
        if existing is None:
            return ledger.STATUS_FAILED, f"invoice_missing {invoice_id}", invoice_id
        if not _provider_session_matches(existing, obj) or obj.get('payment_status') != 'paid' or not obj.get('payment_intent'):
            return ledger.STATUS_FAILED, f"invoice_session_requires_reconciliation {invoice_id}", invoice_id
        if existing.get('status') == 'paid' and existing.get('stripe_payment_intent_id') == obj['payment_intent']:
            return ledger.STATUS_OK, f"invoice_paid {invoice_id}", invoice_id
        if existing.get('status') not in {'open', 'overdue'}:
            return ledger.STATUS_FAILED, f"invoice_state_requires_reconciliation {invoice_id}", invoice_id
        bound_by_lookup = existing.get("checkout_lookup_bind") or {}
        checked = bool(bound_by_lookup) and bound_by_lookup.get("session_id") in (None, obj.get("id"))
        if outcome is not None and (operator_checkout is None or not checked
                                    or bound_by_lookup != operator_checkout.binding):
            return ledger.STATUS_FAILED, f"checkout_binding_not_confirmed {invoice_id}", invoice_id
        if checked and (existing.get("settlement_status") == "returned"
                        or existing.get("stripe_payment_intent_id") not in (None, obj.get("payment_intent"))):
            # A lookup-bound attempt settles only as itself: never over a return, nor over another PaymentIntent
            # recorded on the invoice, on the first read or on a read again (CodeRabbit on #1714).
            return ledger.STATUS_FAILED, f"invoice_state_requires_reconciliation {invoice_id}", invoice_id
        if checked:
            # FF-33-R001 (Q34 on #1670, point 3): the session the checkout lookup bound settles only once Stripe's
            # PaymentIntent shows the money went to the recorded account. Ordinary checkouts are not read again,
            # a later one on the same invoice included (a marker that names no session is read, never passed
            # over).
            if not confirmed:
                paid_to = await checkout_settle.read_payment_destination(
                    stripe_client(os.environ.get("STRIPE_API_KEY")), obj["payment_intent"],
                    existing.get("payee_connect_account_id"), operator_checkout=operator_checkout)
                confirmed = True
            if paid_to != existing.get("payee_connect_account_id"):
                logger.error("provider invoice %s: lookup-bound payment %s went to %s, not the recorded account "
                             "%s; the invoice stays held for reconciliation", invoice_id, obj["payment_intent"],
                             paid_to, existing.get("payee_connect_account_id"))
                return ledger.STATUS_FAILED, f"invoice_destination_requires_reconciliation {invoice_id}", invoice_id
        ts = _iso(_now())
        update = {"status": "paid", "paid_at": ts, "stripe_payment_intent_id": obj["payment_intent"]}
        if settled or existing.get("payment_rail") == psf.RAIL_BANK_TRANSFER:
            update["settlement_status"] = "settled"
            update["settled_at"] = ts
        scope = _provider_event_scope(existing)
        if operator_checkout is not None:
            scope.update(checkout_lookup_bind=operator_checkout.binding,
                         payee_connect_account_id=existing.get("payee_connect_account_id"))
        changed = await db.provider_invoices.update_one(scope, {"$set": update})
        if changed.matched_count == 1:
            if outcome is not None:
                outcome["wrote"] = True
            return ledger.STATUS_OK, f"invoice_paid {invoice_id}", invoice_id
        # A new operator request verifies the payment again after a missed write. A bound event may retry here.
        if operator_checkout is not None or not checked:
            break
    return ledger.STATUS_FAILED, f"invoice_changed_during_settlement {invoice_id}", invoice_id


async def expire_provider_checkout(db, invoice_id: str, obj: Dict[str, Any]):
    """FF-33-R001 PR 4: Stripe expired the provider invoice's Checkout Session `obj` unpaid, so the hold its recorded
    session puts on the invoice (`project_provider_invoice`: "A prior payment attempt needs confirmation.") is released,
    as the barn webhook releases a barn invoice's. Only exactly the recorded session, for the amount and currency the
    invoice was charged, on an open or overdue invoice holding no other change and recording nothing authorised,
    returned, settled or paid. The session is cleared, its expiry recorded and the expired attempt's payer removed
    (the fourth review); every other field stays as it was, written only to the invoice as read. Returns (ledger
    status, summary, invoice id). A replay of the expiry last applied is answered as applied and writes nothing, and so
    is a delivery that a concurrent delivery of the same expiry beat to the write; a replay of an earlier session's
    expiry, once a later one's is recorded, is answered as failed and also writes nothing (the second review): the
    invoice records only the last expiry, so it cannot tell an earlier one that applied from one that never matched,
    and asks for a look. Anything recorded as failed is answered 200, so Stripe does
    not retry it by itself: a resend processes it again. The webhook calls it only with
    FINANCE_FEATURES=provider_checkout_lookup on.

    Unlike the barn webhook, which clears a recorded PaymentIntent with the session, this refuses an invoice that
    records one: the provider webhook records a PaymentIntent only once the session's payment was made, authorised or
    returned (a card paid; a bank transfer `processing`, settled or `returned`), and Stripe expires only a session never
    completed, so a recorded one is not this session's expiry to clear."""
    existing = await db.provider_invoices.find_one({"id": invoice_id}, {"_id": 0})
    if existing is None:
        return ledger.STATUS_FAILED, f"invoice_missing {invoice_id}", invoice_id
    if obj.get("status") != "expired" or obj.get("payment_status") != "unpaid":
        return ledger.STATUS_FAILED, f"invoice_expiry_requires_reconciliation {invoice_id}", invoice_id
    if _provider_expiry_applied(existing, obj):
        return ledger.STATUS_OK, f"invoice_checkout_expired {invoice_id}", invoice_id
    if not provider_expiry_applies(existing, obj):
        return ledger.STATUS_FAILED, f"invoice_expiry_requires_reconciliation {invoice_id}", invoice_id
    changed = await db.provider_invoices.update_one(_provider_event_scope(existing), provider_expiry_update(obj))
    if changed.matched_count != 1:
        # The ledger lets a delivery still processing be delivered again (the first review): one whose write matched
        # nothing because the other delivery of this expiry wrote first is applied, not failed.
        again = await db.provider_invoices.find_one({"id": invoice_id}, {"_id": 0})
        if again is not None and _provider_expiry_applied(again, obj):
            return ledger.STATUS_OK, f"invoice_checkout_expired {invoice_id}", invoice_id
        return ledger.STATUS_FAILED, f"invoice_changed_during_expiry {invoice_id}", invoice_id
    return ledger.STATUS_OK, f"invoice_checkout_expired {invoice_id}", invoice_id


def provider_expiry_applies(existing: Dict[str, Any], obj: Dict[str, Any]) -> bool:
    """Whether the session `obj`'s expiry releases this provider invoice: exactly the recorded session, for the amount
    and currency it was charged, on an open or overdue invoice holding no other change and recording nothing authorised,
    returned, settled or paid. The webhook's rule, which the checkout release step (FF-33-R001 PR 5) applies to a session
    Stripe reports expired and unpaid, read fresh. A bank transfer's session records `awaiting_authorization` until the
    payer authorises it; Stripe expires only a session never completed, so an authorised (`processing`) or later state
    is not this session's expiry."""
    return bool(_provider_session_matches(existing, obj) and existing.get("status") in {"open", "overdue"}
                and existing.get("settlement_status") in (None, "awaiting_authorization")
                and not existing.get("stripe_payment_intent_id"))


def provider_expiry_update(obj: Dict[str, Any]) -> Dict[str, Any]:
    """What an expiry writes: the session cleared and its expiry recorded, as the barn webhook records it."""
    return {"$set": {
        "stripe_checkout_session_id": None, "settlement_status": None, "payment_attempt_status": "expired",
        "last_expired_checkout_session_id": obj["id"],
    }, "$unset": {
        # Who opened the expired attempt (FF-27-R010): a later checkout records its own payer only with payer
        # designation on, so a later attempt's returned transfer must not reach this one's (the fourth review).
        "checkout_payer": "",
    }}


def _provider_expiry_applied(row, obj) -> bool:
    """Whether the invoice already records this session's expiry, and no longer holds the session."""
    return bool(obj.get("id") and row.get("last_expired_checkout_session_id") == obj["id"]
                and row.get("stripe_checkout_session_id") != obj["id"])


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["service-provider-payments"])

    # =========================================================================
    # Stripe Connect onboarding — the provider's own person-level identity,
    # stored on their user document (not the barn-scoped `service_providers`
    # catalog row, which may have one row per barn for the same human).
    # =========================================================================

    @router.post("/service-provider/connect/onboarding-link")
    async def create_onboarding_link(request: Request, body: ConnectOnboardingIn = ConnectOnboardingIn(),
                                     user=Depends(get_current_user)):
        _require_provider(user)
        is_live = _require_live_provider_payments_guard()
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))

        account_id = user.get("stripe_connect_account_id")
        holder, unused = user, None
        if not account_id:
            try:
                account = client.v1.accounts.create(params={
                        "type": "express",
                    "email": user.get("email"),
                    "business_type": body.business_type,
                    "metadata": {"equinesync_user_id": str(user.get("id") or "")},
                })
            except stripe.StripeError as exc:
                # The live account has to be enabled as a Stripe Connect platform
                # (cutover plan 4.2, founder prerequisite) before Express accounts
                # can be created. Fail closed with a disclosure-safe message and
                # write nothing, rather than a bare 500.
                logger.warning("provider connect onboarding refused by Stripe: %s", type(exc).__name__)
                raise HTTPException(503, "Payout onboarding is not available yet: EquineSync's Stripe Connect platform setup is incomplete. Nothing was changed on your account; contact support.")
            account_obj = account if isinstance(account, dict) else account.to_dict()
            account_id = account_obj.get("id")
            holder, unused = await kyc.save_new_account(db.users, user["id"], account_id, {
                "stripe_connect_status": CONNECT_STATUS_NOT_STARTED,
                "stripe_connect_business_type": body.business_type,
                "stripe_connect_created_at": _iso(_now()),
                "payout_eligibility": kyc.initial_eligibility(_now()),
            })
            account_id = holder["stripe_connect_account_id"]

        base_url = (os.environ.get("APP_BASE_URL") or "http://localhost:3000").rstrip("/")
        # KYC-1: account_onboarding until Stripe has the details, then
        # account_update for step-up verification (architecture §3.4).
        link = client.v1.account_links.create(params={
            "account": account_id,
            "type": kyc.onboarding_link_type(holder),
            "refresh_url": f"{base_url}/service-provider/connect/refresh",
            "return_url": f"{base_url}/service-provider/connect/complete",
        })
        link_obj = link if isinstance(link, dict) else link.to_dict()

        await audit.record(
            action="provider.connect.onboarding_link_created", user=user, request=request,
            resource_type="stripe_connect_account", resource_id=account_id,
            metadata={"is_live": is_live, **({"unused_stripe_account_id": unused} if unused else {})},
        )
        return {"url": link_obj.get("url"), "stripe_connect_account_id": account_id}

    @router.get("/service-provider/connect/status")
    async def connect_status(user=Depends(get_current_user)):
        _require_provider(user)
        account_id = user.get("stripe_connect_account_id")
        eligibility = kyc.eligibility_view(user)
        if not account_id:
            return {"status": CONNECT_STATUS_NOT_STARTED, "stripe_connect_account_id": None,
                    "payout_eligibility": eligibility}
        return {
            "status": user.get("stripe_connect_status") or CONNECT_STATUS_NOT_STARTED,
            "stripe_connect_account_id": account_id,
            "payout_eligibility": eligibility,
            "payouts": await payouts.payout_summary(db, account_id),
        }

    # =========================================================================
    # Provider-created invoices — billed to the horse's owner.
    # =========================================================================

    @router.post("/service-provider/invoices")
    async def create_provider_invoice(body: ProviderInvoiceIn, request: Request,
                                      user=Depends(get_current_user)):
        _require_provider(user)
        horse = await require_provider_horse_access(db, user, body.horse_id)
        visit_link = None
        if body.visit_id:
            from core import provider_service_closure as service_closure
            if not service_closure.enabled():
                raise HTTPException(422, "Invoices cannot name a visit yet.")
            visit_link = await service_closure.link_for_invoice(db, user, visit_id=body.visit_id,
                                                                horse_id=body.horse_id)
        owner_id = horse.get("owner_id")
        if not owner_id:
            raise HTTPException(409, "This horse has no owner on file to invoice.")

        items = [_normalize_line(li) for li in body.items]
        if not items:
            raise HTTPException(422, "An invoice needs at least one line item")
        subtotal, discount, tax_rate, tax_amount, total = compute_provider_invoice_money(
            items, body.discount, body.tax_rate)
        # KYC-3 (§3.5, FD-2026-09-09-10): the payee is decided once, here,
        # and stored on the invoice; checkout and refunds read it back.
        try:
            payee = await payee_rules.resolve_payee(
                db, user, body.payee.model_dump() if body.payee else None, now=_now())
        except payee_rules.PayeeError as ex:
            raise HTTPException(ex.status, ex.detail())

        provider_ids = await provider_service_provider_ids(db, user)
        invoice_id = f"pinv_{uuid.uuid4().hex[:24]}"
        doc = {
            "id": invoice_id,
            "barn_id": horse.get("barn_id"),
            "provider_user_id": user.get("id"),
            "provider_id": provider_ids[0] if provider_ids else None,
            "provider_name": user.get("full_name") or user.get("email"),
            "horse_id": body.horse_id,
            "horse_name": horse.get("name"),
            "owner_id": owner_id,
            "items": items,
            "subtotal": subtotal,
            "discount": discount,
            "tax_rate": tax_rate,
            "tax_amount": tax_amount,
            "total": total,
            "due_date": body.due_date,
            "notes": body.notes,
            **({"provider_visit_id": visit_link} if visit_link else {}),
            "status": "open",
            "created_at": _iso(_now()),
            **payee,
        }
        # FD-2026-09-28-38 item 6: a provider on the plan brands the invoice with
        # the business name and footer they keep; the snapshot is what the
        # receipt shows even if the branding changes later.
        if capability_granted(await resolve_provider_entitlements(db, user), branding.CAPABILITY):
            doc["branding"] = branding.snapshot(await branding.get_branding(db, user["id"]))
        if ppd.enabled():   # FF-27-R010: who pays is decided once, at issue, from the owner's designation
            payer = await ppd.provider_payer(db, user, horse=horse, provider_user_id=user["id"])
            doc.update({k: payer[k] for k in ppd.STAMP_FIELDS})
        stamp_barn(user, doc)
        await db.provider_invoices.insert_one(stamp_creation(doc))
        await audit.record(
            action="provider_invoice.created", user=user, request=request,
            resource_type="provider_invoice", resource_id=invoice_id,
            metadata={"amount": total, "horse_id": body.horse_id, "owner_id": owner_id,
                      "payee_kind": payee["payee_kind"], "payee_id": payee["payee_id"],
                      "payee_choice": payee["payee_choice"]},
        )
        await _notify_owner_invoice(doc, "created", prec.created_text(doc), actor=user)
        return _safe_invoice(doc)

    @router.get("/service-provider/payee-options")
    async def provider_payee_options(user=Depends(get_current_user)):
        """KYC-3: what the invoice form may offer as the payee — the
        individual account always, each practice the provider may invoice
        through with its eligibility, and the §3.5 default."""
        _require_provider(user)
        me = await db.users.find_one({"id": user.get("id")}, {"_id": 0}) or user
        return await payee_rules.payee_options(db, me, now=_now())

    @router.get("/service-provider/invoices")
    async def list_provider_invoices(user=Depends(get_current_user)):
        _require_provider(user)
        rows = await db.provider_invoices.find(
            {"provider_user_id": user["id"]}, {"_id": 0},
        ).sort([("created_at", -1)]).to_list(length=500)
        return [_safe_invoice(row) for row in rows]

    # =========================================================================
    # Provider-tier refund/void authority (FD-OPS-024's shape, applied to this
    # surface's own real money movement). A provider may void their own
    # unpaid invoice, or refund their own paid one -- see
    # routes/admin_billing_actions.py for the platform-tier override that
    # covers any provider invoice for dispute resolution.
    # =========================================================================

    @router.post("/service-provider/invoices/{invoice_id}/void")
    async def void_provider_invoice(invoice_id: str, body: ProviderInvoiceVoidBody, request: Request,
                                    user=Depends(get_current_user)):
        _require_provider(user)
        existing = await db.provider_invoices.find_one(
            {"id": invoice_id, "provider_user_id": user["id"]}, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Invoice not found")
        if existing.get("status") == "void":
            return _safe_invoice(existing)  # idempotent no-op
        if existing.get("status") in ("paid", "refunded"):
            raise HTTPException(409, "A paid invoice cannot be voided; issue a refund instead.")

        if existing.get("stripe_checkout_session_id") or existing.get("settlement_status") in {"processing", "awaiting_authorization"}:
            raise HTTPException(409, "A payment attempt needs confirmation before this invoice can be voided.")
        from core import financial_effect_claims as effects
        effect = await effects.claim(db.provider_invoices, existing, user=user, kind="void", request_id=getattr(request.state, "editor_request_id", None))
        await effects.complete(db.provider_invoices, existing, effect, {
            "status": "void", "voided_at": _iso(_now()), "voided_by": user.get("id"), "void_reason": body.reason,
        })
        await log_provider_billing_action(
            db, tier="provider", action="void", user=user, request=request,
            invoice_id=invoice_id, metadata={"reason": body.reason},
        )
        return _safe_invoice(await db.provider_invoices.find_one({"id": invoice_id}, {"_id": 0}))

    @router.post("/service-provider/invoices/{invoice_id}/refund")
    async def refund_provider_invoice(invoice_id: str, body: ProviderInvoiceRefundBody, request: Request,
                                      user=Depends(get_current_user)):
        _require_provider(user)
        existing = await db.provider_invoices.find_one(
            {"id": invoice_id, "provider_user_id": user["id"]}, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Invoice not found")
        # #1758: the claim's request id. An editor command's is its own. A caller's is kept in its own namespace,
        # "direct:<id>", because the editor path settles a command whose answer was lost by finding a completed effect
        # by request id and provider on any of the provider's invoices: a direct refund must never be that effect. An
        # editor request id can never contain the colon (core/editor_commands.py), so no editor id equals a direct one.
        editor_request_id = getattr(request.state, "editor_request_id", None)
        request_id = editor_request_id or (f"direct:{body.request_id}" if body.request_id else None)
        # A refund already done under this request id is answered from its first result, before anything else is
        # read or asked of Stripe (the invoice may be fully refunded by it, which would refuse it below).
        if body.request_id:
            done = next((effect for effect in existing.get("financial_effects") or []
                         if effect.get("kind") == "refund" and effect.get("state") == "completed"
                         and effect.get("request_id") == request_id and effect.get("actor_id") == user["id"]), None)
            if done:
                row = await db.provider_billing_actions.find_one(
                    {"invoice_id": invoice_id, "tier": "provider", "action": "refund",
                     "stripe_refund_id": done.get("provider_id"), "request_id": body.request_id}, {"_id": 0})
                if not row:
                    raise HTTPException(409, "This refund is recorded as done, but its ledger row is missing. "
                                             "Check the saved action; do not repeat it.")
                if row.get("requested_amount_cents") != body.amount_cents:
                    raise HTTPException(409, "This request id was used for another refund amount. Send a new "
                                             "request id for another refund.")
                return {"ok": True, "stripe_refund_id": row["stripe_refund_id"], "amount_cents": row["amount_cents"],
                        "status": row["status_after"], "action": row, "replayed": True}
        if existing.get("status") not in ("paid", "refunded"):
            raise HTTPException(409, "Only a paid invoice can be refunded")
        if not existing.get("stripe_payment_intent_id"):
            raise HTTPException(409, "This invoice has no recorded payment to refund.")

        # FD-2026-09-28-39: an invoice paid under fee-inclusive pricing carries
        # what the owner actually paid; older ones were paid at their total.
        paid_cents = int(existing.get("amount_charged_cents") or total_cents(existing.get("total") or 0))
        already_refunded = int(existing.get("refunded_amount_cents") or 0)
        remaining = refundable_cents(paid_cents, already_refunded)
        amount_cents = body.amount_cents if body.amount_cents is not None else remaining
        if amount_cents <= 0 or amount_cents > remaining:
            raise HTTPException(
                422, f"Refund amount must be between 1 and the remaining refundable balance ({remaining} cents).")

        is_live = _require_live_provider_payments_guard()
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        from core import financial_effect_claims as effects
        # The claim's id, and so Stripe's idempotency key below, are made from that request id, else a fresh one.
        effect = await effects.claim(db.provider_invoices, existing, user=user, kind="refund", request_id=request_id)
        # reverse_transfer pulls the corresponding amount back out of the
        # provider's Connected Account balance (it was moved there by the
        # original destination charge); refund_application_fee returns
        # EquineSync's own cut proportionally. Without both, a refund here
        # would leave the provider holding funds for an invoice the owner
        # was actually refunded on, or leave the platform's fee uncollected
        # back from the owner -- either way the books wouldn't balance.
        refund = client.v1.refunds.create(params={
            "payment_intent": existing["stripe_payment_intent_id"],
            "amount": amount_cents,
            "reverse_transfer": True,
            "refund_application_fee": True,
            "reason": "requested_by_customer",
            "metadata": {
                "equinesync_reason": body.reason[:500],
                "equinesync_actor_user_id": str(user.get("id") or ""),
                "provider_invoice_id": invoice_id,
                # KYC-3: the account the transfer is reversed from is the
                # stored payee, whether practitioner or practice.
                **payee_rules.refund_payee_metadata(existing),
            },
        }, options={"idempotency_key": "provider-refund:" + effect["id"]})
        refund_obj = refund if isinstance(refund, dict) else refund.to_dict()
        stripe_refund_id = refund_obj.get("id")
        if not stripe_refund_id or refund_obj.get("status") != "succeeded":
            raise HTTPException(409, "The processor refund remains pending or unresolved. Check the saved action; do not repeat it.")

        new_refunded = already_refunded + amount_cents
        new_status = "refunded" if new_refunded >= paid_cents else "paid"
        await effects.complete(db.provider_invoices, existing, effect, {
                "status": new_status,
                "refunded_amount_cents": new_refunded,
                "last_refunded_at": _iso(_now()),
                "last_refund_reason": body.reason,
            }, provider_id=stripe_refund_id)
        entry = await log_provider_billing_action(
            db, tier="provider", action="refund", user=user, request=request,
            invoice_id=invoice_id,
            metadata={
                "amount_cents": amount_cents,
                "reason": body.reason,
                "stripe_refund_id": stripe_refund_id,
                "is_live": is_live,
                **payee_rules.refund_payee_metadata(existing),
                # #1758: what a resend of this request id is answered with, and checked against.
                **({"request_id": body.request_id, "requested_amount_cents": body.amount_cents,
                    "status_after": new_status} if body.request_id else {}),
            },
        )
        return {"ok": True, "stripe_refund_id": stripe_refund_id, "amount_cents": amount_cents,
                "status": new_status, "action": entry}

    # =========================================================================
    # Owner-facing: view and pay a provider invoice.
    # =========================================================================

    def _display_name(invoice: Dict[str, Any]) -> str:
        return ((invoice.get("branding") or {}).get("business_name")) or invoice.get("provider_name") or "Your provider"

    async def _notify_owner_invoice(invoice: Dict[str, Any], stage: str, text: Dict[str, str], *, actor=None) -> None:
        """FD-2026-09-28-38 item 5: the payer is told an invoice exists, and
        reminded while it is unpaid. Inbox row, then email through the
        minor-safety chokepoint under the provider's name. Mail never blocks.
        The payer is the owner, or (FF-27-R010, PROVIDER_FEATURES=payer_designation)
        the adult or barn the owner designated for this provider while that holds."""
        recipients = await _payer_recipients(invoice)
        if not recipients:
            return
        now = _now()
        for uid in recipients:
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            await in_app_notices.insert_one(db, {
                "id": str(uuid.uuid4()), "user_id": uid, "event_id": invoice["id"],
                "event_type": f"provider_invoice.{stage}", "category": "billing",
                "title": text["title"], "summary": text["summary"],
                "link": f"/billing/provider-invoices/{invoice['id']}", "link_label": "View invoice",
                "task_id": None, "subject_horse_ids": [invoice.get("horse_id")] if invoice.get("horse_id") else [],
                "occurred_at": _iso(now), "read_at": None, "created_at": _iso(now),
            })
        try:
            provider = actor or await db.users.find_one({"id": invoice.get("provider_user_id")}, {"_id": 0, "id": 1, "barn_id": 1, "role": 1, "email": 1}) or {}
            resolved = await resolve_delivery_recipients(
                db, channel="email", recipient_user_ids=recipients,
                source={"kind": "provider_invoice", "id": invoice["id"]}, template=None, actor_user=provider or None,
            )
            base_url = (os.environ.get("APP_BASE_URL") or "http://localhost:3000").rstrip("/")
            for d in resolved.get("deliveries") or []:
                owner = await db.users.find_one({"id": d.get("user_id")}, {"_id": 0, "full_name": 1}) or {}
                sent = await mailer_send(
                    d["address"], text["title"], template="provider_invoice_notice",
                    variables={"provider_name": _display_name(invoice), "title": text["title"],
                               "summary": text["summary"], "owner_name": owner.get("full_name") or "there",
                               "invoice_url": f"{base_url}/billing/provider-invoices/{invoice['id']}"},
                )
                if isinstance(sent, dict) and sent.get("status") == "error":
                    # FF-29-R007 (lead, Q7): a template that fails to render is answered, no longer raised, so each
                    # mail that did not go is logged here, a provider refusal included. Ids only: no address, no name.
                    logger.warning("provider invoice notice mail failed invoice=%s stage=%s recipient=%s reason=%s",
                                   invoice.get("id"), stage, d.get("user_id"), sent.get("reason") or "send_failed")
        except Exception:
            logger.exception("provider invoice notice mail failed invoice=%s stage=%s", invoice.get("id"), stage)

    async def _payer_recipients(invoice: Dict[str, Any]) -> List[str]:
        """Who is told about an invoice: its current payer (the owner while the switch is off)."""
        if not ppd.enabled():
            return [invoice["owner_id"]] if invoice.get("owner_id") else []
        basis = await ppd.current_basis(db, invoice)
        if basis["payer_kind"] != "facility":
            return [basis["payer_id"]] if basis.get("payer_id") else []
        # A barn payer: its current billing staff (the roles acts_for_payer accepts) by the read path's rule
        # (core/barn_members): a billing person who moved to another barn isn't told about this one's invoices.
        from core.barn_members import member_ids
        return await member_ids(db, basis["payer_id"], ppd.FACILITY_PAYER_ROLES)

    async def _invoice_access(user, invoice: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """FF-27-R010: the issuing provider, or whoever provider_invoice_access lets in (the payer
        reads and pays; the owner keeps a read-only view). Only while the switch is on."""
        if not invoice:
            return None
        if user.get("id") == invoice.get("provider_user_id"):
            return {"access": "provider", "can_pay": False}
        return await ppd.provider_invoice_access(db, user, invoice)

    async def _unpaid_owner_pays_only(user, access: Dict[str, Any]) -> None:
        """Founder 21h (lead, 15 Nov 2026): an owner who has not paid EquineSync reaches a provider bill only to pay it,
        so the owner's read-only view of a bill someone else pays answers as the payment gate does."""
        if access.get("can_pay"):
            return
        from core import paywall_gate
        if await paywall_gate.payment_required(db, user):
            raise HTTPException(status_code=paywall_gate.STATUS_CODE, detail=paywall_gate.DETAIL)

    # ---------------- recurring invoices (FD-2026-09-28-38 item 5) ----------------

    async def _recurring_gate(user, request: Request, resource_id: Optional[str] = None):
        _require_provider(user)
        await require_provider_capability(db, user, prec.CAPABILITY, request=request,
                                          resource_type="provider_recurring_invoice", resource_id=resource_id)

    @router.get("/service-provider/recurring-invoices")
    async def list_recurring(request: Request, user=Depends(get_current_user)):
        await _recurring_gate(user, request)
        rows = await db[prec.COLLECTION].find({"provider_user_id": user["id"]}, {"_id": 0}).sort([("created_at", -1)]).to_list(length=200)
        today = _now().date()
        for r in rows:
            nr = prec.next_run_after(r, today - timedelta(days=1)) if r.get("active") else None
            r["next_run_date"] = nr.isoformat() if nr else None
        return rows

    @router.post("/service-provider/recurring-invoices")
    async def create_recurring(body: RecurringIn, request: Request, user=Depends(get_current_user)):
        await _recurring_gate(user, request)
        horse = await require_provider_horse_access(db, user, body.horse_id)
        if not horse.get("owner_id"):
            raise HTTPException(409, "This horse has no owner on file to invoice.")
        if prec.parse_day(body.start_date) is None or (body.end_date and prec.parse_day(body.end_date) is None):
            raise HTTPException(422, "start_date and end_date must be dates like 2026-10-01.")
        items = [_normalize_line(li) for li in body.items]
        if not items:
            raise HTTPException(422, "A recurring invoice needs at least one line item")
        subtotal, discount, tax_rate, tax_amount, total = compute_provider_invoice_money(items, body.discount, body.tax_rate)
        try:
            payee = await payee_rules.resolve_payee(db, user, body.payee.model_dump() if body.payee else None, now=_now())
        except payee_rules.PayeeError as ex:
            raise HTTPException(ex.status, ex.detail())
        row = prec.new_template(provider=user, horse=horse, body={**body.model_dump(), "items": items}, payee=payee,
                                money={"total": total}, now=_now())
        stamp_barn(user, row)
        await db[prec.COLLECTION].insert_one(stamp_creation(dict(row)))
        await audit.record(action="provider_recurring_invoice.created", user=user, request=request,
                           resource_type="provider_recurring_invoice", resource_id=row["id"],
                           metadata={"horse_id": body.horse_id, "cadence": row["cadence"], "total_preview": total, "start_date": row["start_date"]})
        nr = prec.next_run_after(row, _now().date() - timedelta(days=1))
        return {**{k: v for k, v in row.items() if k != "_id"}, "next_run_date": nr.isoformat() if nr else None}

    async def _own_recurring(user, template_id: str) -> Dict[str, Any]:
        row = await db[prec.COLLECTION].find_one({"id": template_id, "provider_user_id": user["id"]}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Recurring invoice not found")
        return row

    @router.post("/service-provider/recurring-invoices/{template_id}/pause")
    async def pause_recurring(template_id: str, request: Request, user=Depends(get_current_user)):
        await _recurring_gate(user, request, template_id)
        row = await _own_recurring(user, template_id)
        assert_source_record(prec.COLLECTION, row)
        changed = await db[prec.COLLECTION].update_one({"id": template_id, "active": row.get("active"), "updated_at": row.get("updated_at")}, proven_update({"$set": {"active": False, "updated_at": _iso(_now())}}))
        if changed.matched_count != 1: raise HTTPException(409, "Recurring template changed; review its current state")
        await audit.record(action="provider_recurring_invoice.paused", user=user, request=request, resource_type="provider_recurring_invoice", resource_id=template_id)
        return {"ok": True, "active": False}

    @router.post("/service-provider/recurring-invoices/{template_id}/resume")
    async def resume_recurring(template_id: str, request: Request, user=Depends(get_current_user)):
        await _recurring_gate(user, request, template_id)
        row = await _own_recurring(user, template_id)
        assert_source_record(prec.COLLECTION, row)
        if row.get("ended_at"): raise HTTPException(409, "An ended template cannot be resumed; create reviewed new terms")
        changed = await db[prec.COLLECTION].update_one({"id": template_id, "active": row.get("active"), "updated_at": row.get("updated_at")}, proven_update({"$set": {"active": True, "updated_at": _iso(_now())}}))
        if changed.matched_count != 1: raise HTTPException(409, "Recurring template changed; review its current state")
        await audit.record(action="provider_recurring_invoice.resumed", user=user, request=request, resource_type="provider_recurring_invoice", resource_id=template_id)
        return {"ok": True, "active": True}

    @router.delete("/service-provider/recurring-invoices/{template_id}")
    async def end_recurring(template_id: str, request: Request, user=Depends(get_current_user)):
        await _recurring_gate(user, request, template_id)
        row = await _own_recurring(user, template_id)
        assert_source_record(prec.COLLECTION, row)
        ts = _iso(_now())
        changed = await db[prec.COLLECTION].update_one({"id": template_id, "active": row.get("active"), "updated_at": row.get("updated_at")}, proven_update({"$set": {"active": False, "ended_at": ts, "end_date": _now().date().isoformat(), "updated_at": ts}}))
        if changed.matched_count != 1: raise HTTPException(409, "Recurring template changed; review its current state")
        await audit.record(action="provider_recurring_invoice.ended", user=user, request=request, resource_type="provider_recurring_invoice", resource_id=template_id)
        return {"ok": True}

    async def _materialize_recurring(today: date) -> Dict[str, int]:
        """Create today's invoices from active templates, once per period."""
        rows = await db[prec.COLLECTION].find({"active": True}, {"_id": 0}).to_list(length=5000)
        generated = skipped = 0
        for tpl in rows:
            if not prec.runs_on(tpl, today):
                continue
            key = prec.period_key(tpl, today)
            if tpl.get("last_run_period") == key or await db.provider_invoices.find_one(
                    {"recurring_invoice_id": tpl["id"], "period_key": key}, {"_id": 0, "id": 1}):
                skipped += 1
                continue
            provider = await db.users.find_one({"id": tpl["provider_user_id"]}, {"_id": 0}) or {}
            if not capability_granted(await resolve_provider_entitlements(db, provider), prec.CAPABILITY):
                skipped += 1  # the plan lapsed; the template waits, nothing is created
                continue
            subtotal, discount, tax_rate, tax_amount, total = compute_provider_invoice_money(tpl["items"], tpl.get("discount"), tpl.get("tax_rate"))
            invoice_id = f"pinv_{uuid.uuid4().hex[:24]}"
            due = today + timedelta(days=int(tpl.get("due_days") or 0))
            doc = {
                "id": invoice_id, "barn_id": tpl.get("barn_id"), "provider_user_id": tpl["provider_user_id"],
                "provider_id": None, "provider_name": tpl.get("provider_name"), "horse_id": tpl.get("horse_id"),
                "horse_name": tpl.get("horse_name"), "owner_id": tpl.get("owner_id"), "items": tpl["items"],
                "subtotal": subtotal, "discount": discount, "tax_rate": tax_rate, "tax_amount": tax_amount, "total": total,
                "due_date": due.isoformat(), "notes": tpl.get("notes") or tpl.get("description"), "status": "open",
                "created_at": _iso(_now()), "source": "recurring", "recurring_invoice_id": tpl["id"], "period_key": key,
                **(tpl.get("payee") or {}),
            }
            if capability_granted(await resolve_provider_entitlements(db, provider), branding.CAPABILITY):
                doc["branding"] = branding.snapshot(await branding.get_branding(db, tpl["provider_user_id"]))
            if ppd.enabled():   # FF-27-R010: stamped at issue, like a one-off invoice
                horse = await db.horses.find_one({"id": tpl.get("horse_id"), "barn_id": tpl.get("barn_id")},
                                                 {"_id": 0, "id": 1, "barn_id": 1, "owner_id": 1})
                if horse and horse.get("owner_id") == tpl.get("owner_id"):
                    payer = await ppd.provider_payer(db, provider, horse=horse, provider_user_id=tpl["provider_user_id"])
                else:
                    # The template bills the owner it was made for. Never hand a horse that changed
                    # hands to the designation lookup: it would lapse the new owner's designation.
                    payer = {"payer_kind": "user", "payer_id": tpl.get("owner_id"), "payer_name": None,
                             "payer_designation_id": None, "payer_designation_version": None}
                doc.update({k: payer[k] for k in ppd.STAMP_FIELDS})
            await db.provider_invoices.insert_one(doc)
            await db[prec.COLLECTION].update_one({"id": tpl["id"]}, {"$set": {"last_run_period": key, "last_invoice_id": invoice_id, "updated_at": _iso(_now())}})
            await _notify_owner_invoice(doc, "created", prec.created_text(doc))
            generated += 1
        return {"templates": len(rows), "generated": generated, "skipped": skipped}

    async def _remind_unpaid(today: date) -> Dict[str, int]:
        """Reminders on unpaid invoices whose provider is on the plan, once per
        stage, never more than one per invoice per day; muted owners skipped."""
        rows = await db.provider_invoices.find({"status": "open"}, {"_id": 0}).to_list(length=10000)
        sent = 0
        granted_cache: Dict[str, bool] = {}
        # FF-27-R008 (PROVIDER_FEATURES=disputes): an invoice an open dispute holds gets no payment reminders.
        held = await dispute_cases.held_invoice_ids(db, [r["id"] for r in rows]) if dispute_cases.enabled() else set()
        for inv in rows:
            if inv["id"] in held:
                continue
            stages = prec.reminders_due(inv, today)
            if not stages:
                continue
            pid = inv.get("provider_user_id") or ""
            if pid not in granted_cache:
                provider = await db.users.find_one({"id": pid}, {"_id": 0}) or {}
                granted_cache[pid] = capability_granted(await resolve_provider_entitlements(db, provider), prec.CAPABILITY)
            if not granted_cache[pid]:
                continue
            muted = await db.provider_care_schedules.find_one(
                {"provider_user_id": pid, "owner_user_ids": inv.get("owner_id"), "muted_by_owner": True}, {"_id": 0, "id": 1})
            if muted:
                continue
            stamps = dict(inv.get("reminders_sent") or {})
            for stage in stages:
                await _notify_owner_invoice(inv, f"reminder_{stage}", prec.reminder_text(inv, stage, today))
                stamps[stage] = _iso(_now())
                sent += 1
            await db.provider_invoices.update_one({"id": inv["id"]}, {"$set": {"reminders_sent": stamps}})
        return {"open_invoices": len(rows), "reminders_sent": sent}

    async def _create_service_plan_invoice(terms: Dict[str, Any], period_start: str, amount_cents: int,
                                           invoice_id: str, reduced: bool, clipped_to: Optional[str] = None) -> None:
        """One service-plan period's invoice (core/service_plan_invoices), built
        like a recurring one. Safe to call again for an id already created: an
        invoice whose notice never went out (the pass died) is told then."""
        existing = await db.provider_invoices.find_one({"id": invoice_id}, {"_id": 0})
        if existing:
            if not existing.get("owner_notified_at"):
                await _notify_owner_invoice(existing, "created", prec.created_text(existing))
                await db.provider_invoices.update_one({"id": invoice_id}, {"$set": {"owner_notified_at": _iso(_now())}})
            return
        provider = await db.users.find_one({"id": terms["provider_user_id"]}, {"_id": 0}) or {}
        horse = await db.horses.find_one({"id": terms["horse_id"]}, {"_id": 0}) or {}
        payee = await payee_rules.resolve_payee(db, provider, None, now=_now())
        price = round(amount_cents / 100, 2)
        label = f"{terms['service']} ({terms['cadence'].replace('_', ' ')}), period from {period_start}"
        if clipped_to:
            label += f" to the term's end on {clipped_to}"
        if reduced:
            label += f": reduced pause charge of ${price:.2f}"
        items = [{"description": label, "quantity": 1, "unit_amount": price, "amount": price}]
        subtotal, discount, tax_rate, tax_amount, total = compute_provider_invoice_money(items, None, None)
        doc = {
            "id": invoice_id, "barn_id": terms.get("barn_id") or horse.get("barn_id"),
            "provider_user_id": terms["provider_user_id"], "provider_id": None,
            "provider_name": provider.get("full_name") or provider.get("email"), "horse_id": terms["horse_id"],
            "horse_name": horse.get("name"), "owner_id": terms["owner_user_id"], "items": items,
            "subtotal": subtotal, "discount": discount, "tax_rate": tax_rate, "tax_amount": tax_amount, "total": total,
            "due_date": (_now().date() + timedelta(days=service_plan_invoices.DUE_DAYS)).isoformat(),
            "notes": None, "status": "open", "created_at": _iso(_now()),
            "source": "service_plan", "service_plan_id": terms["plan_id"], "period_key": period_start,
            "service_plan_version": terms.get("version"), "service_plan_terms_ref": terms.get("terms_ref"),
            **payee,
        }
        if capability_granted(await resolve_provider_entitlements(db, provider), branding.CAPABILITY):
            doc["branding"] = branding.snapshot(await branding.get_branding(db, terms["provider_user_id"]))
        if ppd.enabled():   # FF-27-R010: the payer designation, on top of the accepting owner
            if horse and horse.get("owner_id") == terms["owner_user_id"]:
                payer = await ppd.provider_payer(db, provider, horse=horse, provider_user_id=terms["provider_user_id"])
            else:
                payer = {"payer_kind": "user", "payer_id": terms["owner_user_id"], "payer_name": None,
                         "payer_designation_id": None, "payer_designation_version": None}
            doc.update({k: payer[k] for k in ppd.STAMP_FIELDS})
        try:
            await db.provider_invoices.insert_one(doc)
        except DuplicateKeyError:
            return  # another pass made this period's invoice (unique service_plan_id + period_key)
        await _notify_owner_invoice(doc, "created", prec.created_text(doc))
        await db.provider_invoices.update_one({"id": invoice_id}, {"$set": {"owner_notified_at": _iso(_now())}})

    async def run_invoice_automation(today: Optional[date] = None) -> Dict[str, Any]:
        day = today or _now().date()
        result = {"day": day.isoformat(), "recurring": await _materialize_recurring(day)}
        if service_plan_invoices.enabled():   # FINANCE_FEATURES=service_plan_invoices (dormant)
            try:
                result["service_plans"] = await service_plan_invoices.materialize(
                    db, day, create_invoice=_create_service_plan_invoice)
            except Exception:  # the reminders below still run
                logger.exception("service-plan invoice pass failed")
                result["service_plans"] = {"error": True}
        result["reminders"] = await _remind_unpaid(day)
        return result

    @router.post("/admin/provider-invoices/run")
    async def run_automation_now(request: Request, user=Depends(get_current_user)):
        require_not_minor(user)
        # FF-42-R001 H3: today's set while IDENTITY_FEATURES=platform_role_matrix is off (ops_admin is no platform
        # role and never matches); the founder alone while it is on.
        if not has_platform_role(user, *platform_authority.roles(
                "POST /api/admin/provider-invoices/run",
                ("super_admin", "platform_admin", "billing_admin", "ops_admin"))):
            raise HTTPException(403, "Platform authority required.")
        mark_platform_gated()  # role passed: this request's unnamed audit rows, refusals too, go to the platform
        privileged_session.enforce(user)  # P01-D (D-03)
        privileged_session.touch_activity(user)
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): messaging / materialisation, step-up
        result = await run_invoice_automation()
        await audit.record(action="admin.provider_invoices.automation_run", user=user, request=request,
                           resource_type="provider_invoice", resource_id="pass", metadata=result)
        return result

    router.run_invoice_automation = run_invoice_automation  # for the lifespan loop

    # ---------------- branding (FD-2026-09-28-38 item 6) ----------------

    async def _branding_gate(user, request: Request):
        _require_provider(user)
        await require_provider_capability(db, user, branding.CAPABILITY, request=request, resource_type="provider_branding")

    @router.get("/service-provider/branding")
    async def get_my_branding(request: Request, user=Depends(get_current_user)):
        await _branding_gate(user, request)
        row = await branding.get_branding(db, user["id"])
        return {**branding.safe(row), "logo_url": branding.logo_read_url(row)}

    @router.put("/service-provider/branding")
    async def put_my_branding(body: BrandingIn, request: Request, user=Depends(get_current_user)):
        await _branding_gate(user, request)
        row = await branding.upsert_text(db, user, business_name=body.business_name, tagline=body.tagline, footer=body.footer)
        await audit.record(action="provider_branding.updated", user=user, request=request, resource_type="provider_branding", resource_id=user["id"],
                           metadata={"business_name": row.get("business_name"), "has_tagline": bool(row.get("tagline")), "has_footer": bool(row.get("footer"))})
        return {**branding.safe(row), "logo_url": branding.logo_read_url(row)}

    @router.post("/service-provider/branding/logo/upload-intent", status_code=201)
    async def logo_intent(body: LogoIntentIn, request: Request, user=Depends(get_current_user)):
        await _branding_gate(user, request)
        out = await branding.logo_upload_intent(db, user, filename=body.filename, mime_type=body.mime_type, byte_size=body.byte_size, request_id=body.request_id)
        await audit.record(action="provider_branding.logo_intent", user=user, request=request, resource_type="provider_branding", resource_id=user["id"],
                           metadata={"mime_type": body.mime_type, "byte_size": body.byte_size})
        return out

    @router.post("/service-provider/branding/logo/confirm")
    async def logo_confirm(body: LogoConfirmIn, request: Request, user=Depends(get_current_user)):
        await _branding_gate(user, request)
        out = await branding.confirm_logo(db, user, byte_size=body.byte_size, storage_key=body.storage_key, request_id=getattr(request.state, "editor_request_id", None))
        await audit.record(action="provider_branding.logo_confirmed", user=user, request=request, resource_type="provider_branding", resource_id=user["id"])
        row = await branding.get_branding(db, user["id"])
        return {**out, "logo_url": branding.logo_read_url(row)}

    @router.delete("/service-provider/branding/logo")
    async def logo_delete(request: Request, user=Depends(get_current_user)):
        await _branding_gate(user, request)
        out = await branding.remove_logo(db, user)
        await audit.record(action="provider_branding.logo_removed", user=user, request=request, resource_type="provider_branding", resource_id=user["id"])
        return out

    @router.get("/provider-invoices/{invoice_id}/branding")
    async def owner_invoice_branding(invoice_id: str, user=Depends(get_current_user)):
        """What the owner's receipt shows above the lines: the snapshot taken
        at creation plus a short-lived logo URL while the provider is on the
        plan. Off the plan, or with no branding, the provider's name alone."""
        require_not_minor(user)
        scope = barn_filter(user, {"id": invoice_id})
        if ppd.enabled():
            invoice = await db.provider_invoices.find_one(scope, {"_id": 0})
            access = await _invoice_access(user, invoice)
            if not access:
                raise HTTPException(404, "Invoice not found")
            await _unpaid_owner_pays_only(user, access)
        else:
            invoice = await db.provider_invoices.find_one(scope, {"_id": 0, "owner_id": 1, "provider_user_id": 1, "provider_name": 1, "branding": 1})
            if not invoice or user.get("id") not in (invoice.get("owner_id"), invoice.get("provider_user_id")):
                raise HTTPException(404, "Invoice not found")
        snap = dict(invoice.get("branding") or {})
        logo_url = None
        if snap.get("has_logo"):
            provider = await db.users.find_one({"id": invoice.get("provider_user_id")}, {"_id": 0}) or {}
            if capability_granted(await resolve_provider_entitlements(db, provider), branding.CAPABILITY):
                logo_url = branding.logo_read_url(await branding.get_branding(db, invoice["provider_user_id"]))
        return {"display_name": snap.get("business_name") or invoice.get("provider_name"), "tagline": snap.get("tagline"),
                "footer": snap.get("footer"), "logo_url": logo_url}

    @router.get("/provider-invoices")
    async def list_owner_provider_invoices(user=Depends(get_current_user)):
        require_not_minor(user)
        if ppd.enabled():   # FF-27-R010: the invoices this person pays or, as the owner, views
            return [_safe_invoice(row) for row in (await ppd.visible_provider_invoices(db, user))[:500]]
        rows = await db.provider_invoices.find(
            barn_filter(user, {"owner_id": user["id"]}), {"_id": 0},
        ).sort([("created_at", -1)]).to_list(length=500)
        return [_safe_invoice(row) for row in rows]

    def _bank_transfer_available() -> bool:
        return stripe_live_session_enabled("provider_invoice_ach")

    @router.get("/provider-invoices/payment-options")
    async def provider_invoice_payment_options(user=Depends(get_current_user)):
        require_not_minor(user)
        return psf.payment_options(_bank_transfer_available())

    @router.get("/provider-invoices/{invoice_id}/pricing")
    async def provider_invoice_pricing(invoice_id: str, user=Depends(get_current_user)):
        """What the owner will pay: the provider's total plus the platform
        service fee (6%, minimum $2.00), and the bank-transfer price."""
        require_not_minor(user)
        scope = barn_filter(user, {"id": invoice_id})
        invoice = await db.provider_invoices.find_one(scope, {"_id": 0})
        if ppd.enabled():
            access = await _invoice_access(user, invoice)
            if not access:
                raise HTTPException(404, "Invoice not found")
            await _unpaid_owner_pays_only(user, access)
        elif not invoice or user.get("id") not in (invoice.get("owner_id"), invoice.get("provider_user_id")):
            raise HTTPException(404, "Invoice not found")
        from core.billing_projection import project_provider_invoice
        projected = project_provider_invoice(invoice)
        if not projected["collectable"]: raise HTTPException(409, projected["collection_hold"] or "This invoice has no collectable balance")
        return projected["quote"]

    @router.post("/provider-invoices/{invoice_id}/checkout")
    async def checkout_provider_invoice(invoice_id: str, request: Request,
                                        body: Optional[ProviderInvoiceCheckoutIn] = None,
                                        user=Depends(get_current_user)):
        require_not_minor(user)
        rail = (body.payment_rail if body else None) or psf.RAIL_CARD
        payer_access = None
        if ppd.enabled():
            # FF-27-R010: only the current payer pays (404 no access, 403 the owner's view,
            # 409 if who pays changed since the person reviewed it).
            invoice = await db.provider_invoices.find_one(barn_filter(user, {"id": invoice_id}), {"_id": 0})
            payer_access = await ppd.require_provider_invoice_payer(
                db, user, invoice, expected_basis_ref=body.expected_basis_ref if body else None)
        else:
            scope = barn_filter(user, {"id": invoice_id, "owner_id": user["id"]})
            invoice = await db.provider_invoices.find_one(scope, {"_id": 0})
            if not invoice:
                raise HTTPException(404, "Invoice not found")
        if invoice.get("status") != "open":
            raise HTTPException(409, f"Invoice is {invoice.get('status')}, not open for payment.")

        from core.billing_projection import project_provider_invoice
        financial = project_provider_invoice(invoice)
        if not financial["collectable"]: raise HTTPException(409, financial["collection_hold"] or "No balance remains")
        # KYC-3 (§3.5): the payee stored on the invoice — the practitioner's
        # own account, or the practice's — receives the money, decides the
        # block rule, and carries the fee tier.
        payee_row, payee_kind = await payee_rules.load_payee_row(db, invoice)
        connect_account_id = (payee_row or {}).get("stripe_connect_account_id")
        # KYC-1: onboarding incomplete, or an admin hold, refuses payment;
        # a step-up in progress does not while Stripe keeps payouts enabled.
        # KYC-2 adds the last-representative freeze for a practice.
        blocked = payee_rules.checkout_block_reason(payee_row, payee_kind)
        if blocked:
            raise HTTPException(409, blocked)
        # FF-33-R004 PR 1 (Q10 on #1670; FINANCE_FEATURES=payee_continuity): the account the invoice was issued to, or
        # nothing. Refused before anything is held or Stripe is called, so the issue-time account stays recorded.
        if (finance_features.enabled(finance_features.PAYEE_CONTINUITY)
                and payee_rules.account_changed_since_issue(invoice, connect_account_id)):
            raise HTTPException(409, payee_rules.ACCOUNT_CHANGED)

        if rail == psf.RAIL_BANK_TRANSFER and not _bank_transfer_available():
            raise HTTPException(409, "Bank transfer is not available yet; pay by card.")

        is_live = _require_live_provider_payments_guard()
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        # FD-2026-09-28-39: the provider's total is what they receive; the owner
        # pays it plus the platform service fee (6%, rounded up, minimum $2.00)
        # as one amount, and the fee is the application fee on the destination
        # charge. The provider fee tiers no longer apply.
        pricing = psf.pricing(psf.SURFACE_PROVIDER_INVOICES, total_cents(invoice["total"]))
        charge = psf.charge_for_rail(pricing, rail)
        amount_cents = charge["amount_cents"]
        fee_cents = charge["application_fee_cents"]
        base_url = (os.environ.get("APP_BASE_URL") or "http://localhost:3000").rstrip("/")
        billed_by = payee_rules.billed_by(invoice) or "Provider"

        session_params: Dict[str, Any] = {
            "mode": "payment",
            "payment_method_types": psf.STRIPE_PAYMENT_METHOD_TYPES[rail],
            "line_items": [{
                "price_data": {
                    "currency": "usd",
                    "product_data": {"name": f"{billed_by} — {invoice.get('horse_name') or 'service'}"},
                    "unit_amount": amount_cents,
                },
                "quantity": 1,
            }],
            "payment_intent_data": {
                "application_fee_amount": fee_cents,
                "transfer_data": {"destination": connect_account_id},
                "metadata": {"provider_invoice_id": invoice_id, "payee_kind": payee_kind},
            },
            "metadata": {"provider_invoice_id": invoice_id,
                         # FF-33-R001 (Q34 point 4, Q35 on #1670): the account this session pays, so the checkout lookup
                         # compares a lost reply's session directly. Live, with no switch; nothing else changes.
                         DESTINATION_METADATA_KEY: connect_account_id,
                         **({"payer_kind": payer_access["payer_kind"], "payer_id": str(payer_access["payer_id"] or ""),
                             "payer_basis_ref": payer_access["basis_ref"]} if payer_access else {})},
            "success_url": f"{base_url}/billing/provider-invoices/{invoice_id}?paid=1",
            "cancel_url": f"{base_url}/billing/provider-invoices/{invoice_id}",
        }
        if rail == psf.RAIL_BANK_TRANSFER:
            session_params["custom_text"] = {"submit": {"message": psf.ach_authorisation_text("This payment")}}
            session_params["payment_method_options"] = dict(psf.BANK_TRANSFER_PAYMENT_METHOD_OPTIONS)
        from core import financial_effect_claims as effects
        # Before Stripe is called, a hold that can't be saved releases itself (the lead on #1670, 7799748398).
        effect = await effects.claim(db.provider_invoices, invoice, user=user, kind="checkout", release_on_failure=True)
        session = client.v1.checkout.sessions.create(params=session_params, options={"idempotency_key": "provider-checkout:" + effect["id"]})
        session_obj = session if isinstance(session, dict) else session.to_dict()

        if not session_obj.get("id") or not session_obj.get("url"):
            raise HTTPException(409, "The payment attempt is unconfirmed; do not repeat it")
        await effects.complete(db.provider_invoices, invoice, effect, provider_checkout_record(
            session_id=session_obj.get("id"), pricing=pricing, charge=charge, rail=rail, payee_kind=payee_kind,
            connect_account_id=connect_account_id,
            payer=({"kind": payer_access["payer_kind"], "id": payer_access["payer_id"],
                    "basis_ref": payer_access["basis_ref"], "by": user.get("id")} if payer_access else None),
        ), provider_id=session_obj["id"])
        await audit.record(
            action="provider_invoice.checkout_created", user=user, request=request,
            resource_type="provider_invoice", resource_id=invoice_id,
            metadata={"amount_cents": amount_cents, "fee_cents": fee_cents, "is_live": is_live,
                      "payment_rail": rail, "proceeds_cents": pricing["proceeds_cents"],
                      "payee_kind": payee_kind, "payee_id": invoice.get("payee_id")
                      or invoice.get("provider_user_id"),
                      **({"payer_kind": payer_access["payer_kind"], "payer_basis_ref": payer_access["basis_ref"]}
                         if payer_access else {})},
        )
        return {"url": session_obj.get("url"), "stripe_checkout_session_id": session_obj.get("id"),
                "amount_cents": amount_cents, "platform_service_fee_cents": fee_cents, "payment_rail": rail}

    # =========================================================================
    # Webhook — anonymous, signature-verified. A SEPARATE Stripe webhook
    # endpoint/secret from subscriptions (routes/subscriptions.py) — these are
    # one-off provider-invoice Checkout Sessions and Connect account updates,
    # not subscription lifecycle events.
    # =========================================================================

    async def _mark_provider_invoice_paid(invoice_id: str, obj: Dict[str, Any], *, settled: bool = False):
        return await mark_provider_invoice_paid(db, invoice_id, obj, settled=settled)

    async def _mark_provider_invoice_returned(invoice_id: str, obj: Dict[str, Any]):
        """A returned bank transfer leaves the invoice open and unpaid, records
        the returned-payment fee as due, and tells the owner (terms 3.4, 3.6)."""
        existing = await db.provider_invoices.find_one({"id": invoice_id}, {"_id": 0})
        if existing is None:
            return ledger.STATUS_FAILED, f"invoice_missing {invoice_id}", invoice_id
        if not _provider_session_matches(existing, obj) or existing.get('status') not in {'open', 'overdue'}:
            return ledger.STATUS_FAILED, f"invoice_return_requires_reconciliation {invoice_id}", invoice_id
        bound_by_lookup = existing.get('checkout_lookup_bind') or {}
        if (bound_by_lookup and bound_by_lookup.get('session_id') in (None, obj.get('id'))
                and existing.get('stripe_payment_intent_id') not in (None, obj.get('payment_intent'))):
            # A lookup-bound invoice that already records another PaymentIntent keeps it: no fee, no notice, as the
            # authorisation and the paid event refuse it (CodeRabbit on #1714); ordinary checkouts are unchanged.
            return ledger.STATUS_FAILED, f"invoice_state_requires_reconciliation {invoice_id}", invoice_id
        if existing.get('settlement_status') == 'returned': return ledger.STATUS_OK, f"invoice_payment_returned {invoice_id}", invoice_id
        ts = _iso(_now())
        changed = await db.provider_invoices.update_one(
            _provider_event_scope(existing),
            {"$set": {"status": "open", "settlement_status": "returned", "payment_returned_at": ts,
                      "returned_payment_fee_due_cents": psf.RETURNED_PAYMENT_FEE_CENTS,
                      "returned_payment_fee_status": "uncollected",
                      "stripe_payment_intent_id": obj.get("payment_intent") or existing.get("stripe_payment_intent_id")}},
        )
        if changed.matched_count != 1: return ledger.STATUS_FAILED, f"invoice_changed_during_return {invoice_id}", invoice_id
        paid_by = (existing.get("checkout_payer") or {}).get("by")
        for payer_user_id in sorted({*(await _payer_recipients(existing)), *([paid_by] if paid_by else [])}):
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            await in_app_notices.insert_one(db, {
                "id": str(uuid.uuid4()), "user_id": payer_user_id, "event_id": invoice_id, "barn_id": existing.get("barn_id"),
                "event_type": "provider_invoice.payment_returned", "category": "billing",
                "title": f"Bank transfer returned for {existing.get('provider_name') or 'a provider'} invoice",
                "summary": (f"Your bank transfer for the {existing.get('provider_name') or 'provider'} invoice was returned unpaid. "
                            f"The invoice is still due. A ${psf.RETURNED_PAYMENT_FEE_CENTS / 100:.2f} returned-payment fee applies."),
                "link": f"/billing/provider-invoices/{invoice_id}", "link_label": "View invoice",
                "task_id": None, "subject_horse_ids": [existing.get("horse_id")] if existing.get("horse_id") else [],
                "occurred_at": ts, "read_at": None, "created_at": ts,
            })
        return ledger.STATUS_OK, f"invoice_payment_returned {invoice_id}", invoice_id

    @router.post("/webhook/stripe-provider-payments")
    async def provider_payments_webhook(request: Request):
        payload = await request.body()
        sig = request.headers.get("Stripe-Signature")
        secret = os.environ.get("STRIPE_PROVIDER_WEBHOOK_SECRET")
        # Stripe delivers account.updated for Express connected accounts only to an
        # endpoint registered to listen on connected accounts, which has its own
        # signing secret; checkout.session.completed for the destination charge
        # arrives on the platform endpoint. Both post here (cutover plan 4.2).
        connect_secret = os.environ.get("STRIPE_PROVIDER_CONNECT_WEBHOOK_SECRET")
        api_key = os.environ.get("STRIPE_API_KEY")
        if not api_key and _is_production():
            raise HTTPException(500, "STRIPE_API_KEY is required in production.")

        if secret or connect_secret:
            if not secret and _is_production():
                raise HTTPException(500, "STRIPE_PROVIDER_WEBHOOK_SECRET is required in production.")
            try:
                ev_obj = construct_webhook_event_any(
                    payload=payload, sig_header=sig, secrets=(secret, connect_secret), api_key=api_key)
                event = ev_obj if isinstance(ev_obj, dict) else (
                    ev_obj.to_dict() if hasattr(ev_obj, "to_dict") else dict(ev_obj))
            except Exception as ex:
                logger.warning("stripe-provider-payments webhook signature invalid: %s", ex)
                raise HTTPException(400, "Invalid webhook signature.")
        else:
            if _is_production():
                raise HTTPException(500, "STRIPE_PROVIDER_WEBHOOK_SECRET is required in production.")
            try:
                import json
                event = json.loads(payload or b"{}")
            except Exception as ex:
                logger.warning("stripe-provider-payments webhook parse failed (dev): %s", ex)
                raise HTTPException(400, "Invalid webhook payload.")

        event_type = event.get("type") or ""
        claim = await ledger.claim(db, "provider_billing_events", event)
        if claim == ledger.CLAIM_DUPLICATE:
            return {"ok": True, "duplicate": True}

        obj = (event.get("data") or {}).get("object") or {}
        outcome, summary, resource_id = ledger.STATUS_IGNORED, f"ignored {event_type}", None
        try:
            if event_type == "checkout.session.completed":
                invoice_id = (obj.get("metadata") or {}).get("provider_invoice_id")
                if not invoice_id:
                    summary = "checkout_without_invoice_metadata"
                elif obj.get("payment_status") == "unpaid":
                    # Bank transfer: authorised, not yet settled (terms 3.5).
                    existing = await db.provider_invoices.find_one({'id': invoice_id}, {'_id': 0})
                    bound_by_lookup = (existing or {}).get('checkout_lookup_bind') or {}
                    if not _provider_session_matches(existing, obj) or existing.get('status') not in {'open', 'overdue'} or existing.get('settlement_status') == 'returned':
                        outcome, summary, resource_id = ledger.STATUS_FAILED, f"invoice_session_requires_reconciliation {invoice_id}", invoice_id
                    elif (bound_by_lookup and bound_by_lookup.get('session_id') in (None, obj.get('id'))
                          and existing.get('stripe_payment_intent_id') not in (None, obj.get('payment_intent'))):
                        # A lookup-bound invoice that already records another PaymentIntent keeps it, as the paid
                        # event's check does (_mark_provider_invoice_paid); ordinary checkouts are unchanged.
                        outcome, summary, resource_id = ledger.STATUS_FAILED, f"invoice_state_requires_reconciliation {invoice_id}", invoice_id
                    else:
                        changed = await db.provider_invoices.update_one(_provider_event_scope(existing),
                            {"$set": {"settlement_status": "processing", "authorized_at": _iso(_now()), "stripe_payment_intent_id": obj.get("payment_intent")}})
                        outcome, summary, resource_id = (ledger.STATUS_OK if changed.matched_count == 1 else ledger.STATUS_FAILED), f"invoice_awaiting_settlement {invoice_id}", invoice_id
                else:
                    outcome, summary, resource_id = await _mark_provider_invoice_paid(invoice_id, obj)

            elif event_type == "checkout.session.async_payment_succeeded":
                invoice_id = (obj.get("metadata") or {}).get("provider_invoice_id")
                if invoice_id:
                    outcome, summary, resource_id = await _mark_provider_invoice_paid(invoice_id, obj, settled=True)
                else:
                    summary = "checkout_without_invoice_metadata"

            elif event_type == "checkout.session.async_payment_failed":
                invoice_id = (obj.get("metadata") or {}).get("provider_invoice_id")
                if invoice_id:
                    outcome, summary, resource_id = await _mark_provider_invoice_returned(invoice_id, obj)
                else:
                    summary = "checkout_without_invoice_metadata"

            elif (event_type == "checkout.session.expired"
                  and finance_features.enabled(finance_features.PROVIDER_CHECKOUT_LOOKUP)):
                # FF-33-R001 PR 4: the recorded session's unpaid expiry releases the invoice's hold, behind the provider
                # lookup's switch (Q36 on #1714). Switched off, the event is ignored as before.
                invoice_id = (obj.get("metadata") or {}).get("provider_invoice_id")
                if invoice_id:
                    outcome, summary, resource_id = await expire_provider_checkout(db, invoice_id, obj)
                else:
                    # Ignored, as this endpoint answers its other checkout events with no provider invoice named:
                    # the platform's other checkout sessions reach it too (the barn webhook records its own failed).
                    summary = "checkout_without_invoice_metadata"

            elif event_type == "account.updated":
                # KYC-1: writes the seven-state payout_eligibility object plus the
                # legacy four-value status, and handles step-up notification.
                if obj.get("id"):
                    elig = await kyc.apply_account_update(db, obj, request=request)
                    summary = f"account_{'ignored' if elig is None else 'synced'} {obj['id']}"  # ignored: no row is its owner
                    outcome, resource_id = ledger.STATUS_OK, obj["id"]

            elif payouts.is_payout_event(event_type):
                # FD-2026-09-19-01 slot (d) and its tripwire: Stripe reports the
                # connected account's payouts here (the connected-account endpoint
                # subscribes to payout.*); each one is recorded against the
                # provider or practice that owns the account.
                await payouts.record_payout_event(db, event, request=request)
                outcome, summary, resource_id = ledger.STATUS_OK, f"payout_recorded {obj.get('id')}", obj.get("id")
        except Exception as ex:
            logger.exception("stripe-provider-payments webhook handler failed event=%s type=%s", event.get("id"), event_type)
            await ledger.finalize(db, "provider_billing_events", event, ledger.STATUS_FAILED,
                                  summary=f"handler_exception {event_type}", error_class=type(ex).__name__)
            raise HTTPException(500, "Webhook handler failed; retry expected.")

        await ledger.finalize(db, "provider_billing_events", event, outcome, summary=summary, resource_id=resource_id)
        return {"ok": True}

    from core.finance_editor_commands import register as register_finance_editors
    register_finance_editors(router, db, get_current_user, "provider")

    return router


async def run_daily_invoice_automation(db) -> Dict[str, Any]:
    """Entry point for the lifespan loop (FD-2026-09-28-38 item 5)."""
    r = build_router(db=db, get_current_user=lambda: None)
    return await r.run_invoice_automation()
