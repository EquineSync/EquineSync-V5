"""routes/billing.py — invoice bookkeeping.

Extracted from routes/operations.py (Phase 3F) as a lift-and-shift of invoice
list/create + a mark-as-paid status flip.

Phase 9A update: invoice **create** now uses typed/normalized line items and is
server-authoritative on money — it computes `subtotal`/`discount`/`tax_rate`/
`tax_amount`/`total` from the line items and **ignores any client-supplied
total**. `/invoices/{id}/pay` remains bookkeeping-only (a status flip to
"paid"); list/scoping/audit behavior is unchanged.

Scope note (historical): this tier was **invoice bookkeeping only** — no payment
processor — until G1. The founder flagged that as its own gap once provider
payments and trainer packages moved real money through Stripe Connect (see
core/provider_payments.py's docstring). This module now closes it with the same
shape those two surfaces already proved:

  * `POST /billing/connect/onboarding-link` — a barn admin/owner/manager onboards
    the *barn's* Stripe Connect Express account (stored on the barn's `barns`
    document, the same platform-level barn record the tenancy gate, dunning, and
    subscriptions already read — not on any one staff user, because the barn is
    the legal payee, per D4's Legal-Payee Principle).
  * `POST /invoices/{id}/checkout` — the invoice's owner pays via Stripe Checkout
    using the standard Connect "destination charge" pattern (the platform's
    Checkout Session collects; Stripe transfers the barn's share to its Connected
    Account). Runs `_enforce_payment_guard` — this IS collecting money, exactly
    what that guard exists for.
  * `POST /webhook/stripe-barn-invoices` (routes/barn_invoice_payments.py — a
    separate mixed-auth router so the anonymous webhook isn't behind the facility
    gate) marks the invoice paid and records `stripe_payment_intent_id`, which is
    the precondition `/stripe-refund` below always required but nothing wrote.

`/invoices/{id}/pay` stays as the bookkeeping-only mark-as-paid flip for barns
that collect outside the platform. The FD-OPS-024 void/refund/credit trio stays
bookkeeping-only too; `/stripe-refund` is the processor-backed reversal.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import unicodedata
from contextlib import nullcontext
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlencode, quote

import stripe
from core import invoice_aging
from core import facility_invoice_tax as facility_tax
from core import invoice_documents
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, field_validator, model_validator

from core.tenancy import barn_filter, find_barn_doc, stamp_barn
from core.active_barn import strict_membership_reads
from core.horse_scope import NOT_MERGED
from core.minor_communication import resolve_delivery_recipients
from core import invoice_email_delivery
from mailer import send as mailer_send
from core import audit
from core import barn_grants
from core import provider_kyc as kyc
from core import billing_access
from core import invoice_notices
from core import invoice_attachments
from core import trainer_billing_authority as tba
from core.billing_projection import enrich_invoices
from core import invoice_financial_commands as financial_commands
from core import checkout_release
from core import finance_features
from core import billing_responsibility as br
from core.invoice_create_receipts import create_or_replay, lookup_receipt
from core import provider_payouts as payouts
from core import barn_platform_fee as barn_fee
from core import platform_service_fee as psf
from core.provider_payments import CONNECT_STATUS_NOT_STARTED
from core.stripe_client import (
    stripe_client,
    stripe_key_mode,
    stripe_live_session_enabled,
    stripe_value as _stripe_value,
)
from core.minor_safety import (
    DECISION_ALLOW,
    MINOR_STATUS_ADULT,
    MINOR_STATUS_MINOR_13_TO_17,
    MINOR_STATUS_UNDER_13,
    MINOR_STATUS_UNKNOWN,
    STUDENT_PROFILE_COLLECTION,
    WORKFLOW_PAYMENT,
    audit_safe_guardian_minor_metadata,
    guardian_minor_public_error_detail,
    guardian_minor_workflow_gate,
    load_guardian_minor_authority_rows,
    load_verified_guardian_linked_students,
    minor_status_for_student,
    normalize_minor_status,
    student_workflow_scope,
)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


from core import invoice_service_periods as service_periods


class LineItem(BaseModel):
    # extra="allow" preserves any legacy keys (e.g. a bare {"label","amount"})
    model_config = ConfigDict(extra="allow")
    description: Optional[str] = None
    label: Optional[str] = None        # legacy alias for description
    quantity: Optional[Decimal] = None
    unit_amount: Optional[Decimal] = None
    amount: Optional[Decimal] = None
    service_from: Optional[str] = None
    service_through: Optional[str] = None

    @model_validator(mode="after")
    def valid_service_period(self):
        service_periods.period(self.model_dump())
        return self


class InvoiceActionBody(BaseModel):
    reason: str = Field(..., min_length=1, max_length=500)


class RefundInvoiceBody(InvoiceActionBody):
    amount: Optional[FiniteFloat] = Field(None, gt=0, description="Partial refund/credit amount; omit for the full total.")


def _invoice_date(value: str) -> str:
    """Keep invoice dates as canonical calendar dates, including legacy sends."""
    try:
        if not isinstance(value, str) or len(value) != 10 or date.fromisoformat(value).isoformat() != value:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("Enter a valid date in YYYY-MM-DD format") from None
    return value


class InvoiceAttachmentRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    private_draft_id: str = Field(..., min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    private_attachment_id: str = Field(..., min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


class InvoiceIn(BaseModel):
    request_id: Optional[str] = Field(None, min_length=12, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    payer_assignment_id: Optional[str] = None
    payer_assignment_version: Optional[int] = Field(None, gt=0)
    owner_id: str
    horse_id: Optional[str] = None
    rider_id: Optional[str] = None
    student_profile_id: Optional[str] = None
    billing_agreement_id: Optional[str] = None
    guardian_guard_scope_reference: Optional[str] = None
    guardian_state_token: Optional[str] = None
    billing_policy_version: Optional[str] = None
    items: List[LineItem]
    service_from: Optional[str] = None
    service_through: Optional[str] = None
    attachment_refs: List[InvoiceAttachmentRef] = Field(default_factory=list, max_length=20)
    # Accepted for backward-compatibility but IGNORED — the server computes the
    # authoritative total from the line items (Phase 9A).
    total: Optional[FiniteFloat] = None
    due_date: Optional[str] = None
    tax_review_version: Optional[str] = Field(None, pattern=r"^[a-f0-9]{64}$")
    aging_basis_version: Optional[str] = Field(None, pattern=r"^[a-f0-9]{64}$")
    # Founder notes, 30 Sep 2026: an issue date beside the due date, defaulting
    # to the day it is created; a draft sent later may move it to the send date.
    issue_date: Optional[str] = None
    status: str = "open"  # open, paid, overdue, draft
    notes: Optional[str] = None
    discount: FiniteFloat = 0.0   # absolute amount, clamped to 0..subtotal
    tax_rate: FiniteFloat = 0.0   # percentage applied to (subtotal - discount)

    @field_validator("due_date")
    @classmethod
    def valid_due_date(cls, value):
        return _invoice_date(value) if value is not None and value.strip() else None

    @model_validator(mode="after")
    def require_due_date_before_issue(self):
        service_periods.period(self.model_dump())
        if self.attachment_refs and (self.status != "draft" or not self.request_id):
            raise ValueError("Save attachments with a stable draft request before reviewing and sending")
        pairs = [(r.private_draft_id, r.private_attachment_id) for r in self.attachment_refs]
        if len(set(pairs)) != len(pairs):
            raise ValueError("Choose each attachment once")
        if self.status != "draft" and self.due_date is None:
            raise ValueError("A due date is required before issuing an invoice")
        return self

    @field_validator("issue_date")
    @classmethod
    def valid_issue_date(cls, value):
        return _invoice_date(value) if value is not None else value


class SendInvoiceIn(BaseModel):
    """Send (or re-send) an invoice to its owner. A draft becomes open. When the
    staff member chose to re-date a draft to its send date, `issue_date` carries
    the new date; otherwise the stored issue date stands."""
    issue_date: Optional[str] = None
    due_date: Optional[str] = None
    tax_review_version: Optional[str] = Field(None, pattern=r"^[a-f0-9]{64}$")
    aging_basis_version: Optional[str] = Field(None, pattern=r"^[a-f0-9]{64}$")
    # A retry of this command replays its receipt. A deliberate resend uses a
    # new id. Legacy callers without an id retain explicit resend semantics.
    request_id: Optional[str] = Field(None, min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")

    attachment_review_hash: Optional[str] = Field(None, pattern=r"^[a-f0-9]{64}$")

    @field_validator("issue_date", "due_date")
    @classmethod
    def valid_issue_date(cls, value):
        return _invoice_date(value) if value is not None else value


class QuickItemIn(BaseModel):
    request_id: Optional[str] = Field(None, min_length=12, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    """A barn's reusable invoice line (board, a service) for the quick-add
    multi-select on the New invoice form."""
    description: str = Field(..., min_length=1, max_length=120)
    unit_amount: FiniteFloat = Field(..., gt=0)


class CatalogItemIn(BaseModel):
    request_id: Optional[str] = Field(None, min_length=12, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    """Barn service catalogue (approved 27 Sep 2026): a named thing the barn
    sells, with a price and a billing kind. `recurring` items are attached to
    an owner or horse as a monthly charge; `per_occurrence` items are picked
    onto an invoice when they happen."""
    description: str = Field(..., min_length=1, max_length=120)
    unit_amount: FiniteFloat = Field(..., gt=0)
    billing_kind: Literal["per_occurrence", "recurring"] = "per_occurrence"
    # "board" marks a board level (stall, pasture, dry lot): a monthly item a
    # horse is on one of at a time, changed by a board move (27 Sep 2026).
    category: Optional[Literal["board"]] = None


class CatalogItemUpdate(BaseModel):
    description: Optional[str] = Field(None, min_length=1, max_length=120)
    unit_amount: Optional[FiniteFloat] = Field(None, gt=0)
    billing_kind: Optional[Literal["per_occurrence", "recurring"]] = None
    active: Optional[bool] = None
    category: Optional[Literal["board", "none"]] = None  # "none" clears it


class InvoiceRefundIn(BaseModel):
    amount: Optional[FiniteFloat] = None
    reason: Optional[str] = None


# "draft" (30 Sep 2026 founder notes): saved, not sent; invisible to the owner,
# never payable, becomes "open" when sent.
_VALID_STATUS = {"open", "paid", "overdue", "draft"}
INVOICE_NUMBER_PREFIX = "INV"
# FD-OPS-024 — barn-tier refund/void/credit authority: "Barn Owner, Barn
# Manager, all trainer accounts may issue refunds, credits, and voids
# relative to their individual accounts client base". Extended from the
# original {admin, barn_manager} (which only ever gated invoice.pay) to add
# barn_owner and trainer for the three new mutation endpoints below; `admin`
# and `barn_manager` keep their existing invoice.pay authority unchanged.
_FINANCIAL_ROLES = {"admin", "barn_owner", "barn_manager", "trainer"}
# FD-2026-10-02-43 item 6 (as clarified): a trainer has this authority over
# their own program, the invoices they raised (`created_by_user_id`). Over the
# facility's invoices, management holds it by role and anyone else on staff
# only while the facility's owner or manager has named them
# (core/barn_grants.require_invoice_authority, which the five routes call).
# Stripe-processor refund reason enum (stripe-refund endpoint below only —
# the bookkeeping-only /refund endpoint above doesn't touch Stripe so it has
# no such constraint).
_STRIPE_REFUND_REASONS = {"duplicate", "fraudulent", "requested_by_customer"}

# Who may onboard the *barn's* Stripe Connect account (G1 barn invoice
# collection). This is the barn's own payout identity — a legal/financial act
# on behalf of the facility — so it's the barn-management set (`barn:manage`
# = admin/barn_manager) plus barn_owner, and deliberately NOT trainer even
# though trainer is in _FINANCIAL_ROLES: a trainer may issue/void/refund
# client invoices for their own book, but does not own the barn's bank
# account (trainers have their own person-level Connect account for
# packages — routes/trainer_billing_packages.py).
_BARN_CONNECT_ROLES = {"admin", "barn_owner", "barn_manager"}
_LIVE_KEY_MODES = {"restricted_live", "secret_live"}


def _require_barn_connect_actor(user):
    billing_access.require_not_minor(user)  # FD-2026-10-02-41 applies before financial reads or onboarding.
    if user.get("role") not in _BARN_CONNECT_ROLES:
        raise HTTPException(403, "Barn owner or manager access required")


logger = logging.getLogger("equinesync.billing")


class ConnectOnboardingIn(BaseModel):
    """D4 (Legal-Payee Principle): the payout recipient is whoever is legally
    entitled to the money. A barn is almost always a business entity, but a
    sole-proprietor stable exists too, so this is asked — not assumed — at
    account creation, same as the provider/trainer surfaces. Only asked at
    *creation*; changing it afterward is a material legal-entity change that
    needs its own reviewed flow, not a silent PATCH."""
    business_type: Literal["individual", "company"] = "company"


class InvoiceCheckoutIn(BaseModel):
    """FD-2026-09-28-39: the rail is chosen in EquineSync's own UI before the
    Checkout Session exists; amount and application fee differ by rail."""
    payment_rail: Literal["card", "bank_transfer"] = "card"
    payer_assignment_version: Optional[int] = Field(None, gt=0)


_BARN_PROJECTION_FOR_FEE = {
    "_id": 0, "id": 1, "name": 1, "stripe_connect_account_id": 1, "stripe_connect_status": 1,
    barn_fee.POLICY_FIELD: 1, "payout_eligibility": 1,
}

# Who may see the fee preview besides the paying owner: the roles that
# manage the barn's invoices (same set that can void/refund/credit them).
_FEE_PREVIEW_STAFF_ROLES = _BARN_CONNECT_ROLES | {"trainer"}


def _barn_fee_preview(existing: Dict[str, Any], barn: Dict[str, Any], *, proceeds_cents=None) -> Dict[str, Any]:
    """FD-2026-09-28-39: the platform service fee on a barn invoice is 5% of the
    invoice total, rounded up, minimum $2.00, no cap, paid by the owner on top
    of the total, so the barn receives its total exactly. This replaced the
    8 Sep 2026 barn policy (0.75% capped at $25, per-barn overrides and
    waivers, core/barn_platform_fee.py), which is kept only for the history
    and refunds of invoices collected under it. The keys the preview route and
    its readers use are kept; the new ones carry the buyer's figures."""
    amount = proceeds_cents if proceeds_cents is not None else _cents(_money(existing.get("total") or 0))
    pricing = psf.pricing(psf.SURFACE_BARN_INVOICES, amount)
    return {
        "amount_cents": amount,
        "fee_cents": pricing["platform_service_fee_cents"],
        "net_to_barn_cents": amount,
        "bps": pricing["platform_service_fee_bps"],
        "cap_cents": None,
        "capped": False,
        "min_fee_cents": pricing["platform_service_fee_min_cents"],
        "mode": "fee_inclusive_buyer_paid",
        "source": "FD-2026-09-28-39",
        "buyer_price_cents": pricing["buyer_price_cents"],
        "ach_discount_cents": pricing["ach_discount_cents"],
        "ach_price_cents": pricing["ach_price_cents"],
        "pricing_version": pricing["pricing_version"],
    }


def checkout_session_record(existing: Dict[str, Any], *, session_id: str, connect_account_id: str,
                            fee_view: Dict[str, Any], pricing: Dict[str, Any], charge: Dict[str, Any],
                            rail: str, is_live: bool) -> Dict[str, Any]:
    """What a barn invoice records once Stripe answers its checkout with a session.
    The checkout route writes it; an operator's lookup of a checkout whose reply
    was lost (FF-33-R001) writes the same, so the session's webhooks finish either."""
    return {
        "stripe_checkout_session_id": session_id,
        "stripe_destination_account_id": connect_account_id,
        "platform_fee_cents": charge["application_fee_cents"],
        "platform_fee_bps": fee_view["bps"],
        "platform_fee_cap_cents": None,
        "platform_fee_policy_mode": fee_view["mode"],
        "platform_fee_policy_source": fee_view["source"],
        "platform_fee_status": barn_fee.FEE_STATUS_PENDING,
        "platform_fee_is_live": is_live,
        "platform_service_fee_cents": charge["application_fee_cents"],
        "buyer_price_cents": pricing["buyer_price_cents"],
        "discount_cents": charge["discount_cents"],
        "amount_charged_cents": charge["amount_cents"],
        "payment_rail": rail,
        "settlement_status": "awaiting_authorization" if rail == psf.RAIL_BANK_TRANSFER else None,
        "pricing_version": psf.PRICING_VERSION,
        "guardian_guard_scope_reference": existing.get("guardian_guard_scope_reference"),
        "guardian_guard_state_token": existing.get("guardian_guard_state_token"),
    }


