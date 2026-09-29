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

from typing import Any, Optional

PACKAGE_PURCHASE_STATUSES = {"pending", "active", "depleted", "void", "failed"}


def _money(x: Any) -> float:
    return round(float(x) + 0.0, 2)


def total_cents(price_dollars: float) -> int:
    return int(round(float(price_dollars) * 100))


# --- FD-2026-09-27-36 / -37 pricing -----------------------------------------

PLATFORM_SERVICE_FEE_BPS = 700
"""7% of Trainer Proceeds, no cap (FD-2026-09-27-36)."""

MIN_PLATFORM_SERVICE_FEE_CENTS = 200
"""$2.00 minimum fee on any rail (FD-2026-09-28-39 decision 2): Stripe's fixed
30 cents per charge and 25 cents per payout make every card ticket below about
$21 a loss at 7%; the minimum, not a higher rate, is what covers small tickets."""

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


def ach_discount_cents(package_price_cents: int, fee_cents: Optional[int] = None) -> int:
    """2% of the Package Price, rounded down, taken from the fee only. Zero-saving
    rule (FD-2026-09-28-39): when the discount would take the fee below the
    $2.00 minimum, there is no discount and both rails show the same price."""
    discount = int(package_price_cents) * ACH_DISCOUNT_BPS // 10_000
    if fee_cents is not None and int(fee_cents) - discount < MIN_PLATFORM_SERVICE_FEE_CENTS:
        return 0
    return discount


def package_pricing(proceeds_cents: int) -> dict:
    proceeds_cents = int(proceeds_cents)
    fee = max(platform_service_fee_cents(proceeds_cents), MIN_PLATFORM_SERVICE_FEE_CENTS) if proceeds_cents > 0 else 0
    price = proceeds_cents + fee
    return {
        "trainer_proceeds_cents": proceeds_cents,
        "platform_service_fee_cents": fee,
        "platform_service_fee_bps": PLATFORM_SERVICE_FEE_BPS,
        "platform_service_fee_min_cents": MIN_PLATFORM_SERVICE_FEE_CENTS,
        "package_price_cents": price,
        "ach_discount_cents": ach_discount_cents(price, fee),
        "ach_price_cents": price - ach_discount_cents(price, fee),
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


# --- refunds, Option C (FD-2026-09-27-37 decision 4; terms 4.1, 4.2) -------

def purchase_money(purchase: dict) -> dict:
    """What was actually paid on a purchase row, in cents, whatever shape it
    was stored in. Rows from before fee-inclusive pricing carry only a float
    `price`; they are read as paid = price, fee = 0 (the old schedule's fee
    was taken at the provider rate and is not reconstructed here)."""
    paid = purchase.get("amount_cents")
    if paid is None:
        paid = purchase.get("package_price_cents")
    if paid is None:
        paid = total_cents(purchase.get("price") or 0)
    fee = int(purchase.get("platform_service_fee_cents") or 0)
    proceeds = purchase.get("trainer_proceeds_cents")
    if proceeds is None:
        proceeds = int(paid) - fee
    return {"paid_cents": int(paid), "fee_cents": fee, "proceeds_cents": int(proceeds)}


def refund_plan(purchase: dict, credits_to_refund: int) -> dict:
    """Option C. A package refunded in full with no Credit consumed returns the
    Platform Service Fee in full; once any Credit has been consumed (or the
    refund is partial) the fee is retained and only the trainer's proceeds
    for the refunded credits go back, in proportion to credits. The retained
    amount is stated in cents so every disclosure can name it in dollars."""
    total = int(purchase.get("lesson_credits_total") or 0)
    remaining = int(purchase.get("lesson_credits_remaining") or 0)
    already_refunded_credits = int(purchase.get("refunded_credits") or 0)
    consumed = total - remaining - already_refunded_credits
    credits_to_refund = int(credits_to_refund)
    if total <= 0 or remaining <= 0:
        raise ValueError("nothing left to refund on this purchase")
    if credits_to_refund < 1 or credits_to_refund > remaining:
        raise ValueError(f"credits to refund must be between 1 and {remaining}")
    money = purchase_money(purchase)
    already_refunded_cents = int(purchase.get("refunded_amount_cents") or 0)
    full_unused = consumed == 0 and already_refunded_credits == 0 and credits_to_refund == remaining
    if full_unused:
        proceeds_refunded = money["proceeds_cents"]
        fee_refunded = money["fee_cents"]
    else:
        proceeds_refunded = money["proceeds_cents"] * credits_to_refund // total
        fee_refunded = 0
    refund_cents = proceeds_refunded + fee_refunded
    refund_cents = min(refund_cents, money["paid_cents"] - already_refunded_cents)
    return {
        "credits_to_refund": credits_to_refund,
        "credits_consumed": consumed,
        "full_unused_package": full_unused,
        "refund_cents": refund_cents,
        "proceeds_refunded_cents": proceeds_refunded,
        "fee_refunded_cents": fee_refunded,
        "fee_retained_cents": money["fee_cents"] - fee_refunded,
        "paid_cents": money["paid_cents"],
        "fee_cents": money["fee_cents"],
        "proceeds_cents": money["proceeds_cents"],
        "credits_remaining_after": remaining - credits_to_refund,
    }


def refund_disclosure(plan: dict, package_name: str) -> str:
    """Terms 4.2.1: the buyer sees the retained fee in dollars, never a
    silently short refund."""
    d = lambda c: f"${c / 100:.2f}"  # noqa: E731
    credits = plan["credits_to_refund"]
    head = f"Refund of {d(plan['refund_cents'])} for {package_name} ({credits} lesson credit{'s' if credits != 1 else ''})."
    if plan["fee_refunded_cents"] and not plan["fee_retained_cents"]:
        return head + f" This includes the EquineSync platform service fee of {d(plan['fee_refunded_cents'])}, refunded in full because no lesson credit was used."
    if plan["fee_retained_cents"]:
        why = ("because a lesson credit was used" if plan["credits_consumed"] else "because the package was not refunded in full")
        return head + f" The EquineSync platform service fee of {d(plan['fee_retained_cents'])} is retained {why}."
    return head
