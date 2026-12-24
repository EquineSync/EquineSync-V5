"""core/horse_ledger_grants.py — horse-ledger access grants (FD-2026-09-09-27)
and the owner's control over who receives what (FD-2026-09-09-28).

Founder decision FD-2026-09-09-27 (docs/FOUNDER_DECISIONS_2026-09-09.md,
10 Sep 2026), generalising the FD-08 leasee grant (core/leasee_grants.py):

* Horse owners and trainers, and barn owners (``admin``) and barn managers,
  may grant vets, farriers, and other providers access to the horse's
  ledger, and prospective trainers, boarding facilities, and prospective
  buyers or lessees when the horse is listed for sale or lease.
* The granting party may redact owner-identifying and similar non-material
  information. No user may remove or hide information material to a buyer,
  lessee, or trainer (farrier records of foundering or repeated abscesses,
  vet records, injuries, daily checks, alerts, the care profile).
* The horse owner may remove any party at any time. Removal is not
  retroactive: the removed user keeps what they already hold (records they
  authored, invoices and payments made or due). Nothing is deleted.
* Removing a barn owner, barn manager, or trainer (a *custodian*) requires
  the horse owner to state why; if the owner's platform access rests on the
  horse's attachment to the facility, the owner must first hold a Horse
  Owner account or be added to another custodian's subscription; another
  custodian may initiate the removal; it is final only when the owner
  approves the transfer of care to the new authorized party.

Shape
-----
``horse_access_grants`` rows with ``grant_type: "ledger_view"`` sit beside the
FD-08 ``lessee`` rows:

    id, barn_id, horse_id, grant_type, category, grantee_user_id | grantee_email,
    granted_by_user_id, granted_by_role, status, scope ["read"], redactions[],
    listing_state_at_grant, starts_at, ends_at, note, history[],
    retained_after_revocation, created_at, updated_at, activated_at,
    revoked_at, revoked_by_user_id, revoke_reason

An active grant puts the grantee's user id into the horse's
``ledger_viewer_user_ids`` list; the granted read (``compose_granted_view``)
and the provider reads (core/provider_access.py, which folds ``provider``
grants into the RF10 grant rows) key on the grant rows themselves.

``custodian_removal_requests`` rows carry the FD-27 removal workflow; an
approved removal puts the removed user into the horse's
``removed_custodian_user_ids`` list, which the ledger reads refuse.

The horse's ``listing`` field (``{"state", "set_by_user_id", "set_at"}``)
gates the prospective categories.
"""
from __future__ import annotations

from core.access_editor_commands import update_one as access_update, insert_grant_pending, finalize_grant

import hashlib
import json
import uuid
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core import audit
from core import leasee_grants as fd08
from core.account_memberships import ACCOUNT_TYPE_INDIVIDUAL_OWNER, MEMBERSHIP_COLLECTION
from core.provider_access import PROVIDER_ROLES
from core.retained_archive import not_archived

DECISION = "FD-2026-09-09-27"
OWNER_DECISION = "FD-2026-09-09-28"

COLLECTION = fd08.COLLECTION
GRANT_TYPE = "ledger_view"
HORSE_FIELD = "ledger_viewer_user_ids"
REMOVED_FIELD = "removed_custodian_user_ids"
LISTING_FIELD = "listing"
REMOVAL_COLLECTION = "custodian_removal_requests"

STATUS_PENDING = fd08.STATUS_PENDING
STATUS_ACTIVE = fd08.STATUS_ACTIVE
STATUS_REVOKED = fd08.STATUS_REVOKED
STATUS_EXPIRED = fd08.STATUS_EXPIRED

SCOPE = ["read"]

# --- categories -----------------------------------------------------------------------

CATEGORY_PROVIDER = "provider"
CATEGORY_PROSPECTIVE_TRAINER = "prospective_trainer"
CATEGORY_BOARDING_FACILITY = "boarding_facility"
CATEGORY_PROSPECTIVE_BUYER = "prospective_buyer"
CATEGORY_PROSPECTIVE_LESSEE = "prospective_lessee"
CATEGORIES = (CATEGORY_PROVIDER, CATEGORY_PROSPECTIVE_TRAINER, CATEGORY_BOARDING_FACILITY,
              CATEGORY_PROSPECTIVE_BUYER, CATEGORY_PROSPECTIVE_LESSEE)

CATEGORY_LABELS = {
    CATEGORY_PROVIDER: "Vet, farrier, or other provider",
    CATEGORY_PROSPECTIVE_TRAINER: "Prospective trainer",
    CATEGORY_BOARDING_FACILITY: "Boarding facility",
    CATEGORY_PROSPECTIVE_BUYER: "Prospective buyer",
    CATEGORY_PROSPECTIVE_LESSEE: "Prospective lessee",
}

# Accounts a category may be granted to.
GRANTEE_ROLES = {
    CATEGORY_PROVIDER: frozenset(PROVIDER_ROLES),
    CATEGORY_PROSPECTIVE_TRAINER: frozenset({"trainer"}),
    CATEGORY_BOARDING_FACILITY: frozenset({"admin", "barn_manager"}),
    CATEGORY_PROSPECTIVE_BUYER: frozenset({"horse_owner", "parent", "rider", "trainer", "admin", "barn_manager"}),
    CATEGORY_PROSPECTIVE_LESSEE: frozenset({"horse_owner", "parent", "rider", "trainer", "admin", "barn_manager"}),
}

# --- listing state ----------------------------------------------------------------------

LISTING_NOT_LISTED = "not_listed"
LISTING_FOR_SALE = "for_sale"
LISTING_FOR_LEASE = "for_lease"
LISTING_FOR_SALE_OR_LEASE = "for_sale_or_lease"
LISTING_STATES = (LISTING_NOT_LISTED, LISTING_FOR_SALE, LISTING_FOR_LEASE, LISTING_FOR_SALE_OR_LEASE)
LISTED_STATES = frozenset({LISTING_FOR_SALE, LISTING_FOR_LEASE, LISTING_FOR_SALE_OR_LEASE})

# The prospective categories need the horse listed; buyers need a sale listing,
# lessees a lease listing. Providers never need a listing.
LISTING_REQUIRED = {
    CATEGORY_PROSPECTIVE_TRAINER: LISTED_STATES,
    CATEGORY_BOARDING_FACILITY: LISTED_STATES,
    CATEGORY_PROSPECTIVE_BUYER: frozenset({LISTING_FOR_SALE, LISTING_FOR_SALE_OR_LEASE}),
    CATEGORY_PROSPECTIVE_LESSEE: frozenset({LISTING_FOR_LEASE, LISTING_FOR_SALE_OR_LEASE}),
}

# --- redaction: identity-only allowlist ---------------------------------------------------

# What a grantor may withhold: who owns and pays for the horse, and how to
# reach them. Nothing about the horse itself.
REDACTIONS: Dict[str, Dict[str, Any]] = {
    "owner_identity": {
        "label": "Owner identity",
        "fields": ("owner_id", "primary_owner_id", "secondary_owner_ids", "owner_user_id", "owner_user_ids",
                   "ownership_structure", "owner_name", "owner_email", "owner_phone", "owner_contact",
                   "guardian_user_id", "guardian_user_ids"),
    },
    "billing_identity": {
        "label": "Billing and insurance identity",
        "fields": ("insurance", "purchase_price", "billing_account_id", "payment_profile_id", "billing_notes"),
    },
    "emergency_contacts": {
        "label": "Emergency contacts",
        "fields": ("emergency_contact_ids", "emergency_contacts"),
    },
}
REDACTION_KEYS = tuple(REDACTIONS)
# Who a redaction hides can also sit inside an object on the horse: the owner who set the emergency veterinary
# authorization (routes/safeguarding.py, owner-only) is named on it, and whether they set it as a minor owner's guardian
# (set_as, FF-10-R008), which says the owner is a minor. Dropped with the redaction, and the object kept.
# #1588: the authorization's procedure approvals (core/emergency_procedures) hold the horse's insurance, which
# billing_identity withholds, and the owner's alternate contact, a person close to the owner whom emergency_contacts and
# owner_identity each withhold.
NESTED_REDACTIONS: Dict[str, Dict[str, tuple]] = {
    "owner_identity": {"emergency_vet_authorization": ("updated_by_name", "updated_by_user_id", "set_as",
                                                    "alternate_contact")},
    "billing_identity": {"emergency_vet_authorization": ("insurance",)},
    "emergency_contacts": {"emergency_vet_authorization": ("alternate_contact",)},
}

# What no issuer can redact from a granted view (FD-27 no-hide rule). These
# names are the sections of ``compose_granted_view``; a redaction request that
# names any of them, or anything outside ``REDACTIONS``, is refused. Provider
# visit notes are the exception to "always part of": a share carries them only
# when the owner side issued it (the founder, 31 Oct 2026; share_carries_provider_notes).
MATERIAL_RECORDS = ("care_profile", "health", "farrier_history", "provider_visit_notes", "daily_checks",
                    "alerts", "equipment", "service_providers", "injuries", "vet_records", "medications")
NO_HIDE_RULE = ("Information material to a buyer, lessee, or trainer cannot be hidden: care, farrier, vet, "
                "injury, daily-check, and alert records are always part of a granted view. Only owner identity, "
                "billing identity, and emergency contacts may be redacted. Provider visit notes are included only "
                "in a share from the horse's owner (or a minor owner's guardian who can share for them).")

# --- custodian removal ----------------------------------------------------------------------

CUSTODIAN_ROLES = ("trainer", "admin", "barn_manager")
REMOVAL_PENDING = "pending_owner_approval"
REMOVAL_BLOCKED = "blocked_account_standing"
REMOVAL_APPROVED = "approved"
REMOVAL_CANCELLED = "cancelled"
# FF-07-R006: approval claims the request first; the horse change and the
# chosen grant ends follow, then the request is marked approved. A request left
# ``approving`` (a failure in between) is finished by approving it again.
REMOVAL_APPROVING = "approving"
# Founder, 8 Nov 2026 22:29Z (item 2, #1187): an owner may undo a removal. The transfer of care stays as it was; only the
# FD-27 fence on that person is lifted (undo_removal). Behind HLC_FEATURES=removal_undo.
REMOVAL_UNDONE = "undone"
REMOVAL_STATUSES = (REMOVAL_PENDING, REMOVAL_BLOCKED, REMOVAL_APPROVING, REMOVAL_APPROVED, REMOVAL_CANCELLED,
                    REMOVAL_UNDONE)
REMOVAL_OPEN = (REMOVAL_PENDING, REMOVAL_BLOCKED)
# FF-07-R006: a request whose custodian no longer holds the custody it named
# (the trainer was replaced, the manager left the barn) stays open but is held:
# approval refuses it until the owner reviews it again (or cancels it).
STALE_CODE = "removal_stale_rereview"
STALE_MESSAGE = ("This person no longer holds the role this request named, so nothing was removed. Cancel this "
                 "request, and open a new one if a removal is still needed.")
REMOVAL_GRANT_END_REASON = "Ended with the transfer of care"
TASK_TERMINAL_STATUSES = ("completed", "skipped", "cancelled")
REMOVAL_REASON_MIN = 5
ACCOUNT_STANDING_REMEDY = (
    "This horse owner's platform access rests on the horse's attachment to this facility. Before the removal "
    "can be approved the owner must sign up for a Horse Owner account, or be added to another barn admin's, "
    "barn manager's, or trainer's subscription."
)

now_utc = fd08.now_utc
iso = fd08.iso
parse_iso = fd08.parse_iso
effective_status = fd08.effective_status
is_owner_of = fd08.is_owner_of
is_assigned_trainer = fd08.is_assigned_trainer
has_oversight = fd08.has_oversight


def new_id() -> str:
    return f"hlg_{uuid.uuid4().hex}"


def _role(user: Dict[str, Any]) -> str:
    return (user.get("role") or "").strip().lower()


def _history(event: str, actor_id: Optional[str], now: datetime, **extra) -> Dict[str, Any]:
    return {"at": iso(now), "event": event, "actor_user_id": actor_id, **extra}


# --- who may do what ------------------------------------------------------------------------

# What is_removed_custodian reads, for a projection on the horses collection.
FENCE_FIELDS = {REMOVED_FIELD: 1, **{field: 1 for field in (*fd08.OWNER_FIELDS, *fd08.OWNER_LIST_FIELDS)}}


