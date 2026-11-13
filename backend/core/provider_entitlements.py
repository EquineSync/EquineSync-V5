"""Service Provider Premium entitlements (founder decision, 8 Sep 2026).

Premium is a real provider business tier. The founder approved these
capabilities for it:

    visit notes, client notes, advanced reporting, premium provider
    workspace features, provider-specific document uploads (where document
    storage and access controls are verified), provider messaging (only
    where messaging permissions, notification rules, and safeguarding
    boundaries are verified).

with one launch constraint that this module enforces structurally:

    Any Premium capability without route-level entitlement enforcement,
    UI gating, audit coverage, and QA evidence must remain disabled until
    verified.

So a capability is only ever GRANTED here when it is in VERIFIED_CAPABILITIES,
the list of capabilities that actually have a route gate, a UI gate, audit
coverage, and tests. Everything else the catalog marks Premium-only is
reported as "disabled_pending_verification" for every plan, Premium included,
until the work that verifies it lands and adds it to that list.

What decides whether a provider is on Premium
---------------------------------------------
Subscription truth for a Stripe-purchased plan lives in the `subscriptions`
collection (routes/subscriptions_webhook_handlers.py writes it), keyed by the
billing workspace with `owner_user_id` = the buyer. A manual or legacy
assignment lives on the user row (`subscription_plan_code` /
`membership_tier` + `subscription_status`, written at signup and by the
legacy membership flow). The resolver checks the subscription row first and
falls back to the user row; either grants Premium only while the status is
one that grants paid-plan limits (`core.entitlements.ENTITLEMENT_ACTIVE_STATUSES`:
active, trialing, past_due). A signup that has not completed Checkout
(`pending_payment`) is not Premium.

Access is a separate question. Entitlement never widens what a provider can
see: `core/provider_access.py`'s grants still govern every horse; Premium
only unlocks capabilities on horses the provider already holds a grant for.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import HTTPException, Request

from core import audit
from core.entitlements import (is_entitlement_active_status, is_user_row_status_active, normalize_plan_code,
                               plan_by_code)
from core.provider_access import is_provider_user

PROVIDER_FREE_PLAN = "service_provider_free"
PROVIDER_PREMIUM_PLAN = "service_provider_premium"

# Every capability the founder approved for Premium, keyed by the catalog
# flag that marks it (core/billing_provisioning.py PLAN_CATALOG
# feature_limits), with the surface it maps to today.
PREMIUM_CAPABILITIES: Dict[str, str] = {
    "client_notes": "Provider visit notes and client notes (POST /service-provider/visit-notes)",
    "advanced_reporting": "Provider reporting (POST /service-provider/reports/{family}/export)",
    "document_uploads": "Provider document uploads (routes/provider_documents.py; R2 bucket proof passed 19 Sep 2026, docs/STORAGE_PROOF_RUNBOOK.md)",
    "messaging": "Provider messaging (routes/provider_messaging.py; grant- and ID-scoped, through the shared minor-safety path, in-app delivery)",
    # FD-2026-09-28-38 items 3 to 6: approved for the Provider plan, each
    # disabled_pending_verification until its slice is built and proved.
    "client_invites": "Provider-initiated client access requests: a provider adds a client by email, the owner approves choosing horses (FD-2026-09-28-38 item 3, Phase A, routes/provider_client_requests.py)",
    "care_reminders": "Care schedules per granted horse with reminders to the owner under the provider's name, seven days before and on the day (FD-2026-09-28-38 item 4, routes/provider_care_reminders.py)",
    "recurring_invoices": "Recurring provider invoices on a monthly or weekly template, and payment reminders on unpaid invoices under the provider's name (FD-2026-09-28-38 item 5, routes/service_provider_payments.py)",
    "branded_invoices": "Branded invoices and receipts: business name, tagline, footer and logo on every invoice the provider issues (FD-2026-09-28-38 item 6, core/provider_branding.py)",
}
# FD-2026-09-18-05 (19 Sep 2026): the undefined "workspace features" placeholder
# is removed; a future workspace capability returns as its own G9 row.

# The launch constraint, as code: only capabilities with a route gate, a UI
# gate, audit coverage, and tests may ever be granted. Add a capability here
# in the same PR that adds all four for it.
# document_uploads joined on 19 Sep 2026 after the Gate D bucket proof
# (docs/evidence/storage-proof-20260919T112426Z.json); the app half runs on
# staging with this build before it is promoted (docs/STORAGE_PROOF_RUNBOOK.md).
# messaging joined on 22 Sep 2026 (G1 A8): route gate, UI card, audit and tests in
# routes/provider_messaging.py, core/provider_messaging.py, test_service_provider_messaging.py.
# client_invites verified 29 Sep 2026 (FD-2026-09-28-38 item 3, Phase A): routes/provider_client_requests.py
# gates every provider route; the dashboard reads capabilities.client_invites.
# care_reminders verified 29 Sep 2026 (FD-2026-09-28-38 item 4): routes/provider_care_reminders.py gates
# every provider route; the dashboard reads capabilities.care_reminders.
# recurring_invoices verified 29 Sep 2026 (FD-2026-09-28-38 item 5): routes/service_provider_payments.py gates
# the recurring routes; the invoices page reads capabilities.recurring_invoices.
# branded_invoices verified 29 Sep 2026 (FD-2026-09-28-38 item 6): routes/service_provider_payments.py gates the
# branding routes; the invoices page reads capabilities.branded_invoices.
VERIFIED_CAPABILITIES: frozenset = frozenset({"client_notes", "advanced_reporting", "document_uploads", "messaging", "client_invites", "care_reminders", "recurring_invoices", "branded_invoices"})

STATE_GRANTED = "granted"
STATE_LOCKED = "locked"                       # verified capability, plan does not include it
STATE_DISABLED = "disabled_pending_verification"  # approved for Premium, not yet verified

DENIED_CODE = "premium_required"


def _plan_flags(plan_code: str) -> Dict[str, Any]:
    try:
        return dict(plan_by_code(plan_code).get("feature_limits") or {})
    except Exception:
        return {}


def _premium_from_user_row(user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    plan = normalize_plan_code(user.get("subscription_plan_code") or user.get("membership_tier"))
    if plan != PROVIDER_PREMIUM_PLAN:
        return None
    status = user.get("subscription_status")
    return {"plan_code": plan, "status": status, "active": is_user_row_status_active(status), "source": "user_row"}


async def _premium_from_subscriptions(db, user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Newest Premium subscription row owned by this user, if any."""
    uid = user.get("id")
    if not uid:
        return None
    try:
        rows = await db.subscriptions.find(
            {"owner_user_id": uid, "plan_tier_code": PROVIDER_PREMIUM_PLAN}, {"_id": 0},
        ).to_list(50)
    except Exception:
        return None
    from core.comped_plans import held_rows
    try:
        rows = await held_rows(db, rows)  # a comp counts only while its workspace holds it
    except Exception:
        return None
    if not rows:
        return None
    rows.sort(key=lambda r: str(r.get("updated_at") or r.get("created_at") or ""), reverse=True)
    # An active row anywhere wins over a stale canceled one.
    active_rows = [r for r in rows if is_entitlement_active_status(r.get("status"))]
    chosen = active_rows[0] if active_rows else rows[0]
    return {
        "plan_code": PROVIDER_PREMIUM_PLAN,
        "status": chosen.get("status"),
        "active": bool(active_rows),
        "source": "subscriptions",
        "subscription_id": chosen.get("id"),
    }


