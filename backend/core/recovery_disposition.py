"""Approved private-recovery classification and content-free lifecycle controls.

Founder accepted the six-point mapping on 2026-10-14. Approval is a policy
classification, not environment activation or permission to execute a purge.
Unknown device branches, shared objects and backups require coordination;
this module deliberately exposes no irreversible deletion shortcut.
"""
from __future__ import annotations

import os
from collections import Counter
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

POLICY_ID = "FD-2026-10-14-PRIVATE-RECOVERY-1"
TEST_POLICY_ID = "test-only-not-production-authority"
SOURCE = "docs/PRIVATE_RECOVERY_DISPOSITION.md"
CLASSIFICATIONS = {
    "active_snapshot": "active_private_customer_record",
    "unconfirmed_ai": "active_private_customer_record",
    "unresolved_command": "preserve_until_outcome_reconciled",
    "conflict_or_late_branch": "preserve_until_explicitly_resolved",
    "discarded_snapshot": "soft_delete_recovery",
    "completion_marker": "preserve_for_late_branches",
    "wrapped_key": "retain_for_all_dependent_snapshots_and_backups",
    "uploaded_source": "dependent_record_policy_or_hold",
    "browser_copy": "authenticated_disposition_acknowledgment",
    "backup": "provider_backup_policy",
    "content_free_audit": "legal_and_audit_record",
}


def resolve_policy(policy_id):
    if policy_id == POLICY_ID:
        return {"id": POLICY_ID, "source": SOURCE, "classification_approved": True,
                "production_activation": False, "classes": dict(CLASSIFICATIONS)}
    if policy_id == TEST_POLICY_ID and os.environ.get("APP_ENV") == "test":
        return {"id": policy_id, "source": "synthetic-fixture", "classification_approved": False,
                "production_activation": False, "classes": dict(CLASSIFICATIONS)}
    raise ValueError("Unknown or unavailable private recovery policy")


def require_current_policy(row):
    policy_id = os.environ.get("INPUT_RECOVERY_RETENTION_POLICY_ID", "").strip()
    resolve_policy(policy_id)
    if row.get("retention_policy_id") != policy_id:
        raise HTTPException(409, {"code": "recovery_policy_changed", "message":
            "This private draft needs a reviewed policy migration before recovery. Its encrypted copy is retained."})


def lifecycle_metadata(payload):
    """Strict metadata only; never source text, form values, or command bodies."""
    unresolved = any(payload.get(k) for k in ("pendingCreate", "pendingApply", "pendingSave", "pendingConfirmation", "sendAttempt", "submission", "attempts"))
    attachment = payload.get("attachment") or {}
    return {"version": 1, "kind": "completion_marker" if payload.get("_recovery_completed") is True else "active_snapshot",
            "unresolved_command": bool(unresolved), "has_source_dependency": bool(attachment.get("source_id")),
            # Existing browser branches have no durable all-device close proof.
            # Do not infer that all branches closed from one completed writer.
            "device_branches_accounted": False}


def _date(value):
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return result if result.tzinfo else None
    except (ValueError, TypeError):
        return None


def classify(row, holds, *, now):
    from core import retention
    normalized = {**row, "id": row.get("draft_id") or row.get("id")}
    if retention.hold_for(normalized, "private_input_recovery", holds):
        return "legal_hold"
    try:
        require_current_policy(row)
    except (ValueError, HTTPException):
        return "policy_migration_required"
    lifecycle = row.get("lifecycle") or {}
    if lifecycle.get("version") != 1:
        return "legacy_lifecycle_requires_review"
    if lifecycle.get("unresolved_command"):
        return "unresolved_command"
    if lifecycle.get("has_source_dependency"):
        return "source_dependency_requires_review"
    if row.get("state") != "discarded":
        return "retain_active_or_late_branch"
    discarded = _date(row.get("discarded_at"))
    if discarded is None or discarded > now:
        return "invalid_discard_timestamp"
    if discarded + timedelta(days=retention.SOFT_DELETE_RECOVERY_DAYS) > now:
        return "soft_delete_window"
    # Classification approval does not create missing cross-device or backup
    # evidence. Until the coordinator exists, expired candidates remain held.
    return "disposition_coordination_required"


