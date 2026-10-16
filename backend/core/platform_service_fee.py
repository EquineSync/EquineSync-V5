"""The platform service fee schedule, one rate per surface (FD-2026-09-28-39).

Every surface prices the same way, as FD-2026-09-27-37 set for trainer
packages: the seller sets what they are to receive (proceeds), the Platform
Service Fee is a percentage of that rounded UP to the cent with a $2.00
minimum and no cap, and the buyer sees and pays one regular price, proceeds
plus fee. Bank transfer is 2% off the regular price, rounded down, taken from
the fee only; when that would take the fee below the minimum there is no
discount and both rails show the same price (the zero-saving rule). The fee
is the application fee on the destination charge, so the seller receives
their proceeds exactly on either rail.

Rates (card): trainer packages 7%, provider invoices 6%, barn invoices 5%.
The minimum, not the rate, is what covers small tickets: Stripe's fixed 30
cents per charge and 25 cents per payout make anything under about $21 a
loss at 7% without it.

Retired by this schedule: the provider fee tiers and $40 cap
(core/provider_payments.platform_fee_cents stays for history and refunds of
old invoices only), and the barn 0.75% / $25-cap policy (core/barn_platform_fee).
"""
from __future__ import annotations

from typing import Dict, Optional

SURFACE_TRAINER_PACKAGES = "trainer_packages"
# Founder approval, 2026-10-14: separately issued agreement invoices use the
# same 7% calculation; they are never prepaid lesson packages.
SURFACE_TRAINER_AGREEMENT_INVOICES = "trainer_agreement_invoices"
SURFACE_PROVIDER_INVOICES = "provider_invoices"
SURFACE_BARN_INVOICES = "barn_invoices"

RATE_BPS: Dict[str, int] = {
    SURFACE_TRAINER_PACKAGES: 700,
    SURFACE_TRAINER_AGREEMENT_INVOICES: 700,
    SURFACE_PROVIDER_INVOICES: 600,
    SURFACE_BARN_INVOICES: 500,
}

MIN_FEE_CENTS = 200
ACH_DISCOUNT_BPS = 200
ACH_SETTLEMENT_BUSINESS_DAYS = 4
RETURNED_PAYMENT_FEE_CENTS = 2500

RAIL_CARD = "card"
RAIL_BANK_TRANSFER = "bank_transfer"
PAYMENT_RAILS = (RAIL_CARD, RAIL_BANK_TRANSFER)
STRIPE_PAYMENT_METHOD_TYPES = {RAIL_CARD: ["card"], RAIL_BANK_TRANSFER: ["us_bank_account"]}

# F-26-7 (Directive 26, 29 Sep 2026): a bank account added by manual entry parks
# the payment on microdeposit verification for a day or more, during which the
# buyer is told the transfer is "processing" and nothing has been debited. Every
# bank-transfer Session requires instant verification; a bank that cannot verify
# instantly means paying by card. Passed as payment_method_options.
BANK_TRANSFER_PAYMENT_METHOD_OPTIONS = {"us_bank_account": {"verification_method": "instant"}}

PRICING_VERSION = "fd39-fee-inclusive"


def rate_bps(surface: str) -> int:
    try:
        return RATE_BPS[surface]
    except KeyError:
        raise ValueError(f"unknown fee surface {surface!r}")


def raw_fee_cents(surface: str, proceeds_cents: int) -> int:
    """The percentage alone, rounded up, before the minimum."""
    proceeds_cents = int(proceeds_cents)
    if proceeds_cents <= 0:
        return 0
    return -(-proceeds_cents * rate_bps(surface) // 10_000)


def fee_cents(surface: str, proceeds_cents: int) -> int:
    proceeds_cents = int(proceeds_cents)
    if proceeds_cents <= 0:
        return 0
    return max(raw_fee_cents(surface, proceeds_cents), MIN_FEE_CENTS)


def ach_discount_cents(buyer_price_cents: int, fee: Optional[int] = None) -> int:
    discount = int(buyer_price_cents) * ACH_DISCOUNT_BPS // 10_000
    if fee is not None and int(fee) - discount < MIN_FEE_CENTS:
        return 0
    return discount


def pricing(surface: str, proceeds_cents: int) -> dict:
    proceeds_cents = int(proceeds_cents)
    fee = fee_cents(surface, proceeds_cents)
    price = proceeds_cents + fee
    discount = ach_discount_cents(price, fee)
    return {
        "surface": surface,
        "proceeds_cents": proceeds_cents,
        "platform_service_fee_cents": fee,
        "platform_service_fee_bps": rate_bps(surface),
        "platform_service_fee_min_cents": MIN_FEE_CENTS,
        "buyer_price_cents": price,
        "ach_discount_cents": discount,
        "ach_price_cents": price - discount,
        "pricing_version": PRICING_VERSION,
    }


def charge_for_rail(p: dict, rail: str) -> dict:
    """What the buyer pays and what the platform keeps on a rail. The
    discount comes out of the fee only; proceeds are identical on both."""
    if rail not in PAYMENT_RAILS:
        raise ValueError(f"unknown payment rail {rail!r}")
    discount = p["ach_discount_cents"] if rail == RAIL_BANK_TRANSFER else 0
    return {
        "payment_rail": rail,
        "amount_cents": p["buyer_price_cents"] - discount,
        "application_fee_cents": p["platform_service_fee_cents"] - discount,
        "discount_cents": discount,
        "proceeds_cents": p["proceeds_cents"],
    }


def ach_authorisation_text(what: str = "This purchase") -> str:
    """Shown by Stripe Checkout beside the bank-transfer authorisation: the
    settlement wait and the returned-payment fee, disclosed where the buyer
    authorises and not only in the terms (terms 3.2, 3.6)."""
    return (
        f"{what} is complete once your bank transfer settles, usually within "
        f"{ACH_SETTLEMENT_BUSINESS_DAYS} business days. A transfer returned unpaid cancels it "
        f"and carries a ${RETURNED_PAYMENT_FEE_CENTS / 100:.2f} returned-payment fee."
    )


def payment_options(bank_transfer_available: bool) -> dict:
    rails = [{"rail": RAIL_CARD, "label": "Card", "discount_bps": 0}]
    if bank_transfer_available:
        rails.append({
            "rail": RAIL_BANK_TRANSFER,
            "label": "Bank transfer",
            "discount_bps": ACH_DISCOUNT_BPS,
            "settlement_business_days": ACH_SETTLEMENT_BUSINESS_DAYS,
            "returned_payment_fee_cents": RETURNED_PAYMENT_FEE_CENTS,
        })
    return {"rails": rails}
