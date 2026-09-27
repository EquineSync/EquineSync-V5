"""core/trainer_billing_packages.py — trainer lesson-package domain logic (G1).

Package purchase, a credit balance, and per-lesson decrement, on top of the
existing Lessons/Training Plans surface (routes/operations.py's `lessons`
collection already has `rider_id` + `trainer_id`; this module never
duplicates that, it only reads it at decrement time).

Money model: real Stripe Connect, same architecture and same reasoning as
routes/service_provider_payments.py's provider payments (the founder's
payout-mechanism decision that session applies here too — a trainer selling
a lesson package to a client's family is the same "platform facilitates,
someone else gets paid" shape as a vet/farrier invoicing a horse owner).
Trainers get their own Connect Express account (stored on their user
document, same fields `stripe_connect_account_id` / `stripe_connect_status`
provider payments already established) rather than reusing a barn-level
account, because a package is sold by one specific trainer to one specific
rider's family, not by the barn generally.

Pricing (FD-2026-09-27-36 as amended by FD-2026-09-27-37, 27 Sep 2026):
the trainer sets **Trainer Proceeds**, the amount they are to receive. The
**Platform Service Fee** is 7% of that, in whole cents rounded UP, with no
cap. The **Package Price** is proceeds plus fee and is the regular price,
displayed everywhere the package appears; the fee is a disclosed component
of that price, never a line added at checkout. Trainer Proceeds are stored
in integer cents and the other two figures are derived, here and only here,
so the trainer's form, the buyer's listing, the receipt and the Stripe
Checkout amount cannot disagree by a cent. Packages created before this
change stored a buyer-facing float `price` at the old provider schedule;
per decision 5 of FD-37 that stored price IS the trainer's proceeds, and
`proceeds_cents_for()` reads it that way until
scripts/backfill_trainer_package_pricing.py writes the derived fields.

Provider payments (B4) and barn invoices keep
`core.provider_payments.platform_fee_cents()`; this module deliberately
does not define a function of that name (see the test pinning that), so the
two schedules cannot be confused.

Still deliberately NOT decided here (flagged, not guessed at): a
payout-cadence override, and guardian-consent gating for a minor rider's
package purchase -- this codebase already has that exact pattern for barn
invoicing (routes/billing.py's `_enforce_payment_guard`), but wiring it in
here is left for a future slice rather than guessed at under this one.
"""
from __future__ import annotations

from typing import Any

PACKAGE_PURCHASE_STATUSES = {"pending", "active", "depleted", "void", "failed"}


def _money(x: Any) -> float:
    return round(float(x) + 0.0, 2)


def total_cents(price_dollars: float) -> int:
    return int(round(float(price_dollars) * 100))


# --- FD-2026-09-27-36 / -37 pricing -----------------------------------------

PLATFORM_SERVICE_FEE_BPS = 700
"""7% of Trainer Proceeds, no cap (FD-2026-09-27-36)."""

MIN_TRAINER_PROCEEDS_CENTS = 1000
"""$10.00 floor on new and edited packages (FD-2026-09-27-37 decision 6):
below about $7.69 the processor's fixed 30 cents outruns the fee."""

ACH_DISCOUNT_BPS = 200
"""2% off the Package Price when the buyer pays by bank transfer
(FD-2026-09-27-37 decision 2). Reduces the fee only; proceeds are untouched.
Charged from slice two (rail chooser); defined here so the derivation has
one home."""


def platform_service_fee_cents(proceeds_cents: int) -> int:
    """Whole cents, rounded up (terms clause 2.5)."""
    proceeds_cents = int(proceeds_cents)
    if proceeds_cents <= 0:
        return 0
    return -(-proceeds_cents * PLATFORM_SERVICE_FEE_BPS // 10_000)


def ach_discount_cents(package_price_cents: int) -> int:
    """Rounded down, so the discount never exceeds 2% of the price and the
    fee can never go negative on a discounted purchase."""
    return int(package_price_cents) * ACH_DISCOUNT_BPS // 10_000


def package_pricing(proceeds_cents: int) -> dict:
    proceeds_cents = int(proceeds_cents)
    fee = platform_service_fee_cents(proceeds_cents)
    price = proceeds_cents + fee
    return {
        "trainer_proceeds_cents": proceeds_cents,
        "platform_service_fee_cents": fee,
        "platform_service_fee_bps": PLATFORM_SERVICE_FEE_BPS,
        "package_price_cents": price,
        "ach_discount_cents": ach_discount_cents(price),
        "ach_price_cents": price - ach_discount_cents(price),
    }


def proceeds_cents_for(package: dict) -> int:
    """The stored proceeds, or the legacy `price` read as proceeds (FD-37 decision 5)."""
    stored = package.get("trainer_proceeds_cents")
    if stored is not None:
        return int(stored)
    return total_cents(package.get("price") or 0)


def with_pricing(package: dict) -> dict:
    """The package as every reader should see it: the derived figures added
    and `price` meaning the Package Price in dollars, whatever shape the
    document was stored in."""
    out = dict(package)
    out.update(package_pricing(proceeds_cents_for(package)))
    out["price"] = _money(out["package_price_cents"] / 100)
    return out


# --- payment rails (FD-2026-09-27-37 slice two) -----------------------------

RAIL_CARD = "card"
RAIL_BANK_TRANSFER = "bank_transfer"
PAYMENT_RAILS = (RAIL_CARD, RAIL_BANK_TRANSFER)

ACH_SETTLEMENT_BUSINESS_DAYS = 4
"""Terms clause 3.2 (decision 3): credits on bank transfer wait for settlement,
ordinarily within four business days."""

RETURNED_PAYMENT_FEE_CENTS = 2500
"""Terms clause 3.6 (decision 7): $25.00 on a returned bank transfer, disclosed
in the authorisation the buyer gives at checkout. Recorded as due on failure;
collecting it is a later directive."""

STRIPE_PAYMENT_METHOD_TYPES = {RAIL_CARD: ["card"], RAIL_BANK_TRANSFER: ["us_bank_account"]}


def charge_for_rail(pricing: dict, rail: str) -> dict:
    """What the buyer pays and what the platform keeps on a given rail. The
    bank-transfer discount comes out of the fee only (clause 2.9); the
    trainer's proceeds are identical on both rails."""
    if rail not in PAYMENT_RAILS:
        raise ValueError(f"unknown payment rail {rail!r}")
    discount = pricing["ach_discount_cents"] if rail == RAIL_BANK_TRANSFER else 0
    return {
        "payment_rail": rail,
        "amount_cents": pricing["package_price_cents"] - discount,
        "application_fee_cents": pricing["platform_service_fee_cents"] - discount,
        "discount_cents": discount,
        "trainer_proceeds_cents": pricing["trainer_proceeds_cents"],
    }


def ach_authorisation_text(charge: dict) -> str:
    """Shown by Stripe Checkout beside the bank-transfer authorisation
    (clauses 3.2 and 3.6): the settlement wait and the returned-payment fee
    are disclosed where the buyer authorises, not only in the terms."""
    return (
        f"Lesson credits become available once your bank transfer settles, usually within "
        f"{ACH_SETTLEMENT_BUSINESS_DAYS} business days. A transfer returned unpaid cancels the purchase "
        f"and carries a ${RETURNED_PAYMENT_FEE_CENTS / 100:.2f} returned-payment fee."
    )
