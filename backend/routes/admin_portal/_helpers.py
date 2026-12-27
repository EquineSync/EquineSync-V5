"""routes/admin_portal/_helpers.py — shared Admin Portal helpers.

Admin-7A.2a (physical move, Feb 2026):
  This file now OWNS the implementations of the shared helpers used by
  every Admin Portal surface module. Admin-7A.1 created the boundary
  via a re-export shim; Admin-7A.2a completes the move by physically
  relocating the helper bodies here so the per-surface modules in
  `routes/admin_portal/` (`reports.py`, `integrations.py`,
  `settings.py`, and — in Admin-7A.2b — `dashboard.py`, `users.py`,
  `facilities.py`, `subscriptions.py`, `billing.py`, `audit_logs.py`,
  `support.py`, `alerts.py`) can `from . import _helpers` directly.

  The portal.py monolith now imports these names FROM `_helpers.py`,
  inverting the dependency. The locked helper surface
  (`SECTION_CAPABILITIES`, `_scrub_text`, `_admin_ref` etc.) is
  unchanged byte-for-byte; Admin-7A.1's behaviour-preservation
  invariants therefore continue to hold.

  NOTE: the package path is `routes/admin_portal/`.

Locked invariants (continuing from Admin-6 round-2):
  - `_scrub_text()` is **Stripe-ID redaction ONLY**. Do NOT describe
    it as general secret/token/password scrubbing — that policy lives
    in `_scrub_metadata`'s sensitive-key drop list, which is a
    separate code path.
"""
from __future__ import annotations

import re as _re_module
from typing import Any, Dict, List, Optional

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import HTTPException


# ----------------------------------------------------------------------
# Sidebar capability map (consumed by /admin/portal/me + frontend mirror)
# ----------------------------------------------------------------------
SECTION_CAPABILITIES: Dict[str, List[str]] = {
    "dashboard":     ["super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor"],
    # F-24-1 (25 Sep 2026, founder-accepted): the auditor role reads the Users
    # view and the holders page so attestation reads need not be the
    # super_admin's; it mutates nothing (users.py's actor matrix).
    "users":         ["super_admin", "platform_admin", "support_admin", "read_only_auditor"],
    "platform_roles": ["super_admin", "read_only_auditor"],  # FD-2026-09-20-28 PA-04, amended by F-24-1
    "emergency_access": ["super_admin"],  # FF-42-R006: core.break_glass.OPERATOR_ROLE
    "facilities":    ["super_admin", "platform_admin", "support_admin"],
    "horses":        ["super_admin", "platform_admin", "support_admin"],
    "approvals":     ["super_admin", "platform_admin"],
    # FF-27-R002: provider credential review; core.provider_credentials.QUEUE_ROLES
    # read the queue (this section must stay the same set); DECIDER_ROLES decide (Q24-1).
    "credentials":   ["super_admin", "platform_admin", "support_admin"],
    "subscriptions": ["super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor"],
    "billing":       ["super_admin", "platform_admin", "billing_admin", "read_only_auditor"],
    "permissions":   ["super_admin", "platform_admin"],
    "support":       ["super_admin", "platform_admin", "support_admin"],
    "alerts":        ["super_admin", "platform_admin", "support_admin", "billing_admin"],
    # Admin-7B (locked Feb 2026): Reports readable by all 5 platform
    # roles; CSV export gated tighter (see reports.REPORTS_CSV_ROLES).
    "reports":       ["super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor"],
    # Admin-7B: integrations is read-only operational visibility — NOT
    # a support surface, so support_admin is excluded.
    "integrations":  ["super_admin", "platform_admin", "billing_admin", "read_only_auditor"],
    "settings":      ["super_admin", "platform_admin"],
    "audit_logs":    ["super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor"],
    # FD-2026-09-09-31: the assist console (any account, any horse, any
    # facility, reason-required and audited) is support work; the feature
    # usability view is readable by every platform role.
    "assist":        ["super_admin", "platform_admin", "support_admin"],
    "features":      ["super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor"],
    # FF-01-R008 clause 3: the Monitoring Proof page, home of the SMS and push proofs. The same two roles as the
    # cards' screen gate. The page reads nothing from the server; the guards are the two proof routes in
    # notifications.py (SMS: these two roles plus step-up; push: these two, or a barn's admin or manager).
    "monitoring_proof": ["super_admin", "platform_admin"],
}


