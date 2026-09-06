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

Commission rate (D1, founder-adopted): the EquineSync Provider Payments
and Platform Fee Policy's "Applies To" section explicitly names trainers
alongside veterinarians, farriers, and other service providers -- a
trainer selling a package is the same commissioned business the policy
governs, not a separate one. So this module no longer keeps its own
independent TRAINER_PACKAGE_PLATFORM_FEE_BPS rate; call sites
(routes/trainer_billing_packages.py) import and call
`core.provider_payments.platform_fee_cents()` directly, passing the
trainer's own tier/override just like a provider invoice would. There is
no `platform_fee_cents()` in this module anymore -- this is a deliberate
removal, not an oversight, so a stale duplicate can't drift out of sync
with the policy's actual math.

Still deliberately NOT decided here (flagged, not guessed at): a
payout-cadence override, and guardian-consent gating for a minor rider's
package purchase -- this codebase already has that exact pattern for barn
invoicing (routes/billing.py's `_enforce_payment_guard`), but wiring it in
here is left for a future slice rather than guessed at under this one.
"""
from __future__ import annotations

from typing import Any

PACKAGE_PURCHASE_STATUSES = {"pending", "active", "depleted", "void"}


def _money(x: Any) -> float:
    return round(float(x) + 0.0, 2)


def total_cents(price_dollars: float) -> int:
    return int(round(float(price_dollars) * 100))