def _barn_bank_transfer_available() -> bool:
    return stripe_live_session_enabled("barn_invoice_ach")


def _require_live_barn_invoices_guard() -> bool:
    """Same founder-readiness shape as every other G1 money surface: a
    test/dev key is never gated (provable end-to-end first); a live key
    needs STRIPE_LIVE_BARN_INVOICES_ENABLED on top of the mode check."""
    mode = stripe_key_mode(os.environ.get("STRIPE_API_KEY"))
    if mode not in _LIVE_KEY_MODES:
        return False
    if not stripe_live_session_enabled("barn_invoices"):
        raise HTTPException(
            503, "Live barn invoice collection requires founder readiness approval before it can be enabled.")
    return True



def _barn_collection_policy(barn: Dict[str, Any]) -> Dict[str, Any]:
    """Read-only readiness shared by the invoice quote and final checkout gate.

    Connect's existing active/step-up policy is retained. No provider API is
    consulted, and private account identifiers or KYC details are not projected.
    """
    hold, code = None, 409
    name = barn.get("name")
    if not isinstance(name, str) or not name.strip() or not barn.get("id"):
        hold = "Payment recipient details require review. Contact the issuer."
    else:
        try:
            blocked = kyc.checkout_block_reason(barn)
        except (TypeError, AttributeError, ValueError):
            blocked = "unknown"
        if blocked:
            hold = "This barn is not currently ready to receive online payments. Contact the issuer."
    mode = stripe_key_mode(os.environ.get("STRIPE_API_KEY"))
    if not hold and mode not in {"secret_test", "restricted_test", "secret_live", "restricted_live"}:
        hold, code = "Online payment configuration is unavailable. Contact the issuer.", 503
    if not hold:
        try:
            _require_live_barn_invoices_guard()
        except HTTPException as exc:
            hold, code = exc.detail, exc.status_code
    options = psf.payment_options(_barn_bank_transfer_available()) if not hold else {"rails": []}
    return {"status": "unavailable" if hold else "ready", "rails": [{**row, "enabled": True} for row in options["rails"]],
            "hold": hold, "http_status": code}


def _require_barn_collection_policy(barn: Dict[str, Any], rail: str) -> None:
    policy = _barn_collection_policy(barn)
    if policy["hold"]:
        raise HTTPException(policy["http_status"], policy["hold"])
    if rail not in {row["rail"] for row in policy["rails"] if row.get("enabled") is True}:
        raise HTTPException(409, "This payment method is not currently available. Review the payment options.")


def money_text(x) -> str:
    try:
        return f"${float(x or 0):,.2f}"
    except (TypeError, ValueError):
        return "$0.00"


def _money(x) -> float:
    return round(float(x) + 0.0, 2)


def _cents(amount: float) -> int:
    return int(round(_money(amount) * 100))


def _today_iso() -> str:
    return _now_utc().date().isoformat()


CATALOG_COLLECTION = "invoice_quick_items"  # the 30 Sep quick items grew into the catalogue; same rows


def catalog_view(row: Dict[str, Any]) -> Dict[str, Any]:
    """A catalogue row as the app reads it; rows written before the catalogue
    existed are per-occurrence and active."""
    return {
        "id": row.get("id"), "barn_id": row.get("barn_id"),
        "description": row.get("description"), "unit_amount": row.get("unit_amount"),
        "billing_kind": row.get("billing_kind") or "per_occurrence",
        "category": row.get("category") or None,
        "active": row.get("active", True) is not False,
        "price_history": row.get("price_history") or [],
        "created_at": row.get("created_at"), "updated_at": row.get("updated_at"),
    }