def _sections_for(role: str) -> List[str]:
    """Return the list of sidebar section keys the given platform_role can see."""
    return [s for s, allowed in SECTION_CAPABILITIES.items() if role in allowed]


# ----------------------------------------------------------------------
# Activity feed allowlist/exclude — used by dashboard surface.
# ----------------------------------------------------------------------
# Curated activity allowlist (prefixes). Anything that doesn't match one
# of these falls out of the admin feed. Keeps the surface calm; full
# trail is still queryable via the dedicated audit-log surface (Admin-6).
_ACTIVITY_PREFIXES = (
    "admin.",
    "subscription.",
    "user.",
    "auth.login.",
    "billing.event.",
    "permission.denied",      # security signal
)

# Codex round-1 (Admin-2) blocker fix: the activity feed must NOT show
# its own dashboard reads back to itself. Read prefixes for every
# Admin-N surface that adds operator-only reads land here so the
# curated Admin-2 dashboard feed does not self-flood.
#
# Since the feed-refusals follow-up to G1a-2 the feed's query does not
# read this list: it leaves out served reads with
# core/audit.not_a_served_read(), the clause the recent lists use, so a
# refused read stays visible. The list is still returned with the feed as
# `exclude_prefixes`, and every entry must be a read action under that
# clause (tests/test_admin_feed_keeps_refusals.py holds it).
_ACTIVITY_EXCLUDE_PREFIXES = (
    # Base Admin-1/2 reads.
    "admin.portal.read.",
    "admin.portal.me",
    # Admin-5 reads (decision 8a — Subscription + Billing Control Center).
    "admin.portal.read.subscriptions",
    "admin.portal.read.subscription_detail",
    "admin.portal.read.billing_events",
    "admin.portal.read.payments",
    # Admin-6 reads (decision 8a continuation — Audit Logs + Support + Alerts).
    "admin.portal.read.audit_logs",
    "admin.portal.read.audit_log_detail",
    "admin.portal.read.support",
    "admin.portal.read.support_detail",
    "admin.portal.read.alerts",
    # HorseOps-1G reads (platform Care Ledger inspection).
    "admin.portal.read.horses",
    "admin.portal.read.horse_ledger_summary",
    # Admin-7B reads (locked Feb 2026 — Reports / Integrations / Settings).
    "admin.portal.read.reports.usage",
    "admin.portal.read.reports.subscriptions",
    "admin.portal.read.reports.facilities",
    "admin.portal.read.reports.export",
    "admin.portal.read.integrations",
    "admin.portal.read.integration_detail",
    "admin.portal.read.settings",
    # FD-31 assist reads (core/platform_assist.py): audited in full, kept
    # out of the curated feed so support work does not flood it.
    "admin.assist.read.",
    # D-08a access rows (core/audit_route.ACCESS_ACTION): one per fail-closed
    # read, the feed's own read included. They match the "admin." allowlist
    # prefix, so without this line every page view would land in the feed.
    "admin.read.access",
)


# ----------------------------------------------------------------------
# Defensive scrub list — these keys must NEVER appear in an activity
# response, even if they leaked into audit_log metadata.
# ----------------------------------------------------------------------
_METADATA_SCRUB_KEYS = {
    "password", "password_hash", "token", "access_token", "refresh_token",
    "jwt", "stripe_secret_key", "stripe_webhook_secret", "client_secret",
    "api_key",
}


# ----------------------------------------------------------------------
# Stripe-shaped ID redaction.
# ----------------------------------------------------------------------
# Codex round-1 fix:
#   * adds `pi_` (payment_intent) and `ch_` (charge) prefixes
#     (`acct_`, a connected payout account, since its id is in the KYC audit details)
#   * scrubs EMBEDDED Stripe IDs inside longer strings, not just
#     whole-string matches
# Real Stripe IDs are `<prefix>_<14-32 base62 chars>` (no underscores
# inside the body). The 14-char minimum keeps the regex from matching
# legitimate snake_case words like `in_progress`, `branch_alpha`, etc.
_STRIPE_VALUE_PATTERNS = ("sub", "evt", "in", "cus", "price", "pi", "ch", "acct")
_STRIPE_EMBEDDED_RE = _re_module.compile(
    r"\b(?:" + "|".join(_STRIPE_VALUE_PATTERNS) + r")_[A-Za-z0-9]{14,}\b"
)
# Whole-string variant — for the readable "[stripe_id_redacted]"
# marker on a value that is EXACTLY a Stripe id. Allows the historical
# inner-`_` shape some test fixtures used.
_STRIPE_VALUE_RE = _re_module.compile(
    r"^(?:" + "|".join(_STRIPE_VALUE_PATTERNS) + r")_[A-Za-z0-9_]{4,}$"
)
_METADATA_VALUE_MAX_LEN = 256


