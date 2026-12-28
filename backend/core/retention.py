"""core/retention.py — the retention and deletion job (FD-2026-09-09-20).

The retention table in ``docs/SERVICE_PROVIDER_REGISTER.md`` section 2 is the
specification; this module is the job it specifies. Six passes, each
bounded and idempotent:

1. **Soft-delete recovery expired.** Feature-module records archived through
   ``DELETE /feature-modules/{module}/records/{id}`` (and owner updates,
   which archive the same way) carry ``archived_at``. Thirty days after
   that stamp the recovery window closes and the row is removed. A row
   holding a ``storage_key`` has its object removed from the configured
   storage provider (Cloudflare R2 in production) first; if the object
   delete fails the row stays, so no object is ever orphaned.
2. **Deleted accounts.** ``core.account_lifecycle.anonymize_and_deactivate_user``
   tombstones the user row at deletion time. Ninety days later the personal
   rows that only that account could use (refresh tokens, notifications,
   notification preferences) are removed and the tombstone is stamped
   ``retention_purged_at``. The tombstone row itself stays because horses,
   invoices, and the audit trail reference its id.
3. **Legal records expired.** Audit log entries and the billing ledgers are
   kept seven years, then removed.
4. **Clinical records expired.** Archived dose records (C59: the original and
   its corrections are kept) stay out of pass 1 and are removed seven years
   after archive (FD-2026-09-20-01 D-V6).
5. **AI assistant counts expired.** The in-app AI assistant's daily question
   counts (``assistant_daily_counts``, a person's and a barn's: numbers only)
   are removed 90 days after the day they count (FD-2026-12-18-01 step 1c).
6. **AI assistant reports expired.** The answers people reported from the
   in-app AI assistant (``assistant_answer_reports``: the reporter's copy of
   the conversation and the answer) are removed 30 days after they were sent
   (FD-2026-12-18-01 step 1d).

A **legal hold** (``legal_holds`` collection, placed and lifted through
``routes/retention.py``) blocks every pass for the records it names: by
record id, by user id, or by barn, optionally narrowed to one collection.
Held rows are counted and reported, never touched.

A row's **correction records** (``core.corrections``) go with it, except those
a hold names. Each run ends with a step, ``correction_records_left_behind``,
that removes the records of a removed type of row whose row is gone and that
no current hold names, so a held record goes on the first run after its hold
lifts (FF-43-R004 PR 3g). A record whose row is still there is never touched.
The step is bounded like the passes, reported in its own phase rather than in
the run's totals, and audited as ``retention.purged``.

**Dry run is the default.** ``run_retention_job(db)`` reports what it would
remove and writes nothing; only ``apply=True`` removes anything. The
background loop in ``core/lifespan.py`` (``DISABLE_RETENTION_JOB`` to keep it
off) applies only when ``RETENTION_JOB_APPLY`` is true, so the staged
automation posture in the cutover plan (section 4.5) is one environment
change: loop on in dry run at cutover, apply after the founder's review.

Every applied removal is recorded in the audit log by record id and count,
never by content, so the trail shows what left and when without keeping
what the retention table says must go. The AI assistant's counts are recorded
by count alone: their ids name a person and a day.
"""
from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core import audit, corrections

RETENTION_POLICY_VERSION = "FD-2026-09-09-20"

SOFT_DELETE_RECOVERY_DAYS = 30
DELETED_ACCOUNT_PURGE_DAYS = 90
LEGAL_RECORD_RETENTION_DAYS = 7 * 365 + 2  # seven years, leap days included
# Clinical records: the founder's seven-year default for clinical records
# (FD-2026-09-20-01 D-V6). Counted from archive, so a record archived long after it
# was made keeps the longer period. The founder may set a longer override.
CLINICAL_RECORD_RETENTION_DAYS = 7 * 365 + 2
# The in-app AI assistant's daily question counts (FD-2026-12-18-01 step 1c): kept 90 days after the day they count, then
# removed. Collection -> its ``day`` field, the UTC date (YYYY-MM-DD) the row counts, compared as a date string.
ASSISTANT_COUNT_RETENTION_DAYS = 90
ASSISTANT_COUNT_COLLECTIONS: Dict[str, str] = {"assistant_daily_counts": "day"}   # core.assistant.counters.COLLECTION
# The answers people reported from the in-app AI assistant (FD-2026-12-18-01 step 1d, core.assistant.reports): kept 30
# days after they were sent, then removed. Collection -> its ``created_at`` field, an ISO time compared as a string.
# The numbers are core.assistant.reports.RETENTION_DAYS and COLLECTION (a test holds them equal).
ASSISTANT_REPORT_RETENTION_DAYS = 30
ASSISTANT_REPORT_COLLECTIONS: Dict[str, str] = {"assistant_answer_reports": "created_at"}

LEGAL_HOLDS_COLLECTION = "legal_holds"
RUNS_COLLECTION = "retention_runs"

HOLD_ACTIVE = "active"
HOLD_LIFTED = "lifted"
# FF-43-R003 PR 2: the portal's hold screen (a list for every role that reads holds; place and lift for the roles the
# routes admit), behind IDENTITY_FEATURES=legal_hold_screen. The routes answer as before either way; with the switch
# on, the list also says what this reader may do there (routes/retention.list_holds).
HOLD_SCREEN_ENV = "IDENTITY_FEATURES"
HOLD_SCREEN_FEATURE = "legal_hold_screen"


def hold_screen_enabled(env=None) -> bool:
    raw = (env if env is not None else os.environ).get(HOLD_SCREEN_ENV) or ""
    return HOLD_SCREEN_FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}

MODE_DRY_RUN = "dry_run"
MODE_APPLY = "apply"

# Feature-module collections (routes/backlog.py MODULES) plus owner updates
# and provider document uploads, every one of which archives with ``archived_at``. The financial and signed
# collections from the same registry are deliberately absent here: they are
# legal records (retention table row 5) and sit in LEGAL_RECORD_COLLECTIONS
# with the seven-year window instead.
SOFT_DELETE_COLLECTIONS: tuple = (
    "stall_assignments",
    "waitlist_entries",
    "pasture_schedules",
    "arena_schedule_blocks",
    "equipment_items",
    "supply_inventory_items",
    "health_reminders",
    "health_documents",
    "farrier_history",
    "medication_administration_logs",
    "injury_lameness_cases",
    "weight_condition_entries",
    "group_messages",
    "owner_media_updates",
    "emergency_contacts",
    "emergency_workflows",
    "training_plans",
    "show_entries",
    "ride_gps_tracks",
    "staff_shifts",
    "staff_task_assignments",
    "shift_handoff_reports",
    "automation_suggestions",
    "integration_connections",
    "offline_sync_queue",
    "document_scan_jobs",
    "qr_horse_ids",
    "owner_updates",
    # Service Provider Premium document uploads (core/provider_documents.py,
    # PR #70): archived rows carry ``archived_at`` and a ``storage_key``, so
    # the object is removed from R2 first and the row thirty days later.
    "provider_documents",
    # Owner horse documents (core/horse_documents.py, G1 A9): same archive and
    # object-first removal contract.
    "horse_documents",
    # Stored photos (core/media_attachments.py, FU-HLC-01): a replaced, removed
    # or withdrawn photo is archived; its object goes first, thirty days later.
    "media_attachments",
)

