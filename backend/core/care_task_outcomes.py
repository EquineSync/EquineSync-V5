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
- Every completion states its outcome (FF-09-R003, FF-21-R005): a single or
  bulk completion with no explicit outcome is refused instead of defaulting
  to done, and each bulk row is validated on its own.
- A recorded outcome is corrected by appending a correction (FF-21-R005,
  FF-09-R007): the ledger keeps the old and new outcome, the reason, who and
  when; the completion keeps its original outcome and evidence. A correction
  never re-runs category side effects and never edits a care plan.

The turnout recording path keeps its own outcome rules (FF-09-R004) and is not
changed here. A worker's occurrence outcome never edits a standing care plan:
this module only decides the task's status.

Off unless ``CARE_TASK_OUTCOMES_ENABLED`` is true for the environment.
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Mapping, Optional

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

ENV = "CARE_TASK_OUTCOMES_ENABLED"
OPEN_OUTCOMES = frozenset({"partial"})
REASON_REQUIRED = frozenset({"partial", "skipped", "refused", "issue"})
OPEN_STATUS = "in_progress"
PROGRESS_FIELD = "progress_record"
PARTIAL_EVENT = "task.partial_recorded"
CORRECTED_EVENT = "task.outcome_corrected"
CORRECTIONS = "task_outcome_corrections"
OUTCOMES = ("done", "partial", "skipped", "refused", "issue")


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


def require_explicit_outcome(fields_set) -> None:
    if "outcome" not in fields_set:
        raise HTTPException(422, {"code": "care_outcome_required",
                                  "message": "Choose what happened: done, partial, skipped, refused or issue."})


class CorrectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_correction_id: str = Field(min_length=6, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    completion_id: str = Field(min_length=1, max_length=128)
    outcome: Literal["done", "partial", "skipped", "refused", "issue"]
    reason: str

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str) -> str:
        value = (value or "").strip()
        if not value:
            raise ValueError("must not be blank")
        if len(value) > 1000:
            raise ValueError("must be at most 1000 characters")
        return value


def _public(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in row.items() if k != "_id"}


async def correct(db, engine, *, user: Dict[str, Any], barn_id: str, task_id: str, body: CorrectionIn,
                  is_lead: bool, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Append a correction to one recorded outcome and settle the task's status."""
    task = await db.tasks.find_one({"id": task_id, "barn_id": barn_id}, {"_id": 0})
    if not task:
        raise HTTPException(404, "Task not found")
    existing = await db[CORRECTIONS].find_one(
        {"task_id": task_id, "barn_id": barn_id, "client_correction_id": body.client_correction_id,
         "corrected_by_user_id": user["id"]}, {"_id": 0})
    if existing:
        if (existing["completion_id"], existing["after"]["outcome"]) != (body.completion_id, body.outcome):
            raise HTTPException(409, {"code": "care_correction_operation_reused",
                                      "message": "That correction id was already used for a different change."})
        return {"correction": existing, "replayed": True}
    completion = await db.task_completions.find_one(
        {"id": body.completion_id, "task_id": task_id, "barn_id": barn_id}, {"_id": 0})
    if not completion or completion.get("voided"):
        raise HTTPException(404, "Recorded outcome not found")
    if not is_lead and completion.get("completed_by_user_id") != user["id"]:
        raise HTTPException(403, "Only the person who recorded it, barn management or a trainer can correct it")
    before = completion.get("outcome")
    if body.outcome == before:
        raise HTTPException(409, {"code": "care_correction_no_change", "message": f"It is already recorded as {before}."})
    was_progress = bool(completion.get(PROGRESS_FIELD))
    becomes_progress = leaves_open(body.outcome)
    other_closing = await db.task_completions.find_one(
        {"task_id": task_id, "barn_id": barn_id, "voided": {"$ne": True}, "id": {"$ne": completion["id"]},
         **canonical_filter()}, {"_id": 0, "id": 1})
    if was_progress and not becomes_progress and other_closing:
        raise HTTPException(409, {"code": "care_correction_task_closed",
                                  "message": "Another recorded outcome already closed this task; correct that one."})
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    row = {"id": "correction_" + uuid.uuid4().hex, "task_id": task_id, "barn_id": barn_id,
           "completion_id": completion["id"], "client_correction_id": body.client_correction_id,
           "before": {"outcome": before, PROGRESS_FIELD: was_progress},
           "after": {"outcome": body.outcome, PROGRESS_FIELD: becomes_progress},
           "reason": body.reason, "corrected_by_user_id": user["id"],
           "corrected_by_name": user.get("full_name") or user.get("email"), "corrected_at": stamp}
    update: Dict[str, Any] = {"outcome": body.outcome, PROGRESS_FIELD: becomes_progress, "corrected_at": stamp,
                              # Guarded on the outcome read above, so no concurrent correction is lost.
                              "correction_ids": [*(completion.get("correction_ids") or []), row["id"]]}
    if "original_outcome" not in completion:
        update["original_outcome"] = before
    moved = await db.task_completions.update_one(
        {"id": completion["id"], "barn_id": barn_id, "outcome": before, "voided": {"$ne": True}},
        {"$set": update})
    if not moved.matched_count:
        raise HTTPException(409, {"code": "care_correction_conflict",
                                  "message": "This outcome changed while you were correcting it. Reload and try again."})
    await db[CORRECTIONS].insert_one(dict(row))
    if becomes_progress:
        # Now partly done: open again, unless another outcome still closes the task.
        status = task.get("status") if other_closing else OPEN_STATUS
    else:
        status = engine._outcome_to_status(body.outcome)
    await db.tasks.update_one({"id": task_id, "barn_id": barn_id},
                              {"$set": {"status": status, "updated_at": stamp}})
    task["status"] = status
    await engine.emit_event(tenant_id=task.get("tenant_id") or "default", event_type=CORRECTED_EVENT, task=task,
                            actor_user_id=user["id"],
                            extra={"completion_id": completion["id"], "correction_id": row["id"],
                                   "before": before, "after": body.outcome, "reason": body.reason})
    return {"correction": row, "replayed": False, "task_status": status}


async def history(db, *, barn_id: str, task_id: str) -> List[Dict[str, Any]]:
    rows = await db[CORRECTIONS].find({"task_id": task_id, "barn_id": barn_id}, {"_id": 0}) \
        .sort("corrected_at", 1).to_list(200)
    return [_public(r) for r in rows]
