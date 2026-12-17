"""core/platform_assist.py — the EquineSync admin surface (FD-2026-09-09-31).

Founder decision FD-2026-09-09-31 (docs/FOUNDER_DECISIONS_2026-09-09.md,
10 Sep 2026): the EquineSync admin surface exists so EquineSync employees
and the founder can manage the platform, assist clients and other users,
gain detailed insight into each feature's function and usability, and
resolve users' issues, with the backend access needed to reach any account
and any information on the platform. "Admin" means an EquineSync employee
(a platform role); "Barn Admin" means a client facility administrator; the
two are named distinctly everywhere.

This module is the rule behind ``routes/admin_portal/assist.py``:

* **Audited cross-tenant reads.** Every assist read requires a stated
  reason and writes an ``admin.assist.read.<scope>`` audit entry carrying
  the operator, the reason, the target, and whether the target holds a
  minor's data. Nothing here mutates.
* **Any account, any information.** ``account_view`` returns the whole
  user row (secrets stripped), the memberships, every horse the person
  owns, follows, or may read, the grants they hold and issued, their
  invoices, support tickets, and recent audit trail, across barns.
  ``horse_view`` returns the whole horse ledger with no redaction, its
  owner, custodians, and grants. ``facility_view`` returns the barn, its
  members, horses, subscription posture, and open support.
* **Feature usability insight.** ``feature_usability`` reports, per
  feature module in the RF4 inventory, its classification, the audit
  activity it generated in the window, the denied and failed share, and
  the open support tickets that name it.
* **The naming split.** ``ADMIN_LABEL`` and ``BARN_ADMIN_LABEL`` are the
  two names; ``ROLE_LABELS["admin"]`` in core/constants.py says "Barn
  Admin"; the portal calls itself "EquineSync Admin".

Secrets never cross this layer. Every user read here fetches an explicit
inclusion-only field list (SR-01, FD-2026-09-24-32: secret fields are
excluded at the query, never post-filtered); the lists are checked at import
against the shared ``USER_SECRET_FIELDS``. As defence in depth, ``scrub``
also strips ``SENSITIVE_KEYS``, ``USER_SECRET_FIELDS`` and trusted-device
``hash`` keys from every document, recursively, and redacts Stripe-shaped
identifiers.
"""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException

from core import audit
from core import horse_ledger_grants as hlg
from core import leasee_grants as fd08
from core.helpers import USER_SECRET_FIELDS
from core.rf4_feature_completion_certification import FEATURE_MODULE_CLASSIFICATIONS

DECISION = "FD-2026-09-09-31"

# --- the naming split ------------------------------------------------------------------------

ADMIN_LABEL = "Admin (EquineSync)"
BARN_ADMIN_LABEL = "Barn Admin"
PORTAL_NAME = "EquineSync Admin"
NAMING_RULE = ('"Admin" means an EquineSync employee holding a platform role; "Barn Admin" means a client '
               'facility administrator (the barn-scoped admin role). The two are named distinctly everywhere.')

# Platform roles that may read any account (support work); auditors and
# billing admins keep their own surfaces.
ASSIST_ROLES = ("super_admin", "platform_admin", "support_admin")
FEATURES_ROLES = ("super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor")

REASON_MIN = 5
SEARCH_LIMIT = 25
AUDIT_SAMPLE = 5000

SENSITIVE_KEYS = frozenset({
    "password", "password_hash", "token", "access_token", "refresh_token", "refresh_tokens", "jwt",
    "stripe_secret_key", "stripe_webhook_secret", "client_secret", "api_key", "mfa_secret", "totp_secret",
    "reset_token", "verification_token", "subscription_id",
})
# Defence in depth only: the projections below keep these out of every user
# read. ``hash`` is the per-device digest inside ``mfa_trusted_devices``.
SCRUB_KEYS = SENSITIVE_KEYS | USER_SECRET_FIELDS | {"hash"}
_STRIPE_RE = re.compile(r"\b(?:cus|sub|in|pi|ch|acct|price|prod|seti|pm|cs|evt|txn|tr|po|re)_[A-Za-z0-9]{14,}\b")


def scrub(value: Any) -> Any:
    """Strip secret-bearing keys and Stripe-shaped identifiers, recursively."""
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items() if k not in SCRUB_KEYS}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, str):
        return _STRIPE_RE.sub("[stripe_id_redacted]", value)
    return value


