"""Controlled duplicate-identity review (FF-02-R008).

A platform reviewer can open a case naming two to five accounts that may be
the same person, attach evidence, and record a decision. The case freezes a
snapshot of each candidate, lists the signals they share (a shared email,
name or phone is a signal, never proof), lists the facts on which they
conflict, and previews what refers to each account.

Nothing here merges, deletes or rewrites an account. A decision records
either that the accounts stay separate or an alias plan (which account would
survive, which would become aliases), and carrying out an alias plan is not
available in the product. Every decision can be challenged, then upheld or
reversed, and the history keeps all of it.

Independence: nobody named in a case may read or act on it, and the reviewer
who decides may not be the person who opened the case or recorded its
evidence (a two-person rule; relax it only by a Founder classification).
One active case per set of accounts: ``active_key`` carries the sorted ids
until the case is withdrawn, under a unique sparse index. Overlapping sets
(A+B, A+C) are separate cases, and each case lists the other active cases
that share a candidate.

Retention: a case keeps a frozen snapshot (email, name, phone) of each
candidate. Account erasure does not yet scrub it; that is a follow-up.

Behind ``IDENTITY_FEATURES=duplicate_review``; every route is 404 while it is
off, which is the production default.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional

ENV_VAR = "IDENTITY_FEATURES"
FEATURE = "duplicate_review"
COLLECTION = "identity_duplicate_cases"

# Who may open a case, add evidence, challenge and read; who may decide.
INTAKE_ROLES = ("super_admin", "platform_admin", "support_admin")
REVIEWER_ROLES = ("super_admin", "platform_admin")

MIN_CANDIDATES, MAX_CANDIDATES = 2, 5

OPEN = "open"
KEPT_SEPARATE = "kept_separate"
ALIAS_PLANNED = "alias_planned"
CHALLENGED = "challenged"
WITHDRAWN = "withdrawn"
DECIDED = (KEPT_SEPARATE, ALIAS_PLANNED)
STATUSES = (OPEN, KEPT_SEPARATE, ALIAS_PLANNED, CHALLENGED, WITHDRAWN)
EVIDENCE_OPEN = (OPEN, CHALLENGED)
MAX_EVIDENCE = 50
MAX_HISTORY = 200

# Kinds of evidence a reviewer may record. A shared email, name or phone is
# deliberately absent: those are signals, listed on the case, never proof.
EVIDENCE_KINDS = (
    "account_holder_statement",   # the person confirms both accounts are theirs
    "verified_email_control",     # the person proved control of each address
    "support_ticket",             # a support conversation that bears on it
    "payment_record",             # payments that tie the accounts to one payer
    "document_review",            # an identity or registration document checked
    "other",
)
SIGNAL_KINDS = ("same_email", "same_name", "same_phone")
# Kinds that need a reference to what was checked (a ticket, payment or
# document id); free-text "other" can be recorded but never supports a plan.
REFERENCE_REQUIRED = ("support_ticket", "payment_record", "document_review")
# An alias plan needs at least one of these: the person themselves, proven
# control of each address, or a referenced document check.
PLAN_SUPPORTING_KINDS = ("account_holder_statement", "verified_email_control", "document_review")
EXECUTION_UNAVAILABLE = "not_available_in_product"

# The user fields a case snapshots. Never credentials, tokens or secrets.
SNAPSHOT_FIELDS = (
    "id", "email", "full_name", "phone", "role", "platform_role", "barn_id", "workspace",
    "account_status", "status", "role_status", "minor_status", "email_verified", "created_at",
)
# Facts on which candidates may conflict; a conflict is listed for review.
CONFLICT_FIELDS = (
    "role", "barn_id", "workspace", "account_status", "role_status", "minor_status", "created_at",
)
# What refers to an account, counted for the impact preview. The preview is
# partial by design and says so: it names exactly what it counted.
IMPACT_SCOPE = "partial"
IMPACT_REFERENCES = (
    ("horses", "owner_id", "horses they own"),
    ("horses", "primary_owner_id", "horses they own as primary owner"),
    ("horses", "owner_user_id", "horses they own by account link"),
    ("horses", "secondary_owner_ids", "horses they co-own"),
    ("horses", "owner_user_ids", "horses they co-own by account link"),
    ("account_memberships", "user_id", "memberships"),
    ("horse_access_grants", "grantee_user_id", "horse access granted to them"),
    ("horse_access_grants", "granted_by_user_id", "horse access they granted"),
    ("barn_privilege_grants", "grantee_user_id", "barn privileges granted to them"),
    ("barn_privilege_grants", "grantor_user_id", "barn privileges they granted"),
    ("guardian_links", "guardian_user_id", "guardian links"),
    ("guardian_terms_agreements", "guardian_user_id", "agreements to the Terms they gave for a child"),
    ("guardian_terms_agreements", "child_user_id", "agreements to the Terms a guardian gave for them"),
    ("billing_responsibilities", "payer_user_id", "billing responsibilities"),
    ("subscriptions", "owner_user_id", "subscriptions"),
)
# Email-keyed references, counted against each candidate's snapshot email.
IMPACT_EMAIL_REFERENCES = (
    ("horse_access_grants", "grantee_email", "pending horse access sent to their email"),
)


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.isoformat()


def snapshot(user: Dict[str, Any]) -> Dict[str, Any]:
    return {field: user.get(field) for field in SNAPSHOT_FIELDS if user.get(field) is not None}


def _norm(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def _digits(value: Any) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def signals(snapshots: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Shared identifiers between candidates: listed for the reviewer, never
    counted as evidence."""
    out = []
    for kind, field, key in (("same_email", "email", _norm), ("same_name", "full_name", _norm),
                             ("same_phone", "phone", _digits)):
        groups: Dict[str, List[str]] = {}
        for snap in snapshots:
            value = key(snap.get(field))
            if value:
                groups.setdefault(value, []).append(snap["id"])
        for ids in groups.values():
            if len(ids) > 1:
                out.append({"kind": kind, "user_ids": ids, "counts_as_evidence": False})
    return out


