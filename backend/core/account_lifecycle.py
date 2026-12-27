"""Account data-export and deletion ("right to erasure," minimal viable form).

Closes the gap identified in the PIA draft (FD-OPS-038): before this module,
no account deletion, data export, or erasure mechanism existed anywhere in
the product — a user or guardian had no built-in way to request either.

Design constraints, carried over from existing product policy rather than
invented fresh:

* A horse is not the personal data of the human who owned or cared for it.
  Horses, invoices, and audit-log rows are never deleted here. Personal
  identifiers on the deleted account are scrubbed to a tombstone; records
  this platform has a legitimate-interest reason to keep (accounting,
  security audit trail, animal-welfare continuity) are preserved with the
  user reference left as an opaque, already-anonymized id — see the PIA's
  retention recommendation (no per-category retention schedule exists yet;
  this does not invent one, it just stops treating "delete nothing" as the
  default for the one thing that clearly should be actionable today).
* Minor safety. A rider/student account that `core.minor_safety.requires_guardian`
  would flag can never delete itself through the self-service path — mirrors
  the platform's existing guardian-required-workflow pattern (messaging,
  waivers, payments, ...) rather than inventing a new rule for this one
  action. Deletion of a minor's own login must be requested by an active
  guardian or a barn admin via the assisted path.
* Guardian continuity. An account that is the *sole* active guardian for a
  student profile cannot self-delete without another guardian first —
  deleting it would silently strip a minor of required guardian coverage.
* Barn continuity. The sole admin/owner of a barn cannot self-delete — it
  would orphan every other member of that barn with no one able to manage it.
"""
from __future__ import annotations

import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException

from core.minor_safety import (
    GUARDIAN_LINK_ACTIVE,
    MINOR_STATUS_ADULT,
    minor_status_for_student,
    normalize_minor_status,
    requires_guardian,
)
from core.account_memberships import MEMBERSHIP_COLLECTION, MEMBERSHIP_STATUS_ENDED
from core.tenancy import resolve_barn_id
from core.entitlements import normalize_subscription_status
from core.store_subscriptions import STORE_PROVIDERS, manage_through_for, subscription_provider

logger = logging.getLogger(__name__)

BARN_ADMIN_ROLES = {"admin", "barn_owner"}

# What a deleted account is called. It is nobody's name (core/ai_minor_names leaves it out).
DELETED_NAME = "Deleted User"

REASON_MINOR_REQUIRES_GUARDIAN = "minor_requires_guardian_action"
REASON_SOLE_GUARDIAN = "sole_active_guardian"
REASON_SOLE_BARN_ADMIN = "sole_barn_admin"