def fences_nobody(horse: Dict[str, Any]) -> bool:
    """Nobody is on the horse's removed list, so ``is_removed_custodian`` is False for everyone on it: a check asked of
    several horses may give every such horse one answer (``core.delegation.require_for_horse_ids``)."""
    return not horse.get(REMOVED_FIELD)


def is_removed_custodian(user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """On the horse's removed list and not one of its owners: the fence never reaches an owner (FD-27). A row read without
    the owner fields answers as if the person owned nothing, so a projection takes ``FENCE_FIELDS``."""
    return bool(user.get("id")) and user.get("id") in (horse.get(REMOVED_FIELD) or []) and not is_owner_of(user, horse)


owner_standing = fd08.owner_standing
acts_as_owner = fd08.acts_as_owner
reads_as_owner = fd08.reads_as_owner


def grantor_role(user: Dict[str, Any], horse: Dict[str, Any], *, owner: Optional[bool] = None) -> Optional[str]:
    """``owner``, ``trainer``, ``admin`` (the barn owner), or ``barn_manager``
    when the user may grant on this horse; None otherwise. A custodian the
    owner has removed from the horse may not grant. ``owner``: as read by
    ``acts_as_owner`` (FF-07-R001)."""
    if is_removed_custodian(user, horse):
        return None
    return fd08.grantor_role(user, horse, owner=owner)


def may_revoke(user: Dict[str, Any], horse: Dict[str, Any], grant: Dict[str, Any], *,
               owner: Optional[bool] = None) -> bool:
    """The owner may remove any party at any time; a trainer only the grants
    they issued; barn owners and managers any."""
    if is_removed_custodian(user, horse):
        return False
    return fd08.may_revoke(user, horse, grant, owner=owner)


def may_view(user: Dict[str, Any], horse: Dict[str, Any], *, owner: Optional[bool] = None) -> bool:
    return grantor_role(user, horse, owner=owner) is not None


def custodian_role_of(user: Dict[str, Any], horse: Dict[str, Any]) -> Optional[str]:
    """The custody this user holds over the horse: ``trainer`` when assigned,
    ``admin`` or ``barn_manager`` when a facility role in the horse's barn."""
    role = _role(user)
    if role == "trainer" and is_assigned_trainer(user, horse):
        return "trainer"
    if role in ("admin", "barn_manager") and user.get("barn_id") == horse.get("barn_id"):
        return role
    return None


# --- listing --------------------------------------------------------------------------------

def listing_state(horse: Dict[str, Any]) -> str:
    listing = horse.get(LISTING_FIELD) if isinstance(horse.get(LISTING_FIELD), dict) else {}
    state = (listing or {}).get("state") or LISTING_NOT_LISTED
    return state if state in LISTING_STATES else LISTING_NOT_LISTED


def in_effect(grant: Dict[str, Any], horse: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    """FF-07-R004: a grant gives access only while it is active and unexpired
    and, for a prospective category, while the horse's listing still admits it.
    Withdrawing the listing stops prospective access at once, without a write."""
    if effective_status(grant, now) != STATUS_ACTIVE:
        return False
    category = grant.get("category")
    return category not in LISTING_REQUIRED or listing_allows(category, listing_state(horse))


def listing_allows(category: str, state: str) -> bool:
    required = LISTING_REQUIRED.get(category)
    return True if required is None else state in required


def listing_requirement(category: str) -> Optional[str]:
    if category == CATEGORY_PROSPECTIVE_BUYER:
        return "listed for sale"
    if category == CATEGORY_PROSPECTIVE_LESSEE:
        return "listed for lease"
    if category in LISTING_REQUIRED:
        return "listed for sale or lease"
    return None


async def set_listing(db, *, horse: Dict[str, Any], actor: Dict[str, Any], state: str, request=None,
                      now: Optional[datetime] = None, owner: Optional[bool] = None) -> Dict[str, Any]:
    if state not in LISTING_STATES:
        raise ValueError(f"listing state must be one of {', '.join(LISTING_STATES)}")
    current = now or now_utc()
    listing = {"state": state, "set_by_user_id": actor.get("id"), "set_by_role": grantor_role(actor, horse, owner=owner),
               "set_at": iso(current)}
    await access_update(db, "horses", {"id": horse["id"]}, {"$set": {LISTING_FIELD: listing}}, final_result={"horse_id":horse["id"]})
    await audit.record(
        action="horse_listing.updated", user=actor, request=request, barn_id=horse.get("barn_id"),
        resource_type="horse", resource_id=horse.get("id"),
        metadata={"state": state, "previous_state": listing_state(horse)},
    )
    return listing


# --- redaction ------------------------------------------------------------------------------

# Providers 5c (founder 20d and 20g, lead 9 Nov 2026): a provider with access sees the horse's owner by default, and an
# owner may still hide billing identity or emergency contacts from them, never the owner identity. Only new provider
# grants: a hide an owner already set stays (no migration), and every other category keeps every hide. Behind
# PROVIDER_FEATURES=provider_identity_shown.
IDENTITY_SHOWN_FEATURE = "provider_identity_shown"
SHOWN_TO_PROVIDERS = ("owner_identity",)
PROVIDER_IDENTITY_RULE = ("A provider with access to a horse sees who owns it, so owner identity can't be hidden from "
                          "them. Billing identity and emergency contacts may still be hidden.")


def identity_shown_enabled(env=None) -> bool:
    from core import provider_features
    return provider_features.enabled(IDENTITY_SHOWN_FEATURE, env)


def hideable(category: Optional[str], env=None) -> tuple:
    """The redactions a grant of this category may carry."""
    if category == CATEGORY_PROVIDER and identity_shown_enabled(env):
        return tuple(k for k in REDACTION_KEYS if k not in SHOWN_TO_PROVIDERS)
    return REDACTION_KEYS


def provider_hides(redactions: Iterable[str], env=None) -> List[str]:
    """A departing provider's hides carried onto their successor's new grant: those a provider grant may still choose
    (all of them, unchanged, while the switch is off)."""
    if not identity_shown_enabled(env):
        return list(redactions)
    keep = hideable(CATEGORY_PROVIDER, env)
    return [k for k in redactions if k in keep]


def validate_redactions(redactions: Optional[Iterable[str]], category: Optional[str] = None) -> List[str]:
    """The identity-only allowlist. Anything else, and any attempt to name a
    material record, is refused with the no-hide rule; owner identity on a new
    provider grant, while provider_identity_shown is on, with its own rule."""
    allowed = hideable(category)
    out: List[str] = []
    for key in redactions or []:
        key = (key or "").strip()
        if not key:
            continue
        if key not in REDACTIONS:
            raise ValueError(NO_HIDE_RULE)
        if key not in allowed:
            raise ValueError(PROVIDER_IDENTITY_RULE)
        if key not in out:
            out.append(key)
    return out


def redacted_fields(redactions: Iterable[str]) -> List[str]:
    fields: List[str] = []
    for key in redactions or []:
        for f in REDACTIONS.get(key, {}).get("fields", ()):
            if f not in fields:
                fields.append(f)
    return fields


def redact_horse(horse: Dict[str, Any], redactions: Iterable[str]) -> Dict[str, Any]:
    redactions = list(redactions or [])
    drop = set(redacted_fields(redactions))
    out = {k: v for k, v in (horse or {}).items() if k not in drop}
    for key in redactions:
        for parent, inner in NESTED_REDACTIONS.get(key, {}).items():
            if isinstance(out.get(parent), dict):
                out[parent] = {k: v for k, v in out[parent].items() if k not in inner}
    return out


# --- documents --------------------------------------------------------------------------------

RETAINED_AFTER_REVOCATION = {
    "authored_records": True,
    "invoices_and_payments_made_or_due": True,
    "note": "Revocation ends forward access only; nothing the removed party authored or is owed is removed.",
}


def new_grant(*, horse: Dict[str, Any], grantor: Dict[str, Any], grantor_kind: str, category: str,
              grantee_user_id: Optional[str], grantee_email: Optional[str], redactions: List[str],
              ends_at: Optional[str], note: Optional[str], now: datetime,
              review: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    ts = iso(now)
    status = STATUS_ACTIVE if grantee_user_id else STATUS_PENDING
    review = review or {}
    return {
        "id": new_id(),
        "barn_id": horse.get("barn_id"),
        "horse_id": horse.get("id"),
        "grant_type": GRANT_TYPE,
        "category": category,
        "grantee_user_id": grantee_user_id,
        "grantee_email": (grantee_email or "").strip().lower() or None,
        "granted_by_user_id": grantor.get("id"),
        "granted_by_role": grantor_kind,
        "status": status,
        "scope": list(SCOPE),
        "redactions": list(redactions),
        "listing_state_at_grant": listing_state(horse),
        "starts_at": ts,
        "ends_at": ends_at,
        "note": (note or "").strip() or None,
        "history": [_history("granted", grantor.get("id"), now, granted_by_role=grantor_kind, category=category,
                             status=status, redactions=list(redactions), ends_at=ends_at)],
        "retained_after_revocation": dict(RETAINED_AFTER_REVOCATION),
        "created_at": ts,
        "updated_at": ts,
        "activated_at": ts if status == STATUS_ACTIVE else None,
        "revoked_at": None,
        "revoked_by_user_id": None,
        "revoke_reason": None,
        # FF-07-R003: what the grantor reviewed before issuing (None for the
        # system grants a provider's accepted client request or succession makes).
        "purpose": review.get("purpose"),
        "projection_version": review.get("projection_version"),
        "reviewed_generated_at": review.get("generated_at"),
    }


VIEW_KEYS = ("id", "barn_id", "horse_id", "grant_type", "category", "grantee_user_id", "grantee_email",
             "granted_by_user_id", "granted_by_role", "scope", "redactions", "listing_state_at_grant", "starts_at",
             "ends_at", "note", "retained_after_revocation", "created_at", "updated_at", "activated_at",
             "revoked_at", "revoked_by_user_id", "revoke_reason", "history", "purpose", "projection_version",
             "reviewed_generated_at", "extended_review")


def view(grant: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    out = {k: grant.get(k) for k in VIEW_KEYS}
    out["status"] = effective_status(grant, now)
    out["category_label"] = CATEGORY_LABELS.get(grant.get("category"), grant.get("category"))
    out["redacted_fields"] = redacted_fields(grant.get("redactions") or [])
    # FF-07-R003 with Providers 5a (lead, 11 Nov 2026): what was reviewed, and until when. The first review covered the
    # end it was issued with; an extension is confirmed separately (extended_review) and never claimed by that review.
    first = next((h for h in grant.get("history") or [] if h.get("event") == "granted"), {})
    extended = grant.get("extended_review") or {}
    out["review"] = {"reviewed": bool(grant.get("projection_version")), "first_review_ends_at": first.get("ends_at"),
                     "extension_confirmed_until": extended.get("ends_at"),
                     "covers_until": extended.get("ends_at") or first.get("ends_at")}
    return out


# --- writes -------------------------------------------------------------------------------------

async def _add_viewer(db, horse_id: str, user_id: str) -> None:
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0, HORSE_FIELD: 1})
    current = list((horse or {}).get(HORSE_FIELD) or [])
    if user_id not in current:
        current.append(user_id)
        await access_update(db, "horses", {"id": horse_id}, {"$set": {HORSE_FIELD: current}})


async def _remove_viewer(db, horse_id: str, user_id: Optional[str]) -> None:
    if not user_id:
        return
    other = await db[COLLECTION].find_one(
        {"horse_id": horse_id, "grant_type": GRANT_TYPE, "grantee_user_id": user_id, "status": STATUS_ACTIVE},
        {"_id": 0, "id": 1})
    if other:
        return
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0, HORSE_FIELD: 1})
    current = [u for u in ((horse or {}).get(HORSE_FIELD) or []) if u != user_id]
    await access_update(db, "horses", {"id": horse_id}, {"$set": {HORSE_FIELD: current}})


