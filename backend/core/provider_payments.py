"""core/provider_payments.py — provider payment domain logic (G1, Stripe Connect).

Founder decision (6 Sep, in response to this session's payout-mechanism
question): provider payments use real Stripe Connect money movement, not
manual/bookkeeping tracking. EquineSync's long-term vision is to be the
all-in-one platform for everything horse-related, which means payment
processing has to exist in real forms, not just record-keeping. The
founder separately flagged that routes/billing.py's barn-invoicing tier
being bookkeeping-only is now itself a gap to fix later — that is tracked
as its own future item (see the Flight Plan), not folded into this change.

This is the first slice, scoped deliberately: Stripe Connect Express
onboarding for providers, provider-created invoices against a horse they
have an active grant for (billed to that horse's owner), and owner-facing
Stripe Checkout using the standard "destination charge" pattern (the
platform's Checkout Session collects payment; Stripe transfers the
provider's share to their Connected Account; a `application_fee_amount`
is the platform's cut). Deliberately NOT in this slice: KYC edge-case
handling beyond what Stripe's hosted onboarding already covers, 1099-K
generation, and a founder-set commission rate (defaults to 0% below,
explicitly not invented) or payout-schedule override (left at each
Connected Account's own Stripe-dashboard-configured default rather than
forced from code) — both are real business-policy decisions, not
engineering ones, and are called out in the PR rather than guessed at.

Second slice: refund/void authority over this surface's own real money
movement, per the same two-tier shape FD-OPS-024 already established for
subscription billing (routes/admin_billing_actions.py) and barn invoicing
(routes/billing.py) — provider tier (the provider who issued an invoice can
void it unpaid or refund it paid, in routes/service_provider_payments.py)
and platform tier (the same platform billing roles can override either
action on any provider invoice for dispute resolution, added to
routes/admin_billing_actions.py). Both real Stripe calls, both gated behind
the same STRIPE_LIVE_PROVIDER_PAYMENTS_ENABLED flag checkout already uses
(this is one money-moving surface, not five separate ones the way
subscriptions' checkout/portal/refund/void/credit are) — a live key still
requires founder readiness approval; test/dev is never gated.

Pure helpers live here; the route handlers
(routes/service_provider_payments.py) own request/response shape, DB
access, and the Stripe client calls themselves.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Tuple

from fastapi import HTTPException

PROVIDER_INVOICE_STATUSES = {"draft", "open", "paid", "void", "refunded"}

CONNECT_STATUS_NOT_STARTED = "not_started"
CONNECT_STATUS_PENDING = "pending"
CONNECT_STATUS_ACTIVE = "active"
CONNECT_STATUS_RESTRICTED = "restricted"


def _money(x: Any) -> float:
    return round(float(x) + 0.0, 2)


def compute_provider_invoice_money(
    items: List[Dict[str, Any]], discount: float, tax_rate: float,
) -> Tuple[float, float, float, float, float]:
    """Server-authoritative money math for a provider invoice. Deliberately
    the same shape as routes/billing.py's compute_money (subtotal, discount,
    tax_rate, tax_amount, total) — kept as its own small pure function here
    rather than importing across the routes/core boundary."""
    if discount is not None and float(discount) < 0:
        raise HTTPException(422, "Discount cannot be negative")
    if tax_rate is not None and float(tax_rate) < 0:
        raise HTTPException(422, "Tax rate cannot be negative")
    subtotal = _money(sum(float(li["amount"]) for li in items))
    disc = _money(min(float(discount or 0), subtotal))
    rate = float(tax_rate or 0)
    tax_amount = _money((subtotal - disc) * rate / 100.0)
    total = _money(subtotal - disc + tax_amount)
    return subtotal, disc, rate, tax_amount, total


def total_cents(total_dollars: float) -> int:
    return int(round(float(total_dollars) * 100))


def platform_fee_cents(invoice_total_cents: int) -> int:
    """Basis-points platform commission on a provider invoice, taken via
    Stripe Checkout's `application_fee_amount` on the destination charge.

    No founder decision has set a commission rate yet — defaults to 0 (the
    provider keeps the full amount) until FD-OPS logs one.
    PROVIDER_PLATFORM_FEE_BPS (e.g. "500" = 5.00%) picks it up with no code
    change once that decision lands.
    """
    try:
        bps = int(os.environ.get("PROVIDER_PLATFORM_FEE_BPS") or "0")
    except ValueError:
        bps = 0
    bps = max(0, bps)
    return (invoice_total_cents * bps) // 10_000


def refundable_cents(paid_cents: int, already_refunded_cents: int) -> int:
    """How much of a paid provider invoice is still refundable. Pure so both
    the provider-tier and platform-tier refund endpoints
    (routes/service_provider_payments.py, routes/admin_billing_actions.py)
    compute the same remaining balance the same way."""
    return max(0, int(paid_cents) - int(already_refunded_cents))


def connect_status_from_account(account_obj: Dict[str, Any]) -> str:
    """Map a Stripe Connect Account object to one of our four redacted
    status values. `account_obj` is the raw (dict-shaped) Stripe Account."""
    if account_obj.get("charges_enabled") and account_obj.get("payouts_enabled"):
        return CONNECT_STATUS_ACTIVE
    if account_obj.get("details_submitted"):
        # Submitted but Stripe still wants more (extra verification,
        # additional owners, etc.) — not a hard failure, just not live yet.
        return CONNECT_STATUS_RESTRICTED
    return CONNECT_STATUS_PENDING
