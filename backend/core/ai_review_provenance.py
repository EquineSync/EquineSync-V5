"""Candidate provenance, clarification and stock truth (FF-38-R003, R005, R006).

Switch: ``AI_FEATURES`` must name ``review_provenance``. Off, the workflow
coordinator behaves as before.

- Every proposed unit keeps where it came from: source type, the source's
  as-of time, the model's own source reference, and that it is an AI
  inference, not a recorded fact (R003).
- Observed inventory sources (a photo, a purchase invoice) never become a
  current quantity or a confirmed storage place: the unit starts with both
  unknown and only the reviewer can enter them (R005).
- A unit that is missing what its destination needs (a unit for a counted
  quantity, a real due date) is held for clarification. Confidence never
  substitutes for it (R003, R005).
- Work tickets record planned work only; creating one is never evidence the
  work was done (R006).
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Dict, List

from core import ai_features

OBSERVED_INVENTORY_SOURCES = frozenset({"photo_inventory", "invoice", "service_invoice", "barn_walk"})


def enabled() -> bool:
    return ai_features.enabled(ai_features.REVIEW_PROVENANCE)


def _short(value: Any, limit: int) -> str | None:
    if isinstance(value, dict):
        value = value.get("description") or value.get("text")
    if not isinstance(value, str):
        return None
    clean = value.strip()
    return clean[:limit] if clean else None


def starts_unknown(source_type: str, lane: str) -> bool:
    return lane == "inventory_supply" and source_type in OBSERVED_INVENTORY_SOURCES


def candidate_provenance(job: Dict[str, Any], raw: Dict[str, Any], lane: str) -> Dict[str, Any]:
    # draft_generated_at is when the model ran, not when the photo was taken
    # or the invoice dated; model_reported_date is the model's own claim.
    return {
        "basis": "ai_inferred",
        "source_type": job.get("source_type"),
        "draft_generated_at": job.get("completed_at") or job.get("created_at"),
        "model_reported_date": _short(raw.get("observed_at") or raw.get("date") or raw.get("as_of"), 40),
        "source_reference": _short(raw.get("source_reference"), 300),
        "quantity_started_unknown": starts_unknown(job.get("source_type"), lane),
    }


def initial_fields(source_type: str, lane: str, fields: Dict[str, Any]) -> Dict[str, Any]:
    if starts_unknown(source_type, lane):
        # A photo count or a purchased quantity is not stock on hand.
        return {**fields, "quantity": None, "storage_location": None}
    return fields


def clarifications(lane: str, fields: Dict[str, Any] | None) -> List[Dict[str, str]]:
    fields = fields or {}
    needed = []
    if lane == "inventory_supply":
        if fields.get("quantity") is not None and not fields.get("unit"):
            needed.append({"field": "unit", "reason": "A counted quantity needs its unit."})
    elif lane == "work_task_repair":
        due = fields.get("due_date")
        if due not in (None, ""):
            # Model output is untyped: anything but a real date string asks.
            valid = False
            if isinstance(due, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", due):
                try:
                    valid = date.fromisoformat(due).isoformat() == due
                except ValueError:
                    valid = False
            if not valid:
                needed.append({"field": "due_date", "reason": "Use a real date (YYYY-MM-DD) or leave it blank."})
    return needed


def record_fields(lane: str, unit: Dict[str, Any], reviewer_id: str, reviewed_at: str) -> Dict[str, Any]:
    out = {"ai_provenance": {**(unit.get("provenance") or {}), "reviewed_by": reviewer_id,
                             "reviewed_at": reviewed_at, "basis": "ai_inferred_human_reviewed"}}
    if lane == "work_task_repair":
        out.update(work_timing="planned", performance_recorded=False)
    if lane == "inventory_supply":
        # The server cannot tell a typed quantity from an accepted proposal,
        # so it only says what it knows about where the value started.
        tracked = unit.get("provenance") or {}
        if (unit.get("fields") or {}).get("quantity") is None:
            basis = "unknown"
        elif "quantity_started_unknown" not in tracked:
            basis = "not_tracked"  # unit created before provenance was on
        elif tracked["quantity_started_unknown"]:
            basis = "entered_in_review"  # it started unknown; only review set it
        else:
            basis = "ai_proposed_reviewed"
        out["quantity_basis"] = basis
    return out