async def active_holds(db):
    # The general admin listing caps at 500; custody operations must not
    # silently ignore older holds. Bounded overflow fails closed.
    rows = await db.legal_holds.find({"status": "active"}).to_list(5001)
    if len(rows) > 5000:
        raise HTTPException(503, "Recovery custody review needs a complete legal-hold inventory; no mutation performed")
    return rows


async def inventory(db, *, limit=500, after=None):
    """Read-only bounded inventory. No ciphertext/key/input leaves this function."""
    from core import retention
    limit = max(1, min(int(limit), 5000))
    holds = await active_holds(db)
    projection = {"_id": 0, "draft_id": 1, "user_id": 1, "barn_id": 1, "state": 1,
                  "retention_policy_id": 1, "discarded_at": 1, "lifecycle": 1,
                  "wrapped_key.key_id": 1}
    rows = await db.private_input_recovery.find({"draft_id": {"$gt": after}} if after else {}, projection).sort("draft_id", 1).to_list(limit + 1)
    examined = rows[:limit]
    now = datetime.now(timezone.utc)
    counts = Counter(classify(r, holds, now=now) for r in examined)
    key_counts = Counter((r.get("wrapped_key") or {}).get("key_id") or "missing" for r in examined)
    return {"mode": "dry_run", "policy_id": os.environ.get("INPUT_RECOVERY_RETENTION_POLICY_ID"),
            "examined": len(examined), "truncated": len(rows) > limit,
            "next_after": examined[-1]["draft_id"] if len(rows) > limit else None, "dispositions": dict(counts),
            "wrapping_key_references": dict(key_counts), "deleted": 0, "deletion_available": False,
            "remaining_controls": ["all-device branch disposition", "shared-source ownership", "backup/key retirement evidence"]}


KEY_RETIREMENT_REQUIRES = "Full current-row inventory plus retained backup restore evidence"


async def rewrap_batch(db, *, apply=False, limit=500, after=None, begin=None):
    """CAS rewrap preserves per-draft key and encrypted content; never retires keys.

No lifecycle eligibility or plaintext authorization is gained by rotation.
The compare-and-swap includes state/revision/old envelope, so a concurrent
writer, discard or rotation wins without being overwritten. Applied changes
carry their content-free operational receipt on the same atomic row update.
``begin`` (G7: the action runner's ``attempt.begin``) is awaited once, just
before the first row write; everything before it only reads.
"""
    from core import input_recovery as recovery, retention
    active, keys, policy = recovery.configuration()
    holds = await active_holds(db)
    rows = await db.private_input_recovery.find({"draft_id": {"$gt": after}} if after else {}).sort("draft_id", 1).to_list(max(1, min(int(limit), 5000)) + 1)
    limit = max(1, min(int(limit), 5000))
    counts = Counter()
    for row in rows[:limit]:
        if retention.hold_for({**row, "id": row.get("draft_id")}, recovery.COLLECTION, holds):
            counts["held"] += 1
            continue
        if row.get("retention_policy_id") != policy:
            counts["policy_migration_required"] += 1
            continue
        old = row.get("wrapped_key") or {}
        if old.get("key_id") == active:
            counts["already_current"] += 1
            continue
        try:
            key = recovery._unwrap(row, keys)
        except (HTTPException, KeyError, TypeError):
            counts["key_unavailable"] += 1
            continue
        if not apply:
            counts["would_rewrap"] += 1
            continue
        if begin is not None:
            await begin()
            begin = None
        wrapped = recovery._wrap(key, row, active, keys[active])
        receipt = {"from_key_id": old.get("key_id"), "to_key_id": active, "at": recovery.now(), "policy_id": policy}
        changed = await db.private_input_recovery.update_one(
            {"_id": row["_id"], "state": row.get("state"), "revision": row.get("revision"), "wrapped_key": old},
            {"$set": {"wrapped_key": wrapped, "last_key_rotation": receipt}})
        counts["rewrapped" if changed.matched_count == 1 else "changed_during_rotation"] += 1
    return {"mode": "apply" if apply else "dry_run", "counts": dict(counts), "truncated": len(rows) > limit,
            "next_after": rows[limit-1]["draft_id"] if len(rows) > limit else None,
            "keys_retired": 0, "key_retirement_requires": KEY_RETIREMENT_REQUIRES}