async def grant(db, *, horse: Dict[str, Any], grantor: Dict[str, Any], grantor_kind: str, category: str,
                grantee: Optional[Dict[str, Any]], grantee_email: Optional[str], redactions: Iterable[str],
                ends_at: Optional[str], note: Optional[str], request=None,
                now: Optional[datetime] = None, review: Optional[Dict[str, Any]] = None,
                carried: bool = False, brought_in_via: str = "ledger_share") -> Dict[str, Any]:
    """``carried``: for a caller that passes only hides already in force on the grantee (a handover's successor), so
    they are checked against the allowlist only, not against what a new provider grant may choose (5c): a hide that
    exists stays. grant() does not check that they are in force; the caller does.

    ``brought_in_via``: how an owner or a barn brought a provider in, recorded on a provider grantee's account
    (core/provider_brought_in, founder 21m): a share, or a handover (``succession``). Recorded only; it changes no
    trial and no screen (the lead, 15 Nov 2026: PF-1, PF-2 are the founder's)."""
    current = now or now_utc()
    doc = new_grant(horse=horse, grantor=grantor, grantor_kind=grantor_kind, category=category,
                    grantee_user_id=(grantee or {}).get("id"),
                    grantee_email=grantee_email or (grantee or {}).get("email"),
                    redactions=validate_redactions(redactions, None if carried else category), ends_at=ends_at, note=note, now=current,
                    review=review)
    staged = await insert_grant_pending(db, COLLECTION, doc)
    if doc["status"] == STATUS_ACTIVE:
        await _add_viewer(db, horse["id"], doc["grantee_user_id"])
    if staged: await finalize_grant(db, COLLECTION, doc)
    await audit.record(
        action="ledger_grant.created", user=grantor, request=request, barn_id=horse.get("barn_id"),
        resource_type="horse_access_grant", resource_id=doc["id"],
        metadata={"horse_id": horse.get("id"), "category": category, "grantee_user_id": doc["grantee_user_id"],
                  "grantee_email_domain": (doc["grantee_email"].split("@")[-1] if doc["grantee_email"] else None),
                  "granted_by_role": grantor_kind, "status": doc["status"], "redactions": doc["redactions"],
                  "listing_state": doc["listing_state_at_grant"], "ends_at": ends_at,
                  "reviewed": bool(doc["projection_version"]), "projection_version": doc["projection_version"]},
    )
    if doc["grantee_user_id"]:
        from core import provider_brought_in
        await provider_brought_in.record(db, provider_user_id=doc["grantee_user_id"], by_user_id=grantor.get("id"),
                                         via=brought_in_via, grant_id=doc["id"], at=doc["created_at"])
    return doc


async def revoke(db, *, grant_row: Dict[str, Any], actor: Dict[str, Any], reason: str, request=None,
                 audit_barn_id: Optional[str] = None,
                 now: Optional[datetime] = None, final: bool = True) -> Dict[str, Any]:
    """Non-retroactive: forward access ends; nothing the grantee authored or
    is owed is touched (``retained_after_revocation`` says so on the row).
    ``final=False`` when the revoke is one step of a larger command (a
    custodian removal), so it never carries that command's completion proof."""
    current = now or now_utc()
    history = list(grant_row.get("history") or []) + [
        _history("revoked", actor.get("id"), current, reason=reason, previous_status=grant_row.get("status"),
                 retained=dict(RETAINED_AFTER_REVOCATION))]
    await access_update(db, COLLECTION,
        {"id": grant_row["id"]},
        {"$set": {"status": STATUS_REVOKED, "revoked_at": iso(current), "revoked_by_user_id": actor.get("id"),
                  "revoke_reason": reason, "history": history, "updated_at": iso(current),
                  "retained_after_revocation": dict(RETAINED_AFTER_REVOCATION)}},
        final_result={"id":grant_row["id"],"status":STATUS_REVOKED} if final and not grant_row.get("grantee_user_id") else None,
    )
    await _remove_viewer(db, grant_row["horse_id"], grant_row.get("grantee_user_id"))
    # The lead, 15 Nov 2026: filed under the barn where it was ended (the horse's now, from the route and the removal
    # approval), so the barn the horse left never reads who ended it there or why. Filed away from the grant's own
    # barn, it carries no grantee account id: that barn's readers see another barn's grantee by name alone.
    filed = audit_barn_id or grant_row.get("barn_id")
    elsewhere = bool(audit_barn_id) and audit_barn_id != grant_row.get("barn_id")
    await audit.record(
        action="ledger_grant.revoked", user=actor, request=request, barn_id=filed,
        resource_type="horse_access_grant", resource_id=grant_row["id"],
        metadata={"horse_id": grant_row.get("horse_id"), "category": grant_row.get("category"),
                  **({} if elsewhere else {"grantee_user_id": grant_row.get("grantee_user_id")}), "reason": reason,
                  "previous_status": grant_row.get("status"), "retroactive": False},
    )
    return await db[COLLECTION].find_one({"id": grant_row["id"]}, {"_id": 0})


# Providers 5a (lead, 11 Nov 2026, option C): the owner side extends a provider's access in place, rather than revoking
# and reissuing it. Only later, only provider access, only while it is active. Behind PROVIDER_FEATURES=grant_extension.
EXTEND_FEATURE = "grant_extension"


def extend_enabled(env=None) -> bool:
    from core import provider_features
    return provider_features.enabled(EXTEND_FEATURE, env)