async def resolve_provider_entitlements(db, user: Dict[str, Any]) -> Dict[str, Any]:
    """The plan in force for a provider and the state of every Premium capability.

    Returns a no-secret dict safe to return to the provider's own UI:
        plan_code, subscription_status, premium (bool), source,
        capabilities: {flag: granted | locked | disabled_pending_verification},
        verified_capabilities: [...], unverified_capabilities: [...]
    """
    premium: Optional[Dict[str, Any]] = None
    if is_provider_user(user):
        premium = await _premium_from_subscriptions(db, user)
        if premium is None or not premium["active"]:
            from_row = _premium_from_user_row(user)
            if from_row is not None and (premium is None or from_row["active"]):
                premium = from_row
    is_premium = bool(premium and premium["active"])
    plan_code = PROVIDER_PREMIUM_PLAN if is_premium else PROVIDER_FREE_PLAN
    flags = _plan_flags(plan_code)
    capabilities: Dict[str, str] = {}
    for flag in PREMIUM_CAPABILITIES:
        if flag not in VERIFIED_CAPABILITIES:
            capabilities[flag] = STATE_DISABLED
        elif flags.get(flag) is True:
            capabilities[flag] = STATE_GRANTED
        else:
            capabilities[flag] = STATE_LOCKED
    return {
        "plan_code": plan_code,
        "subscription_status": (premium or {}).get("status") if premium else user.get("subscription_status"),
        "premium": is_premium,
        "source": (premium or {}).get("source") or "free_default",
        "capabilities": capabilities,
        "verified_capabilities": sorted(VERIFIED_CAPABILITIES),
        "unverified_capabilities": sorted(set(PREMIUM_CAPABILITIES) - VERIFIED_CAPABILITIES),
    }


def capability_granted(entitlements: Dict[str, Any], capability: str) -> bool:
    return (entitlements.get("capabilities") or {}).get(capability) == STATE_GRANTED


async def require_provider_capability(db, user: Dict[str, Any], capability: str, *,
                                      request: Optional[Request] = None,
                                      resource_type: Optional[str] = None,
                                      resource_id: Optional[str] = None) -> Dict[str, Any]:
    """Route-level gate. Returns the resolved entitlements when the capability
    is granted; otherwise writes a denied audit entry and raises 403 with a
    stable `premium_required` code the UI can key on.

    An unverified capability is refused for every plan, Premium included --
    that is the founder's launch constraint, not a bug.
    """
    if capability not in PREMIUM_CAPABILITIES:
        raise KeyError(f"unknown provider capability: {capability!r}")
    entitlements = await resolve_provider_entitlements(db, user)
    if capability_granted(entitlements, capability):
        return entitlements
    state = entitlements["capabilities"][capability]
    detail = {
        "code": DENIED_CODE,
        "capability": capability,
        "state": state,
        "plan_code": entitlements["plan_code"],
        "message": (
            f"{PREMIUM_CAPABILITIES[capability].split(' (')[0]} is not yet available."
            if state == STATE_DISABLED
            else "This is a Service Provider Premium capability."
        ),
    }
    await audit.record(
        action="provider.capability_denied",
        user=user,
        request=request,
        resource_type=resource_type or "provider_capability",
        resource_id=resource_id or capability,
        outcome="denied",
        status_code=403,
        metadata={"capability": capability, "state": state, "plan_code": entitlements["plan_code"],
                  "source": entitlements["source"]},
    )
    raise HTTPException(403, detail)
