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
    """A stored time as ISO 8601, or None when it is not a readable time (never shown as a source's time)."""
    if isinstance(value, datetime):
        return value.isoformat()
    if not isinstance(value, str) or not value:
        return None
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return value


def _area(state: str, words: str, source: str, as_of: str) -> Dict[str, Any]:
    return {"state": state, "words": words, "source": source, "as_of": as_of}


_TEST_KEY_MODES = {"restricted_test", "secret_test"}
_UNREAD = "Payout status could not be read"


async def billing(db, barn_id: str, now: datetime, env: Optional[Mapping[str, str]] = None, *,
                  minor: bool = False) -> Dict[str, Any]:
    read_at = _iso(now)
    if minor:   # FD-2026-10-02-41: a minor sees no billing, whatever the role; the barn's row is not read
        return _area(UNAVAILABLE, "Billing is not available on this account", "platform", read_at)
    try:
        barn = await db.barns.find_one({"id": barn_id}, {
            "_id": 0, "id": 1, "name": 1, "payout_eligibility": 1, "stripe_connect_updated_at": 1,
            "stripe_connect_account_id": 1, "stripe_connect_status": 1})
        if not barn:
            # routes/billing's Connect status reads a missing barns row as not started. A barn not yet moved to
            # the barns collection is still found here; only a barn found nowhere is a missing read.
            from core.tenancy import find_barn_doc
            if await find_barn_doc(db, barn_id, {"id": 1}):
                return _area(UNAVAILABLE, "Payout setup not finished", "platform", read_at)
            return _area(UNKNOWN, _UNREAD, "stripe_connect", read_at)
        return _billing_from(barn, now, read_at, os.environ if env is None else env)
    except Exception:  # noqa: BLE001 - a failed read, or a record we cannot read, is unknown, never ready
        return _area(UNKNOWN, _UNREAD, "stripe_connect", read_at)


def _billing_from(barn: Dict[str, Any], now: datetime, read_at: str, env: Mapping[str, str]) -> Dict[str, Any]:
    from core import provider_kyc as kyc
    from core.provider_payments import CONNECT_STATUS_ACTIVE
    from core.stripe_client import stripe_key_mode, stripe_live_session_enabled
    elig = barn.get("payout_eligibility")
    if elig is not None and not isinstance(elig, dict):
        raise TypeError("payout_eligibility is not a record")
    status = kyc.effective_status(elig, now)
    if status == kyc.ADMIN_HOLD:   # an active block placed by EquineSync, not a review that clears by itself
        # effective_status says ADMIN_HOLD only for a hold record it could read as active (kyc._hold_active).
        hold = elig["admin_hold"]
        return _area(UNAVAILABLE, "On hold by EquineSync", "platform", _iso(hold.get("placed_at")) or read_at)
    # Only a Stripe sync writes stripe_connect_updated_at. Without one, the state is EquineSync's own record (the
    # onboarding link writes a placeholder eligibility, provider_kyc.initial_eligibility), as of this read.
    synced = _iso(barn.get("stripe_connect_updated_at"))
    source, as_of = ("stripe_connect", synced) if synced else ("platform", read_at)
    if status == kyc.ELIGIBLE:
        mode = stripe_key_mode(env.get("STRIPE_API_KEY"))
        # The key and the live switch are this deployment's settings: EquineSync's, as of this read.
        if mode in _TEST_KEY_MODES:
            return _area(UNAVAILABLE, "Test mode: no real payments", "platform", read_at)
        if mode not in _LIVE_KEY_MODES:   # missing, publishable or unrecognised: no payments at all
            return _area(UNAVAILABLE, "Payments are not set up", "platform", read_at)
        if not stripe_live_session_enabled("barn_invoices", env=env):
            return _area(UNAVAILABLE, "Live barn invoices are off", "platform", read_at)
        # Checkout's own gate (routes/billing._barn_collection_policy): never green where checkout would refuse.
        name = barn.get("name")
        if not isinstance(name, str) or not name.strip():
            return _area(UNAVAILABLE, "Payment details need review", "platform", read_at)
        if not barn.get("stripe_connect_account_id") or barn.get("stripe_connect_status") != CONNECT_STATUS_ACTIVE:
            return _area(UNAVAILABLE, "Payout setup not finished", source, as_of)
        if not synced:   # green needs its source's time; no Stripe sync on record means it is not known to be current
            return _area(UNKNOWN, _UNREAD, "platform", read_at)
        return _area(CONFIGURED, "Payouts are set up", source, as_of)
    if status == kyc.PENDING_VERIFICATION:
        return _area(AWAITING_REVIEW, "Stripe is reviewing the payout details", source, as_of)
    words = {
        kyc.NOT_STARTED: "Payout setup not finished",
        kyc.ONBOARDING: "Payout setup not finished",
        kyc.RESTRICTED: "Stripe needs more information",
        kyc.DISABLED: "Payouts disabled",
    }.get(status)
    if words is None:
        return _area(UNKNOWN, _UNREAD, source, as_of)
    return _area(UNAVAILABLE, words, source, as_of)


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
    return _area(UNAVAILABLE, "Not tracked yet", "platform", _iso(now))


# Counted areas: facts, never readiness. Horses, owners and staff are counted as setup readiness counts them
# (routes/onboarding._build_readiness); schedules and emergency contacts as their own screens list them.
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
                    env: Optional[Mapping[str, str]] = None, minor: bool = False) -> Dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    return {
        "as_of": _iso(now),
        "areas": {
            "billing": await billing(db, barn_id, now, env, minor=minor),
            "documents": documents(now, env),
            "permissions": permissions(now),
        },
        "counts": await counts(db, barn_id, now),
    }
