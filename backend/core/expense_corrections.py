"""Expense provenance, review and corrections (FF-36-R005, slice B).

Behind ``FINANCE_FEATURES=expense_corrections`` for every write. Off, an
expense is created and edited exactly as before.

On:

* a new expense records who entered it (``entered_by``), how it arrived
  (``entry_source``: ``entered``) and that nobody has reviewed it yet
  (``review_status``: ``unreviewed``);
* any change to an expense needs a reason. The change is appended to
  ``corrections`` (when, who, why, and each changed field before and after)
  and the expense's first-recorded values are kept once in ``original``.
  Neither is ever rewritten or shortened, so a correction cannot erase what
  was first recorded;
* a reviewer with financial write access can mark the current version
  reviewed; a later correction makes it unreviewed again.

Reading is not switched: wherever an expense amount was shown before, a
corrected expense also shows its original amount, so turning the switch off
later hides nothing that was recorded.

An expense is a reported spending record. A receipt or an imported screen is
evidence that someone reported it, not proof of bank settlement.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Optional

from fastapi import HTTPException

ORIGINAL_FIELDS = ("vendor", "category", "amount", "currency", "spent_at", "receipt_url", "notes")
MAX_REASON = 500


def _changed(before: Dict[str, Any], after: Dict[str, Any]) -> list:
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


def new_expense_fields(user: Dict[str, Any]) -> Dict[str, Any]:
    """Server-set provenance for an expense entered by hand."""
    return {"entered_by": user.get("id"), "entry_source": "entered", "review_status": "unreviewed"}


def correction_fields(existing: Dict[str, Any], data: Dict[str, Any], user: Dict[str, Any],
                      reason: Optional[str], *, now: str) -> Dict[str, Any]:
    """The fields an expense change adds. ``{}`` when nothing changed (nothing is written)."""
    previous = existing.get("data") if isinstance(existing.get("data"), dict) else {}
    changed = _changed(previous, data)
    if not changed:
        return {}
    why = (reason or "").strip()
    if not why:
        raise HTTPException(422, "Say why this expense is being corrected.")
    if len(why) > MAX_REASON:
        raise HTTPException(422, f"Keep the reason to {MAX_REASON} characters.")
    entry = {"at": now, "by": user.get("id"), "reason": why, "fields": changed,
             "before": {k: previous.get(k) for k in changed}, "after": {k: data.get(k) for k in changed}}
    fields: Dict[str, Any] = {"corrections": [*(existing.get("corrections") or []), entry],
                              "review_status": "unreviewed"}
    if not isinstance(existing.get("original"), dict):
        fields["original"] = {**{k: previous.get(k) for k in ORIGINAL_FIELDS},
                              "recorded_by": existing.get("created_by"), "recorded_at": existing.get("created_at")}
    return fields


def review_fields(existing: Dict[str, Any], user: Dict[str, Any], *, now: str) -> Dict[str, Any]:
    return {"review_status": "reviewed", "reviewed_by": user.get("id"), "reviewed_at": now,
            "reviewed_correction_count": len(existing.get("corrections") or [])}


def original_amount_cents(record: Dict[str, Any]) -> Optional[int]:
    """The first-recorded amount in cents, or ``None`` when there is no readable original."""
    original = record.get("original")
    if not isinstance(original, dict):
        return None
    raw = original.get("amount")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        cents = Decimal(str(raw)) * 100
    except (InvalidOperation, ValueError):
        return None
    if not cents.is_finite() or cents != cents.to_integral_value():
        return None
    return int(cents)


def report_fields(record: Dict[str, Any]) -> Dict[str, Any]:
    """Extra report-row fields for a corrected expense; ``{}`` for one never corrected."""
    if not isinstance(record.get("original"), dict):
        return {}
    original = record["original"]
    return {"original_amount_cents": original_amount_cents(record),
            "original_currency": str(original.get("currency") or "USD").upper(),
            "correction_count": len(record.get("corrections") or [])}
