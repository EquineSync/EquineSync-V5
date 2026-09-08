"""Barn-collected invoice platform fee (founder decision, 8 Sep 2026).

A barn collecting board, lesson, or care invoices from its own owners
through the barn's Stripe Connect account pays EquineSync a dedicated
platform fee on each invoice that actually collects:

    0.75% of the invoice amount, capped at $25.00 per paid invoice.

This is deliberately NOT the provider/trainer fee schedule in
`core/provider_payments.py`. Providers collect as outside service
businesses using the marketplace rails; a barn collects from its own
clients as part of core facility operations. The two fees have different
rates, different caps, different admin controls, and share no code path,
so a change to one can never leak into the other (a source test pins that
this module does not import the provider schedule).

Policy, as decided:
  * charged only when payment is successfully collected -- never on a
    draft, void, unpaid, failed, credit, or internal adjustment. Checkout
    only exists for open/overdue invoices, and the fee is recorded as
    "pending_collection" until the webhook confirms the payment;
  * refunded proportionally on a partial refund and in full on a full
    refund (Stripe does the money movement via `refund_application_fee`;
    routes/billing.py records the reversal on the invoice);
  * visible before checkout (the fee-preview endpoint) and on the invoice
    record afterwards;
  * per-barn override (a negotiated rate/cap) and per-barn waiver, each
    with an effective date, an audited history, and a reason -- the
    platform-billing admin surface in routes/admin_billing_actions.py;
  * a test-mode (non-live Stripe key) collection is still passed to Stripe
    as an application fee so the path is exercised end to end, but it is
    recorded with `platform_fee_is_live: false` and must never be counted
    as revenue.

Configuration (platform default; a per-barn policy takes precedence):
    BARN_COLLECTED_INVOICE_PLATFORM_FEE_BPS        default 75
    BARN_COLLECTED_INVOICE_PLATFORM_FEE_CAP_CENTS  default 2500
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import HTTPException

DEFAULT_BPS = 75
DEFAULT_CAP_CENTS = 2500
ENV_BPS = "BARN_COLLECTED_INVOICE_PLATFORM_FEE_BPS"
ENV_CAP_CENTS = "BARN_COLLECTED_INVOICE_PLATFORM_FEE_CAP_CENTS"

# A negotiated barn rate may never exceed the ordinary marketplace ceiling;
# the whole point of the barn fee is to be lower and predictable.
MAX_OVERRIDE_BPS = 200

MODE_DEFAULT = "default"
MODE_OVERRIDE = "override"
MODE_WAIVED = "waived"
MODES = (MODE_DEFAULT, MODE_OVERRIDE, MODE_WAIVED)

# Fields on the `barns` document.
POLICY_FIELD = "platform_fee_policy"
HISTORY_FIELD = "platform_fee_policy_history"

# Values of `platform_fee_status` on an invoice.
FEE_STATUS_PENDING = "pending_collection"
FEE_STATUS_COLLECTED = "collected"
FEE_STATUS_PARTIALLY_REFUNDED = "partially_refunded"
FEE_STATUS_REFUNDED = "refunded"


def _env_int(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(0, value)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(value: Any) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def default_policy() -> Dict[str, Any]:
    """The platform-wide policy from configuration (or the built-in policy)."""
    return {
        "mode": MODE_DEFAULT,
        "bps": _env_int(ENV_BPS, DEFAULT_BPS),
        "cap_cents": _env_int(ENV_CAP_CENTS, DEFAULT_CAP_CENTS),
    }


def calculate_barn_platform_fee(amount_cents: int, bps: Optional[int] = None,
                                cap_cents: Optional[int] = None) -> int:
    """min(round(amount * bps / 10_000), cap), in integer cents.

    Rounds half up so the same invoice always yields the same fee. A
    non-positive amount or rate is a zero fee; a cap of None means uncapped
    (only the waiver uses a zero cap, and then the rate is zero anyway).
    """
    amount = int(amount_cents or 0)
    if bps is None or cap_cents is None:
        base = default_policy()
        bps = base["bps"] if bps is None else bps
        cap_cents = base["cap_cents"] if cap_cents is None else cap_cents
    rate = int(bps or 0)
    if amount <= 0 or rate <= 0:
        return 0
    fee = (amount * rate + 5_000) // 10_000
    if cap_cents is not None:
        fee = min(fee, max(0, int(cap_cents)))
    return fee


def resolve_barn_fee_policy(barn: Optional[Dict[str, Any]], now: Optional[datetime] = None) -> Dict[str, Any]:
    """The policy in force for one barn right now.

    A stored override or waiver applies from its `effective_from`; before
    that moment the platform default applies and the stored policy is
    reported under `pending` so the admin view can show what is scheduled.
    """
    moment = now or _now()
    base = default_policy()
    resolved: Dict[str, Any] = {
        **base,
        "source": "platform_default",
        "effective_from": None,
        "reason": None,
        "pending": None,
    }
    stored = (barn or {}).get(POLICY_FIELD) or {}
    mode = stored.get("mode")
    if mode not in (MODE_OVERRIDE, MODE_WAIVED):
        return resolved
    effective_from = _parse_iso(stored.get("effective_from"))
    if effective_from is not None and effective_from > moment:
        resolved["pending"] = dict(stored)
        return resolved
    if mode == MODE_WAIVED:
        resolved.update({
            "mode": MODE_WAIVED, "bps": 0, "cap_cents": 0, "source": "barn_waiver",
        })
    else:
        cap = stored.get("cap_cents")
        resolved.update({
            "mode": MODE_OVERRIDE,
            "bps": max(0, int(stored.get("bps") or 0)),
            "cap_cents": base["cap_cents"] if cap is None else max(0, int(cap)),
            "source": "barn_override",
        })
    resolved["effective_from"] = stored.get("effective_from")
    resolved["reason"] = stored.get("reason")
    return resolved


def fee_preview(amount_cents: int, policy: Dict[str, Any]) -> Dict[str, Any]:
    """What the owner sees before checkout and the admin sees in a preview."""
    amount = max(0, int(amount_cents or 0))
    bps = int(policy.get("bps") or 0)
    cap = policy.get("cap_cents")
    uncapped = (amount * bps + 5_000) // 10_000 if amount > 0 and bps > 0 else 0
    fee = calculate_barn_platform_fee(amount, bps, cap)
    return {
        "amount_cents": amount,
        "fee_cents": fee,
        "net_to_barn_cents": amount - fee,
        "bps": bps,
        "cap_cents": cap,
        "capped": bool(cap is not None and uncapped > fee),
        "mode": policy.get("mode"),
        "source": policy.get("source"),
    }


def normalize_barn_fee_policy_assignment(mode: Any, bps: Any, cap_cents: Any,
                                         effective_from: Any) -> Dict[str, Any]:
    """Validate an admin assignment; raise 422 on anything the policy forbids.

    Returns the document to store under `platform_fee_policy` (without the
    audit fields the route adds).
    """
    mode_value = (str(mode or "")).strip().lower()
    if mode_value not in MODES:
        raise HTTPException(422, f"mode must be one of {', '.join(MODES)}")
    if mode_value == MODE_OVERRIDE:
        if bps is None:
            raise HTTPException(422, "An override requires bps (basis points).")
        rate = int(bps)
        if rate < 0 or rate > MAX_OVERRIDE_BPS:
            raise HTTPException(
                422, f"A negotiated barn rate must be between 0 and {MAX_OVERRIDE_BPS} bps.")
        cap = None if cap_cents is None else int(cap_cents)
        if cap is not None and cap < 0:
            raise HTTPException(422, "cap_cents must be zero or more.")
    else:
        if bps is not None or cap_cents is not None:
            raise HTTPException(
                422, f"bps and cap_cents are only accepted with mode '{MODE_OVERRIDE}'.")
        rate, cap = (0, 0) if mode_value == MODE_WAIVED else (None, None)
    if effective_from is None or (isinstance(effective_from, str) and not effective_from.strip()):
        effective_iso = _now().isoformat()
    else:
        parsed = _parse_iso(effective_from)
        if parsed is None:
            raise HTTPException(422, "effective_from must be an ISO-8601 timestamp.")
        effective_iso = parsed.isoformat()
    return {"mode": mode_value, "bps": rate, "cap_cents": cap, "effective_from": effective_iso}


def proportional_fee_reversal(fee_cents: int, refund_cents: int, total_cents: int,
                              already_reversed_cents: int, is_full: bool) -> int:
    """How much of a collected fee to record as reversed for one refund.

    A full refund reverses whatever has not been reversed yet, so two
    partial refunds that add up to the total always reverse exactly the
    whole fee with no rounding drift. A partial refund reverses the
    proportional share, rounded half up, never more than what remains.
    """
    fee = max(0, int(fee_cents or 0))
    remaining = max(0, fee - max(0, int(already_reversed_cents or 0)))
    if fee <= 0 or remaining <= 0:
        return 0
    if is_full or int(total_cents or 0) <= 0:
        return remaining
    share = (fee * int(refund_cents) + int(total_cents) // 2) // int(total_cents)
    return min(remaining, max(0, share))
