"""Care preparation records (FF-09-R002): preparing is not feeding.

A preparation records what was made ready for one horse — item, quantity and
unit — who actually prepared it, when, and the checklist result. It is its
own record in ``care_preparations``. It never completes, skips or changes a
task, never logs a medication administration and never edits a care plan:
the occurrence it was prepared for stays pending until someone records the
actual care outcome on the task itself.

Medication preparation is held: it needs a qualification binding this slice
does not have. The hold keys on the item kind the preparer declares; whatever
the kind, a preparation never logs or counts as a medication given. Owners and community helpers do not record preparations here.

Off unless ``CARE_PREPARATION_ENABLED`` is true for the environment.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Mapping, Optional

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, field_validator, model_validator
from pymongo.errors import DuplicateKeyError

COLLECTION = "care_preparations"
ITEM_KINDS = ("hay", "feed", "supplement", "water", "other")
HELD_KINDS = ("medication",)
OUTCOMES = ("prepared", "partial", "not_prepared")
CHECK_RESULTS = ("pass", "fail", "not_applicable")
# An occurrence that already ended cannot be prepared for.
ENDED_TASK_STATUSES = ("completed", "skipped", "cancelled")  # task_engine.TERMINAL_TASK_STATUSES
# Allow for a phone clock a little ahead of the server.
FUTURE_TOLERANCE = timedelta(minutes=5)


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get("CARE_PREPARATION_ENABLED") or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _text(value: str, limit: int) -> str:
    value = (value or "").strip()
    if not value:
        raise ValueError("must not be blank")
    if len(value) > limit:
        raise ValueError(f"must be at most {limit} characters")
    return value


class PreparedItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str
    item: str
    quantity: FiniteFloat
    unit: str

    @field_validator("kind")
    @classmethod
    def _kind(cls, value: str) -> str:
        if value in HELD_KINDS:
            # Not a validation error: the lane exists in the design but is held.
            return value
        if value not in ITEM_KINDS:
            raise ValueError(f"must be one of {', '.join(ITEM_KINDS)}")
        return value

    @field_validator("item")
    @classmethod
    def _item(cls, value: str) -> str:
        return _text(value, 120)

    @field_validator("unit")
    @classmethod
    def _unit(cls, value: str) -> str:
        return _text(value, 32)

    @field_validator("quantity")
    @classmethod
    def _quantity(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0 or value > 100000:
            raise ValueError("must be a positive amount")
        return value


class CheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item: str
    result: Literal["pass", "fail", "not_applicable"]

    @field_validator("item")
    @classmethod
    def _item(cls, value: str) -> str:
        return _text(value, 120)


class PreparationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    horse_id: str = Field(min_length=1, max_length=128)
    task_id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    # The task's updated_at as the preparer saw it; a changed task is stale.
    task_version: Optional[str] = Field(default=None, max_length=64)
    outcome: Literal["prepared", "partial", "not_prepared"]
    reason: Optional[str] = Field(default=None, max_length=500)
    items: List[PreparedItem] = Field(default_factory=list, max_length=20)
    checklist: List[CheckResult] = Field(default_factory=list, max_length=30)
    prepared_at: str = Field(max_length=64)

    @field_validator("prepared_at")
    @classmethod
    def _prepared_at(cls, value: str) -> str:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError("must include a time zone offset")
            return parsed.astimezone(timezone.utc).isoformat()
        except OverflowError as error:  # a date at the calendar's edge
            raise ValueError("must be a date and time") from error

    @model_validator(mode="after")
    def _shape(self) -> "PreparationIn":
        if self.outcome != "not_prepared" and not self.items:
            raise ValueError("a preparation names what was prepared")
        if self.outcome != "prepared" and not (self.reason or "").strip():
            raise ValueError("a partial or missed preparation needs a reason")
        if (self.task_id is None) != (self.task_version is None):
            raise ValueError("task_id and task_version go together")
        return self


def _fingerprint(body: PreparationIn) -> str:
    payload = body.model_dump(exclude={"operation_id"})
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def record_id(barn_id: str, actor_id: str, operation_id: str) -> str:
    """Stable per actor and operation, so a retry can never write twice."""
    key = json.dumps([barn_id, actor_id, operation_id], separators=(",", ":"))
    return "prep_" + hashlib.sha256(key.encode()).hexdigest()[:32]


def _public(doc: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in doc.items() if k not in ("_id", "fingerprint")}
    # Said explicitly so no reader takes a preparation for care given.
    out["administration_recorded"] = False
    return out


async def record_preparation(db, *, user: Dict[str, Any], barn_id: str, horse: Dict[str, Any],
                             body: PreparationIn, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Write one preparation, or return the one this operation already wrote."""
    now = now or datetime.now(timezone.utc)
    if any(item.kind in HELD_KINDS for item in body.items):
        raise HTTPException(409, {"code": "care_preparation_held",
                                  "message": "Medication preparation is not available yet. "
                                             "Record the medication on its own log."})
    if datetime.fromisoformat(body.prepared_at) > now + FUTURE_TOLERANCE:
        raise HTTPException(422, "A preparation cannot be recorded for a future time")
    doc_id = record_id(barn_id, user["id"], body.operation_id)
    fingerprint = _fingerprint(body)
    existing = await db[COLLECTION].find_one({"_id": doc_id})
    if existing is not None:
        return _replay(existing, fingerprint)
    if body.task_id is not None:
        task = await db.tasks.find_one({"id": body.task_id, "barn_id": barn_id},
                                       {"_id": 0, "id": 1, "status": 1, "updated_at": 1, "linked_horse_ids": 1})
        if task is None or horse["id"] not in (task.get("linked_horse_ids") or []):
            raise HTTPException(404, "Care task not found for this horse")
        if task.get("status") in ENDED_TASK_STATUSES:
            raise HTTPException(409, {"code": "care_preparation_stale",
                                      "message": "This care task has already ended."})
        if str(task.get("updated_at") or "") != body.task_version:
            raise HTTPException(409, {"code": "care_preparation_stale",
                                      "message": "This care task changed. Reload it and check before saving."})
    doc = {
        "_id": doc_id,
        "id": doc_id,
        "barn_id": barn_id,
        "horse_id": horse["id"],
        "task_id": body.task_id,
        "task_version": body.task_version,
        "operation_id": body.operation_id,
        "outcome": body.outcome,
        "reason": (body.reason or "").strip() or None,
        "items": [item.model_dump() for item in body.items],
        "checklist": [check.model_dump() for check in body.checklist],
        "prepared_at": body.prepared_at,
        "prepared_by": user["id"],
        "prepared_by_name": user.get("full_name") or user.get("email"),
        "prepared_by_role": user.get("role"),
        "recorded_at": now.isoformat(),
        "fingerprint": fingerprint,
    }
    try:
        await db[COLLECTION].insert_one(dict(doc))
    except DuplicateKeyError:
        # A concurrent retry of the same operation won; return its record.
        winner = await db[COLLECTION].find_one({"_id": doc_id})
        if winner is None:
            raise
        return _replay(winner, fingerprint)
    return {"preparation": _public(doc), "replayed": False}


def _replay(existing: Dict[str, Any], fingerprint: str) -> Dict[str, Any]:
    if existing.get("fingerprint") != fingerprint:
        raise HTTPException(409, {"code": "care_preparation_operation_reused",
                                  "message": "This operation was already saved with different details."})
    return {"preparation": _public(existing), "replayed": True}


async def list_preparations(db, *, barn_id: str, horse_id: str, task_id: Optional[str] = None,
                            limit: int = 100) -> List[Dict[str, Any]]:
    query: Dict[str, Any] = {"barn_id": barn_id, "horse_id": horse_id}
    if task_id is not None:
        query["task_id"] = task_id
    rows = await db[COLLECTION].find(query).sort("prepared_at", -1).to_list(limit)
    return [_public(row) for row in rows]
