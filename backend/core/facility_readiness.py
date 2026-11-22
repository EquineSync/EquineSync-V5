"""FF-01-R003 (R003-2b): what a barn's operating center says is ready, area by area, each from its own source.

The requirement: "Readiness cards state configured / awaiting review / unavailable, with an as-of time. Operational
readiness is never inferred from setup completeness." AC003: an integration with unknown health "shows Unknown with
its source as-of time and no green-ready claim".

The lead's rulings (22 Nov 2026) decide each area's words:
- Billing reads the barn's Stripe Connect payout eligibility (kyc.effective_status). Configured needs eligible, a live
  key and live barn invoices switched on. Awaiting review is pending_verification only. Every other state is
  unavailable, in its own words.
- Documents reads DocuSign's mode. Only live is configured.
- Permissions has no source: unavailable, "Not tracked yet".
- Horses, staff, owners, schedules and emergency contacts are counts: facts with an as-of time, never configured.
- Any failed or missing source read is unknown, with an as-of time and never green.

Nothing here writes, and nothing reads a payment or Connect write path.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional

CONFIGURED = "configured"
AWAITING_REVIEW = "awaiting_review"
UNAVAILABLE = "unavailable"
UNKNOWN = "unknown"
STATES = (CONFIGURED, AWAITING_REVIEW, UNAVAILABLE, UNKNOWN)

_LIVE_KEY_MODES = {"restricted_live", "secret_live"}


def _iso(value: Any) -> Optional[str]:
    if isinstance(value, datetime):
        return value.isoformat()
    return value if isinstance(value, str) and value else None


def _area(state: str, words: str, source: str, as_of: str) -> Dict[str, Any]:
    return {"state": state, "words": words, "source": source, "as_of": as_of}


async def billing(db, barn_id: str, now: datetime, env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    from core import provider_kyc as kyc
    from core.stripe_client import stripe_key_mode, stripe_live_session_enabled
    read_at = _iso(now)
    try:
        barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "payout_eligibility": 1, "stripe_connect_updated_at": 1})
    except Exception:  # noqa: BLE001 - any failed read is unknown, never ready
        barn = None
    if not barn:
        return _area(UNKNOWN, "Payout status could not be read", "stripe_connect", read_at)
    status = kyc.effective_status(barn.get("payout_eligibility"), now)
    # When Stripe last told us about this account; a barn that never connected has only our own read time.
    as_of = _iso(barn.get("stripe_connect_updated_at")) or read_at
    source = os.environ if env is None else env
    if status == kyc.ELIGIBLE:
        if stripe_key_mode(source.get("STRIPE_API_KEY")) not in _LIVE_KEY_MODES:
            return _area(UNAVAILABLE, "Test mode: no real payments", "stripe_connect", as_of)
        if not stripe_live_session_enabled("barn_invoices", env=source):
            return _area(UNAVAILABLE, "Live barn invoices are off", "stripe_connect", as_of)
        return _area(CONFIGURED, "Payouts are set up", "stripe_connect", as_of)
    if status == kyc.PENDING_VERIFICATION:
        return _area(AWAITING_REVIEW, "Stripe is reviewing the payout details", "stripe_connect", as_of)
    words = {
        kyc.NOT_STARTED: "Payout setup not finished",
        kyc.ONBOARDING: "Payout setup not finished",
        kyc.RESTRICTED: "Stripe needs more information",
        kyc.DISABLED: "Payouts disabled",
        kyc.ADMIN_HOLD: "On hold by EquineSync",   # an active block, not a review that clears by itself
    }.get(status)
    if words is None:
        return _area(UNKNOWN, "Payout status could not be read", "stripe_connect", as_of)
    return _area(UNAVAILABLE, words, "stripe_connect", as_of)


def documents(now: datetime, env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    from core import docusign_envelopes as envelopes
    read_at = _iso(now)
    try:
        mode = envelopes.mode(env)
    except Exception:  # noqa: BLE001 - mode() reads the environment; should it ever fail, it is unknown
        return _area(UNKNOWN, "Signing status could not be read", "docusign", read_at)
    state, words = {
        envelopes.MODE_LIVE: (CONFIGURED, "Signing is live"),
        envelopes.MODE_SANDBOX: (UNAVAILABLE, "Test mode: signatures are not binding"),
        envelopes.MODE_OFF: (UNAVAILABLE, "Not set up"),
        envelopes.MODE_MISCONFIGURED: (UNAVAILABLE, "Set up incorrectly"),
    }.get(mode, (UNKNOWN, "Signing status could not be read"))
    return _area(state, words, "docusign", read_at)


def permissions(now: datetime) -> Dict[str, Any]:
    return _area(UNAVAILABLE, "Not tracked yet", "equinesync", _iso(now))


# Counted areas: facts, never readiness. The same counts setup readiness uses (routes/onboarding.py), so the two agree.
_COUNTED = (
    ("horses", "horses", {}),
    ("owners", "owners", {}),
    ("schedules", "recurring_schedules", {}),
    ("emergency_contacts", "emergency_contacts", {"archived_at": {"$exists": False}}),
)


async def counts(db, barn_id: str, now: datetime) -> Dict[str, Dict[str, Any]]:
    from core.barn_scope import BARN_STAFF_ROLES
    read_at = _iso(now)
    out: Dict[str, Dict[str, Any]] = {}
    queries = [(key, getattr(db, name), {"barn_id": barn_id, **extra}) for key, name, extra in _COUNTED]
    # Staff are the people who accepted a staff invitation (FF-05-R001), as setup readiness counts them.
    queries.append(("staff", db.invites, {"barn_id": barn_id, "status": "accepted", "role": {"$in": sorted(BARN_STAFF_ROLES)}}))
    for key, collection, query in queries:
        try:
            out[key] = {"count": await collection.count_documents(query), "as_of": read_at}
        except Exception:  # noqa: BLE001 - a failed count is unknown, never zero
            out[key] = {"count": None, "state": UNKNOWN, "as_of": read_at}
    return out


async def readiness(db, barn_id: str, *, now: Optional[datetime] = None,
                    env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    return {
        "as_of": _iso(now),
        "areas": {
            "billing": await billing(db, barn_id, now, env),
            "documents": documents(now, env),
            "permissions": permissions(now),
        },
        "counts": await counts(db, barn_id, now),
    }