async def resolve_catalog_lines(db, user, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """A line that references the catalogue takes the item's current name and
    price, so a price change applies forward to every recurring charge that
    carries the reference. Lines without a reference, or whose item is gone or
    retired, are left exactly as stored."""
    ids = sorted({li.get("catalog_item_id") for li in items if li.get("catalog_item_id")})
    if not ids:
        return items
    rows = await db[CATALOG_COLLECTION].find(barn_filter(user, {"id": {"$in": ids}}), {"_id": 0}).to_list(length=500)
    by_id = {r["id"]: catalog_view(r) for r in rows}
    out = []
    for li in items:
        item = by_id.get(li.get("catalog_item_id"))
        if not item or not item["active"]:
            out.append(li)
            continue
        # Re-price the quantity, never carry a previously computed amount as
        # an override. The same exact-cent policy applies as manual entry.
        out.append(_normalize_line(LineItem(**{
            **li, "description": item["description"], "quantity": li.get("quantity") if li.get("quantity") is not None else 1,
            "unit_amount": item["unit_amount"], "amount": None,
        })))
    return out


async def notify_owner_billing(db, *, owner_id: str, title: str, summary: str, event_type: str, event_id: str,
                               horse_id: Optional[str], actor: Dict[str, Any], new_id, source_kind: str,
                               barn_name: Optional[str] = None, notice_attempt=None) -> Dict[str, Any]:
    """One path for telling an owner about the barn's billing: an inbox row,
    then email through the minor-safety chokepoint under the barn's name. Mail
    never blocks the caller; the outcome is returned for the staff toast."""
    now = _now_utc()
    if barn_name is None:
        barn = await find_barn_doc(db, actor.get("barn_id") or "primary", {"_id": 0, "name": 1}) or {}
        barn_name = barn.get("name") or "Your barn"
    notification_id = new_id()
    link = "/my-bills"
    if source_kind == "barn_invoice":
        link += "?" + urlencode({"invoice_id": event_id, "facility_id": actor.get("barn_id") or "primary"})
    in_app = {"status": "created", "notification_id": notification_id}
    notification = {
            "id": notification_id, "user_id": owner_id, "event_id": event_id,
            "event_type": event_type, "category": "billing",
            "title": title, "summary": summary,
            "link": link, "link_label": "View invoice" if source_kind == "barn_invoice" else "View billing",
            "task_id": None, "subject_horse_ids": [horse_id] if horse_id else [],
            "occurred_at": _iso(now), "read_at": None, "created_at": _iso(now),
        }
    if notice_attempt:
        in_app = await invoice_notices.inbox(db, notice_attempt, notification)
    else:
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        try:
            written = await in_app_notices.insert_one(db, notification)
            routed = in_app_notices.outcome(written)
            if routed:   # founder C47 PR 2: held, or only the guardians got it; never recorded as created
                in_app = {"status": "held" if routed == in_app_notices.HELD else "guardian_copies"}
        except Exception:
            in_app = {"status": "unknown"}
            logger.exception("barn billing in-app notice outcome unknown kind=%s id=%s", source_kind, event_id)
    # The synchronous mailer can confirm provider acceptance, never delivery.
    # Keep the legacy `emails` count, but count only accepted messages with a
    # provider receipt. Do not expose email addresses or provider error bodies.
    email = {"status": "not_attempted", "attempted": 0, "provider_accepted": 0,
             "delivered": 0, "failed": 0, "disabled": 0, "sandbox": 0,
             "unknown": 0, "held": 0, "outcomes": []}
    if notice_attempt:
        # Once dispatch begins, an interruption cannot prove email was absent.
        await invoice_notices.channel(db, notice_attempt, 'email', {**email, 'status': 'unknown'})
    try:
        resolved = await resolve_delivery_recipients(
            db, channel="email", recipient_user_ids=[owner_id],
            source={"kind": source_kind, "id": event_id}, template=None, actor_user=actor,
        )
    except Exception:
        logger.exception("barn billing notice recipient resolution failed kind=%s id=%s", source_kind, event_id)
        email["status"] = "failed"
        email["reason"] = "recipient_resolution_failed"
        return {"inbox": in_app["status"] == "created", "in_app": in_app,
                "emails": 0, "email": email}

    email["held"] = len(resolved.get("held") or [])
    email["outcomes"].extend({"user_id": h.get("user_id"), "status": "held", "reason": h.get("reason")}
                             for h in resolved.get("held") or [])
    deliveries = resolved.get('deliveries') or []
    dispatch_ids = []
    if notice_attempt:
        try:
            dispatch_ids = await invoice_email_delivery.prepare(db, notice_attempt, deliveries, email['held'])
        except Exception:
            # No provider request begins unless its exact recipient identity
            # was durably stored. Do not automatically retry this send claim.
            email['status'] = 'held'
            email['reason'] = 'delivery_identity_unavailable'
            return {'inbox': in_app['status'] == 'created', 'in_app': in_app, 'emails': 0, 'email': email}
    base_url = (os.environ.get("APP_BASE_URL") or "http://localhost:3000").rstrip("/")
    for index, d in enumerate(deliveries):
        outcome = {"user_id": d.get("user_id"), "status": "unknown"}
        email["attempted"] += 1
        try:
            owner = await db.users.find_one({"id": d.get("user_id")}, {"_id": 0, "full_name": 1}) or {}
            result = await mailer_send(
                d["address"], title, template="barn_invoice_notice",
                preserve_ambiguity=True,
                **({'invoice_notice_dispatch': dispatch_ids[index]} if notice_attempt else {}),
                variables={"barn_name": barn_name, "title": title, "summary": summary,
                           "owner_name": owner.get("full_name") or "there",
                           "invoice_url": f"{base_url}{link}"},
            )
            result = result if isinstance(result, dict) else {}
            status = result.get("status")
            if status in {"sent", "provider_accepted"} and result.get("id") and not result.get("dev"):
                outcome.update(status="provider_accepted", provider_id=str(result["id"]))
            elif status == "dev_logged":
                outcome["status"] = "disabled"
            elif status == "sandbox":
                outcome["status"] = "sandbox"
            elif status == "error":
                outcome["status"] = "failed"
                if result.get("reason") == "render_failed":   # FF-29-R007: nothing was handed to the provider
                    outcome["reason"] = "render_failed"
        except Exception:
            # A transport exception may have occurred after provider acceptance.
            # Leave it unknown rather than implying that a blind retry is safe.
            logger.exception("barn billing notice mail outcome unknown kind=%s id=%s", source_kind, event_id)
        if notice_attempt:
            try:
                await invoice_email_delivery.record_transport(db, dispatch_ids[index], outcome)
            except Exception:
                # The send outcome remains its observed synchronous result;
                # missing durable correlation cannot be guessed by a webhook.
                logger.warning('Invoice email transport evidence needs reconciliation')
        email[outcome["status"]] += 1
        email["outcomes"].append(outcome)
    statuses = {o["status"] for o in email["outcomes"]}
    email["status"] = next(iter(statuses)) if len(statuses) == 1 else ("partial" if statuses else "not_attempted")
    return {"inbox": in_app["status"] == "created", "in_app": in_app,
            "emails": email["provider_accepted"], "email": email}


async def notify_owner_barn_invoice(db, invoice: Dict[str, Any], *, actor: Dict[str, Any], new_id, request_id=None) -> Dict[str, Any]:
    """Founder notes, 30 Sep 2026: sending an invoice tells the owner. Shared
    by Send on the staff form and the monthly recurring run."""
    if invoice.get("payer_assignment_id"):
        governed_send = bool(request_id and invoice.get("tax_details"))
        try:
            with strict_membership_reads() if governed_send else nullcontext():
                await br.resolve_assignment(db, actor, invoice)
        except HTTPException as err:
            if governed_send and err.status_code != 409:
                raise
            delivery = {"inbox": False, "emails": 0, "in_app": {"status": "held", "reason": "responsibility_changed"},
                        "email": {"status": "held", "attempted": 0, "provider_accepted": 0, "delivered": 0, "held": 1,
                                  "outcomes": [{"status": "held", "reason": "responsibility_changed"}]}, "attempted_at": _iso(_now_utc())}
            if request_id:
                attempt, _ = await invoice_notices.begin(db, invoice, actor, request_id, held_delivery=delivery)
                return attempt.get("original_delivery") or invoice_notices.projection(attempt)
            await db.invoices.update_one(barn_filter(actor, {"id": invoice["id"], "sent_at": invoice.get("sent_at"),
                "last_delivery.request_id": {"$exists": False}}), {"$set": {"last_delivery": delivery}})
            return delivery
    barn = await find_barn_doc(db, actor.get("barn_id") or "primary", {"_id": 0, "name": 1}) or {}
    barn_name = barn.get("name") or "Your barn"
    title = f"Invoice {invoice.get('invoice_number') or ''} from {barn_name}".replace("  ", " ").strip()
    # Match the current payer projection, including linked credits and any
    # recorded allocation. The issued service total is not the buyer's price.
    projected = (await enrich_invoices(db, [invoice]))[0]["financial_projection"]
    pricing = projected.get("quote")
    if projected.get("collectable") and pricing:
        buyer = f"${Decimal(pricing['buyer_price_cents']) / 100:,.2f}"
        fee = f"${Decimal(pricing['platform_service_fee_cents']) / 100:,.2f}"
        summary = (f"{buyer} due {invoice.get('due_date')} "
                   f"(regular price including {fee} platform service fee). "
                   "Open My Bills to review current payment options.")
    elif not projected.get("collection_hold") and projected.get("remaining_service_amount_cents") == 0:
        summary = "No remaining service balance. Open My Bills to view this invoice."
    else:
        summary = "Payment amount requires issuer review. Open My Bills to view this invoice."
    attempt, fresh = await invoice_notices.begin(db, invoice, actor, request_id or f"recurring:{invoice['id']}")
    if not fresh:
        return attempt.get('original_delivery') or invoice_notices.projection(attempt)
    delivery = await notify_owner_billing(
        db, owner_id=invoice.get("owner_id"), title=title, summary=summary, event_type="barn_invoice.sent",
        event_id=invoice["id"], horse_id=invoice.get("horse_id"), actor=actor, new_id=new_id,
        source_kind="barn_invoice", barn_name=barn_name, notice_attempt=attempt)
    delivery = await invoice_notices.finish(db, attempt, delivery["email"])
    # Recurring invoices use this helper too. Their channel outcomes must not
    # disappear just because the monthly run only returns generation counts.
    return delivery


async def next_invoice_number(db, barn_id: str) -> str:
    """Per-barn sequence, INV-0001 upward (founder notes 30 Sep 2026, F-27-4):
    the UUID stays the record id; this is what people read and quote."""
    key = f"invoice_number:{barn_id or 'primary'}"
    row = await db.counters.find_one_and_update(
        {"id": key}, {"$inc": {"seq": 1}}, upsert=True, return_document=ReturnDocument.AFTER,
    )
    if not row:
        await db.counters.insert_one({"id": key, "seq": 1})
        seq = 1
    else:
        seq = int(row.get("seq") or 1)
    return f"{INVOICE_NUMBER_PREFIX}-{seq:04d}"


def invoice_delivery_state(inv: Dict[str, Any]) -> str:
    """What the list shows beside the amount: draft, sent (not viewed),
    viewed, paid, overdue, void, refunded."""
    status = inv.get("status")
    if status in ("draft", "paid", "overdue", "void", "refunded", "partially_refunded"):
        return status
    if inv.get("viewed_at"):
        return "viewed"
    if inv.get("sent_at"):
        receipt = inv.get("last_delivery")
        if not receipt:
            return "notification_unknown"
        states = {receipt.get('in_app', {}).get('status'), receipt.get('email', {}).get('status')}
        if 'pending' in states:
            return 'notification_pending'
        if 'unknown' in states or receipt.get('email', {}).get('unknown'):
            return 'notification_unknown'
        if not receipt.get("inbox") and not receipt.get("emails"):
            return "notification_failed"
        return "sent"
    return "open"


def _finite_decimal(value, label: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise HTTPException(422, f"{label} must be a valid finite number") from None
    if not number.is_finite():
        raise HTTPException(422, f"{label} must be a valid finite number")
    return number


def _exact_usd_amount(value: Decimal, label: str) -> float:
    """Persist exact cents through the existing numeric response/storage shape.

    DES-10 does not select a universal rounding rule. Quantity-priced lines
    with fractional cents are held until a governed policy is configured.
    Existing fixed-amount, tax and discount rounding is not redefined here.
    """
    if value.copy_abs() > Decimal("90071992547409.91"):
        raise HTTPException(422, f"{label} is too large to save accurately")
    if value != value.quantize(Decimal("0.01")):
        raise HTTPException(422, f"{label} has fractional cents; adjust the quantity or unit price because no rounding policy is configured")
    result = float(value)
    if not math.isfinite(result) or Decimal(str(result)) != value:
        raise HTTPException(422, f"{label} has more precision than can be saved")
    return result


def _line_amount(li: LineItem) -> float:
    values = {name: _finite_decimal(val, f"Line item {name}") for name, val in
              (("quantity", li.quantity), ("unit_amount", li.unit_amount), ("amount", li.amount)) if val is not None}
    for name, value in values.items():
        if value < 0 or (name == "quantity" and value == 0):
            raise HTTPException(422, f"Line item {name} must be {'greater than zero' if name == 'quantity' else 'nonnegative'}")
    if li.quantity is not None or li.unit_amount is not None:
        if li.quantity is None or li.unit_amount is None:
            raise HTTPException(422, "A quantity-priced line needs both quantity and unit price")
        quantity = values["quantity"]
        numeric_quantity = float(quantity)
        if not math.isfinite(numeric_quantity) or Decimal(str(numeric_quantity)) != quantity:
            raise HTTPException(422, "Line item quantity has more precision than can be saved")
        _exact_usd_amount(values["unit_amount"], "Unit price")
        with localcontext() as context:
            context.prec = 50
            amount = quantity * values["unit_amount"]
            result = _exact_usd_amount(amount, "Line total")
        if li.amount is not None and values["amount"] != amount:
            raise HTTPException(422, "Line amount does not match quantity multiplied by unit price")
        return result
    if li.amount is None:
        raise HTTPException(422, "Each line item needs an amount, or both quantity and unit price")
    # Backward-compatible fixed-amount representation. Existing recorded
    # fixed amounts are not silently reinterpreted as quantity-priced lines.
    fixed = float(values["amount"])
    if not math.isfinite(fixed):
        raise HTTPException(422, "Line amount is too large to save accurately")
    return _exact_usd_amount(Decimal(str(_money(fixed))), "Line amount")


def _normalize_line(li: LineItem) -> dict:
    d = li.model_dump(exclude_none=True)  # keeps legacy/extra keys
    coverage = service_periods.period(d)
    for key in service_periods.FIELDS:
        d.pop(key, None)
    d.update(coverage or {})
    d["amount"] = _line_amount(li)
    description = (li.description or li.label or "").strip()
    if not description:
        raise HTTPException(422, "Each line item needs a description")
    d["description"] = description  # original legacy label is preserved
    d["quantity"] = float(li.quantity) if li.quantity is not None else 1
    d["unit_amount"] = float(li.unit_amount) if li.unit_amount is not None else d["amount"]
    return d


def _subtotal_and_discount(items, discount_value):
    subtotal_value = sum((_finite_decimal(li["amount"], "Line amount") for li in items), Decimal(0))
    subtotal = _exact_usd_amount(subtotal_value, "Subtotal")
    disc = _money(min(float(discount_value), subtotal))  # existing legacy clamp/rounding contract
    return subtotal_value, subtotal, disc


def compute_money(items, discount, tax_rate):
    """Pure, server-authoritative money math over already-normalized line items.

    Shared by the invoice create path (9A) and the recurring-charge materializer
    (9B-2) so both compute identical numbers. ``items`` is a list of dicts each
    carrying a numeric ``amount``. Returns
    ``(subtotal, discount, tax_rate, tax_amount, total)``.
    """
    discount_value = _finite_decimal(discount if discount is not None else 0, "Discount")
    tax_rate_value = _finite_decimal(tax_rate if tax_rate is not None else 0, "Tax rate")
    if discount_value < 0:
        raise HTTPException(422, "Discount cannot be negative")
    if tax_rate_value < 0:
        raise HTTPException(422, "Tax rate cannot be negative")
    subtotal_value, subtotal, disc = _subtotal_and_discount(items, discount_value)
    rate = float(tax_rate_value)
    if not math.isfinite(rate):
        raise HTTPException(422, "Tax rate must be a valid finite number")
    tax_amount = _money((subtotal - disc) * rate / 100.0)
    total = _exact_usd_amount(subtotal_value - Decimal(str(disc)) + _finite_decimal(tax_amount, "Tax amount"), "Total")
    return subtotal, disc, rate, tax_amount, total


def _facility_tax_money(items, discount, terms):
    discount_value = _finite_decimal(discount if discount is not None else 0, "Discount")
    if discount_value < 0:
        raise HTTPException(422, "Discount cannot be negative")
    subtotal_value, subtotal, disc = _subtotal_and_discount(items, discount_value)
    base_cents = facility_tax.cents(subtotal_value) - facility_tax.cents(disc)
    basis_points = terms["rate_basis_points"]
    # The base and rate are nonnegative. Half the denominator rounds an exact tie up.
    tax_cents = (base_cents * basis_points + 5_000) // 10_000
    total_cents = base_cents + tax_cents
    return {
        "subtotal": subtotal, "discount": disc, "tax_rate": basis_points / 100,
        "tax_amount": _exact_usd_amount(Decimal(tax_cents).scaleb(-2), "Tax amount"),
        "total": _exact_usd_amount(Decimal(total_cents).scaleb(-2), "Total"),
        "tax_details": {**terms, "taxable_base_cents": 0 if terms["treatment"] == "exempt" else base_cents,
                        "tax_cents": tax_cents, "total_cents": total_cents},
    }


def _invoice_items(body: InvoiceIn):
    items = [_normalize_line(li) for li in body.items]
    default = service_periods.period(body.model_dump())
    if default:
        items = [{**default, **line} for line in items]
    if not items:
        raise HTTPException(422, "An invoice needs at least one line item")
    return items


def _compute_invoice(body: InvoiceIn):
    """Server-authoritative totals. Returns (items, subtotal, discount, tax_rate, tax_amount, total)."""
    items = _invoice_items(body)
    return (items, *compute_money(items, body.discount, body.tax_rate))


async def ensure_billing_indexes(db) -> None:
    """Phase 9B-2: partial unique index preventing duplicate recurring invoices.

    Enforces one invoice per ``(barn_id, recurring_charge_id, period_key)`` for
    materializer-generated invoices only (``source="recurring"``). Additive and
    idempotent — legacy/manual invoices have no ``source`` field and are excluded
    by the partial filter, so they never conflict.
    """
    await db.invoices.create_index(
        [("barn_id", 1), ("recurring_charge_id", 1), ("period_key", 1)],
        name="uniq_recurring_invoice_period",
        unique=True,
        partialFilterExpression={"source": "recurring"},
    )


def build_router(*, db, get_current_user, list_collection, clean, new_id) -> APIRouter:
    async def require_facility_invoice_adapter(request: Request, user=Depends(get_current_user)):
        if request.method in {"POST", "PATCH", "PUT"} and request.url.path.rstrip("/").endswith(("/invoices", "/invoices/tax-review")):
            try:
                raw = await request.json()
            except ValueError:
                return
            if isinstance(raw, dict):
                tba.hold_program_invoice(raw)
                if (facility_tax.enabled() and user.get("role") != "trainer"
                        and (raw.get("issuer_kind", "facility") != "facility"
                             or raw.get("issuer_id", user.get("barn_id")) != user.get("barn_id")
                             or raw.get("currency", "USD") != "USD")):
                    raise HTTPException(422, "Review this invoice in its issuer and currency context")
                if str(raw.get("billing_agreement_id") or "").startswith("tba_"):
                    raise HTTPException(409, "Trainer agreements cannot be issued through facility invoices")
    router = APIRouter(tags=["billing"], dependencies=[Depends(require_facility_invoice_adapter)])
    async def _load_facility_invoice(scope):
        row = await db.invoices.find_one(scope, {"_id": 0})
        if row:
            tba.hold_program_invoice(row)
        return row

    from routes.billing_summary import build_router as build_summary_router
    router.include_router(build_summary_router(db=db, get_current_user=get_current_user))
    from routes.financial_import_observations import build_router as build_import_review_router
    router.include_router(build_import_review_router(db=db, get_current_user=get_current_user))
    from routes.billing_responsibilities import build_router as build_responsibility_router
    router.include_router(build_responsibility_router(db=db, get_current_user=get_current_user))

    def _minor_status_from_age(age) -> str:
        try:
            years = int(age)
        except (TypeError, ValueError):
            return MINOR_STATUS_UNKNOWN
        if years < 13:
            return MINOR_STATUS_UNDER_13
        if years < 18:
            return MINOR_STATUS_MINOR_13_TO_17
        return MINOR_STATUS_ADULT

    async def _student_from_profile_id(user, student_profile_id):
        if not student_profile_id:
            return None
        return await db[STUDENT_PROFILE_COLLECTION].find_one(
            barn_filter(user, {"id": student_profile_id}),
            {"_id": 0},
        )

    async def _student_from_rider(user, rider: Optional[Dict[str, Any]]):
        if not rider:
            return None
        if rider.get("student_profile_id"):
            linked = await _student_from_profile_id(user, rider["student_profile_id"])
            if linked:
                return linked
            return {
                "id": rider["student_profile_id"],
                "barn_id": user.get("barn_id") or "primary",
                "minor_status": MINOR_STATUS_UNKNOWN,
            }
        minor_status = normalize_minor_status(rider.get("minor_status") or MINOR_STATUS_UNKNOWN)
        if minor_status == MINOR_STATUS_UNKNOWN and rider.get("age") is not None:
            minor_status = _minor_status_from_age(rider.get("age"))
        student = {
            "id": f"rider:{rider.get('id')}",
            "barn_id": rider.get("barn_id") or user.get("barn_id") or "primary",
            "birthdate": rider.get("birthdate"),
            "minor_status": minor_status,
        }
        student["minor_status"] = minor_status_for_student(student)
        return student

    async def _student_from_horse(user, horse_id):
        if not horse_id:
            return None
        horse = await db.horses.find_one(barn_filter(user, {"id": horse_id}), {"_id": 0})
        if not horse or not horse.get("rider_id"):
            return None
        rider = await db.riders.find_one(barn_filter(user, {"id": horse["rider_id"]}), {"_id": 0})
        return await _student_from_rider(user, rider)

    def _remember_student(students: list[Dict[str, Any]], seen: set[str], student: Optional[Dict[str, Any]]) -> None:
        if not student:
            return
        student_id = str(student.get("id") or "").strip()
        if student_id and student_id not in seen:
            students.append(student)
            seen.add(student_id)

    async def _students_for_payment_subjects(user, invoice_doc: dict) -> list[Dict[str, Any]]:
        students: list[Dict[str, Any]] = []
        seen: set[str] = set()
        explicit_subjects = []

        def current_subject(row):
            return bool(row and not row.get("deleted_at") and row.get("status") not in {
                "deleted", "inactive", "archived", "disabled", "suspended",
            })

        if invoice_doc.get("student_profile_id"):
            student = await _student_from_profile_id(user, invoice_doc["student_profile_id"])
            _remember_student(students, seen, student)
            explicit_subjects.append(student if current_subject(student) else None)
        if invoice_doc.get("rider_id"):
            rider = await db.riders.find_one(barn_filter(user, {"id": invoice_doc["rider_id"]}), {"_id": 0})
            student = await _student_from_rider(user, rider)
            _remember_student(students, seen, student)
            explicit_subjects.append(student if current_subject(rider) and current_subject(student) else None)
        if invoice_doc.get("horse_id"):
            horse = await db.horses.find_one(barn_filter(user, {"id": invoice_doc["horse_id"]}), {"_id": 0})
            rider = await db.riders.find_one(barn_filter(user, {"id": horse["rider_id"]}), {"_id": 0}) if horse and horse.get("rider_id") else None
            student = await _student_from_rider(user, rider)
            _remember_student(students, seen, student)
            explicit_subjects.append(student if current_subject(horse) and current_subject(rider) and current_subject(student) else None)
        # A named, current adult beneficiary does not inherit the payer's
        # unrelated children's payment-consent requirements. Every supplied
        # subject must resolve to an adult; missing, mixed, unknown and legacy
        # unscoped invoices retain the existing guardian expansion below.
        if explicit_subjects and all(student and minor_status_for_student(student) == MINOR_STATUS_ADULT
                                     for student in explicit_subjects):
            return students
        barn_id = user.get("barn_id") or invoice_doc.get("barn_id") or "primary"
        owner_id = str(invoice_doc.get("owner_id") or "").strip()
        if owner_id:
            owner = await db.users.find_one(barn_filter(user, {"id": owner_id}), {"_id": 0})
            _remember_student(students, seen, await _student_from_rider(user, owner if owner and owner.get("student_profile_id") else None))
            guardian_links = await load_verified_guardian_linked_students(
                db,
                barn_id=barn_id,
                guardian_user_id=owner_id,
            )
            for linked in guardian_links:
                _remember_student(students, seen, linked.get("student"))
        return students

    def _payment_scope_reference(students: list[Dict[str, Any]], invoice_doc: dict) -> str:
        explicit = str(invoice_doc.get("guardian_guard_scope_reference") or "").strip()
        if explicit:
            return explicit
        agreement = str(invoice_doc.get("billing_agreement_id") or "").strip()
        if agreement:
            return f"billing_agreement:{agreement}"
        guarded = [student for student in students if minor_status_for_student(student) != MINOR_STATUS_ADULT]
        if len(guarded) == 1:
            scoped = student_workflow_scope(guarded[0].get("id"), WORKFLOW_PAYMENT)
            if scoped:
                return scoped
        return f"invoice:{invoice_doc['id']}"

    async def _enforce_payment_guard(*, user, request: Optional[Request], invoice_doc: dict, action: str, record_denial: bool = True) -> Optional[Dict[str, Any]]:
        students = await _students_for_payment_subjects(user, invoice_doc)
        if not students:
            return
        barn_id = user.get("barn_id") or invoice_doc.get("barn_id") or "primary"
        scope_reference = _payment_scope_reference(students, invoice_doc)
        if all(minor_status_for_student(student) == MINOR_STATUS_ADULT for student in students):
            links, consents = [], []
        else:
            links, consents = await load_guardian_minor_authority_rows(
                db,
                barn_id=barn_id,
                student_profile_ids=[student.get("id") for student in students],
                workflow=WORKFLOW_PAYMENT,
            )
        expected_state_token = invoice_doc.get("guardian_guard_state_token")
        if action in ("invoice.pay", "invoice.checkout") and not expected_state_token and not all(
            minor_status_for_student(student) == MINOR_STATUS_ADULT for student in students
        ):
            expected_state_token = "__missing_guardian_guard_state_token__"
        gate = guardian_minor_workflow_gate(
            workflow=WORKFLOW_PAYMENT,
            students=students,
            guardian_links=links,
            workflow_consents=consents,
            barn_id=barn_id,
            scope_reference=scope_reference,
            policy_version=invoice_doc.get("guardian_guard_policy_version") or "billing-payment-v1",
            expected_state_token=expected_state_token,
            action=action,
        )
        if gate["decision"] == DECISION_ALLOW:
            invoice_doc["guardian_guard_scope_reference"] = scope_reference
            invoice_doc["guardian_guard_state_token"] = gate.get("state_token")
            return gate
        if record_denial:
            await audit.record(
                action="invoice.guardian_minor_payment_blocked",
                user=user,
                request=request,
                resource_type="invoice",
                resource_id=invoice_doc.get("id"),
                outcome="denied",
                status_code=403,
                metadata=audit_safe_guardian_minor_metadata(gate),
                _db=db,
            )
        raise HTTPException(status_code=403, detail=guardian_minor_public_error_detail(gate))

    from routes.financial_reconciliation import build_router as build_reconciliation_router
    router.include_router(build_reconciliation_router(db=db, get_current_user=get_current_user, payment_guard=_enforce_payment_guard))

    # ---------------- Invoices ----------------

    @router.get("/invoices")
    async def list_invoices(user=Depends(get_current_user)):
        # Phase 7D-1: owner-scope — a horse_owner sees ONLY their own invoices
        # (still barn-scoped). Staff keep the full barn-scoped list (unchanged).
        # FD-2026-10-02-41: staff see the barn's invoices, a payer (horse owner
        # or parent) their own, a minor account and every other role nothing.
        access = billing_access.billing_access(user)
        extra = {"owner_id": user["id"]} if access == "payer" else {}
        # The router's db, not core.helpers.list_collection (which binds the
        # module-level client): tests inject a fake here.
        rows = await db.invoices.find(barn_filter(user, extra), {"_id": 0}).sort("due_date", -1).to_list(length=500)
        if access == "payer":
            # A draft is the barn's unsent work; the payer never sees it.
            rows = [r for r in rows if await br.can_read_personal(db, user, r)]
        return await _with_names(rows, payer=access == "payer", batch_notices=True)

    @router.get("/billing/my-invoices")
    async def my_invoices(user=Depends(get_current_user)):
        caps = await br.capabilities(db, user)
        if not caps["my_bills"]:
            raise HTTPException(403, billing_access.REFUSAL)
        return await _with_names(await br.personal_invoices(db, user), payer=True)

    async def _with_names(rows: List[Dict[str, Any]], *, payer=False, batch_notices=False) -> List[Dict[str, Any]]:
        """Founder notes, 30 Sep 2026: the list groups by owner or by horse and
        reads names, not ids. One bounded lookup per collection."""
        owner_ids = sorted({r.get("owner_id") for r in rows if r.get("owner_id")})
        horse_ids = sorted({r.get("horse_id") for r in rows if r.get("horse_id")})
        owners = {u["id"]: (u.get("full_name") or u.get("email") or u["id"]) for u in await db.users.find(
            {"id": {"$in": owner_ids}}, {"_id": 0, "id": 1, "full_name": 1, "email": 1}).to_list(length=1000)} if owner_ids else {}
        horses = {h["id"]: (h.get("name") or h["id"]) for h in await db.horses.find(
            {"id": {"$in": horse_ids}}, {"_id": 0, "id": 1, "name": 1}).to_list(length=1000)} if horse_ids else {}
        rows = [r for r in rows if not tba.program_bound(r)]
        prefetched = await invoice_notices.prefetch_list_attempts(db, rows) if batch_notices else None
        out = []
        for r in rows:
            r = dict(r)
            r["owner_name"] = owners.get(r.get("owner_id")) or (None if payer else r.get("owner_name"))
            r["horse_name"] = horses.get(r.get("horse_id")) or r.get("horse_name")
            await invoice_notices.list_delivery(db, r, prefetched)
            r["delivery_state"] = invoice_delivery_state(r)
            out.append(r)
        enriched = await enrich_invoices(db, out)
        if payer:
            from core.financial_evidence import payer_invoice
            return [payer_invoice(row) for row in enriched]
        return enriched

    async def _notify_owner_barn_invoice(invoice: Dict[str, Any], *, actor: Dict[str, Any], request_id=None) -> Dict[str, Any]:
        return await notify_owner_barn_invoice(db, invoice, actor=actor, new_id=new_id, request_id=request_id)

    @router.get("/billing/facility-tax-source")
    async def facility_tax_source(response: Response, user=Depends(get_current_user)):
        facility_tax.require_enabled()
        response.headers["Cache-Control"] = "no-store, private"
        actor = await facility_tax.issuer(db, user)
        return facility_tax.public_version(await facility_tax.active(db, actor))

    @router.post("/billing/facility-tax-source")
    async def publish_facility_tax(body: facility_tax.Publication, response: Response, user=Depends(get_current_user)):
        response.headers["Cache-Control"] = "no-store, private"
        return await facility_tax.publish(db, user, body)

    async def validate_issue_parties(db, user, binding, *, delegated=False, for_issue=False):
        if binding.get("payer_assignment_id"):
            if not delegated:
                br.require_issuer(user)
            return await br.resolve_assignment(db, user, binding, service_date=binding.get("issue_date") or _today_iso())
        elif binding.get("payer_assignment_version") is not None:
            raise HTTPException(409, "Billing responsibility is incomplete")
        else:
            # Legacy owner/parent billing remains, but it cannot be used to
            # bypass the new explicit responsibility path for another role.
            recipient = await br.require_adult(db, user, binding["owner_id"])
            if recipient.get("role") not in billing_access.PAYER_ROLES:
                raise HTTPException(409, "Choose an accepted adult payer responsibility")
            if binding.get("horse_id"):
                horse_scope = barn_filter(user, {"id": binding["horse_id"], "owner_id": binding["owner_id"]})
                horse = await db.horses.find_one(horse_scope, {"_id": 0, "id": 1})
                if not horse:
                    raise HTTPException(409, "Choose an accepted responsibility for a horse belonging to another person")
                if for_issue:
                    await facility_tax.fence(db, "horses", horse_scope)
            if for_issue:
                await facility_tax.fence_payer(db, recipient)

    async def resolve_tax(store, actor, invoice, *, for_issue=False, send_claim=False):
        try:
            with strict_membership_reads():
                assignment = await validate_issue_parties(store, actor, invoice, for_issue=for_issue)
        except HTTPException as err:
            # Only a definitive eligibility refusal before inserting a new
            # Send claim releases the client to start a different command.
            if send_claim and err.status_code == 409 and isinstance(err.detail, str):
                raise HTTPException(409, {"code": "invoice_responsibility_changed",
                                          "message": "Review the current payer and billing responsibility before sending."}) from None
            raise
        if assignment:
            bound = {key: assignment.get(key) for key in (
                "id", "barn_id", "status", "version", "accepted_version", "payer_user_id",
                "source_reference", "source_version", *br.SUBJECT_FIELDS,
            )}
            invoice["responsibility_version"] = invoice_documents.digest(bound)
            if for_issue:
                await facility_tax.fence_responsibility(store, actor, bound)
        return await facility_tax.review(store, actor, invoice, _facility_tax_money, for_issue=for_issue)

    def first_issue_input(body, items):
        return {**body.model_dump(mode="json"), "items": items, "issue_date": body.issue_date or _today_iso()}

    async def dated_draft(store, actor, invoice, issue_date, due_date):
        fields = (*invoice_documents.SOURCE_FIELDS, "attachments", "attachment_version",
                  "guardian_guard_scope_reference", "guardian_guard_state_token")
        lines = invoice.get("items")
        if not isinstance(lines, list) or not lines or not all(facility_tax.supports_single_rate(line) for line in lines):
            facility_tax.hold()
        try:
            normalized = [_normalize_line(LineItem.model_validate(line)) for line in lines]
        except ValueError:
            facility_tax.hold()
        if any(_finite_decimal(saved["amount"], "Line amount") != Decimal(str(line["amount"]))
               for saved, line in zip(lines, normalized)):
            facility_tax.hold()
        with strict_membership_reads():
            choices = await br.payer_choices(store, actor)
        payer = next((row for row in choices if row["id"] == invoice.get("owner_id")), None)
        if payer is None:
            raise HTTPException(409, {"code": "invoice_responsibility_changed",
                                      "message": "Review the current payer and billing responsibility before sending."})
        def display_part(value):
            if not isinstance(value, str):
                return ""
            # Match the Billing chooser's JavaScript trim and whitespace collapse.
            spaced = "".join(" " if c in "\t\n\v\f\r\ufeff" or unicodedata.category(c).startswith("Z") else c
                             for c in value)
            return " ".join(word for word in spaced.split(" ") if word)

        def display_key(row):
            # Compare the actual visible identity, including name-only and
            # email-only labels. Several assignments can name the same adult.
            label = " · ".join(filter(None, (display_part(row.get("full_name")), display_part(row.get("email")))))
            normalized = unicodedata.normalize("NFC", label)
            return unicodedata.normalize("NFC", normalized.upper())

        identity = display_key(payer)
        if not identity or any(row["id"] != payer["id"] and display_key(row) == identity for row in choices):
            raise HTTPException(409, {"code": "invoice_payer_unidentifiable",
                                      "message": "The displayed details cannot distinguish this payer. Review the eligible payer choices."})
        name = display_part(payer.get("full_name"))
        email = display_part(payer.get("email"))
        horse = await store.horses.find_one({"id": invoice["horse_id"], "barn_id": invoice["barn_id"]},
                                           {"name": 1}) if invoice.get("horse_id") else None
        terms = {"owner_name": name or None, "owner_email": email or None,
                 "horse_name": (horse or {}).get("name") or ("Name unavailable" if invoice.get("horse_id") else None),
                 "issue_date": issue_date or invoice.get("issue_date"), "due_date": due_date or invoice.get("due_date"),
                 "items": [{k: line[k] for k in invoice_documents.LINE_FIELDS if k in line} for line in normalized]}
        terms.update({k: invoice[k] for k in service_periods.FIELDS if invoice.get(k)})
        for key, collection, label in (("rider_id", "riders", "rider_name"), ("student_profile_id", "student_profiles", "student_name")):
            if invoice.get(key):
                subject = await store[collection].find_one({"barn_id": invoice["barn_id"], "id": invoice[key]},
                                                         {"_id": 0, "name": 1, "full_name": 1})
                terms[label] = (subject or {}).get("name") or (subject or {}).get("full_name") or "Name unavailable"
        source = {k: invoice.get(k) for k in fields}
        return {**invoice, "items": normalized, "issue_date": terms["issue_date"], "due_date": terms["due_date"],
                "draft_source_version": invoice_documents.digest([source, terms]), "reviewed_invoice": terms}

    @router.post("/invoices/tax-review")
    async def review_direct_tax(body: InvoiceIn, response: Response, user=Depends(get_current_user)):
        facility_tax.require_enabled()
        actor = await facility_tax.issuer(db, user)
        if body.status == "draft" or body.status not in _VALID_STATUS:
            raise HTTPException(422, "Review a first issuance with its intended status")
        items = _invoice_items(body)
        money, proof = await resolve_tax(db, actor, first_issue_input(body, items))
        response.headers["Cache-Control"] = "no-store, private"
        return {"tax_details": money["tax_details"], "tax_review_version": proof["review_version"]}

    @router.get("/invoices/{invoice_id}/tax-review")
    async def review_draft_tax(invoice_id: str, response: Response, issue_date: Optional[date] = None,
                               due_date: Optional[date] = None, user=Depends(get_current_user)):
        facility_tax.require_enabled()
        actor = await facility_tax.issuer(db, user)
        draft = await _load_facility_invoice(barn_filter(actor, {"id": invoice_id, "status": "draft"}))
        if not draft or not invoice_aging.facility(draft):
            raise HTTPException(404, "Facility invoice draft not found")
        invoice = await dated_draft(db, actor, draft, issue_date and issue_date.isoformat(), due_date and due_date.isoformat())
        money, proof = await resolve_tax(db, actor, invoice)
        response.headers["Cache-Control"] = "no-store, private"
        return {"tax_details": money["tax_details"], "tax_review_version": proof["review_version"],
                "reviewed_invoice": {**invoice["reviewed_invoice"], "discount": money["discount"]},
                "saved_issue_date": draft.get("issue_date")}

    @router.post("/invoices/{invoice_id}/send")
    async def send_invoice(invoice_id: str, request: Request, body: SendInvoiceIn = SendInvoiceIn(),
                           receipt_only: bool = False, user=Depends(get_current_user)):
        """Founder notes, 30 Sep 2026: Save draft and Send are separate acts.
        Sending a draft opens it; sending an open invoice again re-notifies."""
        billing_access.require_not_minor(user)
        if user.get("role") not in _FEE_PREVIEW_STAFF_ROLES:
            raise HTTPException(403, "Barn staff only")
        existing = await _load_facility_invoice(barn_filter(user, {"id": invoice_id}))
        if not existing:
            raise HTTPException(404, "Invoice not found")
        governed = ((existing.get("status") == "draft" and invoice_aging.facility(existing) and facility_tax.enabled())
                    or body.tax_review_version is not None)
        tax_resend = (not governed and not receipt_only and existing.get("status") in {"open", "overdue"}
                      and invoice_aging.facility(existing) and "tax_details" in existing)
        if receipt_only and not body.request_id:
            raise HTTPException(422, "The original Send request id is required to check its receipt")
        if governed and not body.request_id:
            raise HTTPException(422, "A stable request id is required to issue this invoice")
        request_id = body.request_id or new_id()
        # Mongo's mandatory unique _id index makes this a cross-process claim.
        # A crashed/ambiguous attempt stays claimed for reconciliation; replay
        # must never risk sending another email merely because a response died.
        attempt_key = hashlib.sha256(
            f"{user.get('barn_id') or 'primary'}:{invoice_id}:{request_id}".encode()
        ).hexdigest()
        command = {"issue_date": body.issue_date, "due_date": body.due_date, "actor_id": user.get("id")}
        if body.tax_review_version is not None:
            command["tax_review_version"] = body.tax_review_version
        if body.attachment_review_hash is not None:
            command["attachment_review_hash"] = body.attachment_review_hash
        if body.aging_basis_version is not None:
            command["aging_basis_version"] = body.aging_basis_version

        async def replay_attempt(store, attempt):
            if attempt.get("command") != command:
                raise HTTPException(409, "This send request was already used with different details")
            if attempt.get("status") == "complete":
                return attempt["response"]
            if attempt.get("issued_response"):
                result = attempt["issued_response"]
                notice = await store.invoice_notice_attempts.find_one({
                    "_id": attempt_key, "request_id": request_id, "invoice_id": invoice_id,
                    "barn_id": attempt["barn_id"], "actor_id": command["actor_id"], "protocol": invoice_notices.PROTOCOL,
                    "$or": [{"sent_at": result["sent_at"]}, {"sent_at": {"$exists": False}}],
                })
                if notice and notice.get("binding") == {k: result.get(k) for k in invoice_notices.BINDING}:
                    delivery = notice.get("original_delivery") or invoice_notices.projection(notice)
                    delivery = await invoice_notices.recover_inbox(store, notice, delivery)
                    delivery, evidence = await invoice_email_delivery.read_email_outcomes(store, notice, delivery)
                    if evidence:
                        result = {**result, "email_delivery": evidence}
                    result = {**result, "last_delivery": delivery, "delivery": delivery}
                    result["delivery_state"] = invoice_delivery_state(result)
                return result
            if attempt.get("status") == "rejected":
                detail = attempt["detail"]
                if isinstance(detail, str):
                    detail = {"code": "invoice_send_rejected", "message": detail}
                raise HTTPException(409, detail)
            raise HTTPException(409, "This send is still processing or its outcome needs review. No new notification was sent; retry this same request to check its receipt.")

        async def claim(db, existing, actor):
            attempts = db.invoice_send_attempts
            previous = await attempts.find_one({"_id": attempt_key})
            if previous:
                from core import financial_evidence as evidence
                await evidence.record_audit(db, existing, action="invoice.send_receipt_checked", user=user,
                    metadata={"request_id":request_id, "command_id":attempt_key}, outcome="receipt_check")
                return None, await replay_attempt(db, previous)
            if receipt_only or existing.get("status") == "paid":
                raise HTTPException(409, "The original Send receipt is unavailable for this invoice.")
            tax_money, tax_proof = {}, None
            reviewed_invoice = existing
            if governed:
                if not facility_tax.enabled() or existing.get("status") != "draft" or not body.tax_review_version:
                    facility_tax.hold()
                await facility_tax.fence_issuer(db, actor)
                reviewed_invoice = await dated_draft(db, actor, existing, body.issue_date, body.due_date)
                tax_money, tax_proof = await resolve_tax(db, actor, reviewed_invoice, for_issue=True, send_claim=True)
                if tax_proof["review_version"] != body.tax_review_version:
                    facility_tax.hold()
            elif tax_resend:
                actor = await facility_tax.issuer(db, user)
                # Bind this new notice to the original issuing facility, even
                # when tax configuration has changed since the document froze.
                ref = existing.get(invoice_documents.REFERENCE)
                scope = facility_tax.scope(actor)
                if not isinstance(ref, dict) or scope["barn_id"] != existing["barn_id"]:
                    raise HTTPException(409, "The original facility invoice document needs reconciliation")
                if not await db[invoice_documents.COLLECTION].find_one({
                    "_id": ref.get("id"), "sha256": ref.get("sha256"),
                    "binding.id": invoice_id, "binding.barn_id": existing["barn_id"],
                    **{f"tax_provenance.{key}": value for key, value in scope.items()},
                }, {"_id": 1}):
                    raise HTTPException(409, "The original facility invoice document needs reconciliation")
                await facility_tax.fence_issuer(db, actor)
            if existing.get("status") == "draft":
                try:
                    service_periods.line_periods(existing)
                except (ValueError, TypeError, AttributeError):
                    raise HTTPException(422, "Review the provided service dates before sending this invoice") from None
            if not governed and existing.get("payer_assignment_id"):
                br.require_issuer(user)
                await br.resolve_assignment(db, user, existing, service_date=body.issue_date or existing.get("issue_date") or _today_iso())
            elif not governed:
                recipient = await br.require_adult(db, user, existing.get("owner_id"))
                if recipient.get("role") not in billing_access.PAYER_ROLES:
                    raise HTTPException(409, "Choose an accepted adult payer responsibility")
            if existing.get("status") not in {"draft", "open", "overdue"}:
                raise HTTPException(409, f"An invoice that is {existing.get('status')} cannot be sent")
            if body.due_date and existing.get("status") != "draft" and body.due_date != existing.get("due_date"):
                raise HTTPException(409, "An issued invoice's due date cannot be changed by resending it")
            if body.issue_date and existing.get("status") != "draft" and body.issue_date != existing.get("issue_date"):
                raise HTTPException(409, "An issued invoice's issue date cannot be changed by resending it")
            try:
                _invoice_date(body.due_date or existing.get("due_date"))
            except ValueError:
                raise HTTPException(422, "A valid due date is required before sending this invoice") from None
            await invoice_attachments.validate_send(db, existing, body.attachment_review_hash)
            first_basis = None
            if existing.get("status") == "draft" and invoice_aging.facility(existing):
                first_basis = await invoice_aging.reviewed_basis(db, existing.get("barn_id"), body.aging_basis_version)
            now = _now_utc()
            from core import financial_evidence as evidence
            evidence_invoice = {**reviewed_invoice, **tax_money, "status": "open"} if governed else existing
            send_cents = tax_money["tax_details"]["total_cents"] if governed else _cents(existing["total"])
            send_evidence = evidence.envelope(evidence_invoice, action="invoice.send", operation_id=attempt_key, user=user,
                links={"request_id":request_id, "command_id":attempt_key}, amount_cents=send_cents)
            try:
                await attempts.insert_one({"_id": attempt_key, "request_id": request_id,
                                           "invoice_id": invoice_id, "barn_id": user.get("barn_id") or "primary",
                                           "command": command, "status": "processing", "created_at": _iso(now), "evidence": send_evidence})
            except DuplicateKeyError:
                if governed or tax_resend:
                    raise
                return None, await replay_attempt(db, await attempts.find_one({"_id": attempt_key}) or {})
            update = {**tax_money, "sent_at": _iso(now), "status": "open" if existing.get("status") == "draft" else existing.get("status")}
            update["last_delivery"] = invoice_notices.pending(request_id, update["sent_at"])
            if governed:
                update["items"] = reviewed_invoice["items"]
            if first_basis is not None:
                update["aging_basis"] = invoice_aging.snapshot(first_basis, actor_id=user["id"], now=now)
            if body.issue_date:
                update["issue_date"] = body.issue_date
            if body.due_date:
                update["due_date"] = body.due_date
            if existing.get("status") == "draft" and invoice_aging.facility(existing):
                update[invoice_documents.REFERENCE] = await invoice_documents.freeze(
                    db, {**existing, **update}, actor_id=user["id"], command_id=attempt_key, **({"tax_provenance": tax_proof} if governed else {}))
            # A draft may have a prospective payer change while Send is open.
            # Fence the payer/version so a stale sender never notifies the old adult.
            from core.billing_payer_changes import BINDING, revision_filter
            issue_scope = {"id": invoice_id, "status": existing.get("status"), "financial_command": None,
                           **{key: existing.get(key) for key in BINDING}, **revision_filter(existing)}
            # Service coverage is immutable through Send. Fence the reviewed
            # source even when another writer omits a payer revision increment.
            issue_scope.update({key: existing[key] if key in existing else {"$exists": False}
                                for key in (*service_periods.FIELDS, "items")})
            if invoice_documents.REFERENCE in update:
                issue_scope.update({key: existing[key] if key in existing else {"$exists": False}
                                    for key in invoice_documents.SOURCE_FIELDS})
            if existing.get("attachments"):
                issue_scope["attachment_version"] = existing.get("attachment_version")
                issue_scope["attachments"] = existing["attachments"]
                # The approval names this service subject as well as its payer.
                # Guard the actual fields even if a concurrent writer omits a
                # financial revision increment.
                issue_scope.update({key: existing.get(key) for key in
                                    ("horse_id", "rider_id", "student_profile_id")})
            issued = await db.invoices.update_one(barn_filter(user, issue_scope), {"$set": update})
            if issued.matched_count != 1:
                detail = {"code": "invoice_send_rejected",
                          "message": "The invoice changed before sending. Refresh its status before starting a new send."}
                await attempts.update_one({"_id": attempt_key}, {"$set": {"status": "rejected", "detail": detail}})
                await evidence.record_audit(db, existing, action="invoice.send_rejected", user=user, outcome="rejected", metadata={"command_id":attempt_key,"request_id":request_id})
                raise HTTPException(409, detail)
            invoice = {**existing, **update}
            if governed:
                invoice["owner_name"] = reviewed_invoice["reviewed_invoice"]["owner_name"]
            if governed or tax_resend:
                receipt = clean(evidence.public_invoice(invoice))
                receipt.pop("last_delivery", None)
                receipt.pop("email_delivery", None)
                receipt.update(delivery_state="notification_unknown", delivery=None)
                await attempts.update_one({"_id": attempt_key}, {"$set": {"status": "issued", "issued_response": receipt}})
            return invoice, None

        if governed or tax_resend:
            async def issue(store):
                actor = await facility_tax.issuer(store, user) if governed else user
                current = await store.invoices.find_one(barn_filter(user, {"id": invoice_id}), {"_id": 0})
                if not current or not invoice_aging.facility(current):
                    raise HTTPException(404, "Facility invoice not found")
                return await claim(store, current, actor)
            invoice, replay = await facility_tax.atomic(db, issue)
        else:
            invoice, replay = await claim(db, existing, user)
        if replay is not None:
            return replay
        attempts = db.invoice_send_attempts
        delivery = await _notify_owner_barn_invoice(invoice, actor=user, request_id=request_id)
        delivery.setdefault("request_id", request_id)
        # The channel ledger publishes current state. This original response
        # must not overwrite a concurrent inbox repair with its older snapshot.
        invoice["last_delivery"] = delivery
        if invoice.get("tax_details"):
            from core.financial_evidence import public_invoice
            invoice = public_invoice(invoice)
        response = {**clean(invoice), "delivery": delivery, "delivery_state": invoice_delivery_state(invoice)}
        # The durable receipt is primary. Auxiliary audit availability cannot
        # turn a known provider result into an indefinitely processing command.
        await attempts.update_one({"_id": attempt_key}, {"$set": {"status": "complete", "response": response,
                                                                  "completed_at": _iso(_now_utc())}})
        try:
            await audit.record(
                action="invoice.sent", user=user, request=request,
                resource_type="invoice", resource_id=invoice_id,
                metadata={"invoice_number": invoice.get("invoice_number"), "was_draft": existing.get("status") == "draft",
                          "issue_date": invoice.get("issue_date"), "emails": delivery["emails"],
                          "due_date": invoice.get("due_date"),
                          "delivery": delivery}, _db=db,
            )
        except Exception:
            logger.exception("invoice send audit unavailable invoice_id=%s", invoice_id)
        return response

    @router.get("/invoices/{invoice_id}/document")
    async def invoice_document(invoice_id: str, download: bool = False, user=Depends(get_current_user)):
        from core import billing_draft_preparation as draft
        billing_access.require_not_minor(user)
        person = await draft.current_adult(db, user)
        existing = await _load_facility_invoice(barn_filter(person, {"id": invoice_id}))
        if not existing or not invoice_aging.facility(existing):
            raise HTTPException(404, "Facility invoice not found")
        if person.get("role") in _FEE_PREVIEW_STAFF_ROLES:
            pass
        elif person.get("id") == existing.get("owner_id") and existing.get("status") != "draft":
            await br.require_personal(db, person, existing)
        else:
            await draft.require(db, person)
            draft.project(person, existing)
            await draft.validate_payer(db, person, existing)
        document = await invoice_documents.read(db, existing)
        content = invoice_documents.pdf(document, existing)
        disposition = "attachment" if download else "inline"
        return Response(content, media_type="application/pdf", headers={
            "Content-Disposition": f'{disposition}; filename="{invoice_documents.filename(document["body"])}"',
            "Cache-Control": "private, no-store", "Pragma": "no-cache", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox", "Referrer-Policy": "no-referrer"})

    @router.post("/invoices/{invoice_id}/notifications/inbox/reconcile")
    async def reconcile_invoice_inbox(invoice_id: str, body: dict, user=Depends(get_current_user)):
        billing_access.require_not_minor(user)
        if user.get('role') not in _FEE_PREVIEW_STAFF_ROLES or user.get('disabled') or user.get('account_status') in {'disabled', 'suspended', 'deleted'}:
            raise HTTPException(403, 'Invoice issuer access required')
        request_id = body.get('request_id')
        if set(body) != {'request_id'} or not isinstance(request_id, str) or not 1 <= len(request_id) <= 200:
            raise HTTPException(422, 'An exact original notice request is required')
        invoice = await _load_facility_invoice(barn_filter(user, {'id': invoice_id}))
        if not invoice:
            raise HTTPException(404, 'Invoice not found')
        attempt = await db.invoice_notice_attempts.find_one({'_id': invoice_notices.key(user.get('barn_id') or 'primary', invoice_id, request_id)})
        if not attempt or attempt.get('protocol') != invoice_notices.PROTOCOL:
            raise HTTPException(409, 'Legacy notice has no safely repeatable inbox identity')
        if (invoice.get('status') not in {'open', 'overdue'} or not invoice.get('sent_at')
                or invoice.get('last_delivery', {}).get('request_id') != request_id
                or any(invoice.get(k) != v for k, v in attempt['binding'].items())):
            raise HTTPException(409, 'Invoice or recipient changed; inbox repair is held')
        if invoice.get('payer_assignment_id'):
            br.require_issuer(user)
            await br.resolve_assignment(db, user, invoice)
        else:
            recipient = await br.require_adult(db, user, invoice.get('owner_id'))
            if recipient.get('role') not in billing_access.PAYER_ROLES:
                raise HTTPException(409, 'Current adult payer responsibility is required')
        delivery = await invoice_notices.repair(db, attempt, user)
        from core import financial_evidence as evidence
        await evidence.record_audit(db, invoice, action='invoice.inbox_reconciled', user=user,
            metadata={'request_id':request_id}, outcome=delivery.get('in_app', {}).get('status', 'unknown'))
        return {'invoice_id': invoice_id, 'request_id': request_id, 'delivery': delivery,
                'email_attempted_by_reconciliation': False}

    async def _attachment_invoice(invoice_id, user, *, issuer_only=False):
        billing_access.require_not_minor(user)
        if not str(user.get("barn_id") or "").strip() or user.get("disabled") or user.get("account_status") in {"disabled", "suspended", "deleted"}:
            raise HTTPException(403, billing_access.REFUSAL)
        invoice = await _load_facility_invoice(barn_filter(user, {"id": invoice_id}))
        if not invoice:
            raise HTTPException(404, "Invoice not found")
        if user.get("role") not in billing_access.STAFF_ROLES:
            if issuer_only:
                raise HTTPException(403, "Invoice issuer access required")
            await br.require_personal(db, user, invoice)
            if not invoice.get("sent_at"):
                raise HTTPException(404, "Invoice attachment not found")
        return invoice

    @router.get("/invoices/{invoice_id}/attachment-review")
    async def attachment_review(invoice_id: str, user=Depends(get_current_user)):
        invoice = await _attachment_invoice(invoice_id, user, issuer_only=True)
        if invoice.get("payer_assignment_id"):
            await br.resolve_assignment(db, user, invoice)
        payer = await br.require_adult(db, user, invoice.get("owner_id"))
        return {"invoice_id": invoice_id, "attachments": invoice.get("attachments", []),
                "attachment_version": invoice.get("attachment_version"),
                "attachment_review_hash": invoice_attachments.review_hash(invoice),
                "payer": {"id": payer["id"], "display_name": payer.get("full_name") or "Assigned adult payer"}}

    @router.get("/invoices/{invoice_id}/attachments/{attachment_id}")
    async def download_invoice_attachment(invoice_id: str, attachment_id: str, user=Depends(get_current_user)):
        invoice = await _attachment_invoice(invoice_id, user)
        metadata, raw = await invoice_attachments.bound_file(db, invoice, attachment_id)
        # A delayed byte read cannot outlive a payer revocation or invoice change.
        current = await _attachment_invoice(invoice_id, user)
        if invoice_attachments.review_hash(current) != invoice_attachments.review_hash(invoice) or current.get("attachments") != invoice.get("attachments"):
            raise HTTPException(409, "Invoice access changed. Review the current bill before downloading.")
        name = metadata["name"].replace("\r", "").replace("\n", "")
        return Response(raw, media_type=metadata["type"], headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
            "Cache-Control": "no-store, private", "X-Content-Type-Options": "nosniff"})

    @router.post("/invoices/{invoice_id}/viewed")
    async def mark_invoice_viewed(invoice_id: str, user=Depends(get_current_user)):
        billing_access.require_not_minor(user)  # FD-2026-10-02-41
        """The owner opened it: 'Sent, not viewed' becomes 'Sent and viewed'.
        Owner only, idempotent, first view wins."""
        existing = await _load_facility_invoice(barn_filter(user, {"id": invoice_id}))
        if not existing or existing.get("owner_id") != user.get("id"):
            raise HTTPException(404, "Invoice not found")
        await br.require_personal(db, user, existing)
        if not existing.get("viewed_at"):
            scope = barn_filter(user, {"id": invoice_id, "owner_id": user["id"]})
            # First view wins, even when two requests read the unviewed bill.
            # Bind the write to the payer responsibility that was authorized.
            from core import financial_evidence as evidence
            viewed_at = _iso(_now_utc())
            view_evidence = evidence.envelope(existing, action="invoice.first_view", operation_id="first-view:" + invoice_id, user=user, amount_cents=_cents(existing['total']), effective_at=viewed_at, state="completed")
            changed = await db.invoices.update_one({**scope, "viewed_at": {"$in": [None, ""]},
                "status": {"$ne": "draft"}, "payer_assignment_id": existing.get("payer_assignment_id"),
                "payer_assignment_version": existing.get("payer_assignment_version"),
                "trainer_program_id": existing.get("trainer_program_id")},
                {"$set": {"viewed_at": viewed_at, "view_evidence": view_evidence}})
            if changed.matched_count == 1:
                await evidence.record_audit(db, existing, action="invoice.first_view", user=user, metadata={"operation_id":"first-view:" + invoice_id})
            existing = await _load_facility_invoice(scope)
            if not existing:
                raise HTTPException(404, "Invoice not found")
            await br.require_personal(db, user, existing)
            if not existing.get("viewed_at"):
                raise HTTPException(409, "Invoice access changed. Reopen this bill before recording its first view.")
        return {"id": invoice_id, "viewed_at": existing.get("viewed_at")}

    # ---- barn service catalogue (approved 27 Sep 2026) ----
    def _require_catalog_staff(user):
        billing_access.require_not_minor(user)
        if user.get("role") not in _FEE_PREVIEW_STAFF_ROLES:
            raise HTTPException(403, "Barn staff only")

    async def _catalog_rows(user, *, include_inactive: bool) -> List[Dict[str, Any]]:
        rows = await db[CATALOG_COLLECTION].find(barn_filter(user, {}), {"_id": 0}).sort("description", 1).to_list(length=500)
        views = [catalog_view(r) for r in rows]
        return views if include_inactive else [v for v in views if v["active"]]

    async def _create_catalog_item(user, request, description: str, unit_amount: float, billing_kind: str, category: Optional[str] = None, request_id: Optional[str] = None):
        if category == "board" and billing_kind != "recurring":
            raise HTTPException(422, "A board level is a monthly item")
        if not description.strip():
            raise HTTPException(422, "Enter a catalogue item name")
        key = _catalog_request_key(user, request_id) if request_id else None
        command = {"description": description.strip(), "unit_amount": unit_amount, "billing_kind": billing_kind, "category": category}
        payload_hash = hashlib.sha256(json.dumps(command, sort_keys=True, allow_nan=False).encode()).hexdigest()
        now = _iso(_now_utc())
        doc = {"id": f"catalog_{key[:32]}" if key else new_id(), "description": description.strip(), "unit_amount": _money(unit_amount),
               "billing_kind": billing_kind, "category": category, "active": True,
               "price_history": [{"at": now, "unit_amount": _money(unit_amount), "by": user.get("id")}],
               "created_by": user.get("id"), "created_at": now, "updated_at": now}
        stamp_barn(user, doc)
        if key:
            doc.update(_id=key, create_request_hash=payload_hash)
        try:
            from core.finance_editor_commands import stamp_creation
            await db[CATALOG_COLLECTION].insert_one(stamp_creation(doc))
        except DuplicateKeyError:
            prior = await db[CATALOG_COLLECTION].find_one({"_id": key, "barn_id": user.get("barn_id") or "primary", "created_by": user["id"]})
            if not prior or prior.get("create_request_hash") != payload_hash:
                raise HTTPException(409, "This catalogue request was already used with different details")
            return catalog_view(prior)
        await audit.record(action="billing.catalog_item.created", user=user, request=request,
                           resource_type="catalog_item", resource_id=doc["id"],
                           metadata={"unit_amount": doc["unit_amount"], "billing_kind": billing_kind})
        return catalog_view(doc)

    def _catalog_request_key(user, request_id):
        return hashlib.sha256(json.dumps([user.get("barn_id") or "primary", user["id"], request_id]).encode()).hexdigest()

    @router.get("/invoices/quick-items/create-receipts/{request_id}")
    @router.get("/billing/catalog/create-receipts/{request_id}")
    async def catalog_create_receipt(request_id: str, user=Depends(get_current_user)):
        _require_catalog_staff(user)
        row = await db[CATALOG_COLLECTION].find_one({"_id": _catalog_request_key(user, request_id),
            "barn_id": user.get("barn_id") or "primary", "created_by": user["id"]}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Catalogue creation receipt not found")
        return {"state": "complete", "item": catalog_view(row)}

    @router.get("/billing/catalog")
    async def list_catalog(include_inactive: bool = False, user=Depends(get_current_user)):
        _require_catalog_staff(user)
        return await _catalog_rows(user, include_inactive=include_inactive)

    @router.post("/billing/catalog")
    async def create_catalog_item(body: CatalogItemIn, request: Request, user=Depends(get_current_user)):
        _require_catalog_staff(user)
        return await _create_catalog_item(user, request, body.description, body.unit_amount, body.billing_kind, body.category, body.request_id)

    @router.patch("/billing/catalog/{item_id}")
    async def update_catalog_item(item_id: str, body: CatalogItemUpdate, request: Request, user=Depends(get_current_user)):
        """Rename, re-price, change the billing kind, retire or restore. A new
        price applies to invoices generated from now on; invoices already
        issued keep the price they were issued at."""
        _require_catalog_staff(user)
        existing = await db[CATALOG_COLLECTION].find_one(barn_filter(user, {"id": item_id}), {"_id": 0})
        if not existing:
            raise HTTPException(404, "Catalogue item not found")
        from core.finance_editor_commands import assert_source_record
        assert_source_record(CATALOG_COLLECTION, existing)
        now = _iso(_now_utc())
        update: Dict[str, Any] = {"updated_at": now}
        changed: Dict[str, Any] = {}
        if body.description is not None and body.description.strip() != existing.get("description"):
            update["description"] = body.description.strip(); changed["description"] = update["description"]
        if body.billing_kind is not None or body.category is not None:
            # Judge the item as it will be after this change, whichever of the
            # two fields the request carries: recurring charges key on the
            # category, so a board level that stops being monthly would still
            # be billed as board.
            next_kind = body.billing_kind if body.billing_kind is not None else (existing.get("billing_kind") or "per_occurrence")
            next_category = (None if body.category == "none" else body.category) if body.category is not None \
                else (existing.get("category") or None)
            if next_category == "board" and next_kind != "recurring":
                raise HTTPException(422, "A board level is a monthly item")
        if body.billing_kind is not None and body.billing_kind != (existing.get("billing_kind") or "per_occurrence"):
            update["billing_kind"] = body.billing_kind; changed["billing_kind"] = body.billing_kind
        if body.category is not None:
            category = None if body.category == "none" else body.category
            if category != (existing.get("category") or None):
                update["category"] = category; changed["category"] = category
        if body.active is not None and body.active != (existing.get("active", True) is not False):
            update["active"] = body.active; changed["active"] = body.active
        if body.unit_amount is not None and _money(body.unit_amount) != _money(existing.get("unit_amount") or 0):
            update["unit_amount"] = _money(body.unit_amount)
            update["price_history"] = (existing.get("price_history") or []) + [
                {"at": now, "unit_amount": update["unit_amount"], "by": user.get("id")}]
            changed["unit_amount"] = {"from": existing.get("unit_amount"), "to": update["unit_amount"]}
        if changed:
            from core.finance_editor_commands import proven_update
            changed_row = await db[CATALOG_COLLECTION].update_one({**barn_filter(user, {"id": item_id}), **{key: existing[key] if key in existing else {"$exists": False} for key in ("description", "billing_kind", "category", "active", "unit_amount", "price_history", "updated_at")}}, proven_update({"$set": update}))
            if changed_row.matched_count != 1:
                raise HTTPException(409, "The catalogue item changed; review its current price before submitting another change")
            await audit.record(action="billing.catalog_item.updated", user=user, request=request,
                               resource_type="catalog_item", resource_id=item_id, metadata=changed)
        return catalog_view({**existing, **update})

    # The 30 Sep quick-add routes, kept for the invoice form: the active catalogue.
    @router.get("/invoices/quick-items")
    async def list_quick_items(user=Depends(get_current_user)):
        _require_catalog_staff(user)
        return await _catalog_rows(user, include_inactive=False)

    @router.post("/invoices/quick-items")
    async def create_quick_item(body: QuickItemIn, request: Request, user=Depends(get_current_user)):
        _require_catalog_staff(user)
        return await _create_catalog_item(user, request, body.description, body.unit_amount, "per_occurrence", request_id=body.request_id)

    @router.delete("/invoices/quick-items/{item_id}")
    async def delete_quick_item(item_id: str, request: Request, user=Depends(get_current_user)):
        """Retire rather than delete: recurring charges and past invoices keep
        their reference, and the price history survives."""
        _require_catalog_staff(user)
        existing = await db[CATALOG_COLLECTION].find_one(barn_filter(user, {"id": item_id}), {"_id": 0})
        if not existing or existing.get("active", True) is False:
            raise HTTPException(404, "Quick item not found")
        await db[CATALOG_COLLECTION].update_one({"id": item_id}, {"$set": {"active": False, "updated_at": _iso(_now_utc())}})
        await audit.record(action="billing.catalog_item.updated", user=user, request=request,
                           resource_type="catalog_item", resource_id=item_id, metadata={"active": False})
        return {"ok": True}

    @router.get("/billing/aging-basis")
    async def invoice_aging_basis(response: Response, user=Depends(get_current_user)):
        response.headers["Cache-Control"] = "no-store, private"
        billing_access.require_not_minor(user)
        if user.get("role") not in _FEE_PREVIEW_STAFF_ROLES:
            raise HTTPException(403, "Barn staff only")
        basis = await invoice_aging.current_basis(db, user.get("barn_id") or "primary")
        if facility_tax.enabled():
            basis = {**basis, "tax_review_required": True}
        if user.get("role") == "trainer":
            return {**basis, "status": "unavailable", "issuer_timezone": None, "zone_missing": False,
                    "reason": "An independent training program needs its own reviewed timezone basis."}
        return {**basis, "zone_missing": basis.get("status") == "unavailable"}

    @router.get("/invoices/payers")
    async def invoice_payers(user=Depends(get_current_user)):
        return await br.payer_choices(db, user)

    @router.get("/billing/drafts/options")
    async def invoice_draft_options(response: Response, user=Depends(get_current_user)):
        from core import billing_draft_preparation as draft
        await draft.require(db, user)
        response.headers["Cache-Control"] = "no-store, private"
        payers = await br.payer_choices(db, user, draft_only=True)
        owners = [p["id"] for p in payers if not p.get("payer_assignment_id")]
        assigned = [p["horse_id"] for p in payers if p.get("horse_id")]
        horses = await db.horses.find(barn_filter(user, {"$or": [{"owner_id": {"$in": owners}}, {"id": {"$in": assigned}}],
            "status": {"$nin": ["deleted", "inactive", "archived"]}, "deleted_at": None, **NOT_MERGED}),
            {"_id": 0, "id": 1, "name": 1, "owner_id": 1}).to_list(length=500)
        items = await _catalog_rows(user, include_inactive=False)
        items = [{k: v for k, v in row.items() if k in {"id", "description", "unit_amount", "billing_kind", "category", "active"}} for row in items]
        await draft.require(db, user)
        return {"payers": payers, "horses": horses, "quick_items": items}

    @router.get("/billing/drafts")
    async def own_invoice_drafts(response: Response, user=Depends(get_current_user)):
        from core import billing_draft_preparation as draft
        await draft.require(db, user)
        response.headers["Cache-Control"] = "no-store, private"
        rows = await db.invoices.find(barn_filter(user, {"created_by_user_id": user["id"], "status": "draft",
            "issuer_kind": {"$ne": "trainer_program"}, "trainer_program_id": None}), {"_id": 0}).sort("created_at", -1).to_list(length=300)
        result = []
        for row in rows:
            try:
                await draft.validate_payer(db, user, row)
                view = draft.project(user, row)
                payer = await db.users.find_one({"id": row["owner_id"]}, {"_id": 0, "full_name": 1})
                horse = await db.horses.find_one(barn_filter(user, {"id": row.get("horse_id")}), {"_id": 0, "name": 1}) if row.get("horse_id") else None
                result.append({**view, "owner_name": (payer or {}).get("full_name"), "horse_name": (horse or {}).get("name")})
            except HTTPException:
                continue  # Current subject access is required even for one's old draft.
        await draft.require(db, user)
        return result

    @router.get("/invoices/create-receipts/{request_id}")
    async def create_receipt(request_id: str, response: Response, user=Depends(get_current_user)):
        response.headers["Cache-Control"] = "no-store, private"
        billing_access.require_not_minor(user)
        from core import billing_draft_preparation as draft
        delegated = user.get("role") not in _FEE_PREVIEW_STAFF_ROLES
        if delegated:
            await draft.require(db, user)
        result = await lookup_receipt(db, user, request_id)
        if (result.get("invoice") or {}).get("tax_details"):
            await facility_tax.issuer(db, user)
        if delegated:
            await draft.require(db, user)
            if result.get("invoice"):
                await draft.validate_payer(db, user, result["invoice"])
                result = {**result, "invoice": draft.project(user, result["invoice"])}
        return result

    async def _create_invoice(body: InvoiceIn, request: Request, user, *, ai_recurring_source=False, db=db, governed=False):
        from core import billing_draft_preparation as draft
        delegated = user.get("role") not in _FEE_PREVIEW_STAFF_ROLES
        if delegated:
            await draft.require(db, user)
            if body.status != "draft" or body.attachment_refs:
                raise HTTPException(403, "Draft preparation cannot issue invoices or add attachments")
        if body.status not in _VALID_STATUS:
            raise HTTPException(422, f"Invalid status; must be one of {sorted(_VALID_STATUS)}")
        billing_access.require_not_minor(user)
        binding = body.model_dump()
        if governed and not body.request_id:
            raise HTTPException(422, "A stable request id is required to issue this invoice")
        ordinary_money, ordinary_basis = None, None
        if not governed:
            ordinary_money = _compute_invoice(body)
            await validate_issue_parties(db, user, binding, delegated=delegated)
            prior_creation = await db.invoice_create_receipts.find_one({
                "author_id": user["id"], "barn_id": user.get("barn_id") or "primary", "request_id": body.request_id}) if body.request_id else None
            if body.status != "draft" and user.get("role") != "trainer" and not prior_creation:
                ordinary_basis = await invoice_aging.reviewed_basis(db, user.get("barn_id") or "primary", body.aging_basis_version)
        if delegated:
            await draft.validate_payer(db, user, {**binding, "issue_date": body.issue_date or _today_iso()})

        async def create_document(*, invoice_id, receipt_key, payload_hash):
            # The governed transaction gets here only for a fresh canonical
            # command. Exact receipts survive later payer and source changes.
            tax_proof = None
            first_basis = ordinary_basis
            if governed:
                items = _invoice_items(body)
                if not facility_tax.enabled() or not body.tax_review_version:
                    facility_tax.hold()
                first_basis = await invoice_aging.reviewed_basis(db, user["barn_id"], body.aging_basis_version)
                await facility_tax.fence_issuer(db, user)
                tax_input = first_issue_input(body, items)
                money, tax_proof = await resolve_tax(db, user, tax_input, for_issue=True)
                if tax_proof["review_version"] != body.tax_review_version:
                    facility_tax.hold()
            else:
                items, subtotal, discount, tax_rate, tax_amount, total = ordinary_money
                money = dict(subtotal=subtotal, discount=discount, tax_rate=tax_rate, tax_amount=tax_amount, total=total)
            if delegated:
                await draft.require(db, user)
                await draft.validate_payer(db, user, {**binding, "issue_date": body.issue_date or _today_iso()})
            invoice_id = invoice_id or new_id()
            barn_id_for_number = (user.get("barn_id") or "primary")
            doc = {
                "id": invoice_id,
                "invoice_number": await next_invoice_number(db, barn_id_for_number),
                "issue_date": tax_input["issue_date"] if governed else (body.issue_date or _today_iso()),
                **(service_periods.period(body.model_dump()) or {}),
                "sent_at": None,
                "viewed_at": None,
                "owner_id": body.owner_id,
                "payer_assignment_id": body.payer_assignment_id,
                "payer_assignment_version": body.payer_assignment_version,
                "horse_id": body.horse_id,
                "rider_id": body.rider_id,
                "student_profile_id": body.student_profile_id,
                "billing_agreement_id": body.billing_agreement_id,
                "items": items,
                **money,
                "due_date": body.due_date,
                "status": body.status,
                "notes": body.notes,
                "created_at": _iso(_now_utc()),
                "guardian_guard_scope_reference": body.guardian_guard_scope_reference,
                "guardian_guard_state_token": body.guardian_state_token,
                "guardian_guard_policy_version": body.billing_policy_version or "billing-payment-v1",
            }
            stamp_barn(user, doc)
            if first_basis is not None:
                doc["aging_basis"] = invoice_aging.snapshot(first_basis, actor_id=user["id"])
            # FD-2026-10-02-43 item 6: who raised it decides whose program it is.
            doc["created_by_user_id"] = user.get("id")
            doc["created_by_role"] = user.get("role")
            await _enforce_payment_guard(user=user, request=request, invoice_doc=doc, action="invoice.create")
            if receipt_key:
                doc["_id"] = receipt_key
                doc["create_request_hash"] = payload_hash
            await br.resolve_assignment(db, user, doc, service_date=doc["issue_date"])
            if not doc.get("payer_assignment_id"):
                current_recipient = await br.require_adult(db, user, doc["owner_id"])
                if current_recipient.get("role") not in billing_access.PAYER_ROLES:
                    raise HTTPException(409, "Billing responsibility changed before invoice creation")
            await invoice_attachments.prepare(db, user, doc, [r.model_dump() for r in body.attachment_refs])
            if delegated:
                await draft.require(db, user)
                await draft.validate_payer(db, user, doc)
            if ai_recurring_source:
                from core.ai_invoice_drafts import claim_recurring_period
                doc.update(await claim_recurring_period(db, user, body, invoice_id))
            if doc.get("status") != "draft" and invoice_aging.facility(doc):
                doc[invoice_documents.REFERENCE] = await invoice_documents.freeze(
                    db, doc, actor_id=user["id"], command_id=receipt_key or invoice_id,
                    **({"tax_provenance": tax_proof} if governed else {}))
            from core import financial_evidence as evidence
            creation_cents = money["tax_details"]["total_cents"] if governed else _cents(money["total"])
            doc['creation_evidence'] = evidence.envelope(doc, action='invoice.created', operation_id=receipt_key or invoice_id, user=user,
                links={'request_id':body.request_id}, amount_cents=creation_cents, effective_at=doc['created_at'], state='completed')
            await db.invoices.insert_one(doc)
            await audit.record(
                action="invoice.created", user=user, request=request,
                resource_type="invoice", resource_id=invoice_id, **({"_db": db} if governed else {}),
                metadata={
                    "amount": money["total"],
                    "status": doc.get("status"),
                    "line_item_count": len(items),
                    "invoice_number": doc.get("invoice_number"),
                },
            )
            return clean(evidence.public_invoice(doc) if governed else doc)

        if body.attachment_refs and not await db.invoice_create_receipts.find_one({
            "author_id": user["id"], "barn_id": user.get("barn_id") or "primary", "request_id": body.request_id}):
            await invoice_attachments.validate_selection(db, user, [r.model_dump() for r in body.attachment_refs])
        canonical = service_periods.canonical_request(body)
        if body.aging_basis_version is None:
            canonical.pop("aging_basis_version", None)
        if not body.attachment_refs:
            canonical.pop("attachment_refs", None)  # Preserve existing request receipt hashes.
        if delegated:
            await draft.require(db, user)
        result = await create_or_replay(db, user, body.request_id, canonical, create_document, governed_issue=governed)
        if delegated:
            await draft.require(db, user)
            await draft.validate_payer(db, user, result)
            return draft.project(user, result)
        return result

    @router.post("/invoices")
    async def create_invoice(body: InvoiceIn, request: Request, user=Depends(get_current_user)):
        reserved = {"ai_invoice_source_key", "ai_preparation_id", "ai_job_id", "ai_output_version", "reviewed_unit_version"}
        if any(reserved.intersection(line.model_dump()) for line in body.items):
            raise HTTPException(422, "AI provenance is recorded only by the reviewed Billing preparation workflow")
        if body.status != "draft" and ((facility_tax.enabled() and user.get("role") != "trainer")
                                       or body.tax_review_version is not None):
            async def issue(store):
                actor = await facility_tax.issuer(store, user)
                return await _create_invoice(body, request, actor, db=store, governed=True)
            return await facility_tax.atomic(db, issue)
        return await _create_invoice(body, request, user)

    @router.post("/invoices/{invoice_id}/pay")
    async def pay_invoice(invoice_id: str, request: Request, user=Depends(get_current_user)):
        # Phase 4B-4: scope by id + barn so a cross-barn invoice 404s (no
        # existence leak / no mutation). Idempotent "set status=paid" preserved.
        scope = barn_filter(user, {"id": invoice_id})
        existing = await _load_facility_invoice(scope)
        if not existing:
            raise HTTPException(404, "Invoice not found")
        await barn_grants.require_invoice_authority(db, user, existing)  # FD-2026-10-02-43 item 6
        if existing.get("financial_ledger"):
            raise HTTPException(409, "Use this invoice’s allocation ledger to preserve its remaining balance and original payment evidence.")
        await _enforce_payment_guard(user=user, request=request, invoice_doc=existing, action="invoice.pay")
        raise HTTPException(409, "Record this payment through the invoice payment review with its method, date received and evidence reference.")

    # ---------------- Stripe Connect collection (G1, barn tier) ----------------
    # The barn's own Connected Account + the owner-facing Checkout Session.
    # Same destination-charge pattern as provider payments / trainer packages;
    # completion is confirmed by the anonymous webhook in
    # routes/barn_invoice_payments.py, never by trusting the redirect.

    @router.post("/billing/connect/onboarding-link")
    async def create_barn_onboarding_link(request: Request,
                                          body: ConnectOnboardingIn = ConnectOnboardingIn(),
                                          user=Depends(get_current_user)):
        _require_barn_connect_actor(user)
        barn_id = user.get("barn_id") or "primary"
        is_live = _require_live_barn_invoices_guard()
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))

        barn = await db.barns.find_one(
            {"id": barn_id},
            {"_id": 0, "stripe_connect_account_id": 1, "name": 1, "payout_eligibility": 1},
        ) or {}
        account_id, unused = barn.get("stripe_connect_account_id"), None
        if not account_id:
            try:
                account = client.v1.accounts.create(params={
                        "type": "express",
                    "email": user.get("email"),
                    "business_type": body.business_type,
                    "metadata": {"equinesync_barn_id": str(barn_id)},
                })
            except stripe.StripeError as exc:
                # The live account has to be enabled as a Stripe Connect platform
                # (cutover plan 4.2, founder prerequisite) before Express accounts
                # can be created. Fail closed with a disclosure-safe message and
                # write nothing, rather than a bare 500.
                logger.warning("barn connect onboarding refused by Stripe: %s", type(exc).__name__)
                raise HTTPException(503, "Payout onboarding is not available yet: EquineSync's Stripe Connect platform setup is incomplete. Nothing was changed on your account; contact support.")
            account_obj = account if isinstance(account, dict) else account.to_dict()
            account_id = account_obj.get("id")
            # Upsert: the platform-level `barns` row may not exist yet for a
            # barn that only ever had the onboarding-era `barn` singleton
            # doc; the tenancy gate already treats a missing row as an
            # active "ghost barn", so creating it here is additive. `id` is not
            # always indexed as unique, so the new row's `_id` is fixed: of two
            # requests at once, one makes the row and the other finds it there.
            try:
                await db.barns.update_one({"id": barn_id}, {"$setOnInsert": {"_id": f"connect-onboarding:{barn_id}"}},
                                          upsert=True)
            except DuplicateKeyError:
                pass
            barn, unused = await kyc.save_new_account(db.barns, barn_id, account_id, {
                "stripe_connect_status": CONNECT_STATUS_NOT_STARTED,
                "stripe_connect_business_type": body.business_type,
                "stripe_connect_created_at": _iso(_now_utc()),
                "stripe_connect_created_by": user.get("id"),
                "payout_eligibility": kyc.initial_eligibility(_now_utc()),
            })
            account_id = barn["stripe_connect_account_id"]

        base_url = (os.environ.get("APP_BASE_URL") or "http://localhost:3000").rstrip("/")
        link = client.v1.account_links.create(params={
            "account": account_id,
            "type": kyc.onboarding_link_type(barn),
            "refresh_url": f"{base_url}/billing/connect/refresh",
            "return_url": f"{base_url}/billing/connect/complete",
        })
        link_obj = link if isinstance(link, dict) else link.to_dict()

        await audit.record(
            action="barn.connect.onboarding_link_created", user=user, request=request,
            resource_type="stripe_connect_account", resource_id=account_id,
            metadata={"barn_id": barn_id, "is_live": is_live, **({"unused_stripe_account_id": unused} if unused else {})},
        )
        return {"url": link_obj.get("url"), "stripe_connect_account_id": account_id}

    @router.get("/billing/connect/status")
    async def barn_connect_status(user=Depends(get_current_user)):
        _require_barn_connect_actor(user)
        barn = await db.barns.find_one(
            {"id": user.get("barn_id") or "primary"},
            {"_id": 0, "stripe_connect_account_id": 1, "stripe_connect_status": 1, "payout_eligibility": 1},
        ) or {}
        account_id = barn.get("stripe_connect_account_id")
        eligibility = kyc.eligibility_view(barn)  # F-27-2: same shape as the trainer and provider panels
        if not account_id:
            return {"status": CONNECT_STATUS_NOT_STARTED, "stripe_connect_account_id": None,
                    "payout_eligibility": eligibility}
        return {
            "status": barn.get("stripe_connect_status") or CONNECT_STATUS_NOT_STARTED,
            "stripe_connect_account_id": account_id,
            "payout_eligibility": eligibility,
            "payouts": await payouts.payout_summary(db, account_id),  # F-27-7
        }

    @router.get("/invoices/payment-options")
    async def invoice_payment_options(user=Depends(get_current_user)):
        billing_access.require_not_minor(user)  # FD-2026-10-02-41
        return psf.payment_options(_barn_bank_transfer_available())

    async def _financial_projection(invoice):
        return (await enrich_invoices(db, [invoice]))[0]["financial_projection"]

    @router.get("/invoices/{invoice_id}/fee-preview")
    async def invoice_fee_preview(invoice_id: str, user=Depends(get_current_user)):
        billing_access.require_not_minor(user)  # FD-2026-10-02-41
        """The platform fee the barn will pay if this invoice collects through
        Checkout -- shown to the owner before they pay and to barn staff on
        the invoice. Scoped exactly like checkout: the invoice's owner, or a
        role that manages the barn's invoices; anyone else 404s."""
        scope = barn_filter(user, {"id": invoice_id})
        existing = await _load_facility_invoice(scope)
        if not existing:
            raise HTTPException(404, "Invoice not found")
        is_owner = existing.get("owner_id") == user.get("id")
        if is_owner:
            await br.require_personal(db, user, existing)
        if not is_owner and user.get("role") not in _FEE_PREVIEW_STAFF_ROLES:
            raise HTTPException(404, "Invoice not found")
        barn = await db.barns.find_one(
            {"id": existing.get("barn_id") or user.get("barn_id") or "primary"},
            _BARN_PROJECTION_FOR_FEE,
        ) or {}
        financial = await _financial_projection(existing)
        collection_hold = financial["collection_hold"]
        # Never display a full-amount quote as current payable truth when the
        # allocation or settlement is unresolved. Original total stays on the bill.
        preview = _barn_fee_preview(existing, barn, proceeds_cents=financial["remaining_service_amount_cents"]) if financial["state"] == "payable" else {
            "amount_cents": None, "fee_cents": None, "buyer_price_cents": None,
            "ach_discount_cents": None, "ach_price_cents": None, "net_to_barn_cents": None,
            "pricing_version": psf.PRICING_VERSION,
        }
        policy = _barn_collection_policy(barn)
        collection_hold = collection_hold or (
            None if existing.get("status") in {"open", "overdue"} else "This invoice is not open for payment."
        ) or policy["hold"]
        # Use current responsibility and the same scoped guardian rule as
        # checkout, but a quote must not mutate the invoice or record a denial.
        try:
            if is_owner:
                await br.require_personal(db, user, existing, action="pay_assigned",
                                          expected_version=existing.get("payer_assignment_version"))
            await _enforce_payment_guard(user=user, request=None, invoice_doc=dict(existing),
                                         action="invoice.checkout", record_denial=False)
        except HTTPException:
            collection_hold = collection_hold or "Payment authorization requires review. Contact the issuer."
        collectable = bool(financial["collectable"] and not collection_hold and policy["rails"])
        name = barn.get("name")
        preview.update({
            "invoice_id": invoice_id,
            "currency": financial.get("currency"),
            "merchant": {"id": barn.get("id"), "display_name": name.strip() if isinstance(name, str) and name.strip() else None},
            "payment_options": {"status": "ready" if collectable else "unavailable", "rails": policy["rails"] if collectable else []},
            "invoice_status": existing.get("status"),
            "collection_hold": collection_hold,
            "financial_projection": financial,
            "collectable": collectable,
            "platform_fee_status": existing.get("platform_fee_status"),
            "platform_fee_collected_cents": existing.get("platform_fee_collected_cents"),
            "platform_fee_refunded_cents": existing.get("platform_fee_refunded_cents"),
        })
        return preview

    @router.post("/invoices/{invoice_id}/checkout")
    async def checkout_invoice(invoice_id: str, request: Request, body: Optional[InvoiceCheckoutIn] = None,
                               user=Depends(get_current_user)):
        billing_access.require_not_minor(user)  # FD-2026-10-02-41: a minor account never pays
        rail = (body.payment_rail if body else None) or psf.RAIL_CARD
        # Owner-only: the invoice's `owner_id` pays with their own card. Scoped
        # by id + barn + owner so another owner's (or another barn's) invoice
        # 404s with no existence leak, same as every other invoice action.
        scope = barn_filter(user, {"id": invoice_id, "owner_id": user["id"]})
        existing = await _load_facility_invoice(scope)
        if not existing:
            raise HTTPException(404, "Invoice not found")
        await br.require_personal(db, user, existing, action="pay_assigned", expected_version=body.payer_assignment_version if body else None)
        if existing.get("status") not in {"open", "overdue"}:
            raise HTTPException(409, f"Invoice is {existing.get('status')}, not open for payment.")
        financial = await _financial_projection(existing)
        if financial["collection_hold"]:
            raise HTTPException(409, financial["collection_hold"])
        total = (financial["remaining_service_amount_cents"] or 0) / 100
        if total <= 0:
            raise HTTPException(409, "Invoice total must be greater than zero to collect payment.")

        barn = await db.barns.find_one(
            {"id": existing.get("barn_id") or user.get("barn_id") or "primary"},
            _BARN_PROJECTION_FOR_FEE,
        ) or {}
        connect_account_id = barn.get("stripe_connect_account_id")
        _require_barn_collection_policy(barn, rail)

        # Money collection from/for a possibly-minor subject — the exact case
        # the guardian-consent guard exists for. Same call pay_invoice makes.
        await _enforce_payment_guard(user=user, request=request, invoice_doc=existing, action="invoice.checkout")

        is_live = _require_live_barn_invoices_guard()
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        # FD-2026-09-28-39: the owner pays the invoice total plus the platform
        # service fee (5%, rounded up, minimum $2.00) as one amount; the fee is
        # the application fee on the destination charge, so the barn receives
        # its total exactly. Recorded as pending until the webhook confirms.
        fee_view = _barn_fee_preview(existing, barn, proceeds_cents=financial["remaining_service_amount_cents"])
        pricing = financial["quote"]
        charge = psf.charge_for_rail(pricing, rail)
        amount_cents = charge["amount_cents"]
        fee_cents = charge["application_fee_cents"]
        base_url = (os.environ.get("APP_BASE_URL") or "http://localhost:3000").rstrip("/")

        payment_intent_data: Dict[str, Any] = {
            "application_fee_amount": fee_cents,
            "transfer_data": {"destination": connect_account_id},
            "metadata": {"equinesync_invoice_id": invoice_id, "barn_connect_account_id": connect_account_id},
        }
        session_params: Dict[str, Any] = {
            "mode": "payment",
            "payment_method_types": psf.STRIPE_PAYMENT_METHOD_TYPES[rail],
            "line_items": [{
                "price_data": {
                    "currency": "usd",
                    "product_data": {"name": f"{barn.get('name') or 'Barn'} — invoice {invoice_id}"},
                    "unit_amount": amount_cents,
                },
                "quantity": 1,
            }],
            "payment_intent_data": payment_intent_data,
            "metadata": {"equinesync_invoice_id": invoice_id, "barn_connect_account_id": connect_account_id},
            "success_url": f"{base_url}/billing/invoices/{invoice_id}?paid=1",
            "cancel_url": f"{base_url}/billing/invoices/{invoice_id}",
        }
        if rail == psf.RAIL_BANK_TRANSFER:
            session_params["custom_text"] = {"submit": {"message": psf.ach_authorisation_text("This payment")}}
            session_params["payment_method_options"] = dict(psf.BANK_TRANSFER_PAYMENT_METHOD_OPTIONS)
        # Re-read responsibility immediately before the provider effect.
        await br.require_personal(db, user, existing, action="pay_assigned", expected_version=body.payer_assignment_version if body else None)
        # Before Stripe is called, a record that can't be saved releases its own hold (the lead on #1670, 7799748398).
        command = await financial_commands.claim(db, existing, actor_id=user["id"], actor=user, kind="checkout",
                                                 release_on_failure=True, details={
            "payer_id": user["id"], "payer_assignment_id": existing.get("payer_assignment_id"),
            "payer_assignment_version": existing.get("payer_assignment_version"),
            "destination_account_id": connect_account_id, "amount_cents": amount_cents,
            "proceeds_cents": fee_view["amount_cents"], "platform_fee_cents": fee_cents,
            "currency": "USD", "payment_rail": rail, "pricing_version": psf.PRICING_VERSION,
        })
        # FF-33-R001 PR 5 (CodeRabbit on #1928): with the checkout release step's switch on, a release may take a claim
        # whose window in Stripe's list has closed. This checkout then asks Stripe only within the time that keeps its
        # session inside that window, offers a session only once it is recorded on the invoice, and moves its receipt
        # only from `processing`, so a receipt a release moved on stays as it was left. Switched off, as before.
        guarded = finance_features.enabled(finance_features.CHECKOUT_LOOKUP)
        only_from = "processing" if guarded else None
        # All adjustment writers share this claim. Re-read linked evidence
        # after acquiring it, so a credit that won first cannot be missed.
        locked = await db.invoices.find_one(scope, {"_id": 0})
        check = await _financial_projection({**locked, "financial_command": None})
        if check["collection_hold"] or check["quote"] != financial["quote"]:
            await financial_commands.finish(db, existing, command, state="rejected", only_from=only_from)
            raise HTTPException(409, check["collection_hold"] or "The invoice changed; review its current payment quote.")
        try:
            current_barn = await db.barns.find_one({"id": barn["id"]}, _BARN_PROJECTION_FOR_FEE) or {}
            _require_barn_collection_policy(current_barn, rail)
            if current_barn.get("stripe_connect_account_id") != connect_account_id or current_barn.get("name") != barn.get("name"):
                raise HTTPException(409, "The payment recipient changed; review the current payment details.")
            await _enforce_payment_guard(user=user, request=request, invoice_doc=locked, action="invoice.checkout")
            await br.require_personal(db, user, locked, action="pay_assigned", expected_version=body.payer_assignment_version if body else None)
            if guarded and not checkout_release.checkout_in_time(command["started_at"], checkout_release.checkout_clock()):
                raise HTTPException(409, checkout_release.CHECKOUT_LATE)
        except HTTPException:
            # No provider effect has begun, so this known authority rejection
            # can release the claim. Unknown failures remain held.
            await financial_commands.finish(db, existing, command, state="rejected", only_from=only_from)
            raise
        session = client.v1.checkout.sessions.create(params=session_params, options={"idempotency_key": f"invoice-checkout:{command['id']}"})
        session_obj = session if isinstance(session, dict) else session.to_dict()
        if not session_obj.get("id"):
            raise HTTPException(502, "Payment session outcome is unknown; the invoice is held for reconciliation.")

        bound = await db.invoices.update_one(
            {**scope, "financial_command.id": command["id"]},
            {"$set": checkout_session_record(existing, session_id=session_obj.get("id"), connect_account_id=connect_account_id,
                                             fee_view=fee_view, pricing=pricing, charge=charge, rail=rail, is_live=is_live)},
        )
        if guarded and bound.matched_count != 1:
            # Stripe holds a session this invoice does not record; it expires unpaid on its own. Logged with its claim,
            # so its expiry can be traced to this checkout (the review of CodeRabbit round 1).
            logger.warning("invoice %s checkout: session %s was not recorded, as claim %s was gone once Stripe made it",
                           invoice_id, session_obj["id"], command["id"])
            raise HTTPException(409, checkout_release.UNBOUND)
        await financial_commands.finish(db, existing, command, state="provider_pending", session_id=session_obj["id"],
                                        release=False, only_from=only_from)
        await audit.record(
            action="invoice.checkout_created", user=user, request=request,
            resource_type="invoice", resource_id=invoice_id,
            metadata={
                "amount_cents": amount_cents, "fee_cents": fee_cents, "is_live": is_live,
                "payment_rail": rail, "proceeds_cents": fee_view["amount_cents"],
                "command_id": command["id"], "checkout_session_id": session_obj["id"],
                "fee_bps": fee_view["bps"], "fee_policy_mode": fee_view["mode"], "fee_policy_source": fee_view["source"],
            },
        )
        return {
            "url": session_obj.get("url"),
            "stripe_checkout_session_id": session_obj.get("id"),
            "platform_fee_cents": fee_cents,
            "amount_cents": amount_cents,
            "payment_rail": rail,
        }

    # ---------------- Refund / void / credit (FD-OPS-024, barn tier) ----------------
    # Barn Owner, Barn Manager, and trainer accounts may issue refunds, credits,
    # and voids against their own client invoices. This tier is bookkeeping-only
    # (see module docstring — no payment processor here), so these endpoints
    # record the reversal/adjustment on the invoice itself rather than moving
    # real money; a barn using a real processor reconciles that money movement
    # on their own and records it here for their books.
    #
    # Unlike `pay_invoice`, these three do NOT run `_enforce_payment_guard`:
    # that guard exists to stop an unconsented party from *collecting* money
    # from/for a minor, and none of void/refund/credit collects anything — each
    # only reduces or reverses an obligation already on the books.

    @router.post("/invoices/{invoice_id}/void")
    async def void_invoice(invoice_id: str, body: InvoiceActionBody, request: Request,
                           user=Depends(get_current_user)):
        scope = barn_filter(user, {"id": invoice_id})
        existing = await _load_facility_invoice(scope)
        if not existing:
            raise HTTPException(404, "Invoice not found")
        await barn_grants.require_invoice_authority(db, user, existing)  # FD-2026-10-02-43 item 6
        if existing.get("status") == "void":
            return existing  # idempotent no-op
        if existing.get("status") == "paid":
            raise HTTPException(409, "A paid invoice cannot be voided; issue a refund instead.")
        command = await financial_commands.claim(db, existing, actor_id=user["id"], actor=user, kind="void")
        await db.invoices.update_one({**scope, "financial_command.id": command["id"]}, {"$set": {
            "status": "void",
            "voided_at": _iso(_now_utc()),
            "voided_by": user.get("id"),
            "void_reason": body.reason,
        }})
        await financial_commands.finish(db, existing, command)
        await audit.record(
            action="invoice.void", user=user, request=request,
            resource_type="invoice", resource_id=invoice_id,
            metadata={"reason": body.reason},
        )
        return await db.invoices.find_one(scope, {"_id": 0})

    @router.post("/invoices/{invoice_id}/refund")
    async def refund_invoice(invoice_id: str, body: RefundInvoiceBody, request: Request,
                             user=Depends(get_current_user)):
        scope = barn_filter(user, {"id": invoice_id})
        # FD-2026-10-02-43 item 6. Only a trainer's own-program check needs the
        # row here; management is decided by role without an extra read.
        await barn_grants.require_invoice_authority(
            db, user,
            None if barn_grants.barn_scope.is_barn_management(user)
            else await db.invoices.find_one(scope, {"_id": 0, "created_by_user_id": 1}))
        # Financial serialization protects the recorded refund and its
        # balance CAS. An unexpected post-claim change stays held; do not
        # restart an ambiguous adjustment as another refund.
        for _attempt in range(1):
            existing = await _load_facility_invoice(scope)
            if not existing:
                raise HTTPException(404, "Invoice not found")
            if existing.get("financial_ledger"):
                raise HTTPException(409, "Use this invoice’s allocation ledger to preserve its remaining balance and original payment evidence.")
            if existing.get("status") not in ("paid", "refunded"):
                raise HTTPException(409, "Only a paid invoice can be refunded")
            total = _money(existing.get("total") or 0)
            stored_refunded = existing.get("refunded_amount")
            already_refunded = _money(stored_refunded or 0)
            remaining = _money(total - already_refunded)
            amount = _money(body.amount) if body.amount is not None else remaining
            if amount <= 0 or amount > remaining:
                raise HTTPException(422, f"Refund amount must be between 0 and the remaining refundable balance ({remaining})")
            new_refunded = _money(already_refunded + amount)
            new_status = "refunded" if new_refunded >= total else "paid"
            command = await financial_commands.claim(db, existing, actor_id=user["id"], actor=user, kind="record_refund")
            guard = {**scope, "financial_command.id": command["id"]}
            guard["refunded_amount"] = stored_refunded if stored_refunded else {"$in": [None, 0]}
            result = await db.invoices.update_one(guard, {"$set": {
                "status": new_status,
                "refunded_amount": new_refunded,
                "last_refunded_at": _iso(_now_utc()),
                "last_refund_reason": body.reason,
            }})
            if getattr(result, "matched_count", 1):
                break
        else:
            raise HTTPException(409, "Invoice changed while refunding; retry")
        await financial_commands.finish(db, existing, command)
        await audit.record(
            action="invoice.refund", user=user, request=request,
            resource_type="invoice", resource_id=invoice_id,
            metadata={"amount": amount, "reason": body.reason},
        )
        return await db.invoices.find_one(scope, {"_id": 0})

    @router.post("/invoices/{invoice_id}/credit")
    async def credit_invoice(invoice_id: str, body: RefundInvoiceBody, request: Request,
                             user=Depends(get_current_user)):
        """Issue account credit against this invoice's owner. Creates a
        negative-total bookkeeping invoice (a credit note) linked to the
        original — this reduces what the owner is shown as owing across
        their invoices without altering the original invoice's own record."""
        scope = barn_filter(user, {"id": invoice_id})
        existing = await _load_facility_invoice(scope)
        if not existing:
            raise HTTPException(404, "Invoice not found")
        await barn_grants.require_invoice_authority(db, user, existing)  # FD-2026-10-02-43 item 6
        if existing.get("financial_ledger"):
            raise HTTPException(409, "Use this invoice’s allocation ledger to preserve its remaining balance and original payment evidence.")
        amount = _money(body.amount) if body.amount is not None else _money(existing.get("total") or 0)
        if amount <= 0:
            raise HTTPException(422, "Credit amount must be positive")
        command = await financial_commands.claim(db, existing, actor_id=user["id"], actor=user, kind="credit")
        credit_id = new_id()
        credit_doc = {
            "id": credit_id,
            "owner_id": existing.get("owner_id"),
            "horse_id": existing.get("horse_id"),
            "rider_id": existing.get("rider_id"),
            "student_profile_id": existing.get("student_profile_id"),
            "credit_for_invoice_id": invoice_id,
            "payer_assignment_id": existing.get("payer_assignment_id"),
            "payer_assignment_version": existing.get("payer_assignment_version"),
            "billing_agreement_id": existing.get("billing_agreement_id"),
            "items": [{"description": f"Credit: {body.reason}", "amount": -amount}],
            "subtotal": -amount,
            "discount": 0.0,
            "tax_rate": 0.0,
            "tax_amount": 0.0,
            "total": -amount,
            "due_date": existing.get("due_date"),
            "status": "credit",
            "notes": body.reason,
            "created_at": _iso(_now_utc()),
            "created_by": user.get("id"),
            "source": "credit",
        }
        stamp_barn(user, credit_doc)
        from core import financial_evidence as evidence
        credit_doc['creation_evidence'] = evidence.envelope(credit_doc, action='invoice.credit_created', operation_id=command['id'], user=user,
            links={'command_id':command['id']}, amount_cents=-_cents(amount), effective_at=credit_doc['created_at'], state='completed')
        await db.invoices.insert_one(credit_doc)
        await financial_commands.finish(db, existing, command)
        await audit.record(
            action="invoice.credit", user=user, request=request,
            resource_type="invoice", resource_id=credit_id,
            metadata={"amount": amount, "reason": body.reason, "credit_for_invoice_id": invoice_id},
        )
        return clean(credit_doc)

    # Stripe-processor refund: reverses a REAL Stripe charge for an invoice
    # actually paid through Stripe (linked PaymentIntent/Charge). Kept as its
    # own endpoint at a distinct path rather than folded into refund_invoice
    # above -- that one is FD-OPS-024's barn-tier bookkeeping adjustment
    # (deliberately skips _enforce_payment_guard and moves no real money);
    # this one runs the guard, calls Stripe, and accumulates refunded_amount
    # atomically via $inc rather than a read-then-set, both because a real
    # concurrent-refund race against a live processor is a real risk a
    # bookkeeping-only adjustment doesn't share.
    @router.post("/invoices/{invoice_id}/stripe-refund")
    async def stripe_refund_invoice(
        invoice_id: str,
        body: InvoiceRefundIn,
        request: Request,
        user=Depends(get_current_user),
    ):
        scope = barn_filter(user, {"id": invoice_id})
        existing = await _load_facility_invoice(scope)
        if not existing:
            raise HTTPException(404, "Invoice not found")
        await barn_grants.require_invoice_authority(db, user, existing)  # FD-2026-10-02-43 item 6
        if existing.get("financial_ledger"):
            raise HTTPException(409, "Use this invoice’s allocation ledger to preserve its remaining balance and original payment evidence.")
        if existing.get("status") not in {"paid", "partially_refunded"}:
            raise HTTPException(409, "Only paid invoices can be refunded")

        payment_intent_id = (
            existing.get("stripe_payment_intent_id") or existing.get("payment_intent_id")
        )
        charge_id = existing.get("stripe_charge_id") or existing.get("charge_id")
        if not payment_intent_id and not charge_id:
            raise HTTPException(409, "Invoice is not linked to a refundable Stripe payment")

        # FD-2026-09-28-39: an invoice paid under fee-inclusive pricing carries
        # what the owner actually paid; older ones were paid at their total.
        charged = existing.get("amount_charged_cents")
        invoice_total = _money(int(charged) / 100) if charged else _money(existing.get("total") or 0)
        already_refunded = _money(existing.get("refunded_amount") or 0)
        remaining = _money(invoice_total - already_refunded)
        if remaining <= 0:
            raise HTTPException(409, "Invoice has already been fully refunded")
        refund_amount = remaining if body.amount is None else _money(body.amount)
        if refund_amount <= 0:
            raise HTTPException(422, "Refund amount must be greater than zero")
        if refund_amount > remaining:
            raise HTTPException(422, "Refund amount exceeds remaining refundable balance")
        # FF-34-R002: a refund whose service amount is over $500 needs a second approver, which only the
        # ledger refund has; this older path never sends one alone.
        from core import refund_approval
        if refund_approval.enabled():
            total_cents = _cents(_money(existing.get("total") or 0))
            refund_cents = _cents(refund_amount)
            # Half-up, as the ledger's refund quote rounds its service share.
            service_cents = (refund_cents * total_cents * 2 + int(charged)) // (2 * int(charged)) if charged else refund_cents
            if service_cents > refund_approval.THRESHOLD_CENTS:
                raise HTTPException(409, "A refund over $500 needs a second approver. Reconcile this invoice's payment into "
                                         "its ledger, then refund it there.")
        reason = (body.reason or "").strip() or None
        if reason and reason not in _STRIPE_REFUND_REASONS:
            raise HTTPException(
                422,
                "Refund reason must be duplicate, fraudulent, or requested_by_customer",
            )

        await _enforce_payment_guard(
            user=user, request=request, invoice_doc=existing, action="invoice.refund"
        )
        params: Dict[str, Any] = {
            "amount": _cents(refund_amount),
            "metadata": {"equinesync_invoice_id": invoice_id},
        }
        if payment_intent_id:
            params["payment_intent"] = payment_intent_id
        else:
            params["charge"] = charge_id
        if reason:
            params["reason"] = reason
        # An invoice collected through the barn's Connect account (see
        # checkout_invoice above) was a destination charge: the barn's share
        # already left the platform balance for the barn's Connected Account.
        # A plain refund would return the owner's money out of the platform's
        # own balance and leave the barn holding the transfer — so pull the
        # transfer back (`reverse_transfer`) and return the platform's fee
        # proportionally (`refund_application_fee`), exactly as the
        # provider-payment refund does. Left off for any invoice that was not
        # Connect-collected, where there is no transfer to reverse.
        if existing.get("stripe_destination_account_id"):
            params["reverse_transfer"] = True
            params["refund_application_fee"] = True
        # Keep the processor's deterministic key for this pre-refund balance.
        # The shared durable claim additionally holds an unknown outcome; a
        # browser retry cannot create another refund while it is unresolved.
        idempotency_key = (
            f"invoice-refund:{invoice_id}:{_cents(already_refunded)}:{_cents(refund_amount)}"
        )
        command = await financial_commands.claim(db, existing, actor_id=user["id"], actor=user, kind="processor_refund", details={
            "amount_cents":params["amount"],"payment_intent":payment_intent_id,"charge":charge_id,"reason":reason,
            "initial_refunded_cents":_cents(already_refunded),"charged_cents":_cents(invoice_total),
            "platform_fee_cents":existing.get("platform_fee_cents"),"platform_fee_refunded_cents":existing.get("platform_fee_refunded_cents"),
            "destination_account":existing.get("stripe_destination_account_id")})
        try:
            refund = stripe_client().v1.refunds.create(
                params=params, options={"idempotency_key": idempotency_key}
            )
        except stripe.StripeError as exc:
            raise HTTPException(502, "Stripe refund failed") from exc

        from core import legacy_processor_refunds
        refund = legacy_processor_refunds.result_dict(refund)
        if refund.get("id"):
            await db[financial_commands.COLLECTION].update_one({"_id":command["id"]},{"$set":{"provider_refund_id":refund["id"]}})
        stored = await db[financial_commands.COLLECTION].find_one({"_id":command["id"]})
        await legacy_processor_refunds.finish(db,existing,stored,refund)
        updated = await db.invoices.find_one(scope, {"_id": 0})
        await audit.record(action="invoice.refunded",user=user,request=request,resource_type="invoice",resource_id=invoice_id,
            metadata={"amount":refund_amount,"currency":"usd","stripe_refund_id":refund["id"],"reason":reason,
                      "refund_status":updated["status"],"payment_reference_type":"payment_intent" if payment_intent_id else "charge"})
        return updated

    from core.finance_editor_commands import register as register_finance_editors
    register_finance_editors(router, db, get_current_user, "billing")

    from routes.trainer_invoice_operations import build_router as trainer_invoice_router
    router.include_router(trainer_invoice_router(db=db, get_current_user=get_current_user, payment_guard=_enforce_payment_guard))
    from routes.trainer_legacy_binding import build_router as trainer_legacy_router
    router.include_router(trainer_legacy_router(db=db, get_current_user=get_current_user))
    async def create_ai_invoice_draft(body, request, user):
        # Internal owner adapter; AI cannot smuggle issuance, another payee,
        # attachments, totals, or notification actions into this entry point.
        br.require_issuer(user)
        tba.hold_program_invoice(body.model_dump())
        if body.status != "draft" or body.attachment_refs or str(body.billing_agreement_id or "").startswith("tba_"):
            raise HTTPException(409, "AI may prepare facility invoice drafts only")
        recurring = any(line.model_dump().get("source_kind") == "recurring_charge" for line in body.items)
        return await _create_invoice(body, request, user, ai_recurring_source=recurring)

    router.create_ai_invoice_draft = create_ai_invoice_draft
    return router
