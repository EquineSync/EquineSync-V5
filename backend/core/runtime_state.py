"""Phase 10B — tiny in-process runtime state for readiness reporting.

Pure process state: no DB, no external calls, no secrets. Written by the
application lifecycle (`core/lifespan.py`) and read by the readiness probe
(`routes/system.py`). Safe to import from both — no circular dependency.

Index-block tracking
--------------------
`on_startup()` runs several independent index-creation / data-integrity
blocks, each wrapped in its own try/except so one failure can't mask
another. Each block reports its own outcome here by name, and
`indexes_ensured` in the readiness snapshot is True only when EVERY block
has reported success -- not, as before, after the first one did.

`failed_index_blocks()` is what `/api/health/ready` uses to flip its HTTP
status to 503 when any block actually failed. A block that has not run
yet (still ``None``) does not count as failed, so readiness during the
startup window keeps its previous meaning; only a recorded failure
degrades it. The deploy workflow's health gate checks the status code
only, so this is what makes a genuine index-creation failure fail a
deploy instead of hiding in the response body.

A block that a configuration flag turns off entirely (today: the owner
digest under ``DISABLE_OWNER_DIGEST``) reports itself as SKIPPED. A
skipped block has nothing to ensure, so it counts toward
`indexes_ensured` like a success; without that, a deployment with the
digest disabled would read ``indexes_ensured: false`` forever with
nothing failed and nothing left to run, which is exactly what the Gate D
app-development service showed on its first boot of this code.
"""
from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional

# Every independent startup block that ensures indexes or repairs data.
# The names are stable identifiers surfaced on /api/health/ready; keep them
# in sync with the `mark_index_block(...)` calls in core/lifespan.py (a
# source test pins that every name here appears there).
INDEX_BLOCKS = (
    "task_engine",          # TaskEngine + refresh/notification/auth/audit/backlog indexes
    "account_memberships",  # Build-Next-3A membership indexes + mirror backfill
    "minor_safety",         # Build-Next-5A minor-safety / guardian safeguarding indexes
    "barn_id_backfill",     # Phase 4A/4B-7 barn_id stamp on legacy + null documents
    "billing_dedup",        # Phase 9B-2 recurring-invoice partial unique index
    "notification_ids",     # a notice written once by a fixed id is one row (notifications.id is unique)
    "barn_ids",             # a barn or person's workspace is one row (barns.id is unique)
    "stripe_id_uniqueness", # Phase 15.B / 15R-C unique indexes on Stripe-keyed collections
    "horse_ledger",         # HorseOps-1A ledger indexes
    "estimate_review",      # FF-36-R001 event estimate review indexes
    "owner_digest",         # Phase-C owner digest indexes (only when the digest is enabled)
    "retention",            # FD-2026-09-09-20 legal-hold / retention-run indexes (only when the job is enabled)
)

# FF-44-R006: background jobs whose loop iterations report failures here.
# Names match core/background_jobs.py where that registry exists. A failure
# is counted and timestamped; it never changes readiness status (a job that
# fails one pass keeps running and may recover), but it is visible on
# /api/health/ready and to whoever is answering an incident.
JOB_NAMES = (
    "task_materializer", "notifications", "owner_digest", "owner_weekly_recap", "auto_nudges",
    "care_reminders", "provider_invoice_automation", "barn_recurring_automation",
    "trainer_invoice_automation", "subscription_email_dispatcher", "dunning_tick",
    "community_help_escalation", "retention_job", "break_glass", "adulthood_transition", "inbox_recurrence",
    "tack_loan_overdue", "provider_succession_handover", "provider_service_plan_sweep",
    "provider_dormancy", "liveness_db_watchdog", "package_credit_expiry", "payment_recovery",
    "facility_authority_notice", "lesson_notice_retry", "group_waitlist_booking", "horse_merge_sweep", "sale_arrival_sweep",
    "rider_health_purge_retry", "handover_notice_retry", "deletion_removal_retry", "docusign_signed_copy_retry",
    "provider_credential_queue_notices", "safeguarding_decision_retry", "estimate_expiry",
    "calendar_link_expiry", "attio_barn_sync",
)

# Sentinel for a block that was deliberately not run because its feature is
# disabled by configuration. Distinct from True/False/None on purpose so the
# readiness snapshot can list it separately.
SKIPPED = "skipped"

