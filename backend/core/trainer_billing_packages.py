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

Deliberately NOT decided here (flagged, not guessed at): a founder-set
commission rate (defaults to 0% via TRAINER_PACKAGE_PLATFORM_FEE_BPS, kept
independently configurable from the provider-payments rate since the two
businesses may warrant different take rates), a payout-cadence override,
and guardian-consent gating for a minor rider's package purchase — this
codebase already has that exact pattern for barn invoicing
(routes/billing.py's `_enforce_payment_guard`), but wiring it in here is
left for the next slice rather than guessed at under this one.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Tuple

from fastapi import HTTPException

PACKAGE_PURCHASE_STATUSES = {"pending", "active", "depleted", "void"}


def _money(x: Any) -> float:
    return round(float(x) + 0.0, 2)


def total_cents(price_dollars: float) -> int:
    return int(round(float(price_dollars) * 100))


def platform_fee_cents(purchase_total_cents: int) -> int:
    """Basis-points platform commission on a trainer package purchase, taken
    via Stripe Checkout's `application_fee_amount` on the destination
    charge. Defaults to 0 (the trainer keeps the full amount) until FD-OPS
    sets a rate. Independent of provider payments' own
    PROVIDER_PLATFORM_FEE_BPS -- these are two different businesses and may
    warrant different take rates.
    """
    try:
        bps = int(os.environ.get("TRAINER_PACKAGE_PLATFORM_FEE_BPS") or "0")
    except ValueError:
        bps = 0
    bps = max(0, bps)
    return (purchase_total_cents * bps) // 10_000