def conflicts(snapshots: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for field in CONFLICT_FIELDS:
        values = {snap["id"]: snap.get(field) for snap in snapshots}
        if len({repr(v) for v in values.values()}) > 1:
            out.append({"field": field, "values": values})
    return out


async def impact(db, snapshots: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """Counts of what refers to each account: what an alias plan would have
    to account for. Read only, and partial: it names what it counted."""
    accounts: Dict[str, List[Dict[str, Any]]] = {}
    for snap in snapshots:
        uid, rows = snap["id"], []
        for collection, field, label in IMPACT_REFERENCES:
            count = await db[collection].count_documents({field: uid})
            rows.append({"collection": collection, "field": field, "label": label, "count": count})
        email = (snap.get("email") or "").strip().lower()
        for collection, field, label in IMPACT_EMAIL_REFERENCES:
            count = await db[collection].count_documents({field: email}) if email else 0
            rows.append({"collection": collection, "field": field, "label": label, "count": count})
        accounts[uid] = rows
    counted = [f"{c}.{f}" for c, f, _ in IMPACT_REFERENCES + IMPACT_EMAIL_REFERENCES]
    return {"scope": IMPACT_SCOPE, "counted": counted, "accounts": accounts,
            "note": "Only the references listed in 'counted' were checked; other records may refer to these accounts."}


def plan_supporting(evidence: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [e for e in evidence or [] if e.get("kind") in PLAN_SUPPORTING_KINDS
            and (e.get("kind") not in REFERENCE_REQUIRED or e.get("reference"))]


async def ensure_indexes(db) -> None:
    coll = db[COLLECTION]
    await coll.create_index("id", unique=True, name="idc_id_unique")
    await coll.create_index("active_key", unique=True, sparse=True, name="idc_active_key_unique")
    await coll.create_index([("status", 1), ("created_at", 1)], name="idc_status_created")
    await coll.create_index("candidate_user_ids", name="idc_candidates")


def history_entry(action: str, actor_id: str, at: datetime, *, before: Optional[str], after: Optional[str],
                  reason: Optional[str] = None, **extra: Any) -> Dict[str, Any]:
    entry = {"action": action, "actor_user_id": actor_id, "at": iso(at), "from_status": before,
             "to_status": after}
    if reason:
        entry["reason"] = reason
    entry.update({k: v for k, v in extra.items() if v is not None})
    return entry


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in (row or {}).items() if k != "_id"}