_started_at_iso: Optional[str] = None
_started_monotonic: Optional[float] = None
# Per-block outcome: None = not run yet, True = ensured, False = failed,
# SKIPPED = disabled by configuration (nothing to ensure).
_index_blocks: Dict[str, object] = {name: None for name in INDEX_BLOCKS}
_job_failures: Dict[str, Dict[str, object]] = {}


def mark_started() -> None:
    global _started_at_iso, _started_monotonic
    _started_at_iso = datetime.now(timezone.utc).isoformat()
    _started_monotonic = time.monotonic()


def mark_job_failure(name: str) -> None:
    """Count one failed iteration of a background job. Never raises for a
    known job, so the loop's own error handling is not disturbed."""
    if name not in JOB_NAMES:
        raise KeyError(f"unknown background job: {name!r}")
    row = _job_failures.setdefault(name, {"count": 0, "last_failed_at": None})
    row["count"] = int(row["count"]) + 1
    row["last_failed_at"] = datetime.now(timezone.utc).isoformat()


def mark_index_block(name: str, ok: bool) -> None:
    """Record the outcome of one named startup block.

    Raises on an unknown name so a typo in lifespan.py fails loudly in tests
    rather than silently creating an untracked block.
    """
    if name not in _index_blocks:
        raise KeyError(f"unknown startup index block: {name!r}")
    first_failure = _index_blocks[name] is not False and not ok
    _index_blocks[name] = bool(ok)
    if name == "billing_dedup" and first_failure:
        # Render scopes service logs to the deploy. The block and process start
        # match the existing public snapshot, including across repeated probes.
        from sentry_sdk.integrations.logging import ignore_logger, ignore_logger_for_sentry_logs

        private_logger = logging.getLogger(__name__ + ".private_incident")
        ignore_logger(private_logger.name)  # Events and breadcrumbs.
        ignore_logger_for_sentry_logs(private_logger.name)
        private_logger.error(
            "startup_index_failed block=%s process_started_at=%s incident_ref=%s "
            "operator_role=render_service_log_operator release_action=hold_promotion",
            name, _started_at_iso, uuid.uuid4().hex,
        )


def mark_index_block_skipped(name: str) -> None:
    """Record that a named block was not run because its feature is disabled.

    Same loud failure on an unknown name as `mark_index_block`.
    """
    if name not in _index_blocks:
        raise KeyError(f"unknown startup index block: {name!r}")
    _index_blocks[name] = SKIPPED


def index_block_pending(name: str) -> bool:
    """True if the named block has not reported an outcome yet."""
    return _index_blocks[name] is None


def failed_index_blocks() -> List[str]:
    """Names of blocks that reported failure, in INDEX_BLOCKS order."""
    return [name for name in INDEX_BLOCKS if _index_blocks[name] is False]


def skipped_index_blocks() -> List[str]:
    """Names of blocks disabled by configuration, in INDEX_BLOCKS order."""
    return [name for name in INDEX_BLOCKS if _index_blocks[name] is SKIPPED]


def all_index_blocks_ensured() -> bool:
    """True only when every tracked block reported success or was skipped.

    A skipped block has nothing to ensure, so it must not hold the flag
    false; a pending or failed block does.
    """
    return all(
        _index_blocks[name] is True or _index_blocks[name] is SKIPPED
        for name in INDEX_BLOCKS
    )


def reset_for_tests() -> None:
    """Clear per-process state. Test-only; never called by the app."""
    global _started_at_iso, _started_monotonic
    _started_at_iso = None
    _started_monotonic = None
    for name in INDEX_BLOCKS:
        _index_blocks[name] = None
    _job_failures.clear()


def snapshot() -> dict:
    """Additive, no-secret readiness fields (booleans, strings, name lists)."""
    uptime = None
    if _started_monotonic is not None:
        uptime = round(time.monotonic() - _started_monotonic, 1)
    return {
        "started_at": _started_at_iso,
        "uptime_seconds": uptime,
        "indexes_ensured": all_index_blocks_ensured(),
        "index_blocks_failed": failed_index_blocks(),
        "index_blocks_skipped": skipped_index_blocks(),
        "index_blocks_pending": [name for name in INDEX_BLOCKS if _index_blocks[name] is None],
        "job_failures": {name: dict(row) for name, row in sorted(_job_failures.items())},
    }