_TOMBSTONE_DOMAIN = "deleted.equinesync.invalid"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def find_linked_minor_profile(db, user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Best-effort lookup of the minor-safety profile behind a *login* account.

    Neither ``riders`` nor ``student_profiles`` is guaranteed to carry the
    login's user id today, so this matches defensively — an explicit link
    field first, then email — and only trusts what it actually finds. It
    never infers "adult" from an absent record; an absent record simply
    means this path has nothing to flag, and the caller's own default holds.
    """
    uid = user.get("id")
    email = (user.get("email") or "").strip().lower() or None
    if not uid and not email:
        return None

    for collection in ("student_profiles", "riders"):
        clauses: List[Dict[str, Any]] = []
        if uid:
            clauses.append({"linked_user_id": uid})
            clauses.append({"user_id": uid})
        if email:
            clauses.append({"email": email})
        doc = await db[collection].find_one({"$or": clauses}, {"_id": 0})
        if doc and (doc.get("birthdate") or doc.get("minor_status")):
            doc = dict(doc)
            doc["_source_collection"] = collection
            return doc
    return None


async def _is_sole_active_guardian(db, user: Dict[str, Any]) -> bool:
    """The only active guardian of a rider who still needs one. An adult rider's link is kept at 18 now (21 December
    2026, #1672), but an adult needs no guardian, so it never holds up the guardian's own deletion, which still ends
    it. A profile that can't be found counts as needing one."""
    uid = user.get("id")
    if not uid:
        return False
    links = await db.guardian_links.find(
        {"guardian_user_id": uid, "status": GUARDIAN_LINK_ACTIVE}, {"_id": 0}
    ).to_list(1000)
    for link in links:
        student_id = link.get("student_profile_id")
        if not student_id:
            continue
        student = await db.student_profiles.find_one({"id": student_id}, {"_id": 0})
        if student is not None and not requires_guardian(minor_status_for_student(student)):
            continue
        siblings = await db.guardian_links.find(
            {"student_profile_id": student_id, "status": GUARDIAN_LINK_ACTIVE}, {"_id": 0}
        ).to_list(100)
        other_active = [s for s in siblings if s.get("guardian_user_id") != uid]
        if not other_active:
            return True
    return False


async def _is_sole_barn_admin(db, user: Dict[str, Any]) -> bool:
    role = (user.get("role") or "").strip().lower()
    if role not in BARN_ADMIN_ROLES:
        return False
    barn_id = resolve_barn_id(user)
    others = await db.users.find(
        {
            "barn_id": barn_id,
            "role": {"$in": sorted(BARN_ADMIN_ROLES)},
            "id": {"$ne": user.get("id")},
            "account_status": {"$nin": ["deleted", "suspended"]},
        },
        {"_id": 0, "id": 1},
    ).to_list(10)
    return len(others) == 0


async def deletion_gate(db, user: Dict[str, Any]) -> Dict[str, Any]:
    """Return the deletion decision for ``user``'s own account.

    ``{"decision": "allow"}`` or ``{"decision": "block", "reason_code": ..., "message": ...}``.
    Checked in order: minor safeguarding, guardian continuity, barn continuity.
    """
    minor_profile = await find_linked_minor_profile(db, user)
    minor_status = normalize_minor_status(
        minor_status_for_student(minor_profile) if minor_profile else MINOR_STATUS_ADULT
    )
    if requires_guardian(minor_status):
        return {
            "decision": "block",
            "reason_code": REASON_MINOR_REQUIRES_GUARDIAN,
            "message": (
                "This account belongs to a minor. An active guardian or a barn "
                "admin must request this deletion — it cannot be self-served."
            ),
        }
    if await _is_sole_active_guardian(db, user):
        return {
            "decision": "block",
            "reason_code": REASON_SOLE_GUARDIAN,
            "message": (
                "This account is the only active guardian on record for at least "
                "one minor. Add a co-guardian or have a barn admin reassign "
                "guardianship before deleting it."
            ),
        }
    if await _is_sole_barn_admin(db, user):
        return {
            "decision": "block",
            "reason_code": REASON_SOLE_BARN_ADMIN,
            "message": (
                "This account is the only admin/owner on its barn. Transfer "
                "barn ownership or add another admin before deleting it."
            ),
        }
    return {"decision": "allow", "reason_code": "ok", "message": None}


# ---------------------------------------------------------------------------
# Plans that can still charge (lead, 12 Nov 2026: an account is never deleted while it can still be charged;
# founder, 12 Nov 2026: "No refund to be issues for early cancelation, but they will not be billed for the next
# subscription cycle.")
# ---------------------------------------------------------------------------

REASON_SUBSCRIPTION_IN_FORCE = "subscription_in_force"
REASON_FACILITY_PLAN_PAYER = "facility_plan_payer"
REASON_STORE_SUBSCRIPTION_IN_FORCE = "store_subscription_in_force"
REASON_SUBSCRIPTION_CANCEL_FAILED = "subscription_cancel_failed"
REASON_STORE_SUBSCRIPTION_ACK = "store_subscription_acknowledgement_required"
_CHARGING_STATUSES = frozenset({"active", "trialing", "past_due"})


def _parse_iso(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def ends_without_another_charge(sub: Dict[str, Any]) -> bool:
    """Set to end no later than the close of the period already paid for (or the trial), so Stripe bills it no more.
    The webhook stores Stripe's intent as ``cancel_at_period_end`` true, set from either the boolean or a ``cancel_at``
    date (routes/subscriptions_webhook_handlers._cancel_state); a ``cancel_at`` after the current period's end still
    bills the periods before it, so it does not count. A past-due plan never counts: its unpaid invoice is retried."""
    if not sub.get("cancel_at_period_end"):
        return False
    if normalize_subscription_status(sub.get("status")) == "past_due":
        return False
    cancel_at, period_end = _parse_iso(sub.get("cancel_at")), _parse_iso(sub.get("current_period_end"))
    return cancel_at is None or period_end is None or cancel_at <= period_end


def can_still_charge(sub: Dict[str, Any]) -> bool:
    """A Stripe subscription that Stripe will bill again unless it is cancelled."""
    return (subscription_provider(sub) == "stripe" and bool(sub.get("stripe_subscription_id"))
            and normalize_subscription_status(sub.get("status")) in _CHARGING_STATUSES
            and not ends_without_another_charge(sub))


def store_keeps_charging(sub: Dict[str, Any]) -> bool:
    """An App Store or Google Play subscription that renews: only the store can stop it."""
    return (subscription_provider(sub) in STORE_PROVIDERS
            and normalize_subscription_status(sub.get("status")) in _CHARGING_STATUSES
            and not sub.get("cancel_at_period_end"))


def portal_opens_here(user: Dict[str, Any], barn_id: Any) -> bool:
    """Whether the Stripe portal (POST /api/subscriptions/customer-portal), asked with no scope in this request, opens
    this barn's plan. That route opens the barn the person is standing in, and only for that barn's management
    (routes.subscriptions._billing_account), so a barn plan they pay for opens here only when both hold. #1587: the
    Terms hold's screen offers a barn plan's control only then, and otherwise says where to go."""
    from core.barn_scope import is_barn_management
    return bool(barn_id) and barn_id == (user or {}).get("barn_id") and is_barn_management(user)


async def deletion_billing_state(db, user: Dict[str, Any]) -> Dict[str, Any]:
    """The plans this person bought that bear on deleting the account:
    - ``stripe``: card plans on their own personal workspace that can still charge (cancelled at Stripe as part of a
      self-service deletion);
    - ``facility``: a barn's own card plan that they paid for and that can still charge (a facility checkout records
      the buyer as ``owner_user_id``). Deleting the account would leave the barn paying on their card, and cancelling
      it would take the plan from the whole barn, so the deletion is refused until support moves or ends it;
    - ``store``: App Store or Google Play subscriptions that keep renewing (a warning only)."""
    from core.billing_workspace import personal_workspace_id
    user_id = (user or {}).get("id")
    rows = await db.subscriptions.find({"owner_user_id": user_id}, {"_id": 0}).to_list(200) if user_id else []
    personal = personal_workspace_id(user) if user_id else None
    charging = [r for r in rows if can_still_charge(r)]
    stripe_rows = [r for r in charging if r.get("barn_id") == personal]
    facility_rows = [r for r in charging if r.get("barn_id") != personal]
    store_rows = [r for r in rows if store_keeps_charging(r)]
    return {
        "stripe": stripe_rows,
        "facility": facility_rows,
        "store": store_rows,
        # For the route's read of Stripe itself (lead, 12 Nov 2026: decide from Stripe, not the local copy): every
        # Stripe row the person bought, whatever its local status, and their personal workspace.
        "stripe_rows": [r for r in rows if subscription_provider(r) == "stripe" and r.get("stripe_subscription_id")],
        "personal_workspace": personal,
        "summary": {
            "plans_to_cancel": [{"plan_tier_code": r.get("plan_tier_code"), "status": r.get("status"),
                                 "current_period_end": r.get("current_period_end")} for r in stripe_rows],
            "facility_plans": [{"plan_tier_code": r.get("plan_tier_code"), "status": r.get("status"),
                                "portal_opens_here": portal_opens_here(user, r.get("barn_id"))} for r in facility_rows],
            "store_subscriptions": [{"plan_tier_code": r.get("plan_tier_code"), "manage_through": manage_through_for(r)}
                                    for r in store_rows],
        },
    }


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

# Subscription rows this account bought, whichever source sold them (Stripe on
# the web, the App Store or Google Play through RevenueCat; FD-2026-09-11-03).
# The export carries the plan, state, amounts, and periods and never a Stripe
# identifier or a store transaction identifier or its hash (FD-2026-09-11-04).
_SUBSCRIPTION_EXPORT_FIELDS = (
    "plan_tier_code", "status", "purchase_platform", "billing_cycle", "amount_cents", "currency",
    "current_period_start", "current_period_end", "trial_end", "cancel_at_period_end", "canceled_at",
    "store", "store_product_id", "store_environment", "created_at", "updated_at", "last_event_at",
)
_STORE_EVENT_EXPORT_FIELDS = ("event_type", "store", "environment", "event_at", "processing_status", "processed_at")


def subscription_export_row(sub: Dict[str, Any]) -> Dict[str, Any]:
    row = {field: sub.get(field) for field in _SUBSCRIPTION_EXPORT_FIELDS}
    row["account_id"] = sub.get("barn_id")
    row["billing_provider"] = subscription_provider(sub)
    row["manage_through"] = manage_through_for(sub)
    return row


async def subscription_history_for_user(db, uid: Optional[str]) -> Dict[str, Any]:
    """Every subscription row the user bought, redacted, plus the store
    webhook events recorded against those accounts."""
    if not uid:
        return {"subscriptions": [], "store_billing_events": []}
    subs = await db.subscriptions.find({"owner_user_id": uid}, {"_id": 0}).to_list(2000)
    rows = [subscription_export_row(sub) for sub in subs]
    store_account_ids = sorted({
        sub.get("barn_id") for sub in subs
        if sub.get("barn_id") and subscription_provider(sub) in ("apple", "google")
    })
    events: List[Dict[str, Any]] = []
    if store_account_ids:
        raw = await db.store_billing_events.find(
            {"account_id": {"$in": store_account_ids}}, {"_id": 0},
        ).to_list(2000)
        events = [{field: ev.get(field) for field in _STORE_EVENT_EXPORT_FIELDS} | {"account_id": ev.get("account_id")}
                  for ev in raw]
    return {"subscriptions": rows, "store_billing_events": events}


# The export holds the person's own records, never rows they wrote about other people (lead, 12 Nov 2026, and FF-43-R001:
# "export permission is not blanket data ownership"). Each section names the rows that are about the person and, where a
# row also carries what staff wrote or other people's details, the fields that are theirs. A field added to one of these
# collections is not exported until it is reviewed here.
EXPORT_CAP = 2000   # rows per section; a section that reaches it says so in "cut_off"
_STUDENT_PROFILE_FIELDS = ("id", "display_name", "birthdate", "minor_status", "status", "linked_user_id",
                           "adult_since", "created_at", "updated_at")
_GUARDIAN_LINK_FIELDS = ("id", "student_profile_id", "relationship", "is_primary", "status", "consent_status",
                         "authority_scopes", "restricted_scopes", "restricted_workflows", "disputed", "created_at",
                         "updated_at", "revoked_at", "revoked_reason", "continuation")
_GUARDIAN_CONSENT_FIELDS = ("id", "student_profile_id", "workflow", "policy_version", "status", "effective_at",
                            "expires_at", "revoked_at", "created_at", "updated_at")
_INCIDENT_FIELDS = ("id", "type", "title", "description", "severity", "occurred_at", "follow_up", "medication_error",
                    "loose_horse", "horse_id", "horse_name", "lesson_id", "lesson_id_unmatched", "status", "created_at",
                    "updated_at")
# A bill the person pays, as the app shows it to its payer (core/trainer_invoice_operations.py's owner view): what was
# billed, by whom, and its state. Who raised, delivered, aged or proved it, Connect account ids, ledger evidence and
# copies of earlier rows stay with the barn (export review, 12 Nov 2026).
# The facility payer view (core.financial_evidence.public_invoice) adds the bill's own sums, payment and refund state,
# what it was for, its public attachments and the issuer's note to the payer (export re-check, 12 Nov 2026).
_INVOICE_FIELDS = ("id", "invoice_number", "issue_date", "owner_id", "currency", "total", "subtotal", "items", "status",
                   "due_date", "created_at", "issued_at", "sent_at", "issuer_kind", "issuer_id", "issuer_name",
                   "trainer_program_id", "service_from", "service_through", "discount", "tax_rate", "tax_amount",
                   "paid_at", "settlement_status", "payment_returned_at", "refunded_amount", "refunded_amount_cents",
                   "last_refunded_at", "horse_id", "rider_id", "student_profile_id", "attachments", "viewed_at",
                   "notes",
                   # What the person was charged (lead, 12 Nov 2026), including the service fee their own bill card
                   # shows them (components/OwnerBillingCard.jsx).
                   "amount_charged_cents", "platform_service_fee_cents", "returned_payment_fee_due_cents", "voided_at")
# The client and rider records as their writers set them (routes/care.py OwnerIn, OnboardingOwnerIn, RiderIn; the
# onboarding import; core/owner_record_links.py): allowlists, so a field added later is not exported until reviewed.
_OWNER_FIELDS = ("id", "barn_id", "full_name", "email", "phone", "horses", "photo_url", "emergency_contact",
                 "billing_preferences", "waiver_signed", "user_id", "linked_user_id", "created_at", "updated_at")
_RIDER_FIELDS = ("id", "barn_id", "full_name", "age", "birthdate", "minor_status", "student_profile_id", "skill_level",
                 "goals", "trainer_id", "emergency_contact", "photo_url", "adult_since", "created_at", "updated_at")
# A saved report setting (routes/report_exports.py): its name and definition; not the store key or the lowered name.
_REPORT_SETTING_FIELDS = ("id", "barn_id", "name", "definition", "created_at", "updated_at")
# The person's own activity: what they did and when, not the details other people's records hold (metadata).
_AUDIT_FIELDS = ("id", "ts", "action", "resource_type", "resource_id", "outcome", "status_code", "ip", "user_agent")


def _only(row: Dict[str, Any], fields: tuple) -> Dict[str, Any]:
    return {field: row[field] for field in fields if field in row}




# This is an export contract, not a copy of the authenticated user document.
# New user fields must be reviewed explicitly before they become downloadable.
# Identity/enrollment fields come from routes/auth.py and routes/membership.py; workspace
# and lifecycle state come from core/barn_joining.py and this module. Internal
# invitation links, authentication state and request-derived context stay out.
_ACCOUNT_EXPORT_FIELDS = (
    "id", "email", "full_name", "role", "role_status", "email_verified",
    "phone", "location", "country", "state", "birthdate", "minor_status", "photo_url",
    "barn_id", "workspace", "account_status", "created_at", "updated_at", "deleted_at",
    "profile_type", "enrollment_path", "limited_trial_expires_at", "membership_tier",
    "subscription_plan_code", "subscription_customer_type", "subscription_status",
    "subscription_updated_at", "subscription_cancelled_at",
    "trial_expires_at", "trial_used", "signup_source", "app_look",
)

# Fixed signup fields and explicit legacy aliases: core/signup_requirements.py,
# core/signup_profile_types.py and frontend/src/pages/Signup.jsx. stored_profile
# also accepts arbitrary keys, so allowing the whole profile would be unsafe.
# credential_license is a professional license, not an authentication secret.
_ACCOUNT_PROFILE_EXPORT_FIELDS = (
    "horse_name", "horse_relationship", "facility_association", "horse_breed", "horse_age",
    "discipline", "skill_level", "goals", "display_name", "facility_affiliation", "service_area",
    "role_type", "specialties", "years_experience", "certifications", "facility_name",
    "facility_address", "facility_role", "stall_capacity", "boarding_options", "provider_type",
    "billing_identity", "credential_license", "service_radius_miles", "bio",
    "facility_or_provider_name", "facility_or_provider_contact", "relationship_to_horse",
    "facility_point_of_contact", "facility_or_trainer_phone", "facility_city", "facility_state",
    "provider_type_detail", "rider_name", "ownership_interest", "connection_description",
    "facility_services_other", "lesson_program", "barn_name", "service_type",
    # Keep legacy discipline strings as well as the normalized string lists.
    "lesson_disciplines_taught", "lesson_disciplines_western", "lesson_disciplines_english",
    "lesson_disciplines_combination",
)
_ACCOUNT_PROFILE_EXPORT_LIST_FIELDS = (
    "facility_services", "lesson_disciplines_taught", "lesson_disciplines_western",
    "lesson_disciplines_english", "lesson_disciplines_combination",
)
_ACCOUNT_CONSENT_EXPORT_FIELDS = (
    "terms_version", "privacy_version", "versions_presented", "terms_accepted_at", "privacy_accepted_at", "source",
    "ip",
)
# #1587 PR 5a: an agreement given at sign-in also says where the person stood before it.
_ACCOUNT_TERMS_ACCEPTANCE_EXPORT_FIELDS = _ACCOUNT_CONSENT_EXPORT_FIELDS + ("prior_state",)
# #1588: an agreement to the emergency vet Authorization Record disclaimer (core/vet_authorization_disclaimer).
_ACCOUNT_VET_DISCLAIMER_EXPORT_FIELDS = ("version", "agreed_at", "text_sha256", "ip")
# FD-2026-12-18-01 step 1d-2: the permission for the AI assistant (core/assistant/permission).
_ACCOUNT_ASSISTANT_PERMISSION_EXPORT_FIELDS = ("version", "allowed_at", "withdrawn_at")


def _export_account_fields(
    source: Dict[str, Any], fields: tuple[str, ...], list_fields: tuple[str, ...] = (),
) -> Dict[str, Any]:
    """Copy known scalar/string-list values; reject unrecognized containers."""
    out = {
        field: source[field] for field in fields
        if field in source and (
            source[field] is None or isinstance(source[field], (str, bool, int, float))
        )
    }
    for field in list_fields:
        if field not in source:
            continue
        value = source[field]
        if value is None:
            out[field] = None
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            out[field] = list(value)
    return out


def _account_export_row(user: Dict[str, Any]) -> Dict[str, Any]:
    """Allowlisted self-profile, independent of auth response redaction rules."""
    row = _export_account_fields(user, _ACCOUNT_EXPORT_FIELDS)
    for key, fields, list_fields in (
        ("profile", _ACCOUNT_PROFILE_EXPORT_FIELDS, _ACCOUNT_PROFILE_EXPORT_LIST_FIELDS),
        ("signup_consent", _ACCOUNT_CONSENT_EXPORT_FIELDS, ()),
        ("terms_acceptance", _ACCOUNT_TERMS_ACCEPTANCE_EXPORT_FIELDS, ()),
        ("emergency_vet_disclaimer_full", _ACCOUNT_VET_DISCLAIMER_EXPORT_FIELDS, ()),
        ("emergency_vet_disclaimer_short", _ACCOUNT_VET_DISCLAIMER_EXPORT_FIELDS, ()),
        ("assistant_permission", _ACCOUNT_ASSISTANT_PERMISSION_EXPORT_FIELDS, ()),
    ):
        if key not in user:
            continue
        value = user[key]
        if value is None:
            row[key] = None
        elif isinstance(value, dict):
            row[key] = _export_account_fields(value, fields, list_fields)
    return row


async def export_user_data(db, user: Dict[str, Any]) -> Dict[str, Any]:
    """Assemble a self-service, read-only export of this account's own data.

    Covers records about the person in their home barn, field by field where a row also holds what others wrote, and
    never the records they created about other people (see the section rules above). Never mutates anything. Horses
    are listed only as a reference (an owner's link to a horse, not the horse's full record) — the horse itself is not
    this person's personal data. Messages are not included yet (lead, 12 Nov 2026: a later slice).
    """
    uid = user.get("id")
    email = (user.get("email") or "").strip().lower() or None
    barn_id = resolve_barn_id(user)

    out: Dict[str, Any] = {
        "generated_at": _now_iso(),
        "account": _account_export_row(user),
    }

    cut_off: Dict[str, bool] = {}
    out["cut_off"] = cut_off

    async def section(name: str, collection: str, query: Dict[str, Any], shape=None, projection=None) -> None:
        rows = await db[collection].find(query, projection or {"_id": 0}).to_list(EXPORT_CAP + 1) if uid else []
        cut_off[name] = len(rows) > EXPORT_CAP
        rows = rows[:EXPORT_CAP]
        out[name] = [shape(r) for r in rows] if shape else rows

    in_barn = {"barn_id": barn_id}
    # The client record the barn keeps about the person: the one linked to their account (the same fields as their own
    # owner read, routes/care.py). An email alone never links a record (core/owner_record_links.py).
    await section("owners", "owners", {**in_barn, "$or": [{"user_id": uid}, {"owner_user_id": uid}, {"account_user_id": uid},
                                                         {"linked_user_id": uid}, {"user_ids": uid}]},
                  shape=lambda r: _only(r, _OWNER_FIELDS))
    # The person's own rider record: through their own profile, or linked to their login. Not a rider whose account
    # pays for them (account_user_id), who is another person (core/rider_access.py).
    own_profiles = [r["id"] for r in await db.student_profiles.find({**in_barn, "linked_user_id": uid},
                                                                    {"_id": 0, "id": 1}).to_list(50) if r.get("id")] if uid else []
    if user.get("student_profile_id"):
        own_profiles.append(user["student_profile_id"])
    await section("riders", "riders", {**in_barn, "$or": [{"student_profile_id": {"$in": own_profiles}}, {"user_id": uid},
                                                         {"rider_user_id": uid}]},
                  shape=lambda r: _only(r, _RIDER_FIELDS))
    # Bills the person pays, not the ones they raised for others, and only the ones the app shows them as payer: never a
    # draft (the barn's unsent work), nor a bill whose payer assignment no longer resolves to them
    # (core.billing_responsibility.can_read_personal). A trainer-program bill addressed to them and sent is exported as
    # theirs: they were charged it. This is wider than its in-app owner view (core/trainer_invoice_operations.py), which
    # also re-checks the agreement and, for a minor, the guardian link; only the payer's own fields are exported.
    from core import billing_responsibility as br
    from core.trainer_billing_authority import program_bound

    async def payer_reads(row: Dict[str, Any]) -> bool:
        if row.get("status") == "draft" or row.get("owner_id") != uid:
            return False
        if program_bound(row):
            return True
        try:
            return await br.can_read_personal(db, user, row)
        except HTTPException:   # a minor account pays no bills (billing_access.require_not_minor); any other error
            return False        # fails the export rather than silently dropping a bill

    # owner_id is the payer on every bill a writer makes (nothing writes a bill_to_user_id). The bills a person pays are
    # theirs wherever they were issued, so this section is not limited to the current barn (lead, 12 Nov 2026).
    bills = await db.invoices.find({"owner_id": uid}, {"_id": 0}).to_list(EXPORT_CAP + 1) if uid else []
    cut_off["invoices"] = len(bills) > EXPORT_CAP
    out["invoices"] = [_only(r, _INVOICE_FIELDS) for r in bills[:EXPORT_CAP] if await payer_reads(r)]
    # The person's own rider profile, not the ones they created as staff; staff notes about it stay with the barn.
    await section("student_profiles", "student_profiles", {**in_barn, "linked_user_id": uid},
                  shape=lambda r: _only(r, _STUDENT_PROFILE_FIELDS))
    # The person's guardian links and consents: the link, its state and dates, without staff names or what staff wrote.
    await section("guardian_links", "guardian_links", {**in_barn, "guardian_user_id": uid},
                  shape=lambda r: _only(r, _GUARDIAN_LINK_FIELDS))
    await section("guardian_workflow_consents", "guardian_workflow_consents", {**in_barn, "guardian_user_id": uid},
                  shape=lambda r: _only(r, _GUARDIAN_CONSENT_FIELDS))
    # #1587 PR 4: agreements to the Terms that a guardian gave for a child's login (core/guardian_terms.py), wherever
    # the child's barn is. The guardian's own export has the full record; the child's says only that a guardian agreed,
    # when and to which versions (the lead, #1587, 17 Dec, point 3). With IDENTITY_FEATURES=guardian_terms off, a person
    # with neither has no such sections, as before.
    from core import guardian_terms
    given = await db[guardian_terms.COLLECTION].find({"guardian_user_id": uid}, {"_id": 0}).sort(
        "terms_accepted_at", 1).to_list(EXPORT_CAP + 1) if uid else []
    about = await db[guardian_terms.COLLECTION].find(
        {"child_user_id": uid}, {"_id": 0, "terms_version": 1, "privacy_version": 1, "terms_accepted_at": 1}).sort(
        "terms_accepted_at", 1).to_list(EXPORT_CAP + 1) if uid else []
    if guardian_terms.enabled() or given or about:
        cut_off["guardian_terms_agreements_given"] = len(given) > EXPORT_CAP
        out["guardian_terms_agreements_given"] = given[:EXPORT_CAP]
        cut_off["guardian_terms_agreements_about_me"] = len(about) > EXPORT_CAP
        out["guardian_terms_agreements_about_me"] = [guardian_terms.about_me(row) for row in about[:EXPORT_CAP]]
    # Incident reports the person filed, with only what they wrote; others' escalations and resolutions stay out.
    # FD-27 (#1700): on a horse whose owner removed them, only what they sent, as a replayed report gives them: no
    # horse name, and no status or time of what others did since.
    from core.horse_scope import fenced_horse_ids
    fenced = set(await fenced_horse_ids(db, user)) if uid else set()

    def _incident_row(row: Dict[str, Any]) -> Dict[str, Any]:
        shaped = _only(row, _INCIDENT_FIELDS)
        if row.get("horse_id") in fenced:
            shaped = {key: value for key, value in shaped.items() if key not in ("status", "updated_at")}
            shaped["horse_name"] = None
        return shaped
    await section("incidents", "incidents", {**in_barn, "reported_by_user_id": uid}, shape=_incident_row)

    from core.leasee_grants import owner_clause  # every owner field, co-owners included (founder C91)
    await section("horses_owned_reference", "horses", {**in_barn, **owner_clause(uid)} if uid else {},
                  projection={"_id": 0, "id": 1, "name": 1})
    # The person's own actor rows, without their metadata: those filed under their home barn, and those the platform
    # files under its own audit barn to keep them away from the barn (a rider's health consents, FF-48-R005), never
    # another barn's. These are rows the person wrote. A safeguarding case's notice and later rows are system or staff
    # rows (no actor, or another actor), so they are never here; filtering further would only drop the person's own
    # report (C48 lead review; tests/test_rider_assessment_family.py pins it).
    # FF-43-R004 PR 2: the common correction record (core/corrections.py, correction_records) has no section. It follows
    # each kind's own history, and none of those is exported: a dose's, an expense's and a care task's corrections stay
    # with the horse's and the barn's records, a message's versions with the message, a date of birth's or a barn age's
    # in the audit rows' metadata.
    from core.audit import PLATFORM_AUDIT_BARN_ID
    audit_query: Dict[str, Any] = {"actor_user_id": uid, "barn_id": {"$in": [barn_id, PLATFORM_AUDIT_BARN_ID]}}
    await section("audit_log_about_me", "audit_log", audit_query, shape=lambda r: _only(r, _AUDIT_FIELDS))
    out["subscription_history"] = await subscription_history_for_user(db, uid)
    # subscription_history reads at most 2000 of each; reaching that is said, not hidden.
    cut_off["subscription_history"] = any(len(out["subscription_history"].get(k) or []) >= 2000
                                          for k in ("subscriptions", "store_billing_events"))
    cut_off["owner_tack"] = cut_off["recurring_orders"] = cut_off["report_settings"] = False
    cut_off["provider_credentials"] = cut_off["emergency_care_clause_approvals"] = False
    cut_off["emergency_care_clause_approvals_about_me"] = False
    cut_off["assistant_daily_counts"] = cut_off["assistant_answer_reports"] = False
    if uid:
        # FF-48-R005: present only when the person has rider-health records.
        from core.rider_health import export_for_account
        try:
            health = await export_for_account(db, uid)
        except Exception:
            logger.exception("account export: rider health section unavailable for %s", uid)
            health = {"unavailable": True}  # said plainly, never silently dropped
        if health is not None:
            out["rider_health"] = health
        # B7 phase 1: the person's own tack list (owner-scoped, not barn-scoped); present only when they keep one.
        tack = await db.owner_tack_items.find({"owner_user_id": uid}, {"_id": 0, "create_request_id": 0,
                                                                       "create_fingerprint": 0}).to_list(EXPORT_CAP + 1)
        cut_off["owner_tack"] = len(tack) > EXPORT_CAP
        if tack:
            out["owner_tack"] = tack[:EXPORT_CAP]
        # B7 phase 4: the person's own Recurring orders (owner-scoped); present only when they keep any.
        orders = await db.recurring_orders.find({"owner_user_id": uid}, {"_id": 0, "create_request_id": 0,
                                                                         "create_fingerprint": 0}).to_list(EXPORT_CAP + 1)
        cut_off["recurring_orders"] = len(orders) > EXPORT_CAP
        if orders:
            out["recurring_orders"] = orders[:EXPORT_CAP]
        # FF-37-R002: the report settings the person saved, in every barn (each holds a name they typed and a report
        # definition, never rows); present only when they saved any. Read whether or not the switch is on today: a
        # setting saved while it was on is still theirs.
        saved = await db.report_settings.find({"owner_user_id": uid}, {"_id": 0}).to_list(EXPORT_CAP + 1)
        cut_off["report_settings"] = len(saved) > EXPORT_CAP
        if saved:
            saved = sorted(saved[:EXPORT_CAP],
                           key=lambda r: (str(r.get("barn_id") or ""), str(r.get("name_key") or "")))
            out["report_settings"] = [_only(r, _REPORT_SETTING_FIELDS) for r in saved]
        # Board #1708: a provider's own licence checks, as their own card shows them, with what they wrote in each
        # answer: what they sent and each decision, with no reviewer named (provider_credentials.export_view). Present
        # only when they have any; read whether or not the switch is on today.
        from core import provider_credentials
        checks = await db[provider_credentials.COLLECTION].find({"provider_user_id": uid}, {"_id": 0}) \
            .to_list(EXPORT_CAP + 1)
        cut_off["provider_credentials"] = len(checks) > EXPORT_CAP
        if checks:
            checks = sorted(checks[:EXPORT_CAP], key=lambda r: (str(r.get("created_at") or ""), str(r.get("id") or "")))
            out["provider_credentials"] = [provider_credentials.export_view(r) for r in checks]
        # #1597: the approvals of a barn's or trainer's emergency care clause the person gave, wherever the barn is: which
        # version, the hash of its words, when, the internet address they approved from, and the child's name for one a
        # guardian gave for a child. A child's own export says only that a parent or guardian approved, which version
        # and when, as guardian_terms does for the Terms. Each is present only when there is one.
        def by_time(rows):
            return sorted(rows[:EXPORT_CAP], key=lambda r: (str(r.get("approved_at") or ""), str(r.get("id") or "")))
        approvals = await db.emergency_care_clause_approvals.find(
            {"$or": [{"approved_by_user_id": uid}, {"user_id": uid, "approved_by_user_id": {"$exists": False}}]},
            {"_id": 0}).to_list(EXPORT_CAP + 1)
        cut_off["emergency_care_clause_approvals"] = len(approvals) > EXPORT_CAP
        if approvals:
            out["emergency_care_clause_approvals"] = [
                {**_only(r, ("party", "party_id", "version", "sha256", "approved_at", "ip")),
                 **({"approved_for": r.get("user_name")} if r.get("on_behalf") else {})} for r in by_time(approvals)]
        about = await db.emergency_care_clause_approvals.find({"user_id": uid, "on_behalf": True}, {"_id": 0}).to_list(
            EXPORT_CAP + 1)
        cut_off["emergency_care_clause_approvals_about_me"] = len(about) > EXPORT_CAP
        if about:
            from core.guardian_terms import ABOUT_ME
            out["emergency_care_clause_approvals_about_me"] = [
                {**_only(r, ("party", "party_id", "version", "approved_at")), "approved_by": ABOUT_ME} for r in by_time(about)]
        # FD-2026-12-18-01 step 1c: the person's own daily counts of questions to the in-app AI assistant, oldest day
        # first: how many they asked and what they cost, numbers only (no question or answer is ever stored). Their
        # barn's counts are the barn's. Present only when they have any; read whether or not the switch is on today.
        from core.assistant import counters
        days = await db[counters.COLLECTION].find({"kind": "person", "user_id": uid}, {"_id": 0}).sort("day", 1) \
            .to_list(EXPORT_CAP + 1)
        cut_off["assistant_daily_counts"] = len(days) > EXPORT_CAP
        if days:
            out["assistant_daily_counts"] = [counters.export_view(r) for r in days[:EXPORT_CAP]]
        # Step 1d: the answers they reported from the AI assistant, oldest first, each with the conversation they sent
        # with it, as they sent it. Present only when they have any; read whether or not the switch is on today.
        from core.assistant import reports
        sent = await db[reports.COLLECTION].find({"user_id": uid}, {"_id": 0}).sort([("created_at", 1), ("id", 1)]) \
            .to_list(EXPORT_CAP + 1)
        cut_off["assistant_answer_reports"] = len(sent) > EXPORT_CAP
        if sent:
            out["assistant_answer_reports"] = [reports.export_view(r) for r in sent[:EXPORT_CAP]]
    # #1587 PR 4: the agreements a guardian gave for a child are named only when the file has their sections.
    named = (", agreements to the Terms you gave for a child or that a guardian gave for you"
             if "guardian_terms_agreements_given" in out else "")
    # Step 1c: the AI assistant's daily counts are named only when the file has them.
    named += ", your daily counts of questions to the AI assistant" if "assistant_daily_counts" in out else ""
    named += ", the AI assistant answers you reported" if "assistant_answer_reports" in out else ""
    out["note"] = (
        "This export holds your account details; the records about you in your current barn: your own rider profile and "
        "records, your guardian links, the incidents you reported, and your own activity log (what you did and when); "
        "and, wherever they are kept, the bills you pay, your subscription history, rider health records, tack, "
        f"recurring orders, saved report settings{named} and, if you are a provider, your licence checks. "
        "Records you created about other people are not included, and "
        "neither are messages. Horses are listed by reference only, not exported in full - a horse's record is not "
        "your personal data. A section marked in cut_off reached the limit of 2000 records."
    )
    return out


# ---------------------------------------------------------------------------
# Deletion
# ---------------------------------------------------------------------------

ACCOUNT_ENDED_REASON = "Account ended"
_SYSTEM_ACTOR = {"id": None, "full_name": "EquineSync", "role": "system"}
_GRANT_BATCH = 500


def _horse_grant_revokers():
    from core import horse_ledger_grants, leasee_grants
    return {leasee_grants.GRANT_TYPE: leasee_grants.revoke, horse_ledger_grants.GRANT_TYPE: horse_ledger_grants.revoke}


async def _revoke_horse_grants(db, query: Dict[str, Any], actor: Dict[str, Any]) -> int:
    """Revoke matching active/pending horse grants in batches through each
    module's own revoke. A row that fails is skipped once, never looped on."""
    from core import leasee_grants

    revokers = _horse_grant_revokers()
    open_statuses = [leasee_grants.STATUS_ACTIVE, leasee_grants.STATUS_PENDING]
    seen, ended = set(), 0
    while True:
        rows = await db[leasee_grants.COLLECTION].find(
            {**query, "status": {"$in": open_statuses}, "id": {"$nin": sorted(seen)}}, {"_id": 0},
        ).to_list(_GRANT_BATCH)
        if not rows:
            return ended
        for row in rows:
            seen.add(row.get("id"))
            revoke = revokers.get(row.get("grant_type"))
            if revoke is None:
                logger.warning("grant %s of type %s has no revoker", row.get("id"), row.get("grant_type"))
                continue
            await revoke(db, grant_row=row, actor=dict(actor), reason=ACCOUNT_ENDED_REASON)
            ended += 1


async def _end_horse_access_grants(db, user: Dict[str, Any], actor: Dict[str, Any]) -> int:
    uid, email = user["id"], (user.get("email") or "").strip().lower()
    received = [{"grantee_user_id": uid}, {"granted_by_user_id": uid}]
    if email:
        # An invitation addressed to this account's email before it claimed it.
        received.append({"grantee_user_id": None, "grantee_email": email})
    return await _revoke_horse_grants(db, {"$or": received}, actor)


async def end_horse_grants_of_ended_accounts(db, *, actor: Optional[Dict[str, Any]] = None,
                                             apply: bool = True) -> Dict[str, Any]:
    """Idempotent sweep: horse grants whose grantor or grantee account has
    ENDED (deleted or disabled). A suspension is not an end: owner horse
    grants keep running through one (founder decision, 25 Oct 2026)."""
    from core.account_memberships import MEMBERSHIP_STATUS_ENDED, PRINCIPAL_STATUS_PROJECTION, membership_status_for_user
    from core import leasee_grants

    people = set()
    async for row in db[leasee_grants.COLLECTION].find(
            {"status": {"$in": [leasee_grants.STATUS_ACTIVE, leasee_grants.STATUS_PENDING]}},
            {"_id": 0, "grantee_user_id": 1, "granted_by_user_id": 1}):
        people.update(v for v in (row.get("grantee_user_id"), row.get("granted_by_user_id")) if v)
    ended = sorted(u["id"] for u in await db.users.find(
        {"id": {"$in": sorted(people)}}, PRINCIPAL_STATUS_PROJECTION).to_list(len(people) or 1)
        if membership_status_for_user(u) == MEMBERSHIP_STATUS_ENDED)
    query = {"$or": [{"grantee_user_id": {"$in": ended}}, {"granted_by_user_id": {"$in": ended}}]}
    found = await db[leasee_grants.COLLECTION].count_documents(
        {**query, "status": {"$in": [leasee_grants.STATUS_ACTIVE, leasee_grants.STATUS_PENDING]}}) if ended else 0
    revoked = await _revoke_horse_grants(db, query, actor or _SYSTEM_ACTOR) if (apply and ended) else 0
    return {"ended_accounts": len(ended), "open_grants": found, "revoked": revoked}


async def end_trainer_grants_of_ended_accounts(db, *, apply: bool = True) -> Dict[str, Any]:
    """Idempotent sweep: trainer grants given or held by an account that has ended (deleted or disabled), for accounts that
    closed before ``trainer_authority.end_for_account`` ran. A suspension is not an end (founder decision, 25 Oct 2026)."""
    from core.account_memberships import MEMBERSHIP_STATUS_ENDED, PRINCIPAL_STATUS_PROJECTION, membership_status_for_user
    from core import trainer_authority

    people = set()
    async for row in db[trainer_authority.GRANTS].find({"active": True}, {"_id": 0, "granted_by_user_id": 1, "trainer_user_id": 1}):
        people.update(v for v in (row.get("granted_by_user_id"), row.get("trainer_user_id")) if v)
    ended = sorted(u["id"] for u in await db.users.find(
        {"id": {"$in": sorted(people)}}, PRINCIPAL_STATUS_PROJECTION).to_list(len(people) or 1)
        if membership_status_for_user(u) == MEMBERSHIP_STATUS_ENDED)
    query = {"active": True, "$or": [{"granted_by_user_id": {"$in": ended}}, {"trainer_user_id": {"$in": ended}}]}
    found = await db[trainer_authority.GRANTS].count_documents(query) if ended else 0
    revoked = 0
    if apply:
        for uid in ended:
            revoked += await trainer_authority.end_for_account(db, uid)
    return {"ended_accounts": len(ended), "open_grants": found, "revoked": revoked}


def _staff_grant_queries(uids):
    """What ends when these accounts end (founder decision, 25 Oct 2026):
    every staff grant they received; lesson cover and billing-program grants
    they gave. Invoice authority and draft preparation follow the grantee, so
    the granting manager ending changes nothing for them."""
    from core import barn_grants

    ids = {"$in": sorted(uids)}
    return (
        {"$or": [{"grantee_user_id": ids}, {"grantor_user_id": ids, "kind": barn_grants.LESSON_COVER}],
         "status": {"$in": list(barn_grants._OPEN)}},
        {"$or": [{"grantee_user_id": ids}, {"grantor_user_id": ids}], "status": "active"},
    )


async def _end_staff_grants(db, uids, now: str) -> int:
    from core import barn_grants, trainer_billing_authority as billing_authority

    privileges, billing = _staff_grant_queries(uids)
    first = await db[barn_grants.COLLECTION].update_many(privileges, {"$set": {
        "status": "revoked", "revoked_at": now, "revoked_by_user_id": None,
        "revoked_by_name": _SYSTEM_ACTOR["full_name"], "revoke_reason": ACCOUNT_ENDED_REASON}})
    second = await db[billing_authority.GRANTS].update_many(billing, {
        "$set": {"status": "revoked", "revoked_by": None, "revoked_at": now,
                 "revocation_reason": ACCOUNT_ENDED_REASON}, "$inc": {"version": 1}})
    return int(getattr(first, "modified_count", 0) or 0) + int(getattr(second, "modified_count", 0) or 0)


async def end_staff_grants_of_ended_accounts(db, *, apply: bool = True) -> Dict[str, Any]:
    """Idempotent sweep for accounts that ENDED without going through
    deletion (disabled). Suspended accounts are not ended."""
    from core.account_memberships import MEMBERSHIP_STATUS_ENDED, PRINCIPAL_STATUS_PROJECTION, membership_status_for_user
    from core import barn_grants, trainer_billing_authority as billing_authority

    people = set()
    for collection, status in ((barn_grants.COLLECTION, {"$in": list(barn_grants._OPEN)}),
                               (billing_authority.GRANTS, "active")):
        async for row in db[collection].find({"status": status}, {"_id": 0, "grantee_user_id": 1, "grantor_user_id": 1}):
            people.update(v for v in (row.get("grantee_user_id"), row.get("grantor_user_id")) if v)
    ended = sorted(u["id"] for u in await db.users.find(
        {"id": {"$in": sorted(people)}}, PRINCIPAL_STATUS_PROJECTION).to_list(len(people) or 1)
        if membership_status_for_user(u) == MEMBERSHIP_STATUS_ENDED)
    if not ended:
        return {"ended_accounts": 0, "open_grants": 0, "revoked": 0}
    privileges, billing = _staff_grant_queries(ended)
    found = (await db[barn_grants.COLLECTION].count_documents(privileges)
             + await db[billing_authority.GRANTS].count_documents(billing))
    revoked = await _end_staff_grants(db, ended, datetime.now(timezone.utc).isoformat()) if apply else 0
    return {"ended_accounts": len(ended), "open_grants": found, "revoked": revoked}


GMAIL_STEP = "gmail_connection"


GMAIL_HELD_REVOKE_MARK = "gmail_revoked_while_held_at"
# A held account's Google revoke that keeps failing is tried at most this many times (Google answers 400 for a token
# that is already dead), then stamped for support (admin Alerts, gmail_held_revoke_failed), as rider health does.
GMAIL_HELD_REVOKE_ATTEMPTS = 5
GMAIL_HELD_REVOKE_FAILED = "gmail_held_revoke_failed_at"
# Tries are spaced in time, not passes (the loop also runs after every boot): a held account whose last try failed
# less than this long ago is not tried again yet (review of #1492; as RIDER_HEALTH_PURGE_GAP).
GMAIL_HELD_REVOKE_GAP = timedelta(minutes=55)
GMAIL_HELD_REVOKE_LAST_FAILED = "gmail_held_revoke_last_failed_at"


async def revoke_gmail_of_deleted_accounts(db, *, apply: bool = True, now: Optional[datetime] = None) -> Dict[str, Any]:
    """FF-05-R009: finish the Gmail revoke for deleted accounts that still need it.

    Selected: a deleted account whose connection still holds a token or was
    never marked revoked, or whose deletion recorded the gmail_connection step
    as incomplete (a revoke that failed after marking the row, before its
    pending candidates were removed). Dry run with ``apply=False``. Only
    deleted accounts: a suspended or disabled login is left to the inbox job,
    which pauses it. Each account is finished on its own; one failure is
    logged and counted, keeps its flag, and does not stop the rest.

    21f (lead, 15 Nov 2026): a hold preserves records, it never keeps access open. For an account a legal hold
    covers, the grant is revoked at Google once (inbox_gmail.revoke_grant_at_google, which writes no row); the
    connection row, its sealed token (dead once revoked) and the import candidates stay, the step stays marked, and
    the user row carries GMAIL_HELD_REVOKE_MARK so later passes do not call Google again. After the lift the usual
    revoke_for_user tidies the rows and the mark is cleared."""
    from core.inbox_gmail import CANDIDATES, CONNECTIONS, revoke_for_user, revoke_grant_at_google
    unfinished = {"$or": [{"status": {"$ne": "revoked"}},
                          {"refresh_token_envelope": {"$exists": True, "$nin": [None, "", {}]}}]}
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    at, cutoff = now.isoformat(), (now - GMAIL_HELD_REVOKE_GAP).isoformat()
    due, marked = set(), set()
    async for user in db.users.find({"account_status": "deleted"},
                                    {"_id": 0, "id": 1, "deletion_cleanup_incomplete": 1, GMAIL_HELD_REVOKE_MARK: 1,
                                     GMAIL_HELD_REVOKE_FAILED: 1, GMAIL_HELD_REVOKE_LAST_FAILED: 1}):
        if user.get(GMAIL_HELD_REVOKE_MARK) or user.get(GMAIL_HELD_REVOKE_FAILED) or \
                str(user.get(GMAIL_HELD_REVOKE_LAST_FAILED) or "") > cutoff:
            marked.add(user["id"])   # done, given up on, or tried within the gap (a held account only: see below)
        if GMAIL_STEP in (user.get("deletion_cleanup_incomplete") or []):
            due.add(user["id"])
        elif await db[CONNECTIONS].find_one({"user_id": user["id"], **unfinished}, {"_id": 1}):
            due.add(user["id"])
    held = await held_account_ids(db, due, collections=[CONNECTIONS, CANDIDATES])
    extra = {"held": len(held)} if held else {}
    if not apply:
        return {"open_connections": len(due), "revoked": 0, "failed": 0, **extra}
    revoked = failed = 0
    for uid in sorted(held - marked):
        try:
            outcome = await revoke_grant_at_google(db, uid)
            if outcome is False:
                # Not revoked (review of #1492): no mark, so the next pass tries again; counted as failed, so the loop
                # records a job failure. After GMAIL_HELD_REVOKE_ATTEMPTS the account is stamped for support.
                failed += 1
                await db.users.update_one({"id": uid}, {"$inc": {"gmail_held_revoke_attempts": 1},
                                                        "$set": {GMAIL_HELD_REVOKE_LAST_FAILED: at},
                                                        "$addToSet": {"deletion_cleanup_incomplete": GMAIL_STEP}})
                await db.users.update_one(
                    {"id": uid, "gmail_held_revoke_attempts": {"$gte": GMAIL_HELD_REVOKE_ATTEMPTS},
                     GMAIL_HELD_REVOKE_FAILED: {"$exists": False}},
                    {"$set": {GMAIL_HELD_REVOKE_FAILED: at}})
                continue
            await db.users.update_one({"id": uid}, {
                "$set": {GMAIL_HELD_REVOKE_MARK: _now_iso(), "gmail_held_revoke_confirmed": outcome is True},
                "$addToSet": {"deletion_cleanup_incomplete": GMAIL_STEP}})
            revoked += 1
        except Exception:
            logger.exception("Gmail revoke for held deleted account %s not finished", uid)
            failed += 1
    for uid in sorted(due - held):
        try:
            await revoke_for_user(db, uid)
            conn = await db[CONNECTIONS].find_one({"user_id": uid}, {"_id": 0, "id": 1})
            if conn:
                await db[CANDIDATES].delete_many({"connection_id": conn["id"]})
            await db.users.update_one({"id": uid}, {"$pull": {"deletion_cleanup_incomplete": GMAIL_STEP},
                                                    "$unset": {GMAIL_HELD_REVOKE_MARK: "", "gmail_held_revoke_confirmed": "",
                                                               "gmail_held_revoke_attempts": "",
                                                               GMAIL_HELD_REVOKE_LAST_FAILED: "",
                                                               GMAIL_HELD_REVOKE_FAILED: ""}})
            revoked += 1
        except Exception:
            logger.exception("Gmail revoke for deleted account %s not finished", uid)
            failed += 1
    return {"open_connections": len(due), "revoked": revoked, "failed": failed, **extra}


RIDER_HEALTH_STEP = "rider_health"
# Lead, 9 Nov 2026 (consent draft section 7.3): a failed purge is retried at most this many times per account, at
# most once per RIDER_HEALTH_PURGE_GAP however often the API restarts; after that the account is marked and support
# finishes it by hand.
RIDER_HEALTH_PURGE_ATTEMPTS = 5
RIDER_HEALTH_PURGE_GAP = timedelta(minutes=55)
RIDER_HEALTH_PURGE_BATCH = 100
_RIDER_HEALTH_PURGE_MARKS = ("rider_health_purge_failed_at", "rider_health_purge_attempts",
                             "rider_health_purge_last_failed_at")


async def retry_rider_health_purges(db, *, apply: bool = True, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Finish deleting the rider-health sessions and readings of deleted accounts (FF-48-R005).

    Selected: a deleted account whose deletion recorded the rider_health step
    as incomplete, or that still holds rider-health sessions or samples, or
    training-log ride entries (FF-48-R005 PR D),
    whose last failed try is at least RIDER_HEALTH_PURGE_GAP old, and that has
    not been given up on. Each account is tried on its own, in id order, at
    most RIDER_HEALTH_PURGE_BATCH per pass. A failed try is counted on the
    user row; the try that reaches RIDER_HEALTH_PURGE_ATTEMPTS stamps
    rider_health_purge_failed_at, which stops the retries and shows support
    "purge failed" (admin Alerts and the user drawer). A success clears the
    step and the counters. A given-up account that no longer holds any rows
    (finished by hand) is purged once more, which with no rows left only
    records the revoke events the ledger needs, and on success is cleared
    the same way, so its alert ends; unsetting the stamp re-arms the
    retries. Dry run with ``apply=False``."""
    from core import rider_health as rh
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    at, cutoff = now.isoformat(), (now - RIDER_HEALTH_PURGE_GAP).isoformat()
    has_collections = await rh._has_collections(db)  # never stored anything here: no rows can be left

    from core import rider_ride_entries

    async def holds_rows(uid):
        return has_collections and bool(await db[rh.SESSIONS].find_one({"user_id": uid}, {"_id": 1})
                                        or await db[rh.SAMPLES].find_one({"user_id": uid}, {"_id": 1})
                                        # PR D: a deleted account's training-log entries go with it too
                                        or await db[rider_ride_entries.COLLECTION].find_one({"rider_user_id": uid}, {"_id": 1}))

    due, resolved = [], []
    async for user in db.users.find({"account_status": "deleted"},
                                    {"_id": 0, "id": 1, "deletion_cleanup_incomplete": 1,
                                     "rider_health_purge_failed_at": 1, "rider_health_purge_last_failed_at": 1}):
        uid = user["id"]
        if user.get("rider_health_purge_failed_at"):
            if not await holds_rows(uid):
                resolved.append(uid)
            continue
        if str(user.get("rider_health_purge_last_failed_at") or "") > cutoff:
            continue  # tried within the gap, by an earlier boot's pass
        if RIDER_HEALTH_STEP in (user.get("deletion_cleanup_incomplete") or []) or await holds_rows(uid):
            due.append(uid)
    # 21f: a deleted account a legal hold covers keeps its sessions and samples until the hold is lifted.
    held = await held_account_ids(db, [*due, *resolved],
                                  collections=[rh.SESSIONS, rh.SAMPLES, rh.CONSENT_STATE, rh.CONSENT_EVENTS,
                                               rider_ride_entries.COLLECTION])
    due = sorted(uid for uid in due if uid not in held)[:RIDER_HEALTH_PURGE_BATCH]
    resolved = [uid for uid in resolved if uid not in held]
    counts = {"due": len(due), "purged": 0, "failed": 0, "stopped": 0, "resolved": len(resolved),
              **({"held": len(held)} if held else {})}
    if not apply:
        return counts
    clear = {"$pull": {"deletion_cleanup_incomplete": RIDER_HEALTH_STEP},
             "$unset": {mark: "" for mark in _RIDER_HEALTH_PURGE_MARKS}}
    for uid in sorted(resolved):
        # The rows are gone, but the revokes may not be: a purge that deleted and then failed on the ledger, or rows
        # removed by hand. Purging again writes only what is missing (the revokes are idempotent by request id).
        try:
            await rh.purge_for_account(db, uid, at=at)
            await db.users.update_one({"id": uid, "rider_health_purge_failed_at": {"$exists": True}}, clear)
        except Exception:
            logger.exception("Rider health purge for deleted account %s: ledger not finished", uid)
            counts["resolved"] -= 1
            counts["failed"] += 1
    for uid in due:
        try:
            await rh.purge_for_account(db, uid, at=at)
            await db.users.update_one({"id": uid}, clear)
            counts["purged"] += 1
        except Exception:
            logger.exception("Rider health purge for deleted account %s not finished", uid)
            counts["failed"] += 1
            try:
                await db.users.update_one({"id": uid}, {"$inc": {"rider_health_purge_attempts": 1},
                                                        "$set": {"rider_health_purge_last_failed_at": at},
                                                        "$addToSet": {"deletion_cleanup_incomplete": RIDER_HEALTH_STEP}})
                stopped = await db.users.update_one(
                    {"id": uid, "rider_health_purge_attempts": {"$gte": RIDER_HEALTH_PURGE_ATTEMPTS},
                     "rider_health_purge_failed_at": {"$exists": False}},
                    {"$set": {"rider_health_purge_failed_at": at}})
                counts["stopped"] += int(getattr(stopped, "modified_count", 0) or 0)
            except Exception:
                logger.exception("Rider health purge for deleted account %s: could not record the failed try", uid)
    return counts


OWNER_TACK_STEP = "owner_tack"
RECURRING_ORDERS_STEP = "recurring_orders"
REPORT_SETTINGS_STEP = "report_settings"
# FD-2026-12-18-01 step 1c: a person's daily counts of questions to the in-app AI assistant (core/assistant/counters).
ASSISTANT_COUNTS_STEP = "assistant_daily_counts"
# Step 1d: the answers a person reported from the AI assistant (core/assistant/reports).
ASSISTANT_REPORTS_STEP = "assistant_answer_reports"
PROVIDER_BROUGHT_IN_STEP = "provider_brought_in"
# Board #1708: a provider's licence checks are closed, not removed (core/provider_credentials.close_for_deleted_account)
# so this step is not one of the lists below; close_credentials_of_deleted_accounts finishes it.
PROVIDER_CREDENTIALS_STEP = "provider_credentials"
# FF-43-R005 (e), PROVIDER_FEATURES=testimonial_consents: the consents a person is the subject of are ended and kept
# (core/testimonial_consents.end_for_deleted_account), not removed; end_consents_of_deleted_accounts finishes it.
TESTIMONIAL_CONSENTS_STEP = "testimonial_consents"
ROLE_PROFILES_STEP = "role_profiles"
# FF-28-R008 (the lead, #2071 7788536474): who blocked whom (core/contact_blocks) and the person's own contact gates
# (core/contact_gates). clear_contact_blocks_of_deleted_accounts finishes it.
CONTACT_BLOCKS_STEP = "contact_blocks"
_PERSONAL_LIST_STEPS = {OWNER_TACK_STEP: "owner_tack_items", RECURRING_ORDERS_STEP: "recurring_orders",
                        REPORT_SETTINGS_STEP: "report_settings",
                        ASSISTANT_COUNTS_STEP: "assistant_daily_counts",   # core.assistant.counters.COLLECTION
                        ASSISTANT_REPORTS_STEP: "assistant_answer_reports",   # core.assistant.reports.COLLECTION
                        PROVIDER_BROUGHT_IN_STEP: "provider_brought_in_records"}   # core.provider_brought_in.RECORDS
# The field each step's rows name the person by; owner_user_id unless listed. Only a person's own assistant counts carry
# a user_id: a barn's carry its barn_id alone, so they stay with the barn. A report names its reporter by user_id.
_PERSONAL_LIST_FIELDS = {PROVIDER_BROUGHT_IN_STEP: "provider_user_id", ASSISTANT_COUNTS_STEP: "user_id",
                         ASSISTANT_REPORTS_STEP: "user_id"}


def _list_field(step: str) -> str:
    return _PERSONAL_LIST_FIELDS.get(step, "owner_user_id")


async def _remove_share_mark(db, uid: str) -> None:
    """Founder 21m: on the user row, invited_by_id set by a share that came before the account (invited_via_grant_id
    marks it) is part of how the provider was brought in, so it goes with them; one an invitation set stays. Run after
    the tombstone (in the provider_brought_in step, and by finish_removals_of_deleted_accounts): core/provider_brought_in
    writes a mark only onto an account that isn't deleted, so a mark that lands while the account is being deleted is
    removed here or never written."""
    await db.users.update_many({"id": uid, "invited_via_grant_id": {"$exists": True}},
                               {"$unset": {"invited_by_id": "", "invited_via_grant_id": ""}})


async def finish_removals_of_deleted_accounts(db, *, apply: bool = True) -> Dict[str, Any]:
    """Finish the removals a deletion could not complete: the person's daily AI assistant counts (FD-2026-12-18-01
    step 1c), the tack list and recurring orders (B7 phases 1 and 4), saved
    report settings (FF-37-R002), how owners and barns brought a provider in (founder 21m, by provider_user_id, and a
    share's mark on the user row), all
    personal data with no ledger role, and the Gmail connection
    (revoke_gmail_of_deleted_accounts), their interests in a barn's openings (clear_interests_of_deleted_accounts),
    the requests they made to a provider or a barn (clear_requests_of_deleted_accounts), their details on their
    role's profile (clear_profiles_of_deleted_accounts) and their contact blocks and gates
    (clear_contact_blocks_of_deleted_accounts).
    Selected: any deleted account that still owns tack items, recurring orders or
    report settings, whether or not its deletion recorded the step,
    so rows written by a request racing the deletion go too. A success clears the step from
    deletion_cleanup_incomplete; a failure is logged, counted and left for the next pass. Dry run with
    ``apply=False``."""
    deleted = [u["id"] async for u in db.users.find({"account_status": "deleted"}, {"_id": 0, "id": 1})]
    counts = {"accounts": 0, "removed": 0, "failed": 0}
    due = {}
    for step, collection in _PERSONAL_LIST_STEPS.items():
        field = _list_field(step)
        for start in range(0, len(deleted), 500):
            for uid in await db[collection].distinct(field, {field: {"$in": deleted[start:start + 500]}}):
                due.setdefault(uid, set()).add(step)
    async for user in db.users.find({"account_status": "deleted",
                                     "deletion_cleanup_incomplete": {"$in": list(_PERSONAL_LIST_STEPS)}},
                                    {"_id": 0, "id": 1, "deletion_cleanup_incomplete": 1}):
        due.setdefault(user["id"], set()).update(set(user["deletion_cleanup_incomplete"]) & set(_PERSONAL_LIST_STEPS))
    # A share's mark still on a deleted account's row (its step failed, or the deletion stopped short) is finished too.
    async for user in db.users.find({"account_status": "deleted", "invited_via_grant_id": {"$exists": True}},
                                    {"_id": 0, "id": 1}):
        due.setdefault(user["id"], set()).add(PROVIDER_BROUGHT_IN_STEP)
    # 21f: a deleted account a legal hold covers keeps these rows until the hold is lifted (HoldsUnreadable: none go).
    held = await held_account_ids(db, due, collections=_PERSONAL_LIST_STEPS.values())
    for uid in held:
        due.pop(uid, None)
    # The share's mark is on the user row, which the lists' holds don't reach: a hold covering that row (on the
    # person's home barn, or on the row itself) keeps the mark, and the step stays recorded until the hold is lifted.
    # Only the mark waits: the step's rows go unless a hold on them keeps them (above).
    marks_held = await held_account_ids(db, [uid for uid, steps in due.items() if PROVIDER_BROUGHT_IN_STEP in steps],
                                        collections=["users"])
    counts["accounts"] = len(due)
    if held:
        counts["held"] = len(held)
    if marks_held:
        counts["marks_held"] = len(marks_held)
    if apply:
        for uid in sorted(due):
            for step in sorted(due[uid]):
                try:
                    result = await db[_PERSONAL_LIST_STEPS[step]].delete_many({_list_field(step): uid})
                    counts["removed"] += int(getattr(result, "deleted_count", 0) or 0)
                    if step == PROVIDER_BROUGHT_IN_STEP:
                        if uid in marks_held:
                            continue
                        await _remove_share_mark(db, uid)
                    await db.users.update_one({"id": uid}, {"$pull": {"deletion_cleanup_incomplete": step}})
                except Exception:
                    logger.exception("account deletion: %s for %s not finished", step, uid)
                    counts["failed"] += 1
    credentials = await close_credentials_of_deleted_accounts(db, deleted, apply=apply)
    counts["credentials_open"], counts["credentials_closed"] = credentials["open"], credentials["closed"]
    if credentials["held"]:
        counts["credentials_held"] = credentials["held"]
    counts["failed"] += credentials["failed"]
    gmail = await revoke_gmail_of_deleted_accounts(db, apply=apply)
    counts["gmail_open"], counts["gmail_revoked"] = gmail["open_connections"], gmail["revoked"]
    counts["failed"] += gmail["failed"]
    interests = await clear_interests_of_deleted_accounts(db, deleted, apply=apply)
    counts["interests_open"], counts["interests_cleared"] = interests["open"], interests["cleared"]
    if interests["held"]:
        counts["interests_held"] = interests["held"]
    counts["failed"] += interests["failed"]
    requests = await clear_requests_of_deleted_accounts(db, deleted, apply=apply)
    counts["requests_open"], counts["requests_cleared"] = requests["open"], requests["cleared"]
    if requests["held"]:
        counts["requests_held"] = requests["held"]
    counts["failed"] += requests["failed"]
    profiles = await clear_profiles_of_deleted_accounts(db, deleted, apply=apply)
    counts["profiles_open"], counts["profiles_cleared"] = profiles["open"], profiles["cleared"]
    if profiles["held"]:
        counts["profiles_held"] = profiles["held"]
    counts["failed"] += profiles["failed"]
    blocks = await clear_contact_blocks_of_deleted_accounts(db, deleted, apply=apply)
    counts["contact_blocks_open"], counts["contact_blocks_cleared"] = blocks["open"], blocks["cleared"]
    if blocks["held"]:
        counts["contact_blocks_held"] = blocks["held"]
    counts["failed"] += blocks["failed"]
    from core import testimonial_consents
    if testimonial_consents.enabled():
        consents = await end_consents_of_deleted_accounts(db, deleted, apply=apply)
        counts["consents_open"], counts["consents_ended"] = consents["open"], consents["ended"]
        if consents["held"]:
            counts["consents_held"] = consents["held"]
        counts["failed"] += consents["failed"]
    return counts


async def _remove_contact_blocks(db, uid: str) -> int:
    """FF-28-R008 (the lead, #2071 7788536474): the blocks a person made and the blocks made of them, in every barn, and
    their own contact gates. The rows hold ids and dates, not names, but who someone blocked is personal to them. They
    go directly, not through ``contact_blocks.unblock``: a deleted account sends and receives nothing, so no send is
    ordered against them. Whatever the switch is now: rows written while it was on go too. Returns the rows removed."""
    from core import contact_blocks, contact_gates
    blocks = await db[contact_blocks.BLOCKS].delete_many({"$or": [{"blocker_user_id": uid}, {"blocked_user_id": uid}]})
    gates = await db[contact_gates.COLLECTION].delete_many({"user_id": uid})
    return int(getattr(blocks, "deleted_count", 0) or 0) + int(getattr(gates, "deleted_count", 0) or 0)


async def clear_contact_blocks_of_deleted_accounts(db, deleted: List[str], *, apply: bool = True) -> Dict[str, int]:
    """Finish removing a deleted person's contact blocks and gates (FF-28-R008): a deletion whose step failed, and a
    row written by a request racing the deletion. Selected: any deleted account that still made, or is named by, a
    block, or still has a gate, or has the step recorded. An account a legal hold covers for these rows waits until the
    hold is lifted. ``open`` counts the rows still to remove, ``cleared`` the rows this pass removed, ``held`` the
    accounts left alone; a dry run (``apply=False``) changes nothing."""
    from core import contact_blocks, contact_gates
    counts = {"open": 0, "cleared": 0, "held": 0, "failed": 0}
    due = set()
    for start in range(0, len(deleted), 500):
        chunk = deleted[start:start + 500]
        named = {"$or": [{"blocker_user_id": {"$in": chunk}}, {"blocked_user_id": {"$in": chunk}}]}
        counts["open"] += await db[contact_blocks.BLOCKS].count_documents(named)
        for field in ("blocker_user_id", "blocked_user_id"):
            due.update(set(await db[contact_blocks.BLOCKS].distinct(field, named)) & set(chunk))
        gates = {"user_id": {"$in": chunk}}
        counts["open"] += await db[contact_gates.COLLECTION].count_documents(gates)
        due.update(await db[contact_gates.COLLECTION].distinct("user_id", gates))
    async for user in db.users.find({"account_status": "deleted", "deletion_cleanup_incomplete": CONTACT_BLOCKS_STEP},
                                    {"_id": 0, "id": 1}):
        due.add(user["id"])
    if not due:
        return counts
    held = await held_account_ids(db, due, collections=[contact_blocks.BLOCKS, contact_gates.COLLECTION])
    counts["held"] = len(held)
    if not apply:
        return counts
    for uid in sorted(due - held):
        try:
            counts["cleared"] += await _remove_contact_blocks(db, uid)
            await db.users.update_one({"id": uid}, {"$pull": {"deletion_cleanup_incomplete": CONTACT_BLOCKS_STEP}})
        except Exception:
            logger.exception("account deletion: %s for %s not finished", CONTACT_BLOCKS_STEP, uid)
            counts["failed"] += 1
    return counts


async def clear_interests_of_deleted_accounts(db, deleted: List[str], *, apply: bool = True) -> Dict[str, int]:
    """Clear an interest in a barn's opening that was linked to a person while their account was being deleted. Only
    linked ones: the deleted account no longer has the address an unlinked one gives. An account a legal hold covers
    for these rows waits. ``open`` counts the rows still to clear, ``cleared`` the rows this pass cleared, ``held`` the
    accounts left alone; a dry run (``apply=False``) changes nothing."""
    from core import service_openings as so
    counts = {"open": 0, "cleared": 0, "held": 0, "failed": 0}
    uncleared = {"$or": [{field: {"$ne": value}} for field, value in so.CLEARED.items()]}
    due = set()
    for start in range(0, len(deleted), 500):
        rows = {"user_id": {"$in": deleted[start:start + 500]}, **uncleared}
        counts["open"] += await db[so.INTERESTS].count_documents(rows)
        due.update(await db[so.INTERESTS].distinct("user_id", rows))
    if not due:
        return counts
    held = await held_account_ids(db, due, collections=[so.INTERESTS])
    counts["held"] = len(held)
    if not apply:
        return counts
    for uid in sorted(due - held):
        try:
            done = await db[so.INTERESTS].update_many({"user_id": uid, **uncleared}, {"$set": so.CLEARED})
            counts["cleared"] += done.modified_count
        except Exception:
            logger.exception("account deletion: interests in openings for %s not cleared", uid)
            counts["failed"] += 1
    return counts


async def clear_requests_of_deleted_accounts(db, deleted: List[str], *, apply: bool = True) -> Dict[str, int]:
    """Clear a deleted person from the requests they made to a provider or a barn, and withdraw one still waiting:
    accounts deleted before the deletion itself did this, and a request sent while it ran. An account a legal hold
    covers for these rows waits. Counts as clear_interests_of_deleted_accounts; a dry run changes nothing."""
    counts = {"open": 0, "cleared": 0, "held": 0, "failed": 0}
    all_held = set()
    for name, module in _request_modules():
        due = set()
        for start in range(0, len(deleted), 500):
            chunk = deleted[start:start + 500]
            rows = module.unforgotten({"$in": chunk})
            counts["open"] += await db[name].count_documents(rows)
            for field in module.PERSON_FIELDS:   # a row can name other people too
                due.update(set(await db[name].distinct(field, rows)) & set(chunk))
        if not due:
            continue
        # Clearing one can change a row elsewhere (the visit planned for it, its calendar entry), so a hold on that
        # row counts here too.
        held = await held_account_ids(db, due, collections=[name, *_copied_to(module)])
        all_held |= held
        if not apply:
            continue
        for uid in sorted(due - held):
            try:
                before = await db[name].count_documents(module.unforgotten(uid))
                await module.forget_person(db, uid)
                left = await db[name].count_documents(module.unforgotten(uid))
                counts["cleared"] += before - left
                counts["failed"] += bool(left)   # a step that failed and was only logged: the next pass tries again
            except Exception:
                logger.exception("account deletion: %s of %s not cleared", name, uid)
                counts["failed"] += 1
    counts["held"] = len(all_held)
    return counts


# The profile a person fills in for their role (core/recovery_profiles.SPECS): collection -> (the field naming the
# person, what a deletion clears, the names it clears unless one must stay). Founder, 16 Dec 2026: deletion applies to
# the person's own details, a child's included. A name of the last kind stays while it is all that keeps a young rider's
# name out of what is sent to the AI provider (core/ai_minor_names.only_record_of_a_name). What goes is set to null,
# never to a placeholder, and nothing else there changes.
_GUARDIAN_PROFILES = "guardian_minor_rider_profiles"
_PROFILE_FIELDS = {
    **{name: ("user_id", ("full_name", "preferred_name", "email"), ()) for name in (
        "owner_intake_profiles", "barn_owner_intake_profiles", "manager_intake_profiles", "trainer_intake_profiles")},
    "staff_intake_profiles": ("user_id", ("full_name", "preferred_name", "email", "emergency_contact_preference"), ()),
    "rider_profiles": ("user_id", ("email", "emergency_contact_name", "emergency_contact_phone"),
                       ("full_name", "preferred_name")),
    _GUARDIAN_PROFILES: ("guardian_user_id", (
        "guardian_full_name", "guardian_email", "emergency_contact_name", "emergency_contact_phone", "minor_birthdate",
        "minor_age_range", "medical_allergy_notes"), ("minor_display_name",)),
}


def _any_left(fields: Iterable[str]) -> Dict[str, Any]:
    return {"$or": [{field: {"$ne": None}} for field in fields]}


async def _clear_profiles(db, uid: str, counts: Dict[str, int], *, apply: bool = True) -> None:
    """Clear one deleted person's profiles. ``counts`` gains each row that held something to clear ("open") and each one
    changed ("cleared"), also when this fails part-way. The names come last: whether one must stay is read from the
    barns' records, and if that read fails everything else is already gone."""
    from core.ai_minor_names import only_record_of_a_name
    found, changed = set(), set()

    async def clear(name, row, fields, judged=None):
        found.add((name, row["_id"]))
        if apply:
            done = await db[name].update_one({"_id": row["_id"], **(judged or {})}, {"$set": dict.fromkeys(fields)})
            if getattr(done, "modified_count", 0):
                changed.add((name, row["_id"]))
    try:
        for name, (person, fields, _names) in _PROFILE_FIELDS.items():
            for row in await db[name].find({person: uid, **_any_left(fields)}, {"_id": 1}).to_list(None):
                await clear(name, row, fields)
        for name, (person, _fields, names) in _PROFILE_FIELDS.items():
            if not names:
                continue
            for row in await db[name].find({person: uid, **_any_left(names)}, dict.fromkeys(names, 1)).to_list(None):
                needed = await only_record_of_a_name(db, uid, guardian=name == _GUARDIAN_PROFILES)
                for field in names:
                    if row.get(field) is not None and not needed(row[field]):
                        # Only the name that was judged: one saved since is judged by the next pass.
                        await clear(name, row, (field,), {field: row[field]})
    finally:
        counts["open"] += len(found)
        counts["cleared"] += len(changed)


async def clear_profiles_of_deleted_accounts(db, deleted: List[str], *, apply: bool = True) -> Dict[str, int]:
    """Clear a deleted person's details from their role's profile: accounts deleted before the deletion itself did this,
    a deletion whose step failed, a profile first saved while the account was being deleted, and a name that had to
    stay and no longer does, because the barn's records now have it or the rider is known to be an adult. An account a
    legal hold covers for these rows waits. Counts as clear_interests_of_deleted_accounts; a name that must stay is not
    open, and a dry run changes nothing."""
    counts = {"open": 0, "cleared": 0, "held": 0, "failed": 0}
    due = set()
    for start in range(0, len(deleted), 500):
        for name, (person, fields, names) in _PROFILE_FIELDS.items():
            due.update(await db[name].distinct(
                person, {person: {"$in": deleted[start:start + 500]}, **_any_left((*fields, *names))}))
    async for user in db.users.find({"account_status": "deleted", "deletion_cleanup_incomplete": ROLE_PROFILES_STEP},
                                    {"_id": 0, "id": 1}):
        due.add(user["id"])
    if not due:
        return counts
    held = await held_account_ids(db, due, collections=_PROFILE_FIELDS)
    counts["held"] = len(held)
    for uid in sorted(due):
        clearing = apply and uid not in held
        try:
            await _clear_profiles(db, uid, counts, apply=clearing)
            if clearing:
                await db.users.update_one({"id": uid}, {"$pull": {"deletion_cleanup_incomplete": ROLE_PROFILES_STEP}})
        except Exception:
            logger.exception("account deletion: %s for %s not finished", ROLE_PROFILES_STEP, uid)
            counts["failed"] += 1
    return counts


async def close_credentials_of_deleted_accounts(db, deleted: List[str], *, apply: bool = True) -> Dict[str, int]:
    """Finish the closing of a deleted provider's licence checks (board #1708) where the deletion could not: its step
    failed, or a row was written by a request racing the deletion. Selected: any deleted account that still has a
    credential row without the deletion stamp, a number's own row, a booking request still holding a copy of the
    summary, or the step recorded. An account a legal hold
    covers for these rows waits until the hold is lifted. ``open`` counts the rows still to close, ``closed`` the
    rows this pass closed, ``held`` the accounts left alone; a dry run (``apply=False``) changes nothing."""
    from core import provider_credentials as pc
    counts = {"open": 0, "closed": 0, "held": 0, "failed": 0}
    due = set()
    for start in range(0, len(deleted), 500):
        chunk = deleted[start:start + 500]
        still_open = {"provider_user_id": {"$in": chunk}, pc.DELETED_AT: None}
        due.update(await db[pc.COLLECTION].distinct("provider_user_id", still_open))
        counts["open"] += await db[pc.COLLECTION].count_documents(still_open)
        due.update(await db[pc.ANSWERS].distinct("provider_user_id", {"provider_user_id": {"$in": chunk}}))
        # A booking request that still holds a copy of the summary on record: written while the account was being
        # deleted, or left by a close that stopped after its stamps.
        due.update(await db[pc.BOOKING_REQUESTS].distinct(
            "provider_user_id", {"provider_user_id": {"$in": chunk}, "credentials_at_request.on_record": True}))
    async for user in db.users.find({"account_status": "deleted",
                                     "deletion_cleanup_incomplete": PROVIDER_CREDENTIALS_STEP}, {"_id": 0, "id": 1}):
        due.add(user["id"])
    if not due:
        return counts
    held = await held_account_ids(db, due, collections=[pc.COLLECTION, pc.ANSWERS, pc.BOOKING_REQUESTS, _NOTICES])
    counts["held"] = len(held)
    if not apply:
        return counts
    for uid in sorted(due - held):
        try:
            user = await db.users.find_one({"id": uid}, {"_id": 0, "deleted_at": 1}) or {}
            counts["closed"] += await pc.close_for_deleted_account(db, uid, at=user.get("deleted_at") or _now_iso())
            await db.users.update_one({"id": uid}, {"$pull": {"deletion_cleanup_incomplete": PROVIDER_CREDENTIALS_STEP}})
        except Exception:
            logger.exception("account deletion: %s for %s not finished", PROVIDER_CREDENTIALS_STEP, uid)
            counts["failed"] += 1
    return counts


async def end_consents_of_deleted_accounts(db, deleted: List[str], *, apply: bool = True) -> Dict[str, int]:
    """FF-43-R005 (e): finish ending a deleted person's testimonial consents where the deletion could not: its step
    failed, or a consent was written by a request racing the deletion. Selected: any deleted account that is still the
    subject of a consent without the deletion's ``retention_from``, or that has the step recorded. An account a legal
    hold covers for these rows waits until the hold is lifted. ``open`` counts the rows still to end, ``ended`` the rows
    this pass ended, ``held`` the accounts left alone; a dry run (``apply=False``) changes nothing."""
    from core import testimonial_consents as tc
    counts = {"open": 0, "ended": 0, "held": 0, "failed": 0}
    due = set()
    for start in range(0, len(deleted), 500):
        still_open = {"subject_user_id": {"$in": deleted[start:start + 500]}, tc.RETENTION_FROM: None}
        due.update(await db[tc.COLLECTION].distinct("subject_user_id", still_open))
        counts["open"] += await db[tc.COLLECTION].count_documents(still_open)
    async for user in db.users.find({"account_status": "deleted",
                                     "deletion_cleanup_incomplete": TESTIMONIAL_CONSENTS_STEP}, {"_id": 0, "id": 1}):
        due.add(user["id"])
    if not due:
        return counts
    held = await held_account_ids(db, due, collections=[tc.COLLECTION])
    counts["held"] = len(held)
    if not apply:
        return counts
    for uid in sorted(due - held):
        try:
            user = await db.users.find_one({"id": uid}, {"_id": 0, "deleted_at": 1}) or {}
            counts["ended"] += await tc.end_for_deleted_account(db, uid, at=user.get("deleted_at") or _now_iso())
            await db.users.update_one({"id": uid},
                                      {"$pull": {"deletion_cleanup_incomplete": TESTIMONIAL_CONSENTS_STEP}})
        except Exception:
            logger.exception("account deletion: %s for %s not finished", TESTIMONIAL_CONSENTS_STEP, uid)
            counts["failed"] += 1
    return counts


# What deleting an account does, shown on /settings/your-data before the person types DELETE (FF-43-R002: preview
# what is deleted, what is kept and what is held, with reasons; lead, 12 Nov 2026). Written from this module's
# anonymize_and_deactivate_user and core/retention.py, not from the legal page; tests/test_deletion_preview.py pins
# each line to the code it describes. Periods appear only where the code guarantees them: the retention job removes
# nothing until it is switched to apply or a super_admin runs it with apply, so no line promises a removal date, and
# "at least seven years" holds because no pass removes a legal record sooner (LEGAL_RECORD_RETENTION_DAYS). Since 21f
# (founder, 14 Nov 2026) a legal hold covering what a deletion would change stops the deletion (deletion_holds below),
# and the hourly retries skip a deleted account a hold covers; the held line says so, the same for everyone.
DELETION_PREVIEW: List[Dict[str, Any]] = [
    {"kind": "removed", "title": "Removed when you delete", "items": [
        "Your name, email address, phone number and photo on your account, and your password: you can no longer "
        "sign in.",
        "Your email address wherever a barn lists it as its contact email. That barn's contact email is left blank.",
        "Your name, your email address and the needs written on the entry, where a barn has you down as interested in "
        "one of its openings and the entry is linked to your account or gives your email address. Its dates and the "
        "barn's own notes stay with the barn.",
        "Your name, and any title, note or details you wrote, on the service, visit and booking requests you sent to "
        "providers. One still waiting is withdrawn. What a visit is for stays as you typed it: the service on a visit "
        "request, and the title of a visit the provider planned. On a visit or booking request you sent for a barn you "
        "manage, only your name goes: what you wrote stays with the barn, and a visit request stays open.",
        "Your name, email address and message on any request you made to join a barn. One still waiting is withdrawn.",
        "Your name and the details you wrote on requests you sent to a barn, such as one for the arena, and the "
        "copies of them on the barn's calendar and in the barn's change log, unless staff have rewritten them. One "
        "still waiting is declined. A booking the barn made from one stays, with its horse, dates and times. On one you "
        "sent as barn staff about a horse that isn't yours, only your name goes, and one still waiting stays open.",
        "What you wrote in the care requests and care messages you sent about a horse, and your name on them. The "
        "request itself stays with the horse: its type, its dates, and what the barn answered or noted. One still "
        "open is closed, except a change for set dates that have started and whose end the barn hasn't reviewed.",
        "Your name on changes you asked for to a horse's turnout, identity or health records, and on documents you "
        "asked a horse's owner for. A change still waiting is withdrawn, and a document request stays open. Why you "
        "asked for a health record to be corrected goes too, unless the correction was made: then the request stays "
        "whole, as part of that record.",
        "Your full name, preferred name and email address on the profile you filled in for your role, and any "
        "emergency contact on it. If you are a parent, also your child's name, birthdate, age range and medical or "
        "allergy notes. A line under Kept says when a rider's or a child's name stays.",
        "Your rider health records, your tack list, your recurring orders and the report settings you saved.",
        "Your daily counts of questions you asked the AI assistant, if you used it.",
        "The AI assistant answers you reported, and the conversation you sent with each.",
        "Your Gmail connection, if you connected one.",
        "The people you blocked from messaging you, and any block that names you.",
        "If you are a provider, the record of how owners and barns brought you in.",
        "Once your account is deleted, any of these steps that failed is tried again automatically, and support "
        "finishes it if it keeps failing.",
    ]},
    {"kind": "ended", "title": "Ended now, kept as history", "items": [
        "Horse sharing and leases, delegations, trainer access, trainer-client links and trainer-program billing "
        "permissions, whether you gave them or were given them.",
        "Staff access you were given, and lesson cover you gave. Invoice authority and invoice-draft preparation "
        "you gave at a barn stay with the person you gave them to.",
        "Guardian links where you are the guardian, and your barn memberships.",
    ]},
    {"kind": "kept", "title": "Kept", "items": [
        # FF-43-R004 PR 2: deleting an account keeps a correction's common record (core/corrections.py,
        # correction_records) as it keeps that kind's own history: a dose's or a care task's with the horse's records
        # (this line), an expense's with the barn's own records, a message's with the message, and a date of birth's or
        # a barn age's with the audit trail. A record goes when the record it corrects goes (core/corrections.py): the
        # purges of expenses and archived dose records, and a horse move's deletion of medication logs, take theirs.
        "Horse records, including care you logged: a horse's history stays with the horse, including horses you "
        "owned.",
        "Your account record without the details removed above: your date of birth, location and sign-up profile "
        "stay on it.",
        # A consent record, which the Privacy Policy keeps for seven years. A person's own is on the account row:
        # signup_consent, given when the account was made (at sign-up or by accepting an invitation), and
        # terms_acceptance, given later (core/terms_prompt.py RECORD_FIELDS). One a guardian gave for a child's login is
        # a row in guardian_terms_agreements (core/guardian_terms.py, #1587 PR 4), which neither deletion nor any
        # clean-up touches. #1588: the latest agreement of each kind to the emergency vet Authorization Record's
        # disclaimer is on the account row too, IP included: emergency_vet_disclaimer_full and _short
        # (core/vet_authorization_disclaimer.py FIELDS). The 90-day clean-up of deleted accounts (core/retention.py)
        # must leave all of them there. The line shows whatever IDENTITY_FEATURES says: it starts with "if", and the
        # records outlive the switch.
        "If you agreed to the Terms of Service and the Privacy Policy, for yourself or for a child, or a parent or "
        "guardian agreed for you, or you agreed to the emergency vet Authorization Record's disclaimer, the record of "
        "it: which versions, the dates, and the internet address it was agreed from. It is the evidence of the "
        "agreement: kept for at least seven years.",
        # FD-2026-12-18-01 step 1d-2: a consent record too, the assistant_permission field of the account row
        # (core/assistant/permission.py). The same rules hold: the later clean-up leaves it, and the line starts with
        # "if" whatever AI_FEATURES says.
        "If you allowed the AI assistant to send your questions to its AI provider, the record of it: which notice you "
        "allowed, when, and when you withdrew it if you did. Kept for at least seven years.",
        # #1597: core/emergency_care_clause_records keeps each approval (name and internet address) and each saved version
        # (the name of who saved it) as written: they are the evidence of what a barn and its client agreed.
        "If you approved a barn's or a trainer's emergency veterinary care clause, for yourself or for a child, or a "
        "parent or guardian approved one for you, the record of it: which version, the date, your name and the internet "
        "address it was approved from. If you filled one in for a barn or as a trainer, your name stays on each version "
        "you saved.",
        "The rest of the profile you filled in for your role, such as goals and notes.",
        "A name on a rider profile, if a barn has that rider, doesn't have them down as an adult, and doesn't have "
        "that name, written the same way, in its own records. This covers your own rider profile and a child's name "
        "you entered as a guardian. It is kept only so that name stays out of what is sent to AI. If you were linked "
        "to more than one child at that barn, a child's name can stay because of any one of them, as your profile "
        "doesn't say which child it means.",
        "A barn's client and rider records about you, which belong to the barn.",
        "Bills, payments and your plan's history: they are financial records.",
        "Messages you sent and reports you filed, other than the care messages above, and notices already delivered to "
        "other people: they stay with the people they were sent to. A notice that quotes what you wrote still does, "
        "and where they name you, your name stays as it was written.",
        "If you are a provider, the record of each licence check: your licence number, who issued it, and each "
        "decision with its date and reason. A check still waiting is withdrawn, and only EquineSync's reviewers can "
        "see the record: kept for at least seven years.",
        "If you take payments, each review EquineSync records of your payout account (its outcome, its date and the "
        "reviewer's note): kept for at least seven years.",
        "The record of who did what and when (the audit trail), which shows your email address as it was and the "
        "internet address and browser you used; billing set-up records; and your rider health consent choices: kept "
        "for at least seven years.",
        "Your name on a barn's own records, such as shifts, tasks, time clock entries, training plans and forms you "
        "signed, and in that barn's change log: beside the changes you made there, and in its copies of those "
        "records. These belong to the barn.",
    ]},
    {"kind": "held", "title": "Held", "items": [
        "A legal hold, which EquineSync places when records must be kept for a legal reason, stops an account "
        "being deleted until it is lifted. It also stops the later clean-up of the records it covers.",
    ]},
]

# FF-43-R005 (e): with PROVIDER_FEATURES=testimonial_consents on, a deletion ends the consents the person is the subject
# of (core/testimonial_consents.end_for_deleted_account) and keeps their record, so the preview says so under "ended".
CONSENTS_ENDED_LINE = ("Permission you gave EquineSync to use your words, photos or video on its website, on social "
                       "media or in ads.")


def deletion_preview() -> List[Dict[str, Any]]:
    """DELETION_PREVIEW, with the line of each deletion step whose feature is on."""
    from core import testimonial_consents
    if not testimonial_consents.enabled():
        return DELETION_PREVIEW
    return [{**section, "items": [*section["items"], CONSENTS_ENDED_LINE]} if section["kind"] == "ended" else section
            for section in DELETION_PREVIEW]


# ---------------------------------------------------------------------------
# 21f: a legal hold blocks account deletion (founder, 14 Nov 2026: "21f hold blocks"; lead's rulings 15 Nov 00:18Z)
# ---------------------------------------------------------------------------
# A hold blocks a deletion by its effect: when the deletion would change or remove a row the hold covers (the rule
# core.retention.hold_for applies, through retention.hold_clauses). A hold naming the person always does, and so does a
# barn hold on the person's home barn; a barn hold covers every barn the deletion writes in (membership rows of any
# status included), and a record hold the one record. A deletion's own filters also carry status conditions (only
# active grants end, for example); the check leaves them out, so a hold on a row the deletion would skip still blocks.
# When unsure, block. The words never mention the hold (routes/account.py, the same for a user or a barn hold);
# support reads the platform-filed audit row and GET /admin/retention/legal-holds.

REASON_DELETION_UNAVAILABLE = "account_deletion_unavailable"
DELETION_HELD_AUDIT_ACTION = "account.delete_blocked"


class AccountDeletionHeld(Exception):
    """An active legal hold covers what this deletion would change: nothing is deleted."""

    def __init__(self, holds: List[Dict[str, Any]]):
        super().__init__("account deletion held")
        self.hold_ids = sorted(str(h.get("id")) for h in holds)


class HoldsUnreadable(Exception):
    """The legal holds could not be read, so whether one covers this deletion is unknown: nothing is deleted."""


def deletion_rows() -> Dict[str, tuple]:
    """Each collection anonymize_and_deactivate_user changes or removes rows in by the person's id, with the fields its
    filters name them by. deletion_targets adds what is found through the grants it revokes (their horses, planned
    rides and show approvals) and the grants addressed to the person's email. The rider-health consent revoke events
    the deletion inserts are new rows; the existing events it stamps and the state it rewrites are here."""
    from core import (barn_grants, care_health_review_grant, care_review_delegation, contact_blocks, contact_gates,
                      delegation, inbox_gmail, leasee_grants, rider_health, rider_ride_entries, service_openings,
                      trainer_authority, trainer_billing_authority, trainer_clients)
    rows = {
        "users": ("id",),
        "guardian_links": ("guardian_user_id",),
        "horses": ("guardian_user_ids", "guardian_user_id"),
        "horse_provider_assignments": ("provider_user_id",),
        "subscriptions": ("owner_user_id",),
        MEMBERSHIP_COLLECTION: ("user_id",),
        leasee_grants.COLLECTION: ("grantee_user_id", "granted_by_user_id"),   # horse_ledger_grants shares it
        barn_grants.COLLECTION: ("grantee_user_id", "grantor_user_id"),
        trainer_billing_authority.GRANTS: ("grantee_user_id", "grantor_user_id"),
        delegation.COLLECTION: ("from_user_id", "to_user_id"),
        care_health_review_grant.COLLECTION: ("set_by_user_id",),
        care_review_delegation.COLLECTION: ("delegate_user_id", "set_by_user_id"),
        trainer_authority.GRANTS: ("granted_by_user_id", "trainer_user_id"),
        trainer_clients.LINKS: ("trainer_user_id", "client_user_id"),
        rider_health.SESSIONS: ("user_id",),
        rider_health.SAMPLES: ("user_id",),
        rider_health.CONSENT_STATE: ("subject_user_id",),    # purge_for_account rewrites the state
        rider_health.CONSENT_EVENTS: ("subject_user_id",),   # and stamps retention_from on existing events
        rider_ride_entries.COLLECTION: ("rider_user_id",),   # FF-48-R005 PR D: the rider's training-log entries
        "owner_tack_items": ("owner_user_id",),
        "recurring_orders": ("owner_user_id",),
        "report_settings": ("owner_user_id",),
        "assistant_daily_counts": ("user_id",),   # step 1c: core.assistant.counters.COLLECTION, a person's own rows
        "assistant_answer_reports": ("user_id",),   # step 1d: core.assistant.reports.COLLECTION, the reporter's
        "provider_brought_in_records": ("provider_user_id",),   # founder 21m: core.provider_brought_in.RECORDS
        # FF-28-R008: the blocks the person made and the blocks made of them, in every barn, and their own gates.
        contact_blocks.BLOCKS: ("blocker_user_id", "blocked_user_id"),
        contact_gates.COLLECTION: ("user_id",),
        # Board #1708: a provider's licence checks are closed and minimised, and the number's own rows removed
        # (core.provider_credentials COLLECTION and ANSWERS).
        "provider_credentials": ("provider_user_id",),
        "provider_credential_answers": ("provider_user_id",),
        # The copy of the provider's credential summary on each booking request is emptied (the request stays).
        "provider_booking_requests": ("provider_user_id",),   # core.provider_credentials.BOOKING_REQUESTS
        inbox_gmail.CONNECTIONS: ("user_id",),
        inbox_gmail.CANDIDATES: ("user_id",),
        service_openings.INTERESTS: ("user_id",),   # and by address: deletion_targets
        # The profile for their role loses their details, and a child's on a guardian's.
        **{name: (person,) for name, (person, _fields, _names) in _PROFILE_FIELDS.items()},
    }
    # FF-43-R005 (e): the consents the person is the subject of are ended and stamped, with the switch on.
    from core import testimonial_consents
    if testimonial_consents.enabled():
        rows[testimonial_consents.COLLECTION] = ("subject_user_id",)
    # The requests they made to a provider or a barn, or about a horse, lose their name and words, and a waiting one is
    # closed. Provider booking requests are above too: the fields are joined.
    for name, module in _request_modules():
        rows[name] = (*rows.get(name, ()), *module.PERSON_FIELDS)
    return rows


def _request_modules() -> tuple:
    """(collection, module) for each kind of request a person makes of a provider or a barn, or about a horse. Each
    module has ``PERSON_FIELDS`` (how its rows name the person), ``forget_person`` and ``unforgotten`` (the rows it has
    left). One that changes rows in another collection too has ``COPIED_TO`` (which) and ``copies`` (the rows)."""
    from core import (barn_joining, care_owner_requests, clinical_correction_requests, horse_documents,
                      horse_identity_requests, provider_booking_requests, provider_service_menu,
                      provider_visit_requests, service_request_deletion, turnout_approvals)
    return ((provider_service_menu.REQUESTS, provider_service_menu),
            (provider_visit_requests.COLLECTION, provider_visit_requests),
            (provider_booking_requests.COLLECTION, provider_booking_requests),
            (barn_joining.COLLECTION, barn_joining),
            (service_request_deletion.COLLECTION, service_request_deletion),
            (care_owner_requests.COLLECTION, care_owner_requests),
            (clinical_correction_requests.COLLECTION, clinical_correction_requests),
            (horse_identity_requests.COLLECTION, horse_identity_requests),
            (horse_documents.REQUESTS_COLLECTION, horse_documents),
            (turnout_approvals.REQUESTS, turnout_approvals))


def _copied_to(module) -> tuple:
    return getattr(module, "COPIED_TO", ())


def _other_collections() -> set:
    """Every collection ``deletion_targets`` can name that ``deletion_rows`` does not."""
    copied_to = {name for _, module in _request_modules() for name in _copied_to(module)}
    return {_NOTICES, *_derived_collections(), *copied_to}


_NOTICES = "notifications"   # core.in_app_notices.COLLECTION


def _derived_collections() -> tuple:
    from core import planned_rides, show_approvals
    return (planned_rides.COLLECTION, show_approvals.COLLECTION)


# A barn's one record, and the older one its profile may still be in (core.tenancy.find_barn_doc).
_BARN_RECORDS = ("barns", "barn")


def _address_as_typed(user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A filter for this person's address as someone typed it: any capitals, and spaces around it. None when the
    account has no address to look for."""
    email = (user.get("email") or "").strip()
    return {"$regex": rf"^\s*{re.escape(email)}\s*$", "$options": "i"} if email else None


def _barns_naming_as_contact(user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The barn records whose contact email is this person's address. They can be at home in another barn."""
    address = _address_as_typed(user)
    return {"contact_email": address} if address else None


async def deletion_targets(db, user: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Collection -> a filter for the rows this account's deletion would change. Beyond deletion_rows: a lease or
    ledger grant addressed to the person's email before they claimed it (the deletion's own email filter), and, for the
    open grants the deletion revokes (each module's revoke, review of #1492), the horse rows it rewrites (the lessee
    or ledger-viewer list, whichever side the person is on), the planned rides it ends and the show approvals it closes
    (both by lease id). And any barn's record, or interest in a barn's opening, that gives the person's address as its
    contact email, and what clearing a request changes elsewhere: a visit an unfinished accept planned for it, and the
    copies of the person's name and words."""
    from core import leasee_grants, service_openings
    uid = user["id"]
    targets = {name: {"$or": [{field: uid} for field in fields]} for name, fields in deletion_rows().items()}
    email = (user.get("email") or "").strip().lower()
    grants = targets[leasee_grants.COLLECTION]
    if email:
        grants["$or"].append({"grantee_user_id": None, "grantee_email": email})
    revoked = await db[leasee_grants.COLLECTION].find(
        {**grants, "status": {"$in": [leasee_grants.STATUS_ACTIVE, leasee_grants.STATUS_PENDING]}},
        {"_id": 0, "id": 1, "horse_id": 1}).to_list(None)
    horse_ids = sorted({g["horse_id"] for g in revoked if g.get("horse_id")})
    lease_ids = sorted({g["id"] for g in revoked if g.get("id")})
    if horse_ids:
        targets["horses"]["$or"].append({"id": {"$in": horse_ids}})
    if lease_ids:
        for name in _derived_collections():
            targets[name] = {"lease_id": {"$in": lease_ids}}
    # Board #1708: an owner's delivered notice of this provider's booking request, whose credential label the
    # deletion rewrites (core.provider_booking_requests.forget_credential_labels). It is another person's row.
    from core import provider_booking_requests
    notices = await provider_booking_requests.notices_a_deletion_rewrites(db, uid)
    if notices:
        targets[_NOTICES] = notices
    for _name, module in _request_modules():
        for name, filters in (await module.copies(db, uid) if _copied_to(module) else {}).items():
            targets.setdefault(name, {"$or": []})["$or"].extend(filters)
    named = _barns_naming_as_contact(user)
    if named:
        targets.update({name: named for name in _BARN_RECORDS})
        targets[service_openings.INTERESTS]["$or"].append(named)
    return targets


async def _all_active_holds(db) -> List[Dict[str, Any]]:
    """Every active hold, with no cap: a capped read could miss one and let a deletion through (review of #1492)."""
    from core import retention
    try:
        return await retention.all_active_legal_holds(db)
    except Exception as exc:
        raise HoldsUnreadable() from exc


async def deletion_holds(db, user: Dict[str, Any], *, collections: Optional[Iterable[str]] = None
                         ) -> List[Dict[str, Any]]:
    """The active legal holds covering a row this account's deletion would change, oldest placed first; [] when none.

    ``collections`` narrows the check to the rows a later step removes (the hourly retries); a name the deletion does
    not know raises, so a mistake fails closed. Raises HoldsUnreadable when the holds or a row cannot be read: the
    caller then deletes nothing."""
    from core import retention
    holds = await _all_active_holds(db)
    if not holds:
        return []
    uid = user["id"]
    covering = []
    try:
        targets = await deletion_targets(db, user)
        if collections is not None:
            known, narrowed = set(deletion_rows()) | _other_collections(), {}
            for name in collections:
                if name not in known:
                    raise KeyError(name)   # fails closed (HoldsUnreadable below)
                if name in targets:        # rides and approvals only exist when a grant is revoked
                    narrowed[name] = targets[name]
            targets = narrowed
        for hold in sorted(holds, key=lambda h: str(h.get("placed_at") or "")):
            scope = hold.get("scope") or {}
            only = scope.get("collection")
            if scope.get("user_id") == uid and not scope.get("record_id"):
                covering.append(hold)   # a hold naming the person: always, whatever collection it names
                continue
            if only and only not in targets:
                continue   # this deletion changes nothing there
            # Everything else by effect. The user row carries the home barn, so a hold on it is found here.
            for name, rows in ({only: targets[only]} if only else targets).items():
                clauses = retention.hold_clauses(name, [hold])
                if (name in _BARN_RECORDS and scope.get("barn_id")
                        and not (scope.get("record_id") or scope.get("user_id"))):
                    clauses = [*clauses, {"id": scope["barn_id"]}]   # a barn's own record names the barn by ``id``
                if (clauses and name in ("provider_brought_in_records", "provider_credential_answers")
                        and scope.get("record_id")):
                    # A record there written before core/provider_brought_in stored its key as ``id`` has only
                    # ``_id`` (#1525's rows, staging only): a hold naming that key covers it too, with nothing written.
                    # A licence number's own row (core.provider_credentials.ANSWERS) has only ``_id`` as well.
                    clauses = [*clauses, {"_id": scope["record_id"]}]
                if clauses and await db[name].find_one({"$and": [rows, {"$or": clauses}]}, {"_id": 1}):
                    covering.append(hold)
                    break
    except HoldsUnreadable:
        raise
    except Exception as exc:
        raise HoldsUnreadable() from exc
    return covering


async def held_account_ids(db, uids: Iterable[str], *, collections: Iterable[str]) -> set:
    """Which of these deleted accounts a legal hold covers for the rows a later step removes. Raises HoldsUnreadable
    when the holds cannot be read, so the pass removes nothing rather than something held."""
    if not await _all_active_holds(db):
        return set()
    names, held = list(collections), set()
    for uid in sorted(set(uids)):
        row = await db.users.find_one({"id": uid}, {"_id": 0, "id": 1, "barn_id": 1, "email": 1})
        if await deletion_holds(db, row or {"id": uid}, collections=names):
            held.add(uid)
    return held


async def anonymize_and_deactivate_user(
    db,
    user: Dict[str, Any],
    *,
    performed_by: Dict[str, Any],
    reason: Optional[str] = None,
) -> Dict[str, Any]:
    """Irreversibly scrub personal identifiers and deactivate the login.

    Preserves horses, invoices, and the audit trail with the deleted user's
    reference left as a tombstoned id rather than erased outright, pending an
    explicit founder-approved retention schedule (see the PIA's
    recommendations). Revokes guardian links where this account is the
    guardian and any active provider-horse grants.
    """
    uid = user["id"]
    # 21f: read again just before the first write, so a hold placed after the route's own check (while Stripe was read
    # and plans cancelled) still stops it. A hold placed after this read, in the milliseconds before a later step (the
    # grant revokes that rewrite horse rows, say), does not stop that step; the hourly retries then keep the rows it
    # covers.
    held = await deletion_holds(db, user)
    if held:
        raise AccountDeletionHeld(held)
    now = _now_iso()
    tombstone_email = f"deleted-{uid}@{_TOMBSTONE_DOMAIN}"
    unusable_hash = "!" + secrets.token_hex(32)  # never a valid bcrypt hash — login becomes impossible

    # First, while the account still has its address: afterwards nothing says which barns gave it as their contact, so
    # no later pass could finish this. It is therefore not a _step: a failure here stops the deletion, and the person
    # can try again. Not in the result either: a barn's manager reads that, and the barns can be other people's.
    named = _barns_naming_as_contact(user)
    if named:
        for name in _BARN_RECORDS:
            await db[name].update_many(named, {"$set": {"contact_email": ""}})
    # The same for a barn's interest queue: an interest linked to no account is found only by the address.
    from core import service_openings
    await service_openings.forget_person(db, uid, _address_as_typed(user))
    # And the requests they made to a provider or a barn, whether or not those features are on: a name left on one, or
    # a waiting one a provider can still answer, stops the deletion too. The hourly pass clears older deletions' rows.
    for _name, requests in _request_modules():
        await requests.forget_person(db, uid)

    await db.users.update_one(
        {"id": uid},
        {
            "$set": {
                "email": tombstone_email,
                "full_name": DELETED_NAME,
                "phone": None,
                "photo_url": None,
                "password_hash": unusable_hash,
                "account_status": "deleted",
                "deleted_at": now,
            },
            # Founder 21m (core/provider_brought_in): how owners and barns brought a provider in goes with them.
            "$unset": {"app_look": "", "provider_brought_in": "", "_google_account_key": "", "_google_link_generation": ""},
        },
    )
    await db.guardian_links.update_many(
        # "continuing": a guardian kept on past a rider's adulthood (FF-04-R013).
        {"guardian_user_id": uid, "status": {"$in": [GUARDIAN_LINK_ACTIVE, "continuing"]}},
        {"$set": {"status": "revoked", "revoked_at": now, "revoked_reason": "guardian_account_deleted"}},
    )
    # A deleted guardian keeps no horse-care standing either.
    await db.horses.update_many({"guardian_user_ids": uid}, {"$pull": {"guardian_user_ids": uid}})
    await db.horses.update_many({"guardian_user_id": uid}, {"$set": {"guardian_user_id": None}})
    await db.horse_provider_assignments.update_many(
        {"provider_user_id": uid, "status": "active"},
        {"$set": {"status": "revoked", "revoked_at": now, "revoked_reason": "provider_account_deleted"}},
    )
    # Subscription rows are billing ledger, kept like invoices with the
    # tombstoned id (both sources, FD-2026-09-11-03). They are stamped so
    # support can see the buyer is gone; a store subscription keeps running
    # at the store until the person cancels it there, and the RevenueCat
    # customer record is removed by support (docs/DATA_RETENTION_JOB.md).
    subscription_rows = await db.subscriptions.count_documents({"owner_user_id": uid})
    if subscription_rows:
        await db.subscriptions.update_many({"owner_user_id": uid}, {"$set": {"owner_deleted_at": now}})
    store_rows = [
        sub for sub in await db.subscriptions.find({"owner_user_id": uid}, {"_id": 0}).to_list(2000)
        if subscription_provider(sub) in ("apple", "google")
    ]

    # FF-04-R009: every membership row (mirror and invite) ends now, not at
    # the next startup backfill, so no membership reader treats this account
    # as a current member. The rows stay for attribution. This runs after
    # the revocations above so a failure here cannot leave them undone; the
    # tombstoned user row already reads as ended to every status check.
    try:
        await db[MEMBERSHIP_COLLECTION].update_many(
            {"user_id": uid, "membership_status": {"$ne": MEMBERSHIP_STATUS_ENDED}},
            {"$set": {"membership_status": MEMBERSHIP_STATUS_ENDED, "updated_at": now}},
        )
    except Exception:
        logger.exception("account deletion: membership rows for %s not ended", uid)
    # FF-04-R009: what this account gave or received ends with it. Each step
    # is separate and logged; a failure is stamped on the user row so support
    # can finish it (end_horse_grants_of_ended_accounts repeats the horse step).
    actor = {"id": performed_by.get("id"), "full_name": performed_by.get("full_name") or "EquineSync",
             "role": performed_by.get("role")}
    incomplete = []

    async def _step(name, run):
        try:
            await run()
        except Exception:
            logger.exception("account deletion: %s for %s not ended", name, uid)
            incomplete.append(name)

    # Owner horse grants (leases, ledger viewers), through each module's own
    # revoke. A suspension does not reach here; they keep running through one.
    await _step("horse_access_grants", lambda: _end_horse_access_grants(db, user, actor))
    # Staff grants: all it received; lesson cover and billing-program grants
    # it gave (invoice authority and draft preparation follow the grantee).
    await _step("staff_grants", lambda: _end_staff_grants(db, [uid], now))

    async def _delegations():
        from core.delegation import end_for_account
        await end_for_account(db, uid, now=now)
    await _step("delegations", _delegations)

    async def _health_review_grants():
        from core.care_health_review_grant import end_for_account
        await end_for_account(db, uid)
    await _step("health_review_grants", _health_review_grants)

    async def _review_delegations():
        from core.care_review_delegation import end_for
        await end_for(db, uid)
    await _step("review_delegations", _review_delegations)

    async def _trainer_horse_grants():
        from core.trainer_authority import end_for_account
        await end_for_account(db, uid)
    await _step("trainer_horse_grants", _trainer_horse_grants)

    async def _trainer_client_links():
        from core.trainer_clients import end_for_account
        await end_for_account(db, uid)
    await _step("trainer_client_links", _trainer_client_links)

    async def _rider_health():
        # FF-48-R005: rider health data does not outlive the account.
        from core.rider_health import purge_for_account
        await purge_for_account(db, uid, at=now)
    await _step(RIDER_HEALTH_STEP, _rider_health)  # retry_rider_health_purges finishes it

    async def _owner_tack():
        # B7 phase 1: a person's own tack list is their personal data, with no ledger role: it goes with them.
        await db.owner_tack_items.delete_many({"owner_user_id": uid})
    await _step(OWNER_TACK_STEP, _owner_tack)  # finish_removals_of_deleted_accounts finishes it

    async def _recurring_orders():
        # B7 phase 4: a person's own Recurring orders are their personal data, with no ledger role: they go with them.
        await db.recurring_orders.delete_many({"owner_user_id": uid})
    await _step(RECURRING_ORDERS_STEP, _recurring_orders)  # finish_removals_of_deleted_accounts finishes it

    async def _report_settings():
        # FF-37-R002: a saved report setting holds a name the person typed and a report definition, never rows: their
        # personal data with no ledger role, in every barn, so it goes with them (whether or not the switch is on).
        await db.report_settings.delete_many({"owner_user_id": uid})
    await _step(REPORT_SETTINGS_STEP, _report_settings)  # finish_removals_of_deleted_accounts finishes it

    async def _assistant_counts():
        # Step 1c: the person's daily counts of questions to the AI assistant are numbers about them with no ledger role:
        # they go with them. Their barn's counts, which hold no user_id, stay with the barn.
        await db.assistant_daily_counts.delete_many({"user_id": uid})
    await _step(ASSISTANT_COUNTS_STEP, _assistant_counts)  # finish_removals_of_deleted_accounts finishes it

    async def _assistant_reports():
        # Step 1d: the answers they reported from the AI assistant hold the conversation they sent with each, their
        # words and the assistant's, with no ledger role: they go with them.
        await db.assistant_answer_reports.delete_many({"user_id": uid})
    await _step(ASSISTANT_REPORTS_STEP, _assistant_reports)  # finish_removals_of_deleted_accounts finishes it

    async def _role_profiles():
        # Their details on the profile they filled in for their role, whatever role they have now.
        await _clear_profiles(db, uid, {"open": 0, "cleared": 0})
    await _step(ROLE_PROFILES_STEP, _role_profiles)  # clear_profiles_of_deleted_accounts finishes it

    async def _provider_brought_in():
        # Founder 21m: the record of how owners and barns brought a provider in (core/provider_brought_in) is the
        # provider's own and goes with them. Rows naming this person as the one who brought someone else in
        # (by_user_id) stay with that provider, as history of the share, like the grants the person gave.
        await db.provider_brought_in_records.delete_many({"provider_user_id": uid})
        await _remove_share_mark(db, uid)   # after the tombstone (above), so a racing mark is removed or refused
    await _step(PROVIDER_BROUGHT_IN_STEP, _provider_brought_in)  # finish_removals_of_deleted_accounts finishes it

    async def _provider_credentials():
        # Board #1708 (the lead, 24 Nov 2026): a licence check is a record of a check. It is kept, minimised and
        # stamped for the seven-year clock; a claim still waiting is withdrawn; the number's own rows are removed.
        from core import provider_credentials
        await provider_credentials.close_for_deleted_account(db, uid, at=now)
    await _step(PROVIDER_CREDENTIALS_STEP, _provider_credentials)  # close_credentials_of_deleted_accounts finishes it

    async def _testimonial_consents():
        # FF-43-R005 (e), the lead on #1672 (8131759562): a consent the person is the subject of is revoked with
        # "Account ended" if it is still waiting or in force, and every one of theirs is stamped for the retention
        # window. A guardian's deletion revokes nothing. With PROVIDER_FEATURES=testimonial_consents off, as before.
        from core import testimonial_consents
        if testimonial_consents.enabled():
            await testimonial_consents.end_for_deleted_account(db, uid, at=now)
    await _step(TESTIMONIAL_CONSENTS_STEP, _testimonial_consents)  # end_consents_of_deleted_accounts finishes it
    # FF-28-R008: who they blocked, who blocked them, and their contact gates, in every barn.
    await _step(CONTACT_BLOCKS_STEP, lambda: _remove_contact_blocks(db, uid))  # clear_contact_blocks_of_deleted_accounts

    async def _gmail():
        # FF-05-R009: a Gmail grant given for inbox import is revoked at
        # Google and its sealed token deleted now, not at the 90-day purge.
        # Google failures are logged inside; a database error lands here and
        # revoke_gmail_of_deleted_accounts finishes it (hourly, through
        # finish_removals_of_deleted_accounts).
        from core.inbox_gmail import revoke_for_user
        await revoke_for_user(db, uid)
    await _step(GMAIL_STEP, _gmail)
    if incomplete:
        try:
            await db.users.update_one({"id": uid}, {"$set": {"deletion_cleanup_incomplete": incomplete,
                                                             "deletion_cleanup_at": now}})
        except Exception:
            logger.exception("account deletion: could not record incomplete cleanup for %s", uid)

    return {
        "deleted_at": now,
        "user_id": uid,
        "performed_by_user_id": performed_by.get("id"),
        "reason": reason,
        "subscription_rows_marked": int(subscription_rows),
        "store_subscription_rows": len(store_rows),
        "revenuecat_customer_deletion_required": bool(store_rows),
    }
