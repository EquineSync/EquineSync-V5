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
requires founder readiness approval; test/dev is never gated. Refunds
already pass `reverse_transfer=True, refund_application_fee=True` on the
Stripe refund call, which is exactly what the fee policy below (§15) means
by "proportional fee reversal on refund" — no further change was needed
there when that policy was adopted.

Third slice: the founder-approved EquineSync Provider Payments and
Platform Fee Policy (D1, adopted from the formal policy document of the
same name) sets the actual commission math that the second paragraph
above said was still an open business decision. Summary of what's
implemented below (see the policy doc for full rationale/definitions):
  - Standard platform transaction fee: 1.5% of the invoice total (§3),
    STANDARD_FEE_BPS_DEFAULT below.
  - Per-invoice fee cap: the fee actually charged is the LESSER of the
    percentage rate and $40.00 (§4) — MAX_FEE_CENTS below.
  - Provider pricing tiers (§5): Free/PAYG providers pay 2.0%, Standard
    (the default) pays 1.5%, Pro pays 1.0%; Enterprise is individually
    negotiated in the 0.50%-0.75% range (§19) and is passed in as an
    explicit override rather than being a lookup value, since it varies
    per contract.
  - Ordinary ceiling: absent an Enterprise-style negotiated exception, no
    ordinary provider's *rate* exceeds 2.0% (§6) — ORDINARY_MAX_BPS below.
    (Enterprise overrides are its own negotiated numbers and are not
    clamped against this ceiling — see the `override_bps` docstring.)
  - Payment processing costs (Stripe's own per-transaction fees) are never
    combined with or hidden inside this platform fee (§7) — those are a
    separate Stripe-side deduction this function has nothing to do with.
  - $0 platform fee on invoices marked/paid as settled outside Checkout
    (§10) and on failed/voided/unsettled transactions (§16) — both are
    call-site responsibilities (only call this for a succeeded, in-platform
    payment), not something this pure function can enforce by itself.
The marketplace customer-acquisition fee (~5%, §11-§12) is NOT
implemented — it requires a provider-discovery feature that does not exist
yet in this codebase, so there is nothing to attach it to. Building that is
its own future slice once discovery exists, not a guess made here.

Fourth: the policy's "Applies To" section (§1) explicitly names trainers
alongside veterinarians, farriers, bodyworkers, haulers, and other service
providers. Trainer package purchases (core/trainer_billing_packages.py,
routes/trainer_billing_packages.py) are therefore the *same* commissioned
business the fee schedule below governs, not a separate one — that module
now calls `platform_fee_cents()` here instead of keeping its own
independently-configured PROVIDER_PLATFORM_FEE_BPS-style env var. See that
module's own docstring for what remains genuinely trainer-package-specific
(payout cadence, guardian-consent gating) and is still deliberately
deferred.

Pure helpers live here; the route handlers
(routes/service_provider_payments.py, routes/trainer_billing_packages.py)
own request/response shape, DB access, and the Stripe client calls
themselves.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

PROVIDER_INVOICE_STATUSES = {"draft", "open", "paid", "void", "refunded"}

CONNECT_STATUS_NOT_STARTED = "not_started"
CONNECT_STATUS_PENDING = "pending"
CONNECT_STATUS_ACTIVE = "active"
CONNECT_STATUS_RESTRICTED = "restricted"

# --- Provider Payments and Platform Fee Policy (D1, founder-adopted) -----
# Standard rate: 1.5% (§3, §32-33).
STANDARD_FEE_BPS_DEFAULT = 150
# Per-invoice fee is the lesser of the percentage and this cap (§4).
MAX_FEE_CENTS = 4_000  # $40.00
# No ordinary (non-negotiated) rate exceeds this, tiers included (§6).
ORDINARY_MAX_BPS = 200
# Self-serve pricing tiers (§5). "standard" is the default and is not
# listed here — it just falls through to STANDARD_FEE_BPS_DEFAULT.
# "enterprise" is deliberately absent: those rates are individually
# negotiated per contract (§19) and must be passed as `override_bps`,
# never looked up from a fixed table.
TIER_BPS = {
    "free": 200,   # Free / pay-as-you-go (§5)
    "payg": 200,   # alias for the same tier, in case that's the stored value
    "standard": STANDARD_FEE_BPS_DEFAULT,
    "pro": 100,
}
# Enterprise (§19): individually negotiated, 0.50%-0.75%. Stored as an
# explicit `provider_billing_fee_bps_override` on the user row, never
# looked up. The band is enforced at assignment time (see
# normalize_fee_tier_assignment) so a typo can't grant a 5% or 0.05% rate.
ENTERPRISE_TIER = "enterprise"
ENTERPRISE_MIN_BPS = 50
ENTERPRISE_MAX_BPS = 75
# What a platform billing admin may assign. "enterprise" is the only tier
# that carries an override; every other assignment clears any stale one.
ASSIGNABLE_TIERS = ("free", "payg", "standard", "pro", ENTERPRISE_TIER)
DEFAULT_TIER = "standard"


def effective_fee_bps(tier: Optional[str] = None, override_bps: Optional[int] = None) -> int:
    """The rate `platform_fee_cents` will actually apply for this
    tier/override pair -- the single place that precedence is decided.
    An override wins outright and is not clamped (it IS the negotiated
    exception to the ordinary ceiling, §6/§19); otherwise the tier is
    looked up, unknown/missing falls back to standard, and the result is
    clamped to the ordinary ceiling."""
    if override_bps is not None:
        return max(0, int(override_bps))
    bps = TIER_BPS.get((tier or "").strip().lower(), STANDARD_FEE_BPS_DEFAULT)
    return min(max(0, bps), ORDINARY_MAX_BPS)


def normalize_fee_tier_assignment(
    tier: Optional[str], override_bps: Optional[int],
) -> Tuple[str, Optional[int]]:
    """Validate a platform admin's fee-tier assignment against the policy
    and return the (tier, override_bps) pair to store on the user row.

    - tier must be one of ASSIGNABLE_TIERS.
    - "enterprise" REQUIRES override_bps, and it must sit inside the §19
      band (ENTERPRISE_MIN_BPS..ENTERPRISE_MAX_BPS). Anything outside that
      band is a policy exception that needs a policy change, not a
      request body.
    - every other tier must NOT carry an override: since an override takes
      precedence in effective_fee_bps, leaving a stale one behind would
      silently keep charging the old negotiated rate. Assigning a
      non-enterprise tier therefore always clears it.
    Raises HTTPException(422) with a reason a human can act on.
    """
    normalized = (tier or "").strip().lower()
    if normalized not in ASSIGNABLE_TIERS:
        raise HTTPException(
            422, f"Unknown fee tier {tier!r}. Choose one of: {', '.join(ASSIGNABLE_TIERS)}.")
    if normalized == ENTERPRISE_TIER:
        if override_bps is None:
            raise HTTPException(
                422, "An enterprise assignment requires override_bps -- the negotiated rate "
                     f"in basis points, {ENTERPRISE_MIN_BPS}-{ENTERPRISE_MAX_BPS} (0.50%-0.75%).")
        bps = int(override_bps)
        if not (ENTERPRISE_MIN_BPS <= bps <= ENTERPRISE_MAX_BPS):
            raise HTTPException(
                422, f"override_bps={bps} is outside the enterprise band "
                     f"({ENTERPRISE_MIN_BPS}-{ENTERPRISE_MAX_BPS} bps, i.e. 0.50%-0.75%). "
                     "A rate outside that band is a fee-policy exception, not an assignment.")
        return normalized, bps
    if override_bps is not None:
        raise HTTPException(
            422, f"override_bps is only valid with tier='{ENTERPRISE_TIER}'; "
                 f"the '{normalized}' tier's rate is fixed by policy at {TIER_BPS[normalized]} bps.")
    return normalized, None


def fee_schedule() -> Dict[str, Any]:
    """The policy's fee schedule as data, for an admin UI. No secrets."""
    return {
        "standard_bps": STANDARD_FEE_BPS_DEFAULT,
        "max_fee_cents": MAX_FEE_CENTS,
        "ordinary_max_bps": ORDINARY_MAX_BPS,
        "default_tier": DEFAULT_TIER,
        "tiers": [
            {"tier": name, "bps": bps, "requires_override": False}
            for name, bps in TIER_BPS.items()
        ] + [{
            "tier": ENTERPRISE_TIER, "bps": None, "requires_override": True,
            "override_min_bps": ENTERPRISE_MIN_BPS, "override_max_bps": ENTERPRISE_MAX_BPS,
        }],
    }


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


def platform_fee_cents(
    invoice_total_cents: int,
    tier: Optional[str] = None,
    override_bps: Optional[int] = None,
) -> int:
    """EquineSync's platform commission on a provider (or trainer-package)
    payment, taken via Stripe Checkout's `application_fee_amount` on the
    destination charge, per the founder-adopted Provider Payments and
    Platform Fee Policy (D1).

    Args:
        invoice_total_cents: the invoice/purchase total the fee is a
            percentage of.
        tier: the provider's self-serve pricing tier (e.g. "free", "payg",
            "standard", "pro" — see TIER_BPS). Unrecognized or missing
            values (None, "", "enterprise", or anything else not in
            TIER_BPS) fall back to STANDARD_FEE_BPS_DEFAULT (1.5%), which
            is the policy's default rate for a provider who hasn't
            explicitly opted into a different tier (§5).
        override_bps: an explicit negotiated rate in basis points,
            for Enterprise contracts (§19, 50-75 bps) or any other
            individually-negotiated arrangement. When given, this value is
            used as-is and is NOT clamped against ORDINARY_MAX_BPS — the
            2% ordinary ceiling (§6) explicitly exists to bound rates
            *absent* a negotiated exception; a negotiated override *is*
            that exception. Callers are responsible for only setting this
            from an actual recorded negotiated rate, never a guess.

    The fee actually charged is the lesser of the resulting percentage and
    MAX_FEE_CENTS ($40, §4) — this makes the cap binding for any invoice
    over roughly $2,667 at the 1.5% standard rate.
    """
    bps = effective_fee_bps(tier, override_bps)
    pct_fee = (int(invoice_total_cents) * bps) // 10_000
    return min(pct_fee, MAX_FEE_CENTS)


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