# A soft-delete collection whose rows are not all this job's to remove: only the
# rows matching the filter are purged. A stored photo held by another service
# (a video, later) is left to that service's own clean-up.
SOFT_DELETE_FILTERS: Dict[str, Dict[str, Any]] = {
    "media_attachments": {"provider": "object_store"},
}

# Legal and audit records: collection -> timestamp field the seven-year
# window is measured from. ``digital_forms`` (signed forms), ``expenses``,
# ``payment_profiles``, ``recurring_billing_rules`` and ``time_clock_entries``
# (payroll evidence) come from the feature-module registry; the rest are the
# ledgers and the audit trail the register names.
LEGAL_RECORD_COLLECTIONS: Dict[str, str] = {
    "audit_log": "ts",
    "billing_actions": "created_at",
    # Explicit financial import review attestations; never payment allocations.
    # Existing section-2 legal/audit class, with the same seven-year/hold rules.
    "financial_import_observations": "created_at",
    "provider_billing_actions": "created_at",
    "digital_forms": "created_at",
    "expenses": "created_at",
    "payment_profiles": "created_at",
    "recurring_billing_rules": "created_at",
    "time_clock_entries": "created_at",
    # Rider-health consent ledger (FF-48-R005): grants, revokes and deletion records, ids and text versions only,
    # no readings. A consent record in the register's legal class (lead, 9 Nov 2026; consent draft 7.4), kept seven
    # years from when it stopped being relied on: core/rider_health stamps retention_from on a revoke or a deletion
    # record when it is made, and on a grant only once a later event has replaced it and none of that type's
    # readings remain. A grant still in force, or whose data is still stored, has no retention_from, so the $lte
    # window never selects it. The ledger outlives the account.
    "rider_health_consent_events": "retention_from",
    # A deleted provider's licence checks (board #1708; the lead's ruling, 24 Nov 2026): a record of a check, in the
    # register's legal class (FD-2026-09-20-01 AT-10), kept seven years from when the account was deleted.
    # core/provider_credentials.close_for_deleted_account stamps retention_from at deletion. A living account's rows
    # have no retention_from, so the $lte window never selects them.
    "provider_credentials": "retention_from",
    # A platform reviewer's record of a payee's payout account (the register's legal class; the lead, 15 Dec 2026): a
    # dated record of a check, like the licence checks above. billing_actions holds the same note as ``reason``,
    # measured from created_at too, so both copies end together.
    "provider_kyc_reviews": "created_at",
}

# Clinical records inside a soft-delete collection: collection -> (timestamp
# field the seven-year window runs from, query naming the clinical rows). The
# soft-delete pass leaves these rows alone; only this window removes them.
#
# medication_administration_logs: a dose record (C59, #1345) is kept with its
# corrections, archive reason included, because "the original is kept". It is
# routes/backlog.py _was_dose_record's test, widened only towards keeping: an
# outcome status (administered, missed, held; any case or spacing, so rows from
# before #1345 count), or a recorder, record time or corrections field present. An
# archived plan that never became a dose still goes after thirty days.
# Whitespace as Python's str.strip() (which _was_dose_record uses) sees it, not
# PCRE's ASCII \s: a pre-#1345 status padded with a no-break space is a dose too.
_STRIP_WHITESPACE = "[" + "".join(re.escape(ch) for ch in map(chr, range(0x110000)) if ch.isspace()) + "]*"
DOSE_STATUS_PATTERN = f"^{_STRIP_WHITESPACE}(administered|missed|held){_STRIP_WHITESPACE}$"
DOSE_RECORD_QUERY: Dict[str, Any] = {"$or": [
    {"data.status": {"$regex": DOSE_STATUS_PATTERN, "$options": "i"}},
    # Only a dose is ever stamped with these (routes/backlog.py), so their presence
    # alone marks one. Presence keeps every row _was_dose_record calls a dose,
    # whatever the value's shape: the safe direction for a clinical record.
    {"recorded_by": {"$exists": True}},
    {"recorded_at": {"$exists": True}},
    {"corrections": {"$exists": True}},
]}
CLINICAL_RECORD_COLLECTIONS: Dict[str, Tuple[str, Dict[str, Any]]] = {
    "medication_administration_logs": ("archived_at", DOSE_RECORD_QUERY),
}

# Safeguarding evidence: never purged by this job and never deleted by any
# route; withdrawal is a state change on the row (FD-2026-09-20-02). Listed
# so the register and the tests can say so; the job reads nothing from it.
SAFEGUARDING_RECORD_COLLECTIONS: tuple = (
    "minor_contact_restrictions",
)

# Per-account rows removed ninety days after the account was deleted. Each
# is keyed by ``user_id`` and is useless to anyone but the deleted login.
DELETED_ACCOUNT_COLLECTIONS: tuple = (
    "refresh_tokens",
    "notifications",
    "notification_preferences",
    # FF-05-R009 Gmail import: the sealed refresh token, sign-in state,
    # recurring candidates and the import ledger (sender, message ids).
    "inbox_connections",
    "inbox_oauth_states",
    "inbox_candidates",
    "inbox_imports",
)

# Row fields a legal hold's ``user_id`` scope is matched against. ``subject_user_id`` names the person a
# rider-health consent ledger row is about; adding a field only ever holds more rows, never fewer.
_USER_FIELDS = ("user_id", "owner_user_id", "uploaded_by_user_id", "created_by", "author_user_id", "subject_user_id",
                # FF-31-R011: who filed a provider document, who uploaded a message attachment,
                # and who archived a row, so a hold on that person covers them too.
                "provider_user_id", "uploader_user_id", "archived_by",
                # FF-28-R008: who made a contact block and who it names, so a hold on either covers the block.
                "blocker_user_id", "blocked_user_id")

# Audit rows name their person differently: ``actor_user_id`` is who acted,
# and a ``resource_type`` of "user" with ``resource_id`` is who was acted on.
# Without these a user hold never covered that person's audit trail. Rows
# written with no barn (and, since #1299, every rider-health audit row)
# sit under the platform barn, so a barn hold does not cover them
# either. Rows that name a person only by
# ``actor_email`` (failed and locked logins) are not matched: see
# docs/DATA_RETENTION_JOB.md section 3.
_AUDIT_USER_FIELDS = ("actor_user_id",)

# The only fields the job reads from a candidate row. Content never leaves
# the collection through this module.
_CANDIDATE_PROJECTION = {
    "_id": 1, "id": 1, "barn_id": 1, "storage_key": 1,
    **{field: 1 for field in _USER_FIELDS},
    **{field: 1 for field in _AUDIT_USER_FIELDS},
    "resource_type": 1, "resource_id": 1,
}


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.isoformat()


def new_id() -> str:
    return str(uuid.uuid4())


