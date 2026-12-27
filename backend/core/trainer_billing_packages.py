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


# --- FD-2026-09-27-36 / -37 pricing, on the shared schedule (FD-2026-09-28-39) ---

from core import platform_service_fee as psf  # noqa: E402

SURFACE = psf.SURFACE_TRAINER_PACKAGES
PLATFORM_SERVICE_FEE_BPS = psf.rate_bps(SURFACE)
"""7% of Trainer Proceeds, no cap (FD-2026-09-27-36)."""

MIN_PLATFORM_SERVICE_FEE_CENTS = psf.MIN_FEE_CENTS
"""$2.00 minimum fee on any rail (FD-2026-09-28-39 decision 2)."""

MIN_TRAINER_PROCEEDS_CENTS = 1000
"""$10.00 floor on new and edited packages (FD-2026-09-27-37 decision 6)."""

ACH_DISCOUNT_BPS = psf.ACH_DISCOUNT_BPS
ACH_SETTLEMENT_BUSINESS_DAYS = psf.ACH_SETTLEMENT_BUSINESS_DAYS
RETURNED_PAYMENT_FEE_CENTS = psf.RETURNED_PAYMENT_FEE_CENTS

# #1775 (the lead's ruling, 29 Nov 2026): how a failed bank payment is settled. A returned transfer carries the
# returned-payment fee (Terms 3.4, 3.6). A bank account that failed microdeposit verification was never debited:
# the purchase is failed with no fee.
SETTLEMENT_RETURNED = "returned"
SETTLEMENT_VERIFICATION_FAILED = "verification_failed"
MICRODEPOSIT_FAILURE_PREFIX = "payment_method_microdeposit_"


def failed_bank_payment_settlement(intent: Optional[dict]) -> str:
    """The one decision, for the webhook and the operator resync alike, of what a failed bank payment was: a failed
    microdeposit verification (Stripe's payment_method_microdeposit_* codes on the PaymentIntent's last_payment_error)
    or a returned transfer (any other failure, or none named). The caller decides that the payment failed."""
    failure = (intent or {}).get("last_payment_error")
    code = str(failure.get("code") or "") if isinstance(failure, dict) else ""
    return SETTLEMENT_VERIFICATION_FAILED if code.startswith(MICRODEPOSIT_FAILURE_PREFIX) else SETTLEMENT_RETURNED
RAIL_CARD = psf.RAIL_CARD
RAIL_BANK_TRANSFER = psf.RAIL_BANK_TRANSFER
PAYMENT_RAILS = psf.PAYMENT_RAILS
STRIPE_PAYMENT_METHOD_TYPES = psf.STRIPE_PAYMENT_METHOD_TYPES


def platform_service_fee_cents(proceeds_cents: int) -> int:
    """The 7% alone, whole cents rounded up (terms clause 2.5), before the minimum."""
    return psf.raw_fee_cents(SURFACE, proceeds_cents)


def ach_discount_cents(package_price_cents: int, fee_cents: Optional[int] = None) -> int:
    return psf.ach_discount_cents(package_price_cents, fee_cents)


def package_pricing(proceeds_cents: int) -> dict:
    p = psf.pricing(SURFACE, proceeds_cents)
    return {
        "trainer_proceeds_cents": p["proceeds_cents"],
        "platform_service_fee_cents": p["platform_service_fee_cents"],
        "platform_service_fee_bps": p["platform_service_fee_bps"],
        "platform_service_fee_min_cents": p["platform_service_fee_min_cents"],
        "package_price_cents": p["buyer_price_cents"],
        "ach_discount_cents": p["ach_discount_cents"],
        "ach_price_cents": p["ach_price_cents"],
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


def charge_for_rail(pricing: dict, rail: str) -> dict:
    """What the buyer pays and what the platform keeps on a given rail (clause 2.9)."""
    shared = {**pricing, "buyer_price_cents": pricing["package_price_cents"], "proceeds_cents": pricing["trainer_proceeds_cents"]}
    out = psf.charge_for_rail(shared, rail)
    return {
        "payment_rail": out["payment_rail"],
        "amount_cents": out["amount_cents"],
        "application_fee_cents": out["application_fee_cents"],
        "discount_cents": out["discount_cents"],
        "trainer_proceeds_cents": out["proceeds_cents"],
    }


def ach_authorisation_text(charge: dict) -> str:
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


def refund_plan(purchase: dict, credits_to_refund: int, *, source: str = "remaining") -> dict:
    """Option C. A package refunded in full with no Credit consumed returns the
    Platform Service Fee in full; once any Credit has been consumed (or the
    refund is partial) the fee is retained and only the trainer's proceeds
    for the refunded credits go back, in proportion to credits. The retained
    amount is stated in cents so every disclosure can name it in dollars."""
    total = int(purchase.get("lesson_credits_total") or 0)
    remaining = int(purchase.get("lesson_credits_remaining") or 0)
    already_refunded_credits = int(purchase.get("refunded_credits") or 0)
    # Credits taken out at expiry (FF-14-R006) or removed by the trainer
    # (FF-14-R007 b) were neither used nor refunded here: they never count as
    # consumed, and they are not in `remaining`, so they can never be refunded
    # through this plan.
    expired_out = int(purchase.get("forfeited_credits") or 0) + int(purchase.get("refund_due_credits") or 0)
    taken_out = expired_out + int(purchase.get("removed_credits") or 0)
    consumed = total - remaining - already_refunded_credits - taken_out
    credits_to_refund = int(credits_to_refund)
    # `source="refund_due"` refunds credits held at expiry (the trainer confirming a
    # refund due as cash); they come from refund_due_credits, never from `remaining`.
    pool = int(purchase.get("refund_due_credits") or 0) if source == "refund_due" else remaining
    if total <= 0 or pool <= 0:
        raise ValueError("nothing left to refund on this purchase")
    if credits_to_refund < 1 or credits_to_refund > pool:
        raise ValueError(f"credits to refund must be between 1 and {pool}")
    money = purchase_money(purchase)
    already_refunded_cents = int(purchase.get("refunded_amount_cents") or 0)
    if source == "refund_due":
        # Option C: the fee comes back only when the whole package expired unused and
        # every credit the buyer paid for is refunded now.
        full_unused = (consumed == 0 and already_refunded_credits == 0 and remaining == 0
                       and int(purchase.get("forfeited_credits") or 0) == 0 and credits_to_refund == total)
    else:
        # A package with credits taken out at expiry or removed by the trainer is never
        # "full unused": the fee is refunded only when every credit the buyer paid for
        # comes back (Option C).
        full_unused = (consumed == 0 and already_refunded_credits == 0 and taken_out == 0
                       and credits_to_refund == remaining)
    if full_unused:
        proceeds_refunded = money["proceeds_cents"]
        fee_refunded = money["fee_cents"]
    else:
        proceeds_refunded = money["proceeds_cents"] * credits_to_refund // total
        fee_refunded = 0
    refund_cents = proceeds_refunded + fee_refunded
    refund_cents = min(refund_cents, money["paid_cents"] - already_refunded_cents)
    if not full_unused:
        # A partial refund reverses exactly what the payer gets back from the
        # trainer's transfer, so a capped refund caps the reversal with it.
        proceeds_refunded = min(proceeds_refunded, refund_cents)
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
        "credits_remaining_after": remaining if source == "refund_due" else remaining - credits_to_refund,
        "source": source,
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