def _redact_stripe_in_string(s: str) -> str:
    """Replace every Stripe-shaped substring inside `s` with
    `[stripe_id_redacted]`. Used so longer strings carrying an
    embedded Stripe ID (e.g. error messages like "missing sub_xxx")
    don't leak."""
    return _STRIPE_EMBEDDED_RE.sub("[stripe_id_redacted]", s)


def _scrub_metadata(meta: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Strip any sensitive-looking keys from audit metadata before
    surfacing it. Defense-in-depth — these keys should never have been
    logged in the first place. Also redacts Stripe-shaped values
    (exact AND embedded) and truncates long strings."""
    if not isinstance(meta, dict):
        return {}
    out: Dict[str, Any] = {}
    for k, v in meta.items():
        k_low = str(k).lower()
        if k_low in _METADATA_SCRUB_KEYS:
            continue
        if any(s in k_low for s in ("password", "secret", "token",
                                    "signature", "authorization", "cookie",
                                    "api_key")):
            continue
        out[k] = _scrub_metadata_value(v)
    return out


def _scrub_metadata_value(v: Any) -> Any:
    """Recursively scrub a metadata value: redact Stripe-shaped strings
    (both whole-string and embedded), truncate long strings, preserve
    numerics/bools/None, recurse into nested dicts/lists."""
    if isinstance(v, str):
        # Whole-string redaction (kept for backwards readability —
        # operator sees a clean marker rather than a partial match).
        if _STRIPE_VALUE_RE.match(v):
            return "[stripe_id_redacted]"
        # Embedded redaction — catches Stripe IDs nested inside longer
        # strings like "Error: subscription sub_xyz failed".
        v = _redact_stripe_in_string(v)
        if len(v) > _METADATA_VALUE_MAX_LEN:
            return v[:_METADATA_VALUE_MAX_LEN] + "…(truncated)"
        return v
    if isinstance(v, dict):
        return _scrub_metadata(v)
    if isinstance(v, list):
        return [_scrub_metadata_value(x) for x in v]
    return v


def _scrub_text(s: Optional[str]) -> Optional[str]:
    """Boundary scrub for free-text fields destined for the API
    surface. **Stripe-ID redaction ONLY** — replaces embedded
    Stripe-shaped substrings with `[stripe_id_redacted]`. Does NOT
    drop general secrets, tokens, or passwords (that policy lives in
    `_scrub_metadata`'s sensitive-key drop list). Callers handle
    length policy."""
    if not isinstance(s, str):
        return s
    return _redact_stripe_in_string(s)


# ----------------------------------------------------------------------
# Opaque admin_ref system (Admin-5 onward).
#
# Per locked decision 4a, Admin-5+ surfaces only opaque local refs —
# raw Stripe-shaped IDs (`sub_…`, `evt_…`, `in_…`, `cus_…`, `price_…`)
# NEVER cross the API boundary, even when they happen to BE the local
# entity id.
# ----------------------------------------------------------------------
def _admin_ref(prefix: str, mongo_id) -> str:
    """Return an opaque, API-safe identifier derived from Mongo `_id`.
    Never Stripe-shaped. Example: `as_507f1f77bcf86cd799439011`."""
    return f"{prefix}_{str(mongo_id)}"


def _resolve_admin_ref(prefix: str, ref: str) -> ObjectId:
    """Parse a `<prefix>_<hex24>` admin_ref back to its Mongo ObjectId.
    Any malformed input → 404 (we never reveal which prefix was used).

    A record has one reference: only the exact text `_admin_ref` gives for the id resolves.
    `ObjectId` accepts upper-case hex, so `as_507F…` would otherwise open the same record as
    `as_507f…` and be stored under a second spelling wherever the reference is recorded (an
    access row's resource, G1a), where a search by reference would miss it."""
    expected = f"{prefix}_"
    if not ref or not ref.startswith(expected):
        raise HTTPException(404, "Not found.")
    try:
        oid = ObjectId(ref[len(expected):])
    except (InvalidId, TypeError, ValueError):
        raise HTTPException(404, "Not found.")
    if ref != _admin_ref(prefix, oid):
        raise HTTPException(404, "Not found.")
    return oid


def _attach_admin_ref(prefix: str, row: Dict[str, Any]) -> Dict[str, Any]:
    """Mint `admin_ref` from `_id`; drop both `_id` and raw `id` from
    the outbound payload. Mutates and returns the row."""
    if not isinstance(row, dict):
        return row
    mid = row.pop("_id", None)
    row.pop("id", None)
    if mid is not None:
        row["admin_ref"] = _admin_ref(prefix, mid)
    return row


def _strip_keys(doc: Optional[Dict[str, Any]], keys) -> Optional[Dict[str, Any]]:
    if not isinstance(doc, dict):
        return doc
    return {k: v for k, v in doc.items() if k not in keys}


# ----------------------------------------------------------------------
# Phase Admin-4b — facility mutation surface constants.
#
# Locked founder decisions (Feb 2026):
#   - Mutable whitelist: name, address, phone, contact_email, timezone,
#     notes. Everything else is rejected with 422.
#   - Disable reason is an enum CATEGORY + optional short details.
#     Audit metadata stores ONLY the category + `reason_provided` bool;
#     the free-text details never enter `audit_log`.
#   - Soft-disable only. No hard deletes are introduced.
#   - `super_admin` + `platform_admin` can edit/disable/reenable.
#     `support_admin` keeps read-only access. `billing_admin` and
#     `read_only_auditor` have no facility surface access (already
#     enforced by SECTION_CAPABILITIES['facilities']).
# ----------------------------------------------------------------------
_FACILITY_MUTABLE_FIELDS = (
    "name", "address", "phone", "contact_email", "timezone", "notes",
)

_FACILITY_NEVER_EDITABLE = frozenset({
    "id", "_id", "created_at", "updated_at", "barn_id", "status",
    "disabled_at", "disabled_by", "disabled_reason", "disabled_reason_details",
    "reenabled_at", "reenabled_by",
    "subscription_id", "subscription_tier_code",
    "subscription_entitlements", "subscription_updated_at",
    "stripe_customer_id",
    "demo_seed_key", "created_by_seed", "demo_seed",
})

_FACILITY_DISABLE_REASON_CATEGORIES = frozenset({
    "billing_dispute",
    "customer_request",
    "abuse",
    "security",
    "other",
})

# Roles permitted to mutate facility profile / soft-disable / reenable.
_FACILITY_WRITER_ROLES = frozenset({"super_admin", "platform_admin"})

# Length caps for whitelisted free-text fields.
_FACILITY_FIELD_LIMITS = {
    "name":          (1, 120),    # required non-empty
    "address":       (0, 300),
    "phone":         (0, 32),
    "contact_email": (0, 254),    # RFC max
    "timezone":      (1, 64),     # required non-empty if provided
    "notes":         (0, 2000),
}

_FACILITY_DISABLE_DETAILS_MAX_LEN = 200


__all__ = [
    "SECTION_CAPABILITIES", "_sections_for",
    "_ACTIVITY_PREFIXES", "_ACTIVITY_EXCLUDE_PREFIXES",
    "_METADATA_SCRUB_KEYS", "_STRIPE_VALUE_PATTERNS",
    "_STRIPE_EMBEDDED_RE", "_STRIPE_VALUE_RE", "_METADATA_VALUE_MAX_LEN",
    "_redact_stripe_in_string", "_scrub_metadata", "_scrub_metadata_value",
    "_scrub_text",
    "_admin_ref", "_resolve_admin_ref", "_attach_admin_ref",
    "_strip_keys",
    # Phase Admin-4b additions.
    "_FACILITY_MUTABLE_FIELDS",
    "_FACILITY_NEVER_EDITABLE",
    "_FACILITY_DISABLE_REASON_CATEGORIES",
    "_FACILITY_WRITER_ROLES",
    "_FACILITY_FIELD_LIMITS",
    "_FACILITY_DISABLE_DETAILS_MAX_LEN",
]