def _flag(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in ("1", "true", "yes")


def apply_mode_enabled() -> bool:
    """True when the background loop may remove records (``RETENTION_JOB_APPLY``)."""
    return _flag("RETENTION_JOB_APPLY")


def upload_sweep_enabled() -> bool:
    """True when a run looks for abandoned uploads at all (``RETENTION_UPLOAD_SWEEP``, off by default)."""
    return _flag("RETENTION_UPLOAD_SWEEP")


def automation_enabled() -> bool:
    """True when the background loop runs at all (``DISABLE_RETENTION_JOB`` unset)."""
    return not _flag("DISABLE_RETENTION_JOB")


def batch_size() -> int:
    try:
        return max(1, int(os.environ.get("RETENTION_JOB_BATCH_SIZE", "500")))
    except ValueError:
        return 500


def policy() -> Dict[str, Any]:
    """The decided windows, as the admin surface and the docs report them."""
    return {
        "policy_version": RETENTION_POLICY_VERSION,
        "soft_delete_recovery_days": SOFT_DELETE_RECOVERY_DAYS,
        "deleted_account_purge_days": DELETED_ACCOUNT_PURGE_DAYS,
        "legal_record_retention_days": LEGAL_RECORD_RETENTION_DAYS,
        "clinical_record_retention_days": CLINICAL_RECORD_RETENTION_DAYS,
        "soft_delete_collections": list(SOFT_DELETE_COLLECTIONS),
        "legal_record_collections": dict(LEGAL_RECORD_COLLECTIONS),
        "clinical_record_collections": {name: field for name, (field, _) in CLINICAL_RECORD_COLLECTIONS.items()},
        "assistant_count_retention_days": ASSISTANT_COUNT_RETENTION_DAYS,
        "assistant_count_collections": dict(ASSISTANT_COUNT_COLLECTIONS),
        "assistant_report_retention_days": ASSISTANT_REPORT_RETENTION_DAYS,
        "assistant_report_collections": dict(ASSISTANT_REPORT_COLLECTIONS),
        "deleted_account_collections": list(DELETED_ACCOUNT_COLLECTIONS),
        "rider_health_person_collections": dict(RIDER_HEALTH_PERSON_COLLECTIONS),
        "automation_enabled": automation_enabled(),
        "apply_mode_enabled": apply_mode_enabled(),
        "upload_sweep_enabled": upload_sweep_enabled(),
        "abandoned_upload_days": ABANDONED_UPLOAD_DAYS,
        "abandoned_upload_collections": list(ABANDONED_UPLOAD_COLLECTIONS),
        "batch_size": batch_size(),
    }


# ---------------------------------------------------------------------------
# Legal holds
# ---------------------------------------------------------------------------

class LegalHoldError(ValueError):
    pass


def _clean_scope(scope: Optional[Dict[str, Any]]) -> Dict[str, Optional[str]]:
    scope = scope or {}
    cleaned = {
        key: (str(scope.get(key)).strip() or None) if scope.get(key) is not None else None
        for key in ("collection", "record_id", "user_id", "barn_id")
    }
    if not (cleaned["record_id"] or cleaned["user_id"] or cleaned["barn_id"]):
        raise LegalHoldError("A legal hold must name a record id, a user id, or a barn id.")
    return cleaned


async def place_legal_hold(
    db, *, reference: str, reason: str, scope: Dict[str, Any], placed_by: Dict[str, Any],
) -> Dict[str, Any]:
    reference = (reference or "").strip()
    reason = (reason or "").strip()
    if len(reference) < 3:
        raise LegalHoldError("A legal hold needs the written-notice reference.")
    if len(reason) < 3:
        raise LegalHoldError("A legal hold needs a reason.")
    hold = {
        "id": new_id(),
        "reference": reference,
        "reason": reason,
        "scope": _clean_scope(scope),
        "status": HOLD_ACTIVE,
        "placed_by_user_id": placed_by.get("id"),
        "placed_at": iso(now_utc()),
        "lifted_by_user_id": None,
        "lifted_at": None,
        "lift_note": None,
        "policy_version": RETENTION_POLICY_VERSION,
    }
    await db[LEGAL_HOLDS_COLLECTION].insert_one(dict(hold))
    await audit.record(
        action="retention.legal_hold.placed", user=placed_by,
        resource_type="legal_hold", resource_id=hold["id"],
        metadata={"reference": reference, "scope": hold["scope"]},
    )
    return hold


async def lift_legal_hold(
    db, hold_id: str, *, lifted_by: Dict[str, Any], note: Optional[str] = None,
) -> Dict[str, Any]:
    hold = await db[LEGAL_HOLDS_COLLECTION].find_one({"id": hold_id}, {"_id": 0})
    if not hold:
        raise LegalHoldError("Legal hold not found.")
    if hold.get("status") != HOLD_ACTIVE:
        raise LegalHoldError("Legal hold is already lifted.")
    stamp = iso(now_utc())
    changes = {
        "status": HOLD_LIFTED,
        "lifted_by_user_id": lifted_by.get("id"),
        "lifted_at": stamp,
        "lift_note": (note or "").strip() or None,
    }
    await db[LEGAL_HOLDS_COLLECTION].update_one({"id": hold_id}, {"$set": changes})
    await audit.record(
        action="retention.legal_hold.lifted", user=lifted_by,
        resource_type="legal_hold", resource_id=hold_id,
        metadata={"reference": hold.get("reference"), "note": changes["lift_note"]},
    )
    return {**hold, **changes}


async def list_legal_holds(db, *, status: Optional[str] = None) -> List[Dict[str, Any]]:
    query: Dict[str, Any] = {}
    if status:
        query["status"] = status
    rows = await db[LEGAL_HOLDS_COLLECTION].find(query, {"_id": 0}).sort("placed_at", -1).to_list(500)
    return rows


async def active_legal_holds(db) -> List[Dict[str, Any]]:
    """At most 500, newest first (list_legal_holds): for showing. Anything that decides what may be deleted reads
    all_active_legal_holds, so an old hold is never cut off by a page size."""
    return await list_legal_holds(db, status=HOLD_ACTIVE)


async def all_active_legal_holds(db) -> List[Dict[str, Any]]:
    """Every active hold, uncapped (21f): what blocks an account deletion must never be cut off at a page size."""
    return await db[LEGAL_HOLDS_COLLECTION].find({"status": HOLD_ACTIVE}, {"_id": 0}).to_list(None)


# FF-30-R011 PR B (behind COMMS_FEATURES=agreement_package_holds): a record hold also covers the record's package, so
# a held agreement keeps what shows how it was made. That is the audit rows about the record (``resource_id``), and
# for a document request (a hold naming document_requests, or no collection), its guardian copies and their audit rows.
# It only ever holds more, and only in these two collections.
_PACKAGE_COLLECTIONS = ("audit_log", "document_requests")
_GUARDIAN_COPY_FIELD = "guardian_envelope_of"   # core/guardian_envelopes.PARENT_FIELD
_GUARDIAN_COPY_ID = "-g-"                       # a copy's id: the request's id, this, a hash (child_id there)


def agreement_package_holds_enabled() -> bool:
    from core import comms_features
    return comms_features.enabled(comms_features.AGREEMENT_PACKAGE_HOLDS)


def _holds_a_request(scope: Dict[str, Any]) -> bool:
    return not scope.get("collection") or scope["collection"] == "document_requests"   # none named, as for the row


def _package_holds(row: Dict[str, Any], collection: str, scope: Dict[str, Any]) -> bool:
    """Whether a record hold's package takes in ``row``. The switch is read only for the two package collections."""
    if collection not in _PACKAGE_COLLECTIONS or not agreement_package_holds_enabled():
        return False
    record_id = scope["record_id"]
    if collection == "audit_log":
        resource_id = row.get("resource_id")
        return resource_id == record_id or (_holds_a_request(scope) and isinstance(record_id, str)
                                            and isinstance(resource_id, str)
                                            and resource_id.startswith(record_id + _GUARDIAN_COPY_ID))
    return _holds_a_request(scope) and row.get(_GUARDIAN_COPY_FIELD) == record_id


def _package_clauses(collection: str, scope: Dict[str, Any]) -> List[Dict[str, Any]]:
    """``_package_holds`` as query clauses."""
    if collection not in _PACKAGE_COLLECTIONS or not agreement_package_holds_enabled():
        return []
    record_id = scope["record_id"]
    if collection == "audit_log":
        clauses: List[Dict[str, Any]] = [{"resource_id": record_id}]
        if _holds_a_request(scope) and isinstance(record_id, str):
            # Ids that start with the copy prefix, as a range: from the prefix up to (not including) the prefix with
            # its last character's successor. Exact: the rows the startswith in _package_holds takes in.
            prefix = record_id + _GUARDIAN_COPY_ID
            clauses.append({"resource_id": {"$gte": prefix, "$lt": prefix[:-1] + chr(ord(prefix[-1]) + 1)}})
        return clauses
    return [{_GUARDIAN_COPY_FIELD: record_id}] if _holds_a_request(scope) else []


def hold_for(row: Dict[str, Any], collection: str, holds: Iterable[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The first active hold covering ``row`` in ``collection``, else None."""
    row_id = row.get("id")
    user_ids = {row.get(field) for field in _USER_FIELDS if row.get(field)}
    if collection == "users" and row_id:
        user_ids.add(row_id)
    if collection == "audit_log":
        user_ids.update(row.get(field) for field in _AUDIT_USER_FIELDS if row.get(field))
        if row.get("resource_type") == "user" and row.get("resource_id"):
            user_ids.add(row["resource_id"])
    barn_id = row.get("barn_id")
    for hold in holds:
        if hold.get("status") != HOLD_ACTIVE:
            continue
        scope = hold.get("scope") or {}
        if scope.get("record_id") and _package_holds(row, collection, scope):   # FF-30-R011 PR B
            return hold
        if scope.get("collection") and scope["collection"] != collection:
            continue
        if scope.get("record_id"):
            if row_id and scope["record_id"] == row_id:
                return hold
            continue
        if scope.get("user_id"):
            if scope["user_id"] in user_ids:
                return hold
            continue
        if scope.get("barn_id") and barn_id and scope["barn_id"] == barn_id:
            return hold
    return None


def hold_clauses(collection: str, holds: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Query clauses matching the rows ``hold_for`` holds in ``collection``.

    The same rule as ``hold_for``, written as a query, so the candidate query
    can leave held rows out (``$nor``) and the report can count them (``$or``)
    in the database. Without it, held rows came back first in every batch and
    one hold covering a full batch stopped the collection from ever purging.
    """
    clauses: List[Dict[str, Any]] = []
    for hold in holds:
        if hold.get("status") != HOLD_ACTIVE:
            continue
        scope = hold.get("scope") or {}
        if scope.get("record_id"):
            clauses.extend(_package_clauses(collection, scope))   # FF-30-R011 PR B
        if scope.get("collection") and scope["collection"] != collection:
            continue
        if scope.get("record_id"):
            clauses.append({"id": scope["record_id"]})
            continue
        if scope.get("user_id"):
            user_id = scope["user_id"]
            fields = list(_USER_FIELDS)
            if collection == "users":
                fields.append("id")
            if collection == "audit_log":
                fields.extend(_AUDIT_USER_FIELDS)
                clauses.append({"resource_type": "user", "resource_id": user_id})
            clauses.extend({field: user_id} for field in fields)
            continue
        if scope.get("barn_id"):
            clauses.append({"barn_id": scope["barn_id"]})
    return clauses


def correction_record_holds(holds: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Query clauses for the correction records (core.corrections) the active ``holds`` name: by the record's id, the
    person who made it (``operator.user_id``) or the barn of the record it corrects (``target.barn_id``), under the same
    rule as ``hold_clauses``. A hold scoped to another collection names none."""
    clauses: List[Dict[str, Any]] = []
    for hold in holds:
        if hold.get("status") != HOLD_ACTIVE:
            continue
        scope = hold.get("scope") or {}
        if scope.get("collection") and scope["collection"] != corrections.COLLECTION:
            continue
        if scope.get("record_id"):
            clauses.append({"id": scope["record_id"]})
        elif scope.get("user_id"):
            clauses.append({"operator.user_id": scope["user_id"]})
        elif scope.get("barn_id"):
            clauses.append({"target.barn_id": scope["barn_id"]})
    return clauses


def _split_by_holds(query: Dict[str, Any], clauses: List[Dict[str, Any]]) -> tuple:
    """(query for rows no hold covers, query for held rows or None)."""
    if not clauses:
        return query, None
    return {"$and": [query, {"$nor": clauses}]}, {"$and": [query, {"$or": clauses}]}


# FF-30-R011 PR A (behind COMMS_FEATURES=retention_hold_trace): which hold kept what. Counts only, never rows; a row
# two holds cover counts under each, and the phases' own ``held`` counts are unchanged. Rider health is never traced,
# in any pass (its own, or the consent ledger in the legal pass: _UNTRACED_COLLECTIONS): which hold kept a person's
# rider-health records would say that the person used rider health, and more roles can read a run than may be told
# that (admin_portal/users.py). Their own counts stand, as before.
def hold_trace_enabled() -> bool:
    from core import comms_features
    return comms_features.enabled(comms_features.RETENTION_HOLD_TRACE)


def _trace_key(hold: Dict[str, Any]) -> int:
    """A hold's place in the trace: the row itself, read once per run, so two rows never share one (nothing makes a
    hold's stored ``id`` unique or present)."""
    return id(hold)


def _tally(trace: Dict[Any, Dict[str, Dict[str, int]]], hold: Dict[str, Any], phase: str, collection: str,
           n: int) -> None:
    counts = trace.setdefault(_trace_key(hold), {}).setdefault(phase, {})
    counts[collection] = counts.get(collection, 0) + n


async def _count_by_hold(db, collection: str, query: Dict[str, Any], holds: List[Dict[str, Any]],
                         trace: Dict[Any, Dict[str, Dict[str, int]]], phase: str, held: int) -> None:
    """Add to ``trace`` how many rows of ``query`` each hold keeps: the phase's own held query for that hold alone.
    Each hold keeps a subset of the phase's ``held`` rows, so with none held there is nothing to count, and where only
    one hold could hold any it keeps them all: no read either way."""
    if not held or collection in _UNTRACED_COLLECTIONS:
        return
    covering = [(hold, clauses) for hold in holds for clauses in [hold_clauses(collection, [hold])] if clauses]
    if len(covering) == 1:
        _tally(trace, covering[0][0], phase, collection, held)
        return
    for hold, clauses in covering:
        n = await db[collection].count_documents({"$and": [query, {"$or": clauses}]})
        if n:
            _tally(trace, hold, phase, collection, n)


def _hold_trace(holds: List[Dict[str, Any]], trace: Dict[Any, Dict[str, Dict[str, int]]]) -> List[Dict[str, Any]]:
    """One entry per active hold (one keeping nothing too), oldest placed first."""
    entries = []
    for hold in sorted(holds, key=lambda h: (str(h.get("placed_at") or ""), str(h.get("id")))):
        by_phase = trace.get(_trace_key(hold), {})
        entries.append({
            "hold_id": hold.get("id"), "reference": hold.get("reference"), "reason": hold.get("reason"),
            "scope": hold.get("scope") or {},
            "held": sum(n for counts in by_phase.values() for n in counts.values()),
            "by_phase": by_phase,
        })
    return entries


# ---------------------------------------------------------------------------
# The job
# ---------------------------------------------------------------------------

def _row_filter(row: Dict[str, Any]) -> Dict[str, Any]:
    if row.get("id"):
        return {"id": row["id"]}
    return {"_id": row["_id"]}


def _row_ref(row: Dict[str, Any]) -> str:
    return str(row.get("id") or row.get("_id"))


_CONFIGURED_OBJECT_STORES = ("r2", "s3", "s3_compatible")


def object_store_usable() -> bool:
    """True when an object delete would reach the configured store.

    ``storage.get_provider()`` falls back to the local development stub when the
    configured R2/S3 store fails to initialise, and the stub's delete only logs
    "pretending to delete". Counting that as a delete would purge the row and
    orphan the real object (FF-31-R011). So when a real store is configured, or
    the app runs as production or staging, the stub never counts as one.
    """
    from storage import get_provider
    if get_provider().name() != "local_dev_stub":
        return True
    configured = (os.environ.get("STORAGE_PROVIDER") or "").strip().lower()
    deployed = (os.environ.get("APP_ENV") or "").strip().lower() in ("production", "prod", "staging")
    return configured not in _CONFIGURED_OBJECT_STORES and not deployed


async def _delete_object(key: str) -> bool:
    """Ask the configured store to remove one object. True means the store accepted
    the delete (S3/R2 also accept a key that is already gone); it is not proof the
    provider purged its own copies. A failure, or no real store to ask, keeps the
    row so the object is retried next run."""
    from storage import get_provider
    if not object_store_usable():
        return False
    try:
        await get_provider().delete(key)
        return True
    except Exception:
        return False


async def _purge_collection(
    db, collection: str, query: Dict[str, Any], *, holds: List[Dict[str, Any]],
    apply: bool, limit: int, run_id: str, actor: Optional[Dict[str, Any]],
    trace: Optional[Dict[str, Any]] = None, phase: str = "", list_ids: bool = True,
) -> Dict[str, Any]:
    # Held rows are left out of the batch, so a hold over more rows than the
    # batch size never stops the rest of the collection from purging. They
    # are counted, not listed.
    # ``list_ids`` False: the audit row gives the count and no record ids, for a collection whose ids name a person
    # and a day (the AI assistant's counts: ``person:<user_id>:<day>``). Listing them would keep, in a record kept for
    # years, what the row's own window says must go, and after the person's account is deleted.
    open_query, held_query = _split_by_holds(query, hold_clauses(collection, holds))
    rows = await db[collection].find(open_query, _CANDIDATE_PROJECTION).to_list(limit)
    held = await db[collection].count_documents(held_query) if held_query else 0
    if trace is not None:
        await _count_by_hold(db, collection, query, holds, trace, phase, held)
    stats = {
        "candidates": len(rows), "held": held, "purged": 0,
        "objects_deleted": 0, "object_failures": 0,
    }
    purged_refs: List[str] = []
    forgotten = 0
    store_usable = object_store_usable()
    # The correction records a legal hold names stay even as the row they correct goes (FF-43-R004 PR 3a).
    held_records = correction_record_holds(holds) if collection in corrections.FOLLOWS else []
    # The rows, and the correction records, removed before a failure are still audited.
    try:
        for row in rows:
            if hold_for(row, collection, holds):
                # Second check: the query and hold_for state one rule, so this
                # should never fire; if it does the row is still kept.
                stats["held"] += 1
                continue
            if not apply:
                # Report what apply would do: with no real store to ask, the row is kept.
                if row.get("storage_key") and not store_usable:
                    stats["object_failures"] += 1
                    continue
                stats["purged"] += 1
                if row.get("storage_key"):
                    stats["objects_deleted"] += 1
                continue
            if row.get("storage_key"):
                if not await _delete_object(row["storage_key"]):
                    stats["object_failures"] += 1
                    continue
                stats["objects_deleted"] += 1
            # FF-43-R004 (the owner, 20 Dec, #1672): a correction record goes when the record it corrects goes. Its
            # records go first, so if that fails the row stays a candidate and the next run removes both.
            if collection in corrections.FOLLOWS and row.get("id"):
                forgotten += await corrections.forget(db, collection, [row["id"]], keep=held_records)
            await db[collection].delete_many(_row_filter(row))
            stats["purged"] += 1
            purged_refs.append(_row_ref(row))
    finally:
        if apply and (purged_refs or forgotten):
            await audit.record(
                action="retention.purged", user=actor, actor_role=None if actor else "system",
                resource_type="collection", resource_id=collection,
                metadata={
                    "run_id": run_id, "policy_version": RETENTION_POLICY_VERSION,
                    "count": len(purged_refs), **({"record_ids": purged_refs} if list_ids else {}),
                    "objects_deleted": stats["objects_deleted"],
                    **({"correction_records": forgotten} if forgotten else {}),
                },
            )
    return stats


LEFT_BEHIND_PHASE = "correction_records_left_behind"


async def _purge_records_left_behind(
    db, *, holds: List[Dict[str, Any]], apply: bool, limit: int, run_id: str, actor: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """FF-43-R004 PR 3g (the lead, #1672 7899467897 c): the correction records of a removed type of row
    (``corrections.FOLLOWS``) whose row is gone. A purge keeps those a current hold names as their row goes, and until
    now nothing came back for them once the hold lifted. Removed here unless a current hold names them: at most
    ``limit`` a type per run, the first by id. A record whose row is still there is never touched. Counted in this
    phase, not in the run's totals (they count the app's own rows, and a row's records were never in them); each
    removal is audited as ``retention.purged``, by record id and count."""
    held_records = correction_record_holds(holds)
    phase: Dict[str, Any] = {"collections": {}}
    for collection in corrections.FOLLOWS:
        found = [r["id"] for r in await corrections.left_behind(db, collection, limit=limit, keep=held_records)]
        held = len(await corrections.left_behind(db, collection, limit=limit, held=held_records)) if held_records else 0
        stats = {"candidates": len(found), "held": held, "purged": len(found)}   # a dry run: what apply would do
        if apply:
            stats["purged"] = await corrections.forget_left_behind(db, collection, found, keep=held_records)
            if stats["purged"]:
                await audit.record(
                    action="retention.purged", user=actor, actor_role=None if actor else "system",
                    resource_type="collection", resource_id=corrections.COLLECTION,
                    metadata={"run_id": run_id, "policy_version": RETENTION_POLICY_VERSION, "phase": LEFT_BEHIND_PHASE,
                              "rows_of": collection, "count": stats["purged"], "record_ids": found,
                              "correction_records": stats["purged"]},
                )
        phase["collections"][collection] = stats
    return phase


async def _purge_deleted_accounts(
    db, *, cutoff: str, holds: List[Dict[str, Any]], apply: bool, limit: int,
    run_id: str, actor: Optional[Dict[str, Any]], trace: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    query = {
        "account_status": "deleted",
        "deleted_at": {"$lte": cutoff},
        "retention_purged_at": {"$exists": False},
    }
    open_query, held_query = _split_by_holds(query, hold_clauses("users", holds))
    users = await db.users.find(open_query, {"_id": 0, "id": 1, "barn_id": 1, "deleted_at": 1}).to_list(limit)
    stats: Dict[str, Any] = {
        "candidates": len(users),
        "held": await db.users.count_documents(held_query) if held_query else 0,
        "purged": 0,
        "rows_removed": {name: 0 for name in DELETED_ACCOUNT_COLLECTIONS},
        "purged_user_ids": [],
    }
    if trace is not None:
        await _count_by_hold(db, "users", query, holds, trace, "deleted_accounts", stats["held"])
    for user in users:
        if hold_for(user, "users", holds):
            stats["held"] += 1  # second check, as in _purge_collection
            continue
        removed: Dict[str, int] = {}
        for name in DELETED_ACCOUNT_COLLECTIONS:
            if apply:
                res = await db[name].delete_many({"user_id": user["id"]})
                removed[name] = int(getattr(res, "deleted_count", 0) or 0)
            else:
                removed[name] = await db[name].count_documents({"user_id": user["id"]})
            stats["rows_removed"][name] += removed[name]
        stats["purged"] += 1
        if not apply:
            continue
        stamp = iso(now_utc())
        await db.users.update_one({"id": user["id"]}, {"$set": {"retention_purged_at": stamp}})
        stats["purged_user_ids"].append(user["id"])
        await audit.record(
            action="retention.account_purged", user=actor, actor_role=None if actor else "system",
            barn_id=user.get("barn_id"), resource_type="user", resource_id=user["id"],
            metadata={
                "run_id": run_id, "policy_version": RETENTION_POLICY_VERSION,
                "deleted_at": user.get("deleted_at"), "rows_removed": removed,
            },
        )
    return stats


# FF-48-R005, founder answer 18 (15 Nov 2026): two small per-person rider-health records outlive the account's
# deletion, because core/rider_health.purge_for_account records its revokes through them: which readings are switched
# on (the consent state) and the person's event counter. They go 90 days after deletion with the other per-person
# records, the state before the counter. The consent ledger stays (LEGAL_RECORD_COLLECTIONS, seven years). Collection
# -> the field naming the person. Every person with a state row has a counter (a state is written only after the
# counter is taken), so the counter's ids are the candidates.
RIDER_HEALTH_PERSON_COLLECTIONS: Dict[str, str] = {
    "rider_health_consent_state": "subject_user_id",
    "rider_health_consent_seq": "_id",
}
_RIDER_HEALTH_COUNTER = "rider_health_consent_seq"
_RIDER_HEALTH_READINGS = ("rider_health_sessions", "rider_health_samples")
# Every rider-health collection: the hold trace (FF-30-R011 PR A) never attributes one to a hold, whichever pass
# reads it. A rider's ride entries are rider health too (an entry comes only from a saved ride). No pass reads them;
# one that starts to leaves them out here, as rider health, adds them to test_ff30_r011's pinned set, and adds this
# file and that test to test_ff48_r005_ride_entries's list of files that may name them.
_UNTRACED_COLLECTIONS = frozenset({"rider_health_consent_events", *RIDER_HEALTH_PERSON_COLLECTIONS,
                                   *_RIDER_HEALTH_READINGS})
_LOOKUP_CHUNK = 500


async def _purge_rider_health_person_records(
    db, *, cutoff: str, holds: List[Dict[str, Any]], apply: bool, limit: int,
    run_id: str, actor: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Remove a deleted person's rider-health consent state and counter once the 90 days have passed.

    Not while the rider-health removal is unfinished (the step still marked on the account, the account given up for
    support, or readings still stored). core/account_lifecycle.retry_rider_health_purges (hourly) purges a marked
    account, or one still holding readings, again; a given-up account it leaves until support has removed its
    readings, then finishes its ledger. Either way purge_for_account takes a counter value for each revoke it still
    has to write, and a counter started over would put those revokes out of order. Those accounts are counted and
    retried on a later run. Held accounts stay, as in _purge_deleted_accounts; ``holds`` is every active hold,
    uncapped (all_active_legal_holds), so an old hold is never cut off by a page size. ``limit`` caps removals, not
    accounts looked at, so held or unfinished accounts early in the order never keep a later eligible one waiting.
    Unlike the other phases, every counter id is read each run (only people who used rider health have one).
    """
    stats: Dict[str, Any] = {
        "candidates": 0, "held": 0, "unfinished": 0, "purged": 0,
        "rows_removed": {name: 0 for name in RIDER_HEALTH_PERSON_COLLECTIONS},
    }
    ids = sorted(row["_id"] for row in await db[_RIDER_HEALTH_COUNTER].find({}, {"_id": 1}).to_list(None))
    for start in range(0, len(ids), _LOOKUP_CHUNK):
        if stats["purged"] >= limit:
            break
        users = await db.users.find(
            {"id": {"$in": ids[start:start + _LOOKUP_CHUNK]}, "account_status": "deleted",
             "deleted_at": {"$lte": cutoff}},
            {"_id": 0, "id": 1, "barn_id": 1, "deleted_at": 1, "deletion_cleanup_incomplete": 1,
             "rider_health_purge_failed_at": 1},
        ).to_list(None)
        for user in sorted(users, key=lambda u: u["id"]):
            if stats["purged"] >= limit:
                break
            stats["candidates"] += 1
            uid = user["id"]
            # A hold on the account, its barn or the person, or one scoped to either collection, keeps both rows.
            person = {"id": uid, "subject_user_id": uid, "barn_id": user.get("barn_id")}  # id: the counter's _id
            if hold_for(user, "users", holds) or any(hold_for(person, name, holds)
                                                     for name in RIDER_HEALTH_PERSON_COLLECTIONS):
                stats["held"] += 1
                continue
            if ("rider_health" in (user.get("deletion_cleanup_incomplete") or [])
                    or user.get("rider_health_purge_failed_at")
                    or any([await db[name].find_one({"user_id": uid}, {"_id": 1}) for name in _RIDER_HEALTH_READINGS])):
                stats["unfinished"] += 1
                continue
            removed: Dict[str, int] = {}
            for name, field in RIDER_HEALTH_PERSON_COLLECTIONS.items():
                if apply:
                    res = await db[name].delete_many({field: uid})
                    removed[name] = int(getattr(res, "deleted_count", 0) or 0)
                else:
                    removed[name] = await db[name].count_documents({field: uid})
                stats["rows_removed"][name] += removed[name]
            stats["purged"] += 1
            if not apply:
                continue
            await audit.record(
                action="retention.rider_health_person_records_purged", user=actor,
                # Filed under no barn (lead, 9 Nov 2026, as routes/rider_health files its own rows): that a named rider
                # used rider health is itself health data, and a barn's audit read must not show it. Seven-year rows.
                actor_role=None if actor else "system", barn_id=audit.PLATFORM_AUDIT_BARN_ID,
                resource_type="user", resource_id=uid,
                metadata={"run_id": run_id, "policy_version": RETENTION_POLICY_VERSION,
                          "deleted_at": user.get("deleted_at"), "rows_removed": removed},
            )
    return stats


# FF-31-R011: an upload intent that was never confirmed leaves a row and maybe an object nobody can see. After a week
# (the intent's link lives 15 minutes) the row and its object go. Only rows whose bytes went to the object store:
# a protected (private recovery) row has no object here, and AI draft sources have their own workflow cleanup.
ABANDONED_UPLOAD_DAYS = 7
# A claimed row is retaken only once its claim is this old, so two overlapping runs (instances booting together, an
# admin run during the loop) cannot both claim it: the first claim renews abandoned_at.
ABANDONED_CLAIM_LEASE_MINUTES = 60
STATUS_UPLOAD_PENDING = "upload_pending"
STATUS_UPLOAD_ABANDONED = "upload_abandoned"
ABANDONED_UPLOAD_COLLECTIONS: Dict[str, Dict[str, Any]] = {
    "horse_documents": {},
    "provider_documents": {},
    "lease_agreement_copies": {},
    "message_attachments": {"message_id": None},
    # Stored photos (core/media_attachments.py): only the object store's rows.
    "media_attachments": {"provider": "object_store"},
}


def _abandoned_query(cutoff: str, extra: Dict[str, Any], lease_cutoff: str) -> Dict[str, Any]:
    # An ``upload_abandoned`` row is one an earlier run claimed and then stopped on (a restart, a store or database
    # error): no confirm route accepts it, so a run finishes it once that claim's lease has run out.
    return {"$or": [{"status": STATUS_UPLOAD_PENDING},
                    {"status": STATUS_UPLOAD_ABANDONED, "abandoned_at": {"$lte": lease_cutoff}}],
            "created_at": {"$lte": cutoff},
            "storage_key": {"$exists": True, "$nin": [None, ""]},
            "storage_provider": {"$ne": "protected_recovery"}, **extra}


async def _sweep_abandoned(
    db, collection: str, query: Dict[str, Any], *, holds: List[Dict[str, Any]],
    delete: bool, limit: int, run_id: str, actor: Optional[Dict[str, Any]],
    trace: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Like ``_purge_collection``, but a row is first claimed (still unconfirmed, then marked abandoned), so a
    confirmation that lands mid-run keeps its file: confirm only accepts an ``upload_pending`` row. The claim is
    stamped when it is made (the lease runs from there), and every later write names this run, so a run that took
    over a stale claim is never undone, nor its purge counted, by the run it took over from."""
    open_query, held_query = _split_by_holds(query, hold_clauses(collection, holds))
    rows = await db[collection].find(open_query, _CANDIDATE_PROJECTION).to_list(limit)
    held = await db[collection].count_documents(held_query) if held_query else 0
    if trace is not None:
        await _count_by_hold(db, collection, query, holds, trace, "abandoned_uploads", held)
    stats = {"candidates": len(rows), "held": held, "purged": 0, "objects_deleted": 0, "object_failures": 0,
             "confirmed_meanwhile": 0, "claim_lost": 0}
    purged_refs: List[str] = []
    store_usable = object_store_usable()
    for row in rows:
        if hold_for(row, collection, holds):
            stats["held"] += 1
            continue
        if not store_usable:
            stats["object_failures"] += 1          # no real store to ask: kept, in a dry run as in a delete
            continue
        if not delete:
            stats["purged"] += 1
            stats["objects_deleted"] += 1
            continue
        claimed = await db[collection].update_one(
            {**_row_filter(row), **query},
            {"$set": {"status": STATUS_UPLOAD_ABANDONED, "abandoned_at": iso(now_utc()), "retention_run_id": run_id}})
        if getattr(claimed, "modified_count", 0) != 1:
            stats["confirmed_meanwhile"] += 1      # confirmed (or changed) since it was read: left alone
            continue
        if not await _delete_object(row["storage_key"]):
            await db[collection].update_one({**_row_filter(row), "status": STATUS_UPLOAD_ABANDONED,
                                             "retention_run_id": run_id},
                                            {"$set": {"status": STATUS_UPLOAD_PENDING},
                                             "$unset": {"abandoned_at": "", "retention_run_id": ""}})
            stats["object_failures"] += 1          # back to pending, so a later run tries again
            continue
        stats["objects_deleted"] += 1
        removed = await db[collection].delete_many({**_row_filter(row), "status": STATUS_UPLOAD_ABANDONED,
                                                    "retention_run_id": run_id})
        if getattr(removed, "deleted_count", 0) != 1:
            stats["claim_lost"] += 1              # another run took the claim over: its purge, not this run's
            continue
        stats["purged"] += 1
        purged_refs.append(_row_ref(row))
    if purged_refs:
        await audit.record(
            action="retention.abandoned_uploads_purged", user=actor, actor_role=None if actor else "system",
            resource_type="collection", resource_id=collection,
            metadata={"run_id": run_id, "policy_version": RETENTION_POLICY_VERSION, "count": len(purged_refs),
                      "record_ids": purged_refs, "objects_deleted": stats["objects_deleted"]},
        )
    return stats


async def run_retention_job(
    db, *, apply: bool = False, now: Optional[datetime] = None,
    trigger: str = "admin", actor: Optional[Dict[str, Any]] = None,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    """One bounded pass over the retention windows.

    ``apply=False`` (the default) reports and writes nothing except the run
    record. ``apply=True`` removes what the report names. Shared by the
    lifespan loop and ``POST /admin/retention/run`` so neither can drift.
    """
    current = now or now_utc()
    run_id = new_id()
    mode = MODE_APPLY if apply else MODE_DRY_RUN
    per_collection = limit or batch_size()
    # Every active hold, uncapped, for every phase (lead, 15 Nov 2026, found reading #1507): list_legal_holds reads at
    # most 500, newest first, so with more active holds an older one was ignored and the rows it holds went. The $nor
    # each phase builds from these stays small at pilot scale.
    holds = await all_active_legal_holds(db)
    trace: Optional[Dict[str, Any]] = {} if hold_trace_enabled() else None   # FF-30-R011 PR A

    soft_cutoff = iso(current - timedelta(days=SOFT_DELETE_RECOVERY_DAYS))
    account_cutoff = iso(current - timedelta(days=DELETED_ACCOUNT_PURGE_DAYS))
    legal_cutoff = iso(current - timedelta(days=LEGAL_RECORD_RETENTION_DAYS))
    clinical_cutoff = iso(current - timedelta(days=CLINICAL_RECORD_RETENTION_DAYS))
    # A count of day D goes once the run's UTC date is D + 90 days or later.
    assistant_cutoff = (current - timedelta(days=ASSISTANT_COUNT_RETENTION_DAYS)).astimezone(timezone.utc).date().isoformat()
    # A report sent at T goes on the first run at T + 30 days or later.
    report_cutoff = iso(current - timedelta(days=ASSISTANT_REPORT_RETENTION_DAYS))

    soft: Dict[str, Any] = {"cutoff": soft_cutoff, "collections": {}}
    for name in SOFT_DELETE_COLLECTIONS:
        query: Dict[str, Any] = {"archived_at": {"$lte": soft_cutoff}}
        if name in SOFT_DELETE_FILTERS:
            query = {"$and": [query, SOFT_DELETE_FILTERS[name]]}
        if name in CLINICAL_RECORD_COLLECTIONS:
            # Clinical rows wait for their own seven-year window below.
            query = {"$and": [query, {"$nor": [CLINICAL_RECORD_COLLECTIONS[name][1]]}]}
        soft["collections"][name] = await _purge_collection(
            db, name, query,
            holds=holds, apply=apply, limit=per_collection, run_id=run_id, actor=actor,
            trace=trace, phase="soft_delete_recovery_expired",
        )

    accounts = await _purge_deleted_accounts(
        db, cutoff=account_cutoff, holds=holds, apply=apply,
        limit=per_collection, run_id=run_id, actor=actor, trace=trace,
    )
    rider_health_records = await _purge_rider_health_person_records(
        db, cutoff=account_cutoff, holds=holds, apply=apply,
        limit=per_collection, run_id=run_id, actor=actor,
    )

    legal: Dict[str, Any] = {"cutoff": legal_cutoff, "collections": {}}
    for name, field in LEGAL_RECORD_COLLECTIONS.items():
        legal["collections"][name] = await _purge_collection(
            db, name, {field: {"$lte": legal_cutoff}},
            holds=holds, apply=apply, limit=per_collection, run_id=run_id, actor=actor,
            trace=trace, phase="legal_records_expired",
        )

    clinical: Dict[str, Any] = {"cutoff": clinical_cutoff, "collections": {}}
    for name, (field, rows) in CLINICAL_RECORD_COLLECTIONS.items():
        clinical["collections"][name] = await _purge_collection(
            db, name, {"$and": [{field: {"$lte": clinical_cutoff}}, rows]},
            holds=holds, apply=apply, limit=per_collection, run_id=run_id, actor=actor,
            trace=trace, phase="clinical_records_expired",
        )

    assistant: Dict[str, Any] = {"cutoff": assistant_cutoff, "collections": {}}
    for name, field in ASSISTANT_COUNT_COLLECTIONS.items():
        assistant["collections"][name] = await _purge_collection(
            db, name, {field: {"$lte": assistant_cutoff}},
            holds=holds, apply=apply, limit=per_collection, run_id=run_id, actor=actor,
            trace=trace, phase="assistant_counts_expired", list_ids=False,
        )

    reports: Dict[str, Any] = {"cutoff": report_cutoff, "collections": {}}
    for name, field in ASSISTANT_REPORT_COLLECTIONS.items():
        reports["collections"][name] = await _purge_collection(
            db, name, {field: {"$lte": report_cutoff}},
            holds=holds, apply=apply, limit=per_collection, run_id=run_id, actor=actor,
            trace=trace, phase="assistant_reports_expired",
        )

    # Abandoned uploads (RETENTION_UPLOAD_SWEEP): deleted only when this run applies and RETENTION_JOB_APPLY is on,
    # whoever started the run; otherwise counted as a dry run would.
    upload_cutoff = iso(current - timedelta(days=ABANDONED_UPLOAD_DAYS))
    sweep_deletes = apply and apply_mode_enabled()
    uploads: Dict[str, Any] = {"enabled": upload_sweep_enabled(), "deletes": False, "cutoff": upload_cutoff,
                               "counted_only": False, "collections": {}}
    if uploads["enabled"]:
        uploads["deletes"] = sweep_deletes
        # An apply run with RETENTION_JOB_APPLY off only counts these: its totals and audit must not say they went.
        uploads["counted_only"] = apply and not sweep_deletes
        for name, extra in ABANDONED_UPLOAD_COLLECTIONS.items():
            uploads["collections"][name] = await _sweep_abandoned(
                db, name, _abandoned_query(upload_cutoff, extra, iso(current - timedelta(minutes=ABANDONED_CLAIM_LEASE_MINUTES))),
                holds=holds, delete=sweep_deletes,
                limit=per_collection, run_id=run_id, actor=actor,
                # Only counted (an apply with RETENTION_JOB_APPLY off): left out of the trace, as of the totals.
                trace=None if uploads["counted_only"] else trace,
            )

    # FF-43-R004 PR 3g: last, the correction records a lifted hold left behind (its own phase, not in the totals).
    left_behind = await _purge_records_left_behind(
        db, holds=holds, apply=apply, limit=per_collection, run_id=run_id, actor=actor,
    )

    totals = {"candidates": 0, "held": 0, "purged": 0, "objects_deleted": 0, "object_failures": 0}
    for block in (soft, legal, clinical, assistant, reports) + (() if uploads["counted_only"] else (uploads,)):
        for stats in block["collections"].values():
            for key in totals:
                totals[key] += stats.get(key, 0)
    for key in ("candidates", "held", "purged"):
        totals[key] += accounts[key] + rider_health_records[key]

    finished = now_utc()
    run = {
        "id": run_id,
        "mode": mode,
        "trigger": trigger,
        "triggered_by_user_id": (actor or {}).get("id"),
        "policy_version": RETENTION_POLICY_VERSION,
        "started_at": iso(current),
        "finished_at": iso(finished),
        "active_legal_holds": len(holds),
        "phases": {
            "soft_delete_recovery_expired": soft,
            "deleted_accounts": accounts,
            "rider_health_person_records": rider_health_records,
            "legal_records_expired": legal,
            "clinical_records_expired": clinical,
            "assistant_counts_expired": assistant,
            "assistant_reports_expired": reports,
            "abandoned_uploads": uploads,
            LEFT_BEHIND_PHASE: left_behind,
        },
        "totals": totals,
    }
    if trace is not None:
        run["hold_trace"] = _hold_trace(holds, trace)
    await db[RUNS_COLLECTION].insert_one(dict(run))
    await audit.record(
        action="retention.run_completed" if apply else "retention.dry_run_completed",
        user=actor, actor_role=None if actor else "system",
        resource_type="retention_run", resource_id=run_id,
        metadata={"mode": mode, "trigger": trigger, "totals": totals,
                  "active_legal_holds": len(holds), "policy_version": RETENTION_POLICY_VERSION},
    )
    return run


async def recent_runs(db, *, limit: int = 50) -> List[Dict[str, Any]]:
    return await db[RUNS_COLLECTION].find({}, {"_id": 0}).sort("started_at", -1).to_list(limit)


async def ensure_retention_indexes(db) -> None:
    await db[LEGAL_HOLDS_COLLECTION].create_index([("status", 1), ("placed_at", -1)])
    await db[RUNS_COLLECTION].create_index([("started_at", -1)])
    await db.users.create_index([("account_status", 1), ("deleted_at", 1)])
