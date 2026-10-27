"""Honest task outcomes (FF-21-R004): partial is not done.

Today every ``partial`` and ``issue`` completion marks the task ``completed``,
and an outcome other than done needs no reason. With this lane on:

- A ``partial`` outcome is a progress record. The task stays open
  (``in_progress``), stays on the board, and a later done, skipped or refused
  outcome still closes it. The partial record is kept, marked
  ``progress_record``, and is never the canonical completion: every lookup
  for the completion that closed a task skips it, with the switch on or off,
  so turning the switch off later cannot strand a task. Its event is ``task.partial_recorded``, so owner
  digests and notifications never read it as completed care.
- Every outcome other than ``done`` needs a reason, from
  ``payload_actual.reason`` or the completion notes.
- Category side effects (vet record, farrier history, follow-up scheduling)
  run once, when the task actually closes, not on a partial.
- One closing completion per task (FF-09-R010): a closing row carries a
  ``canonical_claim`` under a partial unique index, so two different
  completion ids racing on one task cannot both close it; the loser is kept
  as a voided duplicate with a note, exactly as a later duplicate is today.
  A void releases the claim.

The turnout recording path keeps its own outcome rules (FF-09-R004) and is not
changed here. A worker's occurrence outcome never edits a standing care plan:
this module only decides the task's status.

Off unless ``CARE_TASK_OUTCOMES_ENABLED`` is true for the environment.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, Mapping, Optional

from fastapi import HTTPException

ENV = "CARE_TASK_OUTCOMES_ENABLED"
OPEN_OUTCOMES = frozenset({"partial"})
REASON_REQUIRED = frozenset({"partial", "skipped", "refused", "issue"})
OPEN_STATUS = "in_progress"
PROGRESS_FIELD = "progress_record"
CLAIM_FIELD = "canonical_claim"
CLAIM_INDEX = "care_one_closing_completion"
PARTIAL_EVENT = "task.partial_recorded"


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def reason_of(payload_actual: Optional[Dict[str, Any]], notes: Optional[str]) -> Optional[str]:
    reason = (payload_actual or {}).get("reason")
    if isinstance(reason, str) and reason.strip():
        return reason.strip()
    return (notes or "").strip() or None


def require_reason(outcome: str, payload_actual: Optional[Dict[str, Any]], notes: Optional[str]) -> None:
    if outcome in REASON_REQUIRED and not reason_of(payload_actual, notes):
        raise HTTPException(422, {"code": "care_outcome_reason_required",
                                  "message": f"Say why this was {outcome}: add a reason or a note."})


def leaves_open(outcome: str) -> bool:
    return outcome in OPEN_OUTCOMES


def canonical_filter() -> Dict[str, Any]:
    """Completions that can close a task. A progress record never does.

    Applied whether or not the switch is on: rows written before this lane
    carry no marker, so the filter changes nothing for them."""
    return {PROGRESS_FIELD: {"$ne": True}}


_claim_index_ready: set = set()
_log = logging.getLogger(__name__)


async def ensure_claim_index(db, *, strict: bool = False) -> None:
    """The partial unique index behind one closing completion per task.

    Only rows that carry the claim are indexed, so rows written before this
    lane never conflict. Built at startup (``strict``: a failure surfaces in
    the index bootstrap) and checked again before a claimed write; there a
    failure is logged and the completion still goes through, unguarded until
    the index exists, rather than failing the person recording care."""
    key = id(db)
    if key in _claim_index_ready:
        return
    try:
        await db.task_completions.create_index(
            [("tenant_id", 1), ("barn_id", 1), (CLAIM_FIELD, 1)], unique=True, name=CLAIM_INDEX,
            partialFilterExpression={CLAIM_FIELD: {"$exists": True}})
    except Exception:
        if strict:
            raise
        _log.warning("care: could not ensure index %s; closing completions are unguarded", CLAIM_INDEX,
                     exc_info=True)
        return
    _claim_index_ready.add(key)


def is_claim_conflict(error) -> bool:
    """Whether a DuplicateKeyError came from the closing-claim index."""
    details = getattr(error, "details", None) or {}
    if CLAIM_FIELD in (details.get("keyPattern") or {}):
        return True
    return CLAIM_INDEX in str(error)