def require_reason(reason: Optional[str]) -> str:
    clean = (reason or "").strip()
    if len(clean) < REASON_MIN:
        raise HTTPException(422, {"code": "assist_reason_required",
                                  "message": "State why you are opening this record; every assist read is audited "
                                             "with its reason."})
    return clean


CASE_REF_MAX = 120
# Control, format (bidi overrides, zero-width) and line/paragraph separators: a
# reference is one visible line, so none of these may appear in it.
_UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})


# The Assist screen sends the reason and the reference in these headers, percent-encoded,
# so they stay out of the URL and so out of access logs (a reason often names a person).
REASON_HEADER = "X-Assist-Reason"
CASE_REF_HEADER = "X-Assist-Case-Ref"


def from_header_or_query(header_value: Optional[str], query_value: Optional[str]) -> Optional[str]:
    """The header (percent-decoded, UTF-8) when sent, else the query parameter."""
    if header_value is None:
        return query_value
    if not header_value.isascii():
        # A browser cannot send this; a raw UTF-8 header would be stored mis-decoded.
        raise HTTPException(422, {"code": "assist_header_invalid",
                                  "message": "The reason or reference header must be percent-encoded UTF-8."})
    try:
        return unquote(header_value, encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        raise HTTPException(422, {"code": "assist_header_invalid",
                                  "message": "The reason or reference header must be percent-encoded UTF-8."})


def clean_case_ref(case_ref: Optional[str]) -> Optional[str]:
    """The optional ticket or incident reference for an assist read (founder 14i,
    9 Nov 2026): recorded when one exists, never required. Blank means none."""
    clean = (case_ref or "").strip()
    if not clean:
        return None
    if len(clean) > CASE_REF_MAX or any(unicodedata.category(ch) in _UNSAFE_CATEGORIES for ch in clean):
        raise HTTPException(422, {"code": "assist_case_ref_invalid",
                                  "message": f"A ticket or incident reference is optional; when given it must be "
                                             f"one line of at most {CASE_REF_MAX} characters."})
    return clean


def _is_minor_data(user: Optional[Dict[str, Any]]) -> bool:
    raw = (user or {}).get("minor_status")
    # A band that isn't text can't be read, so it is unknown, which is minor data (#1587 PR 2).
    status = raw.strip().lower() if isinstance(raw, str) else ("unknown" if raw else "")
    return bool(user) and status not in ("", "adult")


_RESULT_STATUS = {"success": 200, "not_found": 404, "denied": 403}


async def record_access(db, operator: Dict[str, Any], *, scope: str, target_kind: str, target_id: Optional[str],
                        reason: str, request=None, includes_minor_data: bool = False,
                        extra: Optional[Dict[str, Any]] = None, required: bool = False,
                        case_ref: Optional[str] = None, result: str = "success") -> None:
    """Write the ``admin.assist.read.<scope>`` row. With ``required`` (P01-E, D-08: the
    customer-data reads) the store must acknowledge the row first, or
    ``audit.AuditUnavailable`` (503) is raised and the caller returns nothing.
    ``result`` is ``success`` (the view is returned), ``not_found`` (written before the
    404) or ``denied`` (written before a break-glass 403), so whether an id exists is
    never answered without a row."""
    status_code = _RESULT_STATUS[result]
    write = audit.record_required if required else audit.record
    metadata = {"reason": reason, "decision": DECISION, "includes_minor_data": includes_minor_data,
                "operator_platform_role": (operator.get("platform_role") or ""), **(extra or {})}
    if case_ref:
        metadata["case_ref"] = case_ref
    await write(
        action=f"admin.assist.read.{scope}", user=operator, request=request,
        resource_type=target_kind, resource_id=target_id,
        outcome=result, status_code=status_code,
        metadata=metadata,
    )


# --- any account ------------------------------------------------------------------------------

USER_SUMMARY_FIELDS = ("id", "email", "full_name", "role", "role_status", "platform_role", "barn_id",
                       "profile_type", "enrollment_path", "created_at")


# SR-01: each user read below names its fields. A projection that is None or
# {} would fetch the whole row, so every one is built here and checked once.
_FORBIDDEN_USER_FIELDS = (USER_SECRET_FIELDS | SENSITIVE_KEYS) - {"_id"}


def _inclusion(fields: Iterable[str]) -> Dict[str, int]:
    fields = tuple(fields)
    leaked = _FORBIDDEN_USER_FIELDS.intersection(fields)
    if leaked or not fields:
        raise RuntimeError(f"assist projection must list safe fields only: {sorted(leaked)}")
    return {"_id": 0, **{f: 1 for f in fields}}


SUMMARY_PROJECTION = _inclusion(USER_SUMMARY_FIELDS)


def _summary(user: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not user:
        return None
    return {k: user.get(k) for k in USER_SUMMARY_FIELDS}


async def search_accounts(db, q: str) -> List[Dict[str, Any]]:
    needle = (q or "").strip()
    if len(needle) < 2:
        return []
    pattern = {"$regex": re.escape(needle), "$options": "i"}
    rows = await db.users.find({"$or": [{"email": pattern}, {"full_name": pattern}, {"id": needle}]},
                               SUMMARY_PROJECTION).to_list(SEARCH_LIMIT)
    return [_summary(r) for r in rows[:SEARCH_LIMIT]]


def _account_label(user: Dict[str, Any]) -> Optional[str]:
    """Admin (EquineSync) for a platform role; Barn Admin for the facility ``admin`` role; else None."""
    if user.get("platform_role"):
        return ADMIN_LABEL
    if (user.get("role") or "") == "admin":
        return BARN_ADMIN_LABEL
    return None


# The account fields support reads. ``mfa_enabled`` is the boolean only; the
# MFA material itself stays behind USER_SECRET_FIELDS.
ACCOUNT_VIEW_FIELDS = USER_SUMMARY_FIELDS + ("account_status", "email_verified", "workspace", "minor_status",
                                             "mfa_enabled", "last_login_at", "profile")
ACCOUNT_PROJECTION = _inclusion(ACCOUNT_VIEW_FIELDS)

# Barn and subscription documents carry no user secrets, but support needs a
# known shape, not whatever a document happens to hold.
BARN_VIEW_FIELDS = ("id", "name", "facility_type", "disciplines", "address", "timezone", "contact_email",
                    "contact_phone", "status", "disabled_at", "disabled_reason", "reenabled_at", "created_by",
                    "created_at", "updated_at", "source", "account_type", "billing_scope", "owner_user_id",
                    "subscription_status", "subscription_tier_code", "subscription_updated_at", "stripe_customer_id",
                    "stripe_connect_status", "payout_eligibility", "dunning_restricted", "dunning_stage",
                    "demo_seed", "created_by_seed")
BARN_PROJECTION = _inclusion(BARN_VIEW_FIELDS)
# Includes every field subscription_provider() reads (core/store_subscriptions.py).
SUBSCRIPTION_VIEW_FIELDS = ("id", "barn_id", "owner_user_id", "plan_tier_code", "plan_id", "status", "billing_cycle",
                            "amount_cents", "currency", "current_period_start", "current_period_end", "trial_end",
                            "cancel_at_period_end", "canceled_at", "billing_provider", "purchase_platform", "store",
                            "store_product_id", "store_environment", "source_conflict", "stripe_customer_id",
                            "stripe_subscription_id", "stripe_price_id", "apple_original_transaction_id",
                            "apple_product_id", "dunning_stage", "created_at", "updated_at")
SUBSCRIPTION_PROJECTION = _inclusion(SUBSCRIPTION_VIEW_FIELDS)

# --- support tickets: who asked -------------------------------------------------------------------
#
# ADM-004 / P01-B (APG-00 finding S5, E-07-6). The one live intake path, ``POST /api/support/tickets``
# (routes/support.py, the pilot support form), stores the requester as ``submitter_user_id``; the admin
# support roster and detail read that same field. The account view used to join on three names that
# no writer sets, so a person's tickets never appeared on their account. Older rows may still carry one
# of the legacy names below; they are read here, never written. When a row carries more than one of
# these fields the canonical one decides: a ticket belongs to exactly one requester.
TICKET_REQUESTER_FIELD = "submitter_user_id"
TICKET_REQUESTER_LEGACY_FIELDS = ("user_id", "created_by_user_id", "requester_user_id")
TICKET_REQUESTER_FIELDS = (TICKET_REQUESTER_FIELD,) + TICKET_REQUESTER_LEGACY_FIELDS
TICKET_LIMIT = 200


def ticket_requester_id(ticket: Dict[str, Any]) -> Optional[str]:
    """The user id a ticket belongs to: the canonical field, else the first legacy field that is set."""
    for field in TICKET_REQUESTER_FIELDS:
        value = (ticket or {}).get(field)
        if value:
            return str(value)
    return None


async def tickets_for_user(db, user_id: str) -> List[Dict[str, Any]]:
    """Every support ticket this person asked for, each once, whichever intake path wrote it.

    The query matches any requester field. The cursor is scanned and a row kept only if
    ``ticket_requester_id`` resolves to this person, so a row whose canonical field names someone
    else is not theirs even if a legacy field says otherwise. The scan stops once TICKET_LIMIT
    eligible tickets are collected or the cursor is exhausted: rows that belong to someone else
    never consume the limit (Codex R-413-01)."""
    out: List[Dict[str, Any]] = []
    async for row in db.support_tickets.find({"$or": [{f: user_id} for f in TICKET_REQUESTER_FIELDS]},
                                             {"_id": 0}):
        if ticket_requester_id(row) == user_id:
            out.append(row)
            if len(out) >= TICKET_LIMIT:
                break
    return out


async def account_view(db, user_id: str) -> Optional[Dict[str, Any]]:
    user = await db.users.find_one({"id": user_id}, ACCOUNT_PROJECTION)
    if not user:
        return None
    memberships = await db.account_memberships.find({"user_id": user_id}, {"_id": 0}).to_list(100)
    owner_clauses = [{f: user_id} for f in fd08.OWNER_FIELDS + fd08.OWNER_LIST_FIELDS]
    horses_owned = await db.horses.find({"$or": owner_clauses}, {"_id": 0}).to_list(500)
    horses_followed = await db.horses.find(
        {"$or": [{fd08.HORSE_FIELD: user_id}, {hlg.HORSE_FIELD: user_id}, {"trainer_id": user_id},
                 {"guardian_user_ids": user_id}, {"rider_user_ids": user_id}]}, {"_id": 0}).to_list(500)
    grants_held = await db[hlg.COLLECTION].find({"grantee_user_id": user_id}, {"_id": 0}).to_list(500)
    grants_issued = await db[hlg.COLLECTION].find({"granted_by_user_id": user_id}, {"_id": 0}).to_list(500)
    invoices = await db.provider_invoices.find(
        {"$or": [{"provider_user_id": user_id}, {"owner_user_id": user_id}, {"billed_user_id": user_id}]},
        {"_id": 0}).to_list(500)
    tickets = await tickets_for_user(db, user_id)
    removals = await db[hlg.REMOVAL_COLLECTION].find(
        {"$or": [{"target_user_id": user_id}, {"initiated_by_user_id": user_id}, {"owner_user_id": user_id}]},
        {"_id": 0}).to_list(200)
    # The portal's served reads are left out, inside the query, so that views of this account
    # in the portal do not fill the fifty. Assist's own read rows stay: who opened this account
    # through Assist is this view's own record.
    recent_audit = await db.audit_log.find(
        {"$and": [{"$or": [{"actor_user_id": user_id}, {"resource_id": user_id}]},
                  audit.not_a_served_read(keep_assist_reads=True)]},
        {"_id": 0}).sort("ts", -1).to_list(50)
    notifications = await db.notifications.count_documents({"user_id": user_id})
    barn = await db.barns.find_one({"id": user.get("barn_id")}, BARN_PROJECTION) if user.get("barn_id") else None
    return scrub({
        "decision": DECISION,
        "user": user,
        "barn": barn,
        "memberships": memberships,
        "horses": {"owned": horses_owned, "followed": [h for h in horses_followed
                                                       if h.get("id") not in {o.get("id") for o in horses_owned}]},
        "grants": {"held": grants_held, "issued": grants_issued},
        "custodian_removals": removals,
        "invoices": invoices,
        "support_tickets": tickets,
        "notifications_count": notifications,
        "recent_audit": recent_audit,
        "includes_minor_data": _is_minor_data(user),
        "label": _account_label(user),
    })


# --- any horse ---------------------------------------------------------------------------------

async def horse_view(db, horse_id: str) -> Optional[Dict[str, Any]]:
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
    if not horse:
        return None
    # The whole ledger, no redaction: the granted-view composer with an
    # empty redaction list and every barn's rows (support sees what each barn
    # holds, including an old barn's originals after a move or a sale).
    ledger = await hlg.compose_granted_view(db, horse, {"id": None, "category": "equinesync_admin", "redactions": []},
                                            every_barn=True)
    owner = await hlg.horse_owner_user(db, horse)
    trainer = (await db.users.find_one({"id": horse.get("trainer_id")}, SUMMARY_PROJECTION)
               if horse.get("trainer_id") else None)
    barn = await db.barns.find_one({"id": horse.get("barn_id")}, BARN_PROJECTION) if horse.get("barn_id") else None
    grants = await db[hlg.COLLECTION].find({"horse_id": horse_id}, {"_id": 0}).to_list(500)
    removals = await db[hlg.REMOVAL_COLLECTION].find({"horse_id": horse_id}, {"_id": 0}).to_list(200)
    from core import service_request_fence
    requests_ = await db.service_requests.find({"horse_id": horse_id}, {"_id": 0}).to_list(200)
    owner_minor = _is_minor_data(owner)
    return scrub({
        "decision": DECISION,
        "horse": horse,
        "barn": barn,
        "owner": _summary(owner),
        "trainer": _summary(trainer),
        "ledger": {k: v for k, v in ledger.items() if k not in ("grant_id", "category", "view", "preview",
                                                                "redactions_applied", "redacted_fields",
                                                                "material_records_notice", "decision")},
        "grants": grants,
        "custodian_removals": removals,
        "service_requests": [service_request_fence.shown(row) for row in requests_],
        "includes_minor_data": owner_minor,
    })


# --- any facility ---------------------------------------------------------------------------------

MEMBER_FIELDS = USER_SUMMARY_FIELDS + ("minor_status", "last_login_at")
MEMBER_PROJECTION = _inclusion(MEMBER_FIELDS)


async def facility_view(db, barn_id: str) -> Optional[Dict[str, Any]]:
    barn = await db.barns.find_one({"id": barn_id}, BARN_PROJECTION)
    if not barn:
        return None
    members = await db.users.find({"barn_id": barn_id}, MEMBER_PROJECTION).to_list(2000)
    horses = await db.horses.find({"barn_id": barn_id}, {"_id": 0}).to_list(2000)
    tickets = await db.support_tickets.find({"barn_id": barn_id}, {"_id": 0}).to_list(500)
    open_tickets = [t for t in tickets if (t.get("status") or "") not in ("resolved", "closed")]
    subscription = (await db.subscriptions.find_one({"barn_id": barn_id}, SUBSCRIPTION_PROJECTION)
                    if hasattr(db, "subscriptions") else None)
    # FD-2026-09-11-03: the source that sold the subscription, so support
    # sends a store-bought subscription's cancellation or refund to the store.
    subscription_source = None
    if subscription:
        from core.store_subscriptions import is_store_subscription, manage_through_for, subscription_provider
        subscription_source = {
            "billing_provider": subscription_provider(subscription),
            "purchase_platform": subscription.get("purchase_platform"),
            "store": subscription.get("store"),
            "store_environment": subscription.get("store_environment"),
            "manage_through": manage_through_for(subscription),
            "store_managed": is_store_subscription(subscription),
            "status": subscription.get("status"),
            "plan_tier_code": subscription.get("plan_tier_code"),
        }
    return scrub({
        "decision": DECISION,
        "facility": barn,
        "barn_admins": [{k: m.get(k) for k in MEMBER_FIELDS} for m in members if (m.get("role") or "") == "admin"],
        "members": [{k: m.get(k) for k in MEMBER_FIELDS} for m in members],
        "member_count": len(members),
        "horses": [{"id": h.get("id"), "name": h.get("name"), "status": h.get("status"),
                    "primary_owner_id": h.get("primary_owner_id") or h.get("owner_id")} for h in horses],
        "horse_count": len(horses),
        "subscription": subscription,
        "subscription_source": subscription_source,
        "support_tickets_open": open_tickets,
        "includes_minor_data": any(_is_minor_data(m) for m in members),
        "barn_admin_label": BARN_ADMIN_LABEL,
    })


# --- feature usability -------------------------------------------------------------------------------

# Audit action prefixes that belong to each feature module. The module key
# itself (with underscores) is always included, so a feature that audits
# under its own name needs no entry here.
FEATURE_ACTION_PREFIXES: Dict[str, List[str]] = {
    "payments": ["payment", "provider_invoice", "provider_payout", "billing", "stripe"],
    "recurring-billing": ["recurring_billing", "billing_run", "invoice"],
    "forms-signatures": ["form", "digital_form", "docusign", "signature"],
    "group-messaging": ["message", "messaging", "conversation"],
    "health-documents": ["document", "provider_document", "health_document"],
    "document-scans": ["document_scan", "scan"],
    "medication-logs": ["medication"],
    "farrier-history": ["farrier"],
    "injury-tracking": ["injury"],
    "health-reminders": ["reminder", "health_reminder"],
    "owner-updates": ["owner_update"],
    "staff-scheduling": ["shift", "schedule", "staff_schedule"],
    "time-clock": ["time_clock", "clock"],
    "staff-tasks": ["task", "staff_task"],
    "supply-inventory": ["inventory", "supply"],
    "training-plans": ["training_plan", "training"],
    "integrations": ["integration", "webhook"],
    "offline-sync": ["offline", "sync"],
    "ai-automation": ["ai", "automation"],
    "emergency-contacts": ["emergency_contact"],
    "emergency-workflows": ["emergency"],
    "handoff-reports": ["handoff"],
    "expenses": ["expense"],
    "equipment": ["equipment"],
    "arena-schedule": ["arena"],
    "pasture-schedule": ["pasture", "turnout"],
    "stall-map": ["stall"],
    "competitions": ["competition"],
    "qr-horse-id": ["qr"],
    "ride-gps": ["ride", "gps"],
    "waitlist": ["waitlist"],
    "weight-trends": ["weight"],
}

FAILURE_OUTCOMES = frozenset({"denied", "error", "failure", "failed"})


def _prefixes_for(feature: str) -> List[str]:
    own = feature.replace("-", "_")
    extra = FEATURE_ACTION_PREFIXES.get(feature, [])
    return list(dict.fromkeys([own] + extra))


def _action_matches(action: str, prefixes: Iterable[str]) -> bool:
    head = (action or "").split(".")[0]
    return head in set(prefixes)


async def feature_usability(db, *, days: int = 30, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Per feature module: what it is (RF4 classification), how much audited
    activity it produced in the window, how much of that was refused or
    failed, and the open support tickets that name it."""
    current = now or datetime.now(timezone.utc)
    since = (current - timedelta(days=max(1, min(days, 365)))).isoformat()
    rows = await db.audit_log.find({}, {"_id": 0, "action": 1, "ts": 1, "outcome": 1}).sort("ts", -1).to_list(AUDIT_SAMPLE)
    rows = [r for r in rows if (r.get("ts") or "") >= since]
    tickets = await db.support_tickets.find({}, {"_id": 0, "status": 1, "category": 1, "feature": 1, "title": 1,
                                                 "subject": 1}).to_list(2000)
    open_tickets = [t for t in tickets if (t.get("status") or "") not in ("resolved", "closed")]
    features = []
    for key, classification in FEATURE_MODULE_CLASSIFICATIONS.items():
        prefixes = _prefixes_for(key)
        hits = [r for r in rows if _action_matches(r.get("action") or "", prefixes)]
        failures = [r for r in hits if (r.get("outcome") or "").lower() in FAILURE_OUTCOMES]
        names = {key, key.replace("-", "_"), key.replace("-", " ")}
        ticket_hits = [t for t in open_tickets
                       if any((t.get(f) or "").lower() in names or key in (t.get(f) or "").lower()
                              for f in ("category", "feature", "title", "subject"))]
        features.append({
            "feature": key,
            "classification": classification,
            "audit_action_prefixes": prefixes,
            "activity": len(hits),
            "failures": len(failures),
            "failure_share": round(len(failures) / len(hits), 3) if hits else 0.0,
            "open_support_tickets": len(ticket_hits),
            "signal": ("no_activity" if not hits else
                       "failing" if hits and len(failures) / len(hits) >= 0.25 else
                       "support_load" if ticket_hits else "healthy"),
        })
    features.sort(key=lambda f: (-f["failures"], -f["open_support_tickets"], -f["activity"], f["feature"]))
    return {
        "decision": DECISION,
        "window_days": days,
        "since": since,
        "audit_rows_considered": len(rows),
        "audit_sample_cap": AUDIT_SAMPLE,
        "features": features,
    }


def naming() -> Dict[str, Any]:
    return {"decision": DECISION, "admin_label": ADMIN_LABEL, "barn_admin_label": BARN_ADMIN_LABEL,
            "portal_name": PORTAL_NAME, "rule": NAMING_RULE,
            "platform_roles": list(FEATURES_ROLES), "facility_admin_role": "admin"}