def may_extend(grant_row: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    """Provider access, active now, with an end date to move later (access with no end date has nothing to extend)."""
    return (grant_row.get("category") == CATEGORY_PROVIDER and effective_status(grant_row, now) == STATUS_ACTIVE
            and bool(grant_row.get("ends_at")))


def extension_terms(grant_row: Dict[str, Any], new_end: datetime) -> Dict[str, Any]:
    """What the person extending confirms (lead, 11 Nov 2026): exactly what the review showed for this grant, with the
    new end. The view doesn't change; how long it lasts does, and records added later are included all along."""
    return {"grant_id": grant_row.get("id"), "category_label": CATEGORY_LABELS.get(grant_row.get("category")),
            "purpose": grant_row.get("purpose"), "previous_ends_at": grant_row.get("ends_at"), "ends_at": iso(new_end),
            "redacted_fields": redacted_fields(grant_row.get("redactions") or []),
            "limitations": [NO_HIDE_RULE, LIVE_VIEW_NOTE, REVOCATION_LIMIT]}


def check_extend(grant_row: Dict[str, Any], ends_at: Any, now: datetime) -> datetime:
    """The new end, or ShareRefused: active provider access with an end date (effective status, so access whose end
    has passed is never revived), and a new end later than both the current one and now. Run before an editor command
    claims its receipt (core/access_editor_commands.validate) and again inside extend, so a mistake is refused, never
    held pending."""
    new_end = parse_iso(ends_at) if isinstance(ends_at, str) else None
    if not new_end:
        raise ShareRefused(422, "ends_at must be an ISO-8601 timestamp")
    if not may_extend(grant_row, now):
        raise ShareRefused(409, "Only active provider access with an end date can be extended.")
    old_end = parse_iso(grant_row["ends_at"])
    if not old_end or new_end <= old_end or new_end <= now:
        raise ShareRefused(422, "The new end date must be later than the current one.")
    return new_end


async def check_grantee_standing(db, grant_row: Dict[str, Any]) -> None:
    """The recipient may still hold this access, as check_share requires when it is issued: an account whose membership
    ended, or that no longer holds a role this category admits, isn't given more time."""
    from core.account_memberships import (MEMBERSHIP_STATUS_ENDED, PRINCIPAL_STATUS_PROJECTION,
                                          membership_status_for_user)
    grantee = await db.users.find_one({"id": grant_row.get("grantee_user_id")},
                                      {"_id": 0, "id": 1, "role": 1, **PRINCIPAL_STATUS_PROJECTION})
    if not grantee or membership_status_for_user(grantee) == MEMBERSHIP_STATUS_ENDED:
        raise ShareRefused(409, "That account is no longer active, so its access can't be extended.")
    if (grantee.get("role") or "").strip().lower() not in GRANTEE_ROLES.get(grant_row.get("category"), ()):
        raise ShareRefused(409, "That account no longer holds a role this access is for, so it can't be extended.")


async def extend(db, *, grant_row: Dict[str, Any], actor: Dict[str, Any], ends_at: Any, request=None,
                 now: Optional[datetime] = None, confirmed: bool = False) -> Dict[str, Any]:
    """Move a provider grant's end date later, in place: the same grant, the same terms and view, a later end. Recorded
    in the grant's history (from and to) and audited. Refused with ShareRefused when it isn't provider access active now
    with an end date, or the new end isn't later than both the current one and now. The write is conditional on the
    end date it read, so two extensions at once never both apply."""
    current = now or now_utc()
    if confirmed is not True:   # the lead: the person extending confirms what the review showed (extension_terms)
        raise ShareRefused(422, "Confirm what the extension means before extending.")
    new_end = check_extend(grant_row, ends_at, current)
    await check_grantee_standing(db, grant_row)
    history = list(grant_row.get("history") or []) + [
        _history("extended", actor.get("id"), current, previous_ends_at=grant_row["ends_at"], ends_at=iso(new_end),
                 confirmed=True)]
    # The first review's stamp (projection_version, reviewed_generated_at) stays as it was: the record of that review.
    confirmation = {"at": iso(current), "by_user_id": actor.get("id"), "previous_ends_at": grant_row["ends_at"],
                    "ends_at": iso(new_end)}
    done = await access_update(db, COLLECTION,
        {"id": grant_row["id"], "status": STATUS_ACTIVE, "ends_at": grant_row["ends_at"]},
        {"$set": {"ends_at": iso(new_end), "history": history, "extended_review": confirmation, "updated_at": iso(current)}})
    if getattr(done, "matched_count", 1) != 1:
        raise ShareRefused(409, "This access changed before the extension could be saved. Look again.")
    await audit.record(
        action="ledger_grant.extended", user=actor, request=request, barn_id=grant_row.get("barn_id"),
        resource_type="horse_access_grant", resource_id=grant_row["id"],
        metadata={"horse_id": grant_row.get("horse_id"), "category": grant_row.get("category"),
                  "grantee_user_id": grant_row.get("grantee_user_id"), "previous_ends_at": grant_row["ends_at"],
                  "ends_at": iso(new_end)},
    )
    # Providers 5b: approving a provider's request for more time is this extension, so it answers any open request on
    # this access, with the date given. Here, not in a route, so every way of extending answers it. Never fails this:
    # the extension is saved and audited by now.
    try:
        from core import provider_access_requests
        await provider_access_requests.answer_with_extension(db, grant_row, new_end, actor, current)
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception("Access requests on %s were not answered", grant_row.get("id"))
    return await db[COLLECTION].find_one({"id": grant_row["id"]}, {"_id": 0})


async def activate_pending_grants(db, user: Dict[str, Any], *, now: Optional[datetime] = None,
                                  via_invite: bool = False) -> int:
    """When an account shows it holds this email: every pending FD-27 grant addressed to the email whose category
    admits the account's role becomes active. Cross-barn is allowed; prospective parties are usually outside the barn.
    An account whose email isn't verified gets nothing yet (``config.inbox_proven``): the grant waits, and verifying
    the email activates it (routes/auth.py verify_email). ``via_invite``: accepting an emailed invite proves the inbox."""
    from core.config import inbox_proven
    email = (user.get("email") or "").strip().lower()
    if not email or not user.get("id"):
        return 0
    if not via_invite and not inbox_proven(user):
        return 0
    current = now or now_utc()
    rows = await db[COLLECTION].find(
        {"grant_type": GRANT_TYPE, "status": STATUS_PENDING, "grantee_email": email}, {"_id": 0}).to_list(200)
    activated = 0
    for row in rows:
        if _role(user) not in GRANTEE_ROLES.get(row.get("category"), frozenset()):
            continue
        history = list(row.get("history") or []) + [_history("activated", user.get("id"), current, via="account")]
        await access_update(db, COLLECTION,
            {"id": row["id"]},
            {"$set": {"status": STATUS_ACTIVE, "grantee_user_id": user.get("id"), "activated_at": iso(current),
                      "history": history, "updated_at": iso(current)}},
        )
        await _add_viewer(db, row["horse_id"], user["id"])
        await audit.record(
            action="ledger_grant.activated", actor_role="system", barn_id=row.get("barn_id"),
            resource_type="horse_access_grant", resource_id=row["id"],
            metadata={"horse_id": row.get("horse_id"), "category": row.get("category"),
                      "grantee_user_id": user.get("id")},
        )
        # Founder 21m: a share sent before the account existed brought the provider in; mark the account invited
        # (only when nothing marks it yet), and record the share either way (core/provider_brought_in).
        from core import provider_brought_in
        await provider_brought_in.record(db, provider_user_id=user.get("id"), by_user_id=row.get("granted_by_user_id"),
                                         via=provider_brought_in.VIA_LEDGER_SHARE, grant_id=row["id"], at=iso(current))
        await provider_brought_in.mark_invited_if_share_came_first(db, provider_user_id=user.get("id"), grant_row=row)
        activated += 1
    return activated


async def active_grants_for_user(db, user: Dict[str, Any], now: Optional[datetime] = None,
                                 horse_id: Optional[str] = None) -> List[Dict[str, Any]]:
    query: Dict[str, Any] = {"grant_type": GRANT_TYPE, "grantee_user_id": user.get("id"), "status": STATUS_ACTIVE}
    if horse_id:
        query["horse_id"] = horse_id
    rows = await db[COLLECTION].find(query, {"_id": 0}).to_list(500)
    current = now or now_utc()
    return [row for row in rows if effective_status(row, current) == STATUS_ACTIVE]


async def provider_grant_rows(db, user: Dict[str, Any], now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """FD-27 ``provider`` grants shaped like RF10 ``horse_provider_assignments``
    rows so core/provider_access.py folds them into every provider read."""
    if _role(user) not in PROVIDER_ROLES:
        return []
    if getattr(db, COLLECTION, None) is None:  # a store without the grants collection has no FD-27 grants
        return []
    category_by_role = {"veterinarian": "vet", "farrier": "farrier"}
    rows = []
    for row in await active_grants_for_user(db, user, now):
        if row.get("category") != CATEGORY_PROVIDER:
            continue
        rows.append({
            "id": row["id"], "horse_id": row.get("horse_id"), "barn_id": row.get("barn_id"),
            "provider_user_id": row.get("grantee_user_id"), "status": STATUS_ACTIVE,
            "category": category_by_role.get(_role(user), "other"),
            "source": "fd27_grant", "redactions": list(row.get("redactions") or []),
        })
    return rows


# --- the granted read ----------------------------------------------------------------------------

# Account ids on the horse's identity whose names don't end in _user_id(s): a share never carries them (lead, 9 Nov).
IDENTITY_ACCOUNT_FIELDS = ("trainer_id", "owner_id", "primary_owner_id", "secondary_owner_ids")
REMOVED = "Removed"   # the only reason a share shows for a removed provider assignment


def _identity(horse: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "barn_id", "name", "barn_name", "breed", "age", "dob", "color", "height_hands", "discipline",
            "sex", "markings", "photo_url", "registered_name", "show_name", "stall", "status", "microchip_number",
            "tattoo_number", "registry_numbers", "ownership_structure", "primary_owner_id", "owner_id",
            "secondary_owner_ids", "owner_user_ids", "emergency_contact_ids", "insurance", "purchase_price",
            "allergies", "emergency_notes", "behavior_flags", "trainer_id", "listing")
    return {k: horse.get(k) for k in keys if k in horse}


# FF-06-R008: who at the barn recorded a clinical entry is the barn's own record, not part of a share, which keeps a
# reviewed projection's shape as it was.
_NOT_SHARED = {"created_by_user_id": 0, "created_by_name": 0, "created_by_role": 0, "created_by_org": 0}


async def share_carries_provider_notes(db, horse: Dict[str, Any], grant_row: Dict[str, Any]) -> bool:
    """Whether this share shows the horse's provider visit notes: only when the person who issued it decides as the
    horse's owner now (``decides_as_owner``: an owner or co-owner, a person on an owner record, or a known minor owner's
    guardian through a link that grants ``GUARDIAN_GRANT_AUTHORITY_SCOPE``, never someone the owner removed). The
    founder, 31 Oct 2026: provider notes "should stay guarded and only be shared at owner's approval";
    a share issued by the assigned trainer or the barn is not the owner's approval (the lead, 15 Nov 2026). Decided
    from the grant's issuer at read time, so an issuer who has since lost owner standing stops carrying the notes, and
    any failure to decide shows none."""
    issuer_id = grant_row.get("granted_by_user_id")
    if not issuer_id:
        return False
    try:
        issuer = await db.users.find_one({"id": issuer_id}, {"_id": 0, "password_hash": 0})
        if not issuer:
            return False
        return await decides_as_owner(db, issuer, horse)
    except Exception:  # noqa: BLE001 - fail closed: a share whose issuer can't be read shows no provider notes
        import logging
        logging.getLogger(__name__).warning("granted view: share issuer unreadable; provider notes withheld", exc_info=True)
        return False


async def owner_shared_provider_grants(db, grants: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Of a provider's grants (core/provider_access.provider_grants rows), those that come from a share the owner side
    issued: FD-27 rows (``source`` "fd27_grant") whose real grant carries provider notes (share_carries_provider_notes).
    A barn assignment, or a share the trainer or barn issued, is not the owner's approval (the lead, 15 Nov 2026). Any
    failure to read a grant or its horse leaves it out (fail closed)."""
    ids = [g.get("id") for g in grants if g.get("source") == "fd27_grant" and g.get("id")]
    if not ids:
        return []
    try:
        real = {r["id"]: r for r in await db[COLLECTION].find({"id": {"$in": ids}}, {"_id": 0}).to_list(len(ids))}
        horses = {h["id"]: h for h in await db.horses.find(
            {"id": {"$in": sorted({r.get("horse_id") for r in real.values() if r.get("horse_id")})}},
            {"_id": 0}).to_list(len(ids))}
    except Exception:  # noqa: BLE001 - fail closed: no other provider's notes when the shares can't be read
        import logging
        logging.getLogger(__name__).warning("operating center: shares unreadable; other providers' notes withheld",
                                            exc_info=True)
        return []
    kept = []
    for grant in grants:
        row = real.get(grant.get("id"))
        horse = horses.get((row or {}).get("horse_id"))
        if row and horse and await share_carries_provider_notes(db, horse, row):
            kept.append(grant)
    return kept


async def compose_granted_view(db, horse: Dict[str, Any], grant_row: Dict[str, Any], *,
                               every_barn: bool = False, carries_notes: Optional[bool] = None) -> Dict[str, Any]:
    """What a grantee sees: the horse's ledger with only the grant's identity
    redactions applied. Every material record section is always present
    (empty when nothing is recorded), which is how the no-hide rule reads.

    ``every_barn`` is for EquineSync support only (platform_assist): it reads
    every barn's rows for the horse, as the support view did before reads were
    scoped to the current barn. Grantees never get it."""
    horse_id = horse.get("id")
    redactions = list(grant_row.get("redactions") or [])
    identity = redact_horse(_identity(horse), redactions)

    # A share never hands its recipient anyone's account id (lead, 9 Nov 2026): the barn's staff who checked a horse or
    # answered an alert, a provider (even nested, as a medication order's source), whoever listed the horse, or the owner,
    # guardian or minor a removed provider assignment names. Every key named user_id or user_ids, or ending _user_id or
    # _user_ids, is left out at any depth of every section, so such a field added later is too. An account id stored
    # under any other name is not caught: a writer must use one of those names, or add the field to
    # IDENTITY_ACCOUNT_FIELDS (identity) or strip it here. EquineSync support's horse view (every_barn, platform_assist
    # alone) keeps everything this strips (the clinical rows' created_by_* stay out for everyone, as _NOT_SHARED says).
    def is_account_key(k: str) -> bool:
        return k in ("user_id", "user_ids") or k.endswith("_user_id") or k.endswith("_user_ids")

    def strip_ids(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: strip_ids(v) for k, v in value.items() if not is_account_key(k)}
        if isinstance(value, list):
            return [strip_ids(v) for v in value]
        return value

    def without_account_ids(rows: Any) -> Any:
        return rows if every_barn else strip_ids(rows)

    # The horse's identity carries no account id either (lead, 9 Nov 2026): not the trainer's, and not the owners'
    # whatever the owner_identity redaction (the owners' names still follow that rule), nor whoever listed it.
    if not every_barn:
        identity = {k: v for k, v in strip_ids(identity).items() if k not in IDENTITY_ACCOUNT_FIELDS}
    profile = await db.horse_care_profiles.find_one({"horse_id": horse_id}, {"_id": 0}) or {}
    from core.care_ledger_turnout import project  # C72: turnout group, stall and time read from the horse record
    care_profile = {k: project(k, profile.get(k), horse, ledger_barn_id=profile.get("barn_id"))
                    for k in ("feeding", "hay_access", "stall_bedding", "turnout", "handling_behavior", "riding_training")}
    care_profile = without_account_ids({k: v for k, v in care_profile.items() if v})
    # FF-07-R004: each section says how many rows it shows and whether the
    # cap cut it short, so a long history is never silently partial.
    sections: Dict[str, Dict[str, Any]] = {}

    async def capped(name: str, cursor, cap: int) -> List[Dict[str, Any]]:
        rows = await cursor.to_list(cap + 1)
        sections[name] = {"shown": min(len(rows), cap), "truncated": len(rows) > cap, "cap": cap}
        return rows[:cap]

    # What the horse's current barn holds: after a move or a sale the old barn keeps its originals, which would show
    # each record twice and carry what didn't travel.
    from core.tenancy import current_barn_rows
    here = {"horse_id": horse_id} if every_barn else current_barn_rows(horse)
    meds = without_account_ids(await capped(
        "medications", db.medications.find(not_archived(here), {"_id": 0, **_NOT_SHARED}), 200))
    # G-071 (core/shared_visit_records): a vet or farrier visit for several horses is in the share of each of them, held
    # where another horse is on it: a share is of this horse alone. EquineSync support's horse view reads it as before.
    from core import shared_visit_records as svr
    listed = here if every_barn else svr.listing_every_horse(here)

    def held(rows: List[Dict[str, Any]], collection: str) -> List[Dict[str, Any]]:
        return rows if every_barn else svr.for_readers(rows, {horse_id}, collection)
    # FF-06-R008-A: a share carries a correction's label, kind, values and date, never its reason or any person, and
    # nothing recorded on the wrong horse (the lead, 22 Nov 2026).
    from core import clinical_corrections
    elsewhere = clinical_corrections.NOT_ON_THE_WRONG_HORSE
    vet_records = without_account_ids(clinical_corrections.for_a_share(held(await capped(
        "vet_records", db.vet_records.find(not_archived({**listed, **elsewhere}),
                                           {"_id": 0, **_NOT_SHARED}).sort("date", -1), 100),
        svr.VET)))
    injuries = without_account_ids(clinical_corrections.for_a_share(await capped("injuries", db.injuries.find(
        not_archived({**here, **elsewhere}), {"_id": 0, **_NOT_SHARED}), 200)))
    wellness = without_account_ids(await capped("wellness", db.wellness.find(not_archived(here), {"_id": 0}).sort("created_at", -1), 20))
    farrier = without_account_ids(held(await capped("farrier_history", db.farrier_history.find(
        not_archived(listed), {"_id": 0}).sort("date", -1), 100), svr.FARRIER))
    # Notes follow the horse (by horse_id), as before. Their author snapshot (14a) never reaches a grantee whole. A share
    # never hands its recipient a provider's email or account id (lead, 9 Nov 2026): the stored provider name (full name
    # or email) passes through safe_name, and the account id is left out, except for EquineSync support's horse view
    # (every_barn, platform_assist alone), which needs it for case work. With PROVIDER_FEATURES=visit_attribution on,
    # each note says who made it and their practice instead of the stored name.
    from core import care_provider_visits as cpv
    from core import provider_visits as pv
    from core.authorship import AUTHOR_FIELDS
    from core.participant_inbox import safe_name
    named = pv.attribution_enabled()
    unshown = {*AUTHOR_FIELDS, *(() if every_barn else ("provider_user_id",)), *(("provider_name",) if named else ())}

    def shared_note(n: Dict[str, Any]) -> Dict[str, Any]:
        row = {k: v for k, v in n.items() if k not in unshown}
        if "provider_name" in row:
            row["provider_name"] = safe_name(row["provider_name"], fallback=None)
        return {**row, **({"attribution": pv.attribution(n)} if named else {})}

    # A note on a profile merged into this horse stays there (C93) and is read through it, where its merge would have
    # moved it: what this share showed when such notes moved (lead, 11 Nov 2026).
    from core.horse_merge_preview import merged_away
    merged = await merged_away(db, horse_id)
    note_query = {"$or": [{"horse_id": horse_id}, *merged]} if merged else {"horse_id": horse_id}
    # Provider notes only on a share the owner side issued (share_carries_provider_notes); EquineSync support's
    # every-barn view reads them whatever the share. The section stays present, empty when withheld, and says the notes
    # are the owner's to share (``owner_only``): on every such share, so it says nothing about whether any exist.
    # ``carries_notes`` given: decided by the caller over several shares (the ledger view of a recipient who holds more
    # than one on this horse).
    if carries_notes is None:
        carries_notes = every_barn or await share_carries_provider_notes(db, horse, grant_row)
    if carries_notes:
        notes = [without_account_ids(shared_note(n)) for n in await capped(
            "provider_visit_notes", db.provider_visit_notes.find(note_query, {"_id": 0}).sort("created_at", -1), 100)]
    else:
        notes, sections["provider_visit_notes"] = [], {"shown": 0, "truncated": False, "cap": 100, "owner_only": True}
    # 14a: the provider visits completed on this horse, by horse_id like the notes (agreed with HLC, 9 Nov 2026):
    # structured facts and who made each, never the provider's words. Only with the switch on.
    visits = [{"id": v.get("id"), "completed_at": v.get("completed_at"),
               # as every ledger reader sees them: a known category, a well-formed follow-up date (Care's public_facts)
               "category": cpv.public_facts(v)["category"],
               "follow_up_due": (cpv.public_follow_up(v.get("follow_up")) or {}).get("due_date"),
               "attribution": pv.attribution(v)}
              for v in await capped("provider_visits", db.horse_provider_visit_entries.find(
                  {"horse_id": horse_id, "retracted": {"$ne": True}}, {"_id": 0}).sort("completed_at", -1), 100)] \
        if named else None
    checks = await capped("daily_checks", db.horse_daily_check_logs.find(
        # A grant recipient reads the recorded check, never the AI review behind it (staff working material).
        here, {"_id": 0, "applied_amend_client_write_ids": 0, "ai_care_review": 0,
                                 "notes_review": 0}).sort("checked_at", -1), 20)  # the barn's note review is staff-side
    checks = without_account_ids(checks)
    alerts = without_account_ids(await capped("alerts", db.horse_ledger_alerts.find(
        {**here, "status": {"$in": ["open", "acknowledged"]}}, {"_id": 0, "notes_review": 0}), 50))
    equipment = without_account_ids(await capped("equipment", db.horse_equipment.find(
        {**here, "status": {"$ne": "retired"}}, {"_id": 0}), 100))
    # The barn's provider assignments, removed ones included (the horse's history), without any account id: the
    # provider's, and on a removed one who removed it and for whom (possibly a minor).
    providers = without_account_ids(await capped("service_providers", db.horse_provider_assignments.find(here, {"_id": 0}), 100))
    if not every_barn:   # a recipient reads only that it was removed, never why (it can reveal a minor or a guardian);
        # a reactivated one keeps an old reason on the row, which says nothing true now, so it shows none
        providers = [{**{k: v for k, v in r.items() if k != "revoked_reason"},
                      **({"revoked_reason": REMOVED} if r.get("status") == "revoked" else {})} for r in providers]
    return {
        "horse_id": horse_id,
        "grant_id": grant_row.get("id"),
        "category": grant_row.get("category"),
        "view": "granted",
        "decision": DECISION,
        "listing": listing_state(horse),
        "redactions_applied": redactions,
        "redacted_fields": redacted_fields(redactions),
        "material_records_notice": NO_HIDE_RULE,
        "identity": identity,
        "care_profile": care_profile,
        "health": {"medications": meds, "vet_records": vet_records, "injuries": injuries, "wellness": wellness,
                   "allergies": horse.get("allergies") or []},
        "farrier_history": farrier,
        "provider_visit_notes": notes,
        **({"provider_visits": visits} if visits is not None else {}),
        "daily_checks": checks,
        "alerts": alerts,
        "equipment": equipment,
        "service_providers": providers,
        "sections": sections,
        "generated_at": iso(now_utc()),
    }


# --- review before issuing a share (FF-07-R003) ----------------------------------------------------

PURPOSE_MIN, PURPOSE_MAX = 3, 300
OPEN_ENDED = "open-ended"
REVOCATION_LIMIT = ("Ending this access stops what the recipient can open from then on. It cannot recall anything "
                    "they already saw, noted or copied.")
LIVE_VIEW_NOTE = ("The recipient sees these records as they stand when they open them, so anything recorded later "
                  "is included too.")


# The body fields a share reads, with their limits: anything else in their
# place (a number, a list, an operator object) is refused before any query.
SHARE_TEXT_FIELDS = {"category": 40, "user_id": 128, "email": 254, "ends_at": 64, "note": 500,
                     "purpose": PURPOSE_MAX, "projection_version": 80}
REDACTIONS_MAX = 20


class ShareRefused(Exception):
    """A share that cannot be reviewed or issued as asked (status, detail)."""

    def __init__(self, status: int, detail: Any):
        super().__init__(detail)
        self.status, self.detail = status, detail


async def check_share(db, *, horse_id: str, user: Dict[str, Any], body: Dict[str, Any],
                      user_projection: Optional[Dict[str, Any]] = None, now: Optional[datetime] = None
                      ) -> Dict[str, Any]:
    """Every check a ledger share passes before it is reviewed or issued: who
    may grant, the category and the listing, the redactions, the recipient and
    duplicates, the end date and the purpose. Raises ShareRefused. Used by the
    review, the create route and the editor command's before-claim check, so
    the three agree."""
    from core.account_memberships import (MEMBERSHIP_STATUS_ENDED, PRINCIPAL_STATUS_PROJECTION,
                                          membership_status_for_user)
    current = now or now_utc()
    for field, limit in SHARE_TEXT_FIELDS.items():
        value = body.get(field)
        if value is not None and (not isinstance(value, str) or len(value) > limit):
            raise ShareRefused(422, f"{field} must be text of at most {limit} characters")
    redactions_in = body.get("redactions")
    if redactions_in is not None and (not isinstance(redactions_in, list) or len(redactions_in) > REDACTIONS_MAX
                                      or not all(isinstance(r, str) for r in redactions_in)):
        raise ShareRefused(422, "redactions must be a list of redaction names")
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
    owner = await acts_as_owner(db, user, horse)  # FF-07-R001: owner records, never a minor
    if not horse or (horse.get("barn_id") != user.get("barn_id") and not owner):
        raise ShareRefused(404, "Horse not found")
    kind = grantor_role(user, horse, owner=owner)
    if not kind:
        raise ShareRefused(403, "Only the horse's owner, its assigned trainer, or a barn owner or manager "
                                "may grant ledger access.")
    category = body.get("category")
    if category not in CATEGORIES:
        raise ShareRefused(422, f"category must be one of {', '.join(CATEGORIES)}")
    if not listing_allows(category, listing_state(horse)):
        raise ShareRefused(409, f"This horse is not {listing_requirement(category)}; set the listing first.")
    try:
        redactions = validate_redactions(body.get("redactions"), category)
    except ValueError as exc:
        raise ShareRefused(422, str(exc)) from None
    purpose = body.get("purpose")
    purpose = purpose.strip() if isinstance(purpose, str) else ""
    if not PURPOSE_MIN <= len(purpose) <= PURPOSE_MAX:
        raise ShareRefused(422, f"Say what this access is for ({PURPOSE_MIN} to {PURPOSE_MAX} characters).")
    ends_at = body.get("ends_at") or None
    if ends_at:
        parsed = parse_iso(ends_at)
        if not parsed:
            raise ShareRefused(422, "ends_at must be an ISO-8601 timestamp")
        if parsed <= current:
            raise ShareRefused(422, "ends_at must be in the future")
        ends_at = iso(parsed)
    user_id, email = body.get("user_id"), (body.get("email") or "").strip().lower() or None
    if not user_id and not email:
        raise ShareRefused(422, "user_id or email is required")
    if user_id and email:
        # One recipient, named one way: what is reviewed is who receives it.
        raise ShareRefused(422, "Give the recipient's user id or their email, not both")
    query = {"id": user_id} if user_id else {"email": email}
    projection = {**(user_projection or {"_id": 0, "id": 1, "email": 1, "role": 1, "barn_id": 1, "full_name": 1}),
                  **PRINCIPAL_STATUS_PROJECTION}
    grantee = await db.users.find_one(query, {**projection, "email_verified": 1})
    if user_id and not grantee:
        raise ShareRefused(404, "No account matches that user id")
    from core.config import inbox_proven
    if grantee and not user_id and not inbox_proven(grantee):
        # Shared by email to an account that hasn't verified it: the share waits for that email, as for no account,
        # and goes to whoever verifies the inbox, never to whoever signed up with the address first.
        grantee = None
    if grantee is not None:
        grantee.pop("email_verified", None)
    allowed_roles = GRANTEE_ROLES[category]
    if grantee:
        # FF-04-R014: read at commit, so a stale editor cannot grant to an
        # account that ended after it opened. Suspension does not stop
        # owner horse grants (founder decision, 25 Oct 2026).
        if membership_status_for_user(grantee) == MEMBERSHIP_STATUS_ENDED:
            raise ShareRefused(409, "That account is not active")
        if (grantee.get("role") or "").strip().lower() not in allowed_roles:
            raise ShareRefused(409, f"{CATEGORY_LABELS[category]} access is for {', '.join(sorted(allowed_roles))} accounts.")
        if is_owner_of(grantee, horse):
            raise ShareRefused(409, "That account already owns this horse.")
        dup = await db[COLLECTION].find_one(
            {"horse_id": horse_id, "grant_type": GRANT_TYPE, "category": category, "grantee_user_id": grantee["id"],
             "status": STATUS_ACTIVE}, {"_id": 0, "id": 1, "ends_at": 1, "status": 1})
        if dup and effective_status(dup) == STATUS_ACTIVE:
            raise ShareRefused(409, "That account already holds an active grant of this category on this horse.")
    else:
        dup = await db[COLLECTION].find_one(
            {"horse_id": horse_id, "grant_type": GRANT_TYPE, "category": category, "grantee_email": email,
             "status": STATUS_PENDING}, {"_id": 0, "id": 1})
        if dup:
            raise ShareRefused(409, "A pending grant of this category already exists for that email.")
    return {"horse": horse, "issuer_id": user.get("id"), "kind": kind, "category": category, "redactions": redactions, "ends_at": ends_at,
            "grantee": grantee, "email": email, "purpose": purpose, "note": body.get("note")}


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def share_terms(checked: Dict[str, Any]) -> Dict[str, Any]:
    grantee = checked.get("grantee") or {}
    return {"category": checked["category"], "recipient_user_id": grantee.get("id"),
            "recipient_email": None if grantee else checked.get("email"), "purpose": checked["purpose"],
            "redactions": list(checked["redactions"]), "ends_at": checked["ends_at"]}


def projection_version(terms: Dict[str, Any], projection: Dict[str, Any]) -> str:
    """One hash of the share's terms and the exact view the recipient would get,
    without the moment it was composed: the same terms over the same records
    give the same version, and any change in either gives another."""
    material = {k: v for k, v in projection.items() if k not in ("generated_at", "grant_id")}
    digest = hashlib.sha256(_canonical({"terms": terms, "projection": material}).encode()).hexdigest()
    return "lpv1:" + digest[:40]


async def review_share(db, checked: Dict[str, Any]) -> Dict[str, Any]:
    """What the grantor reviews before issuing: the named recipient, the
    category and purpose, the redactions and what they hide, the resolved
    duration, the material limitations, and the exact projection with its
    version and the moment it was composed."""
    horse = checked["horse"]
    # The reviewer is the share's issuer, so the review shows what the issued share will (provider notes included only
    # when the issuer acts as the owner: share_carries_provider_notes); its version is hashed over that.
    projection = await compose_granted_view(db, horse, {"id": None, "category": checked["category"],
                                                         "redactions": checked["redactions"],
                                                         "granted_by_user_id": checked.get("issuer_id")})
    terms = share_terms(checked)
    grantee = checked.get("grantee")
    if grantee and grantee.get("barn_id") and grantee.get("barn_id") == horse.get("barn_id"):
        # A member of the horse's own barn is named as the barn already knows them.
        recipient = {"user_id": grantee.get("id"), "full_name": grantee.get("full_name"), "role": grantee.get("role"),
                     "has_account": True}
    elif grantee:
        # Anyone else is named only by what the grantor typed: a review is not a
        # way to look up a stranger's name or role.
        recipient = {"user_id": grantee.get("id") if not checked.get("email") else None,
                     "email": checked.get("email"), "has_account": True}
    else:
        recipient = {"email": checked.get("email"), "has_account": False,
                     "note": "No account has this email yet. The access waits until that person joins the barn."}
    return {"horse_id": horse.get("id"), "horse_name": horse.get("name"), "recipient": recipient,
            "category": checked["category"], "category_label": CATEGORY_LABELS.get(checked["category"]),
            "purpose": checked["purpose"], "redactions": list(checked["redactions"]),
            "redacted_fields": redacted_fields(checked["redactions"]),
            "ends_at": checked["ends_at"], "duration": checked["ends_at"] or OPEN_ENDED,
            "limitations": [NO_HIDE_RULE, LIVE_VIEW_NOTE, REVOCATION_LIMIT],
            "listing_requirement": listing_requirement(checked["category"]),
            "projection": projection, "projection_version": projection_version(terms, projection),
            "generated_at": projection["generated_at"]}


async def record_review(*, user: Dict[str, Any], checked: Dict[str, Any], review: Dict[str, Any], request=None) -> None:
    """Every review is audited (by shape: who it named, never the records shown)."""
    grantee, email = checked.get("grantee") or {}, checked.get("email")
    # The row holds an account id only where the review showed one (a member of
    # the horse's barn, or an id the grantor typed): an email never becomes a
    # stranger's id in the barn's audit log.
    shown = review.get("recipient") or {}
    await audit.record(
        action="ledger_grant.reviewed", user=user, request=request, barn_id=checked["horse"].get("barn_id"),
        resource_type="horse", resource_id=checked["horse"].get("id"),
        metadata={"category": checked["category"], "grantee_user_id": shown.get("user_id"),
                  "grantee_has_account": bool(grantee),
                  "grantee_email_domain": email.split("@")[-1] if email else None,
                  "redactions": list(checked["redactions"]), "projection_version": review["projection_version"]})


async def require_reviewed(db, checked: Dict[str, Any], version: Optional[str]) -> Dict[str, Any]:
    """The version the grantor reviewed must still be what would be issued.
    Returns the review stamp to store with the grant; raises ShareRefused 409
    when the terms or the records changed since the review."""
    if not version:
        raise ShareRefused(422, {"code": "ledger_share_review_required",
                                 "message": "Review what the recipient will see before granting access."})
    review = await review_share(db, checked)
    if review["projection_version"] != version:
        raise ShareRefused(409, {"code": "ledger_share_review_changed",
                                 "message": "What the recipient would see changed since you reviewed it. "
                                            "Review it again before granting access."})
    return {"purpose": checked["purpose"], "projection_version": version, "generated_at": review["generated_at"]}


# --- custodian removal (reasoned, standing-checked, owner-approved transfer of care) ---------------

# What a removal request says, at rest and in every view, about the owner's account standing. The request is read by
# the facility's own custodians, so it never tells them how the owner stands elsewhere: every reason the owner's access
# does not rest on the facility (their own Horse Owner account, an individual owner membership, a membership elsewhere)
# is stored and shown as one sentence, so the reasons can't be told apart by elimination (FF-07; the lead, 13 Nov 2026).
STANDING_APART = "the owner's account does not rest on this facility"
NO_OWNER_ACCOUNT = "owner account not found"
ONLY_THIS_FACILITY = "only membership is the horse's facility"
DEPENDENT_BASES = (NO_OWNER_ACCOUNT, ONLY_THIS_FACILITY)   # the only bases a view passes through; each names nothing elsewhere


async def owner_account_standing(db, owner: Optional[Dict[str, Any]], facility_barn_id: Optional[str]) -> Dict[str, Any]:
    """Does this owner's platform access rest on the horse's attachment to the facility? Not dependent when the owner
    holds an individual Horse Owner account (a standalone owner, or an ``individual_owner`` membership) or an active
    membership elsewhere, all stored as STANDING_APART. Dependent otherwise."""
    if not owner:
        return {"dependent_on_facility": True, "basis": NO_OWNER_ACCOUNT, "remedy": ACCOUNT_STANDING_REMEDY}
    apart = {"dependent_on_facility": False, "basis": STANDING_APART, "remedy": None}
    if _role(owner) == "horse_owner" and not owner.get("barn_id"):
        return apart
    rows = await db[MEMBERSHIP_COLLECTION].find({"user_id": owner.get("id")}, {"_id": 0}).to_list(100)
    if any(row.get("account_type") == ACCOUNT_TYPE_INDIVIDUAL_OWNER for row in rows):
        return apart
    if any(row.get("barn_id") and row.get("barn_id") != facility_barn_id
           and (row.get("membership_status") or "active") == "active" for row in rows):
        return apart
    return {"dependent_on_facility": True, "basis": ONLY_THIS_FACILITY, "remedy": ACCOUNT_STANDING_REMEDY}


def _horse_owner_id(horse: Dict[str, Any]) -> Optional[str]:
    for f in fd08.OWNER_FIELDS:
        if horse.get(f):
            return horse.get(f)
    for f in fd08.OWNER_LIST_FIELDS:
        if horse.get(f):
            return (horse.get(f) or [None])[0]
    return None


async def owns_in_own_right(db, user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """Named on the horse, or one of the people on an owner record it names (FF-07-R001): not through a guardian link."""
    return is_owner_of(user, horse) or await fd08._on_owner_record(db, user.get("id"), horse)


async def removed_from_horse(db, user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """FD-27 for a route that decides: on the removed list and no owner. ``is_removed_custodian`` is sync, so it can't
    see an owner record, and someone on one is an owner."""
    return is_removed_custodian(user, horse) and not await fd08._on_owner_record(db, user.get("id"), horse)


async def decides_as_owner(db, user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """Who may authorize or withdraw access on a horse: an owner, or a minor owner's guardian through a link that keeps
    ``GUARDIAN_GRANT_AUTHORITY_SCOPE`` (founder C104; lead, 4 Nov 2026: withdrawing follows giving, and a narrowed link
    is respected), never someone the owner removed. A guardian isn't an owner, so the FD-27 list still reaches them."""
    return not await removed_from_horse(db, user, horse) and await acts_as_owner(db, user, horse)


REMOVAL_RECUSAL = "You're part of this transfer of care, so another owner decides it."


async def recused_from_removal(db, user: Dict[str, Any], horse: Dict[str, Any], row: Dict[str, Any],
                               successor_id: Optional[str] = None) -> bool:
    """A guardian who is the custodian leaving, or the one taking over, leaves the decision to someone else. An owner
    in their own right decides their own horse."""
    return user.get("id") in (row.get("target_user_id"), successor_id) and not await owns_in_own_right(db, user, horse)


async def _whose_standing(db, decider: Dict[str, Any], horse: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Whose account a decision rests on: the decider's own, or for a guardian the minor they act for (founder C104)."""
    from core import care_item_instructions as cii
    uid, barn_id = decider.get("id"), horse.get("barn_id") or ""
    if await owns_in_own_right(db, decider, horse):
        return decider
    for minor in (await cii._minor_owners(db, horse, barn_id))[0]:
        if await cii.guardian_stands_for_minor(db, uid, minor, fd08.GUARDIAN_GRANT_AUTHORITY_SCOPE):
            return await db.users.find_one({"id": minor.get("user_id")}, {"_id": 0, "id": 1, "role": 1, "barn_id": 1})
    return decider


async def other_owner_ids(db, horse: Dict[str, Any], user_id: Optional[str]) -> List[str]:
    """Everyone else who owns the horse. Any one of them decides (founder C98), so each is told. An owner record stands
    for its own people, never a paying-account link (founder C27): a notice to the record's id reaches nobody."""
    from core.provider_care_reminders import owner_user_ids
    named = owner_user_ids(horse)
    records = {row["id"]: row for row in await db.owners.find(
        {"id": {"$in": named}}, {"_id": 0, "id": 1, **{field: 1 for field in fd08.RECORD_PEOPLE_FIELDS}}).to_list(len(named))} if named else {}
    people: List[str] = []
    for uid in named:
        row = records.get(uid)
        if row is None:
            people.append(uid)
            continue
        for field in fd08.RECORD_PEOPLE_FIELDS:
            value = row.get(field)
            people.extend(value if isinstance(value, list) else [value])
    return list(dict.fromkeys(uid for uid in people if uid and uid != user_id))


async def horse_owner_user(db, horse: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    owner_id = _horse_owner_id(horse)
    if not owner_id:
        return None
    # Inclusion-only (SR-01). minor_status is read so platform_assist.horse_view can classify the read
    # (P01-I, F-P01A-1); request_removal's account-standing check does not use it.
    return await db.users.find_one({"id": owner_id}, {"_id": 0, "id": 1, "role": 1, "barn_id": 1, "email": 1,
                                                       "full_name": 1, "minor_status": 1})


def new_removal_request(*, horse: Dict[str, Any], initiator: Dict[str, Any], initiator_role: str,
                        target: Dict[str, Any], target_role: str, reason: str,
                        successor: Optional[Dict[str, Any]], standing: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    ts = iso(now)
    status = REMOVAL_BLOCKED if standing.get("dependent_on_facility") else REMOVAL_PENDING
    return {
        "id": f"hcr_{uuid.uuid4().hex}",
        "barn_id": horse.get("barn_id"),
        "horse_id": horse.get("id"),
        "owner_user_id": _horse_owner_id(horse),
        "target_user_id": target.get("id"),
        "target_role": target_role,
        "initiated_by_user_id": initiator.get("id"),
        "initiated_by_role": initiator_role,
        "reason": reason.strip(),
        "successor_user_id": (successor or {}).get("id"),
        "successor_role": _role(successor) if successor else None,
        "status": status,
        "account_standing": dict(standing),
        "history": [_history("requested", initiator.get("id"), now, initiated_by_role=initiator_role,
                             target_role=target_role, status=status)],
        "created_at": ts,
        "updated_at": ts,
        "approved_at": None,
        "approved_by_user_id": None,
        "cancelled_at": None,
    }


REMOVAL_VIEW_KEYS = ("id", "barn_id", "horse_id", "owner_user_id", "target_user_id", "target_role",
                     "initiated_by_user_id", "initiated_by_role", "reason", "successor_user_id", "successor_role",
                     "status", "account_standing", "history", "created_at", "updated_at", "approved_at",
                     "approved_by_user_id", "cancelled_at", "effective_at", "ended_grant_ids", "undone_at",
                     "undone_by_user_id")


def _standing_view(standing: Any) -> Dict[str, Any]:
    """Fails closed: exactly the three keys, passed through only for a dependent standing whose basis is one of the two
    that name nothing elsewhere; anything else (a not-dependent standing, a basis stored before STANDING_APART, a
    missing or odd one) reads as STANDING_APART."""
    if isinstance(standing, dict) and standing.get("dependent_on_facility") is True \
            and standing.get("basis") in DEPENDENT_BASES:
        return {"dependent_on_facility": True, "basis": standing["basis"], "remedy": ACCOUNT_STANDING_REMEDY}
    return {"dependent_on_facility": False, "basis": STANDING_APART, "remedy": None}


def _history_view(history: Any) -> List[Dict[str, Any]]:
    """Fails closed too: dict entries only ([] when the history isn't a list), and an entry keeps its basis only when
    it is one of DEPENDENT_BASES (a blocked request's)."""
    if not isinstance(history, list):
        return []
    return [{k: v for k, v in entry.items() if k != "basis" or v in DEPENDENT_BASES}
            for entry in history if isinstance(entry, dict)]


def removal_view(row: Dict[str, Any]) -> Dict[str, Any]:
    view = {k: row.get(k) for k in REMOVAL_VIEW_KEYS}
    view["account_standing"] = _standing_view(view.get("account_standing"))
    view["history"] = _history_view(view.get("history"))
    return view


# --- rows another barn wrote (the lead, 15 Nov 2026: the move gap) ----------------------------------------------
# A facility move or a sale leaves the horse's grants and removals on it, each with the barn it was written in. A reader
# who does not act as the owner reads such a row as a stub: who reads the horse now and until when (so the new barn can
# end it), and of anything else only what it was and when. Owners keep the rows whole. No stored row is rewritten.
# granted_by_me says only whether this reader gave the grant (so a trainer may still end their own), naming nobody.
LIVE_STUB_KEYS = ("id", "status", "category", "category_label", "redactions", "redacted_fields", "starts_at", "ends_at",
                  "in_effect", "granted_by_me")
ENDED_STUB_DATES = ("created_at", "starts_at", "ends_at", "revoked_at")
REMOVAL_STUB_DATES = ("created_at", "approved_at", "effective_at", "cancelled_at", "undone_at")
FENCE_DATED = (REMOVAL_APPROVED, REMOVAL_APPROVING, REMOVAL_UNDONE)


def written_elsewhere(row: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """Whether a grant or removal row was written while the horse was in another barn. Fails closed: a row with no barn
    on it, or a horse with none, counts as another barn's."""
    barn = horse.get("barn_id")
    return not barn or row.get("barn_id") != barn


def grant_stub(item: Dict[str, Any], grantee_name: Optional[str] = None) -> Dict[str, Any]:
    """A grant another barn wrote, from its view (``view`` plus the listing's in_effect). Still in effect (active or
    pending): what the new barn needs to see and end it, the grantee by name alone. Otherwise its kind, status and
    dates only."""
    if item.get("status") in (STATUS_ACTIVE, STATUS_PENDING):
        return {**{k: item.get(k) for k in LIVE_STUB_KEYS},
                "grantee": {"full_name": grantee_name} if grantee_name else None, "written_elsewhere": True}
    return {"kind": "ledger_grant", "status": item.get("status"), **{k: item.get(k) for k in ENDED_STUB_DATES},
            "written_elsewhere": True}


def removal_stub(row: Dict[str, Any]) -> Dict[str, Any]:
    """A custodian removal another barn wrote: its kind, status and dates only."""
    return {"kind": "custodian_removal", "status": row.get("status"), **{k: row.get(k) for k in REMOVAL_STUB_DATES},
            "written_elsewhere": True}


def fence_as_read(horse: Dict[str, Any], removals: List[Dict[str, Any]]) -> Tuple[List[str], Dict[str, Any]]:
    """The removed-custodian fence for a reader who does not act as the owner: the people a removal written here
    fenced, and of the rest only how many and when (the date of the latest removal that fenced each, where there is
    one). Someone on the fence with no removal written here counts as removed elsewhere."""
    here, dates, elsewhere = [], [], 0
    for uid in horse.get(REMOVED_FIELD) or []:
        rows = [r for r in removals if r.get("target_user_id") == uid and r.get("status") in FENCE_DATED]
        if any(not written_elsewhere(r, horse) for r in rows):
            here.append(uid)
            continue
        elsewhere += 1
        when = max((r.get("effective_at") or r.get("approved_at") or "" for r in rows), default="")
        if when:
            dates.append(when)
    return here, {"count": elsewhere, "dates": sorted(dates)}


async def request_removal(db, *, horse: Dict[str, Any], initiator: Dict[str, Any], initiator_role: str,
                          target: Dict[str, Any], target_role: str, reason: str,
                          successor: Optional[Dict[str, Any]], request=None,
                          now: Optional[datetime] = None) -> Dict[str, Any]:
    current = now or now_utc()
    owner = await horse_owner_user(db, horse)
    standing = await owner_account_standing(db, owner, horse.get("barn_id"))
    doc = new_removal_request(horse=horse, initiator=initiator, initiator_role=initiator_role, target=target,
                              target_role=target_role, reason=reason, successor=successor, standing=standing,
                              now=current)
    from core.access_editor_commands import final_insert
    if not await other_owner_ids(db, horse, initiator.get("id")):
        await final_insert(db, REMOVAL_COLLECTION, doc)
    else: await db[REMOVAL_COLLECTION].insert_one(dict(doc))
    await audit.record(
        action="custodian_removal.requested", user=initiator, request=request, barn_id=horse.get("barn_id"),
        resource_type="custodian_removal_request", resource_id=doc["id"],
        metadata={"horse_id": horse.get("id"), "target_user_id": target.get("id"), "target_role": target_role,
                  "initiated_by_role": initiator_role, "status": doc["status"],
                  "dependent_on_facility": standing.get("dependent_on_facility"),
                  "successor_user_id": doc["successor_user_id"]},
    )
    return doc


class RemovalStale(Exception):
    """The custodian no longer holds the custody the request named."""


class RemovalConflict(Exception):
    """The request changed (approved, cancelled, held) since it was read."""


async def managers_by_membership(db, barn_id: Any) -> List[str]:
    """Founder C89: the barn's managers, by core/barn_members, which reads a home role and an active membership alike."""
    from core import barn_members
    return await barn_members.member_ids(db, barn_id, ("barn_manager",))


async def custody_here(db, user: Dict[str, Any], horse: Dict[str, Any]) -> Optional[str]:
    """``custodian_role_of``, and a manager here by an active membership (founder C89), who can be named as successor and
    so can be removed in turn. Another person's custody is read here, where their active barn isn't theirs to give."""
    role = custodian_role_of(user, horse)
    if role or user.get("barn_id") == horse.get("barn_id"):
        return role
    return "barn_manager" if user.get("id") in await managers_by_membership(db, horse.get("barn_id")) else None


async def custodian_candidates(db, horse: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """FF-07-R006: who may be named instead of typing an id. ``targets``: the
    people who hold custody of this horse now (its assigned trainer, the
    barn's owners and managers), never one already removed and never one who
    owns the horse. ``successors``: the barn's trainer, owner and manager
    accounts, and a manager here by an active membership (founder C89)."""
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    projection = {**PRINCIPAL_STATUS_PROJECTION, "full_name": 1, "role": 1, "barn_id": 1}
    people = await db.users.find({"barn_id": horse.get("barn_id"), "role": {"$in": list(CUSTODIAN_ROLES)}},
                                 projection).to_list(500)
    trainer_ids = {horse.get(f) for f in fd08.TRAINER_FIELDS if horse.get(f)}
    outside = [t for t in trainer_ids if t not in {p.get("id") for p in people}]
    if outside:
        people += await db.users.find({"id": {"$in": sorted(outside)}}, projection).to_list(len(outside))
    people = [p for p in people if principal_is_current(p)]

    def entry(p):
        return {"id": p.get("id"), "full_name": p.get("full_name"), "role": p.get("role")}
    owners = set(await other_owner_ids(db, horse, None))
    targets = [entry(p) for p in people if not is_removed_custodian(p, horse) and p.get("id") not in owners
               and custodian_role_of(p, horse)]
    successors = [entry(p) for p in people if not is_removed_custodian(p, horse) and p.get("barn_id") == horse.get("barn_id")]
    home = {e["id"] for e in successors}
    guests = [g for g in await managers_by_membership(db, horse.get("barn_id"))
              if g not in home and not is_removed_custodian({"id": g}, horse)]
    if guests:
        rows = await db.users.find({"id": {"$in": guests}}, projection).to_list(len(guests))
        found = [entry({**p, "role": "barn_manager"}) for p in rows if principal_is_current(p)]
        successors += found
        targets += [e for e in found if e["id"] not in {t["id"] for t in targets} and e["id"] not in owners]
    key = lambda e: (str(e.get("full_name") or ""), str(e.get("id")))
    return {"targets": sorted(targets, key=key), "successors": sorted(successors, key=key)}


async def removal_impact(db, *, row: Dict[str, Any], horse: Dict[str, Any]) -> Dict[str, Any]:
    """FF-07-R006: what approving this removal would do, before it is done.
    Read only."""
    target = await db.users.find_one({"id": row.get("target_user_id")}, {"_id": 0, "id": 1, "full_name": 1,
                                                                          "role": 1, "barn_id": 1}) or {}
    current = await current_custody(db, row, horse)
    issued = await db[COLLECTION].find(
        {"horse_id": horse.get("id"), "granted_by_user_id": row.get("target_user_id"),
         "status": {"$in": [STATUS_ACTIVE, STATUS_PENDING]}}, {"_id": 0}).to_list(200)
    grants = [{"id": g.get("id"), "grant_type": g.get("grant_type"), "category": g.get("category"),
               "status": effective_status(g), "grantee_user_id": g.get("grantee_user_id"),
               "grantee_email": g.get("grantee_email"), "ends_at": g.get("ends_at"), "barn_id": g.get("barn_id")}
              for g in issued if effective_status(g) in (STATUS_ACTIVE, STATUS_PENDING)]
    tasks = await db.tasks.find(
        {"linked_horse_ids": horse.get("id"), "assignee_user_id": row.get("target_user_id"),
         "status": {"$nin": list(TASK_TERMINAL_STATUSES)}},
        {"_id": 0, "id": 1, "title": 1, "scheduled_at": 1, "status": 1}).sort("scheduled_at", 1).to_list(200)
    trainer_handover = row.get("target_role") == "trainer"
    return {
        "removal_id": row.get("id"),
        "target": {"user_id": target.get("id"), "full_name": target.get("full_name"),
                   "requested_role": row.get("target_role"), "current_role": current},
        "stale": current != row.get("target_role"),
        "stale_message": STALE_MESSAGE if current != row.get("target_role") else None,
        "effect": "On approval. Their forward access to this horse's ledger ends at that moment; nothing they "
                  "authored, and no invoice or payment made or due, is removed.",
        "issued_grants": grants,
        "issued_grants_note": ("Access they gave others stays unless you choose to end it with the approval. Once they "
                               "are removed, none of it carries the horse's provider visit notes, unless they are on "
                               "the horse's owner record."),
        "open_tasks": tasks,
        "open_tasks_note": ("These open tasks stay assigned to them; reassign them from the task list (each move "
                            "keeps its reason)." if tasks else None),
        "trainer_handover": ("The horse's trainer assignment passes to the new authorized party if they are a "
                             "trainer." if trainer_handover else None),
    }


async def current_custody(db, row: Dict[str, Any], horse: Dict[str, Any]) -> Optional[str]:
    """The custody the request's target holds of this horse now. Someone who has come to own it holds none to remove."""
    target = await db.users.find_one({"id": row.get("target_user_id")}, {"_id": 0, "id": 1, "role": 1, "barn_id": 1})
    return await custody_here(db, target, horse) if target and not await owns_in_own_right(db, target, horse) else None


async def grants_to_end(db, *, row: Dict[str, Any], horse: Dict[str, Any], ids: Iterable[str]) -> List[Dict[str, Any]]:
    """The grants an approval may end: current access the removed person gave
    on this horse. Raises ValueError for anything else."""
    rows = []
    for gid in dict.fromkeys(g for g in ids if g):
        g = await db[COLLECTION].find_one({"id": gid, "horse_id": horse.get("id"),
                                           "granted_by_user_id": row.get("target_user_id")}, {"_id": 0})
        if not g or effective_status(g) not in (STATUS_ACTIVE, STATUS_PENDING):
            raise ValueError("Only current access this person gave on this horse can be ended with the approval.")
        rows.append(g)
    return rows


async def _claim_removal(db, row: Dict[str, Any], updates: Dict[str, Any], **kwargs) -> None:
    """Writes only while the request is still in the status it was read in."""
    guard = {"id": row["id"], "status": row.get("status")}
    if not await db[REMOVAL_COLLECTION].find_one(guard, {"_id": 0, "id": 1}):
        raise RemovalConflict("This request changed since you opened it. Reload and review it again.")
    result = await access_update(db, REMOVAL_COLLECTION, guard, {"$set": updates}, **kwargs)
    if result is not None and not getattr(result, "matched_count", 1):
        raise RemovalConflict("This request changed since you opened it. Reload and review it again.")


async def approve_removal(db, *, row: Dict[str, Any], owner: Dict[str, Any], horse: Dict[str, Any],
                          successor: Dict[str, Any], request=None, end_grant_ids: Iterable[str] = (),
                          now: Optional[datetime] = None) -> Dict[str, Any]:
    """The owner approves the transfer of care to the successor. Re-checks
    account standing (the owner may have fixed it since the request), then:
    the target loses forward ledger access on this horse, a removed trainer's
    assignment passes to a trainer successor, and the grants the target issued
    stay (the owner may revoke them separately). Nothing is deleted."""
    current = now or now_utc()
    standing = row.get("account_standing") if row.get("status") == REMOVAL_APPROVING else \
        await owner_account_standing(db, await _whose_standing(db, owner, horse), horse.get("barn_id"))
    if row.get("status") != REMOVAL_APPROVING and standing.get("dependent_on_facility"):
        history = list(row.get("history") or []) + [_history("blocked", owner.get("id"), current,
                                                              basis=standing.get("basis"))]
        await _claim_removal(db, row, {"status": REMOVAL_BLOCKED, "account_standing": standing, "history": history,
                                       "updated_at": iso(current)})
        await audit.record(
            action="custodian_removal.blocked", user=owner, request=request, barn_id=horse.get("barn_id"),
            resource_type="custodian_removal_request", resource_id=row["id"],
            metadata={"horse_id": horse.get("id"), "basis": standing.get("basis")},
        )
        raise PermissionError(ACCOUNT_STANDING_REMEDY)
    resuming = row.get("status") == REMOVAL_APPROVING
    if resuming:
        # A failure left this approval part-done: finish it exactly as it was
        # approved (its successor and its chosen grants), whatever is passed now.
        stored = await db.users.find_one({"id": row.get("successor_user_id")}, {"_id": 0})
        # By the role it was approved under: a manager by membership may hold another role at home.
        successor = {**stored, "role": row.get("successor_role") or stored.get("role")} if stored else successor
        end_ids = list(row.get("ended_grant_ids") or [])
        chosen = await db[COLLECTION].find({"id": {"$in": end_ids}}, {"_id": 0}).to_list(len(end_ids) or 1)
        ending = [g for g in chosen if effective_status(g) in (STATUS_ACTIVE, STATUS_PENDING)]
        # A grant revoked just before the failure may still be listed on the horse.
        for g in chosen:
            if g.get("status") == STATUS_REVOKED:
                await (_remove_viewer(db, g["horse_id"], g.get("grantee_user_id")) if g.get("grant_type") == GRANT_TYPE
                       else fd08._remove_from_horse(db, g["horse_id"], g.get("grantee_user_id")))
        effective_at = row.get("effective_at") or iso(current)
    else:
        # FF-07-R006: never apply a removal against custody that has since changed.
        if await current_custody(db, row, horse) != row.get("target_role"):
            raise RemovalStale(STALE_MESSAGE)
        ending = await grants_to_end(db, row=row, horse=horse, ids=end_grant_ids)
        end_ids = [g["id"] for g in ending]
        effective_at = iso(current)
        history = list(row.get("history") or []) + [_history("approving", owner.get("id"), current,
                                                              successor_user_id=successor.get("id"),
                                                              successor_role=_role(successor), ended_grant_ids=end_ids)]
        # Claimed first, so a concurrent cancel and approve can never both apply.
        await _claim_removal(db, row, {
            "status": REMOVAL_APPROVING, "approved_by_user_id": owner.get("id"), "effective_at": effective_at,
            "successor_user_id": successor.get("id"), "successor_role": _role(successor),
            "account_standing": standing, "ended_grant_ids": end_ids, "history": history, "updated_at": iso(current)})
        row = {**row, "status": REMOVAL_APPROVING, "history": history}
    removed = list(horse.get(REMOVED_FIELD) or [])
    if row["target_user_id"] not in removed and not await owns_in_own_right(db, {"id": row["target_user_id"]}, horse):
        removed.append(row["target_user_id"])   # someone who came to own the horse since the request stays off the list
    horse_set: Dict[str, Any] = {REMOVED_FIELD: removed}
    if row.get("target_role") == "trainer" and _role(successor) == "trainer":
        for f in fd08.TRAINER_FIELDS:
            if horse.get(f) == row["target_user_id"]:
                horse_set[f] = successor.get("id")
        if not any(horse.get(f) for f in fd08.TRAINER_FIELDS):
            horse_set["trainer_id"] = successor.get("id")
    await access_update(db, "horses", {"id": horse["id"]}, {"$set": horse_set})
    for g in ending:
        if g.get("grant_type") == GRANT_TYPE:   # filed where the approval is made: the horse's barn (#1500 review)
            await revoke(db, grant_row=g, actor=owner, reason=REMOVAL_GRANT_END_REASON, request=request, now=current,
                         final=False, audit_barn_id=horse.get("barn_id"))
        else:
            await fd08.revoke(db, grant_row=g, actor=owner, reason=REMOVAL_GRANT_END_REASON, request=request,
                              now=current, final=False)
    history = list(row.get("history") or []) + [_history("approved", owner.get("id"), current,
                                                          successor_user_id=successor.get("id"),
                                                          ended_grant_ids=end_ids, resumed=resuming)]
    # The last step: only now is the transfer of care recorded as done.
    await _claim_removal(db, row, {"status": REMOVAL_APPROVED, "approved_at": iso(current), "history": history,
                                   "updated_at": iso(current)})
    await audit.record(
        action="custodian_removal.approved", user=owner, request=request, barn_id=horse.get("barn_id"),
        resource_type="custodian_removal_request", resource_id=row["id"],
        metadata={"horse_id": horse.get("id"), "target_user_id": row.get("target_user_id"),
                  "target_role": row.get("target_role"), "successor_user_id": successor.get("id"),
                  "successor_role": _role(successor), "retroactive": False, "effective_at": effective_at,
                  "ended_grant_ids": end_ids, "resumed": resuming},
    )
    return await db[REMOVAL_COLLECTION].find_one({"id": row["id"]}, {"_id": 0})


def removal_undo_on() -> bool:
    from core import hlc_features  # read when used: harnesses stub core modules
    return hlc_features.enabled(hlc_features.REMOVAL_UNDO)


UNDO_NOT_APPROVED = "Only a removal that was approved can be undone, and only once."


async def _still_removed(db, horse: Dict[str, Any], row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Another removal of the same person on this horse that keeps them off: approved, or part-way through approval."""
    return await db[REMOVAL_COLLECTION].find_one(
        {"horse_id": horse.get("id"), "target_user_id": row.get("target_user_id"),
         "status": {"$in": [REMOVAL_APPROVED, REMOVAL_APPROVING]}, "id": {"$ne": row.get("id")}}, {"_id": 0, "id": 1})


async def undo_unfinished(db, row: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """An undo cut short after its claim: the request says undone and the person is still listed, with nothing else
    keeping them there. Undoing again finishes it; nothing else counts as undoing twice."""
    return row.get("status") == REMOVAL_UNDONE and row.get("target_user_id") in (horse.get(REMOVED_FIELD) or []) \
        and not await _still_removed(db, horse, row)


UNDO_RETRY = "The horse's record changed while this was being undone. Undo it again to finish."


async def _lift_the_fence(db, horse: Dict[str, Any], target: str, *, clear_trainer: bool = False) -> None:
    """Take the person off the list, as approve_removal writes it: the list as read, less this person, only while it is
    still that list. ``clear_trainer``: a removed trainer whose care passed to someone who isn't a trainer is still named
    in the trainer field, as approval moves it only to a trainer successor. With the fence lifted that would make them the
    assigned trainer again, which the undo never does, so the field is cleared in the same write. In every other case the
    trainer field is the barn's current choice and is left as it is."""
    for _attempt in range(3):
        listed = list(horse.get(REMOVED_FIELD) or [])
        if target not in listed:
            return
        named = [f for f in fd08.TRAINER_FIELDS if horse.get(f) == target] if clear_trainer else []
        query = {"id": horse["id"], REMOVED_FIELD: listed, **{f: target for f in named}}
        result = await access_update(db, "horses", query, {"$set": {REMOVED_FIELD: [u for u in listed if u != target],
                                                                    **{f: None for f in named}}})
        if result is None or getattr(result, "matched_count", 1):
            return
        horse = await db.horses.find_one({"id": horse["id"]}, {"_id": 0}) or {}
    raise RemovalConflict(UNDO_RETRY)


async def undo_removal(db, *, row: Dict[str, Any], owner: Dict[str, Any], horse: Dict[str, Any], request=None,
                       now: Optional[datetime] = None) -> Dict[str, Any]:
    """Founder, 8 Nov 2026 (item 2): an owner may undo a removal they made. Only the FD-27 fence on that person is lifted,
    so they see again what their own role gives them. The transfer of care stands: the successor keeps the role, the
    removed person isn't made the assigned trainer again, and the access the removal ended stays ended (the owner shares
    it again if they want to). The request is marked first, then the person comes off the horse's list; an undo cut short
    in between is finished by undoing again (``undo_unfinished``). Another removal of the same person on this horse,
    approved or being approved, keeps them listed."""
    current = now or now_utc()
    target = row.get("target_user_id")
    if row.get("status") == REMOVAL_APPROVED:
        history = list(row.get("history") or []) + [_history("undone", owner.get("id"), current)]
        await _claim_removal(db, row, {"status": REMOVAL_UNDONE, "undone_at": iso(current),
                                       "undone_by_user_id": owner.get("id"), "history": history,
                                       "updated_at": iso(current)})
    elif not await undo_unfinished(db, row, horse):
        raise RemovalConflict(UNDO_NOT_APPROVED)
    still = await _still_removed(db, horse, row)
    if target and not still:
        # The one state approval leaves a trainer field behind: a trainer removed, care passed to a non-trainer.
        successor_role = row.get("successor_role")
        if successor_role is None:   # a row approved before the role was stored on it: the approval's own record first
            successor_role = next((h.get("successor_role") for h in reversed(row.get("history") or [])
                                   if h.get("successor_role")), None)
        if successor_role is None and row.get("successor_user_id"):   # then their account, read today
            successor_role = _role(await db.users.find_one({"id": row["successor_user_id"]}, {"_id": 0, "role": 1}) or {})
        left_behind = row.get("target_role") == "trainer" and successor_role != "trainer"
        await _lift_the_fence(db, horse, target, clear_trainer=left_behind)
    await audit.record(
        action="custodian_removal.undone", user=owner, request=request, barn_id=horse.get("barn_id"),
        resource_type="custodian_removal_request", resource_id=row["id"],
        metadata={"horse_id": horse.get("id"), "target_user_id": target, "target_role": row.get("target_role"),
                  "still_removed_by": still.get("id") if still else None},
    )
    return await db[REMOVAL_COLLECTION].find_one({"id": row["id"]}, {"_id": 0})


async def cancel_removal(db, *, row: Dict[str, Any], actor: Dict[str, Any], reason: Optional[str], horse: Dict[str, Any],
                         request=None, now: Optional[datetime] = None) -> Dict[str, Any]:
    current = now or now_utc()
    history = list(row.get("history") or []) + [_history("cancelled", actor.get("id"), current, reason=reason)]
    # As request_removal: while another owner is still to be told, the notice is the action's final proof.
    final = None if await other_owner_ids(db, horse, actor.get("id")) else {"id": row["id"], "status": REMOVAL_CANCELLED}
    await _claim_removal(db, row, {"status": REMOVAL_CANCELLED, "cancelled_at": iso(current), "history": history,
                                   "updated_at": iso(current)}, final_result=final)
    await audit.record(
        action="custodian_removal.cancelled", user=actor, request=request, barn_id=horse.get("barn_id") or row.get("barn_id"),
        resource_type="custodian_removal_request", resource_id=row["id"],
        metadata={"horse_id": row.get("horse_id"), "reason": reason},
    )
    return await db[REMOVAL_COLLECTION].find_one({"id": row["id"]}, {"_id": 0})


async def ensure_horse_ledger_grant_indexes(db) -> None:
    await db[COLLECTION].create_index([("grant_type", 1), ("category", 1), ("status", 1)])
    await db[REMOVAL_COLLECTION].create_index("id", unique=True)
    await db[REMOVAL_COLLECTION].create_index([("horse_id", 1), ("status", 1)])
    await db[REMOVAL_COLLECTION].create_index([("target_user_id", 1), ("status", 1)])
