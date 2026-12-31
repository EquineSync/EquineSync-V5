"""core/dose_corrections.py — who may correct a dose record, and what a correction keeps (FF-10-R003).

Founder C59 (3 Nov 2026): the person who recorded a dose may correct or void it within 24 hours, and barn management
at any time. A reason is always required and the original record is kept.

One rule for both dose stores: ``medication_logs`` (``/medication-logs`` in routes/care.py) and the Health Care Logs
store, ``medication_administration_logs`` (the ``medication-logs`` feature module in routes/backlog.py). A record that
doesn't say who recorded it, or when, can be corrected by barn management only: a missing stamp never widens who may
change a clinical record.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, Optional

from fastapi import HTTPException

from core import barn_scope
from core.helpers import new_id

logger = logging.getLogger(__name__)

CORRECTION_WINDOW = timedelta(hours=24)
CLOCK_SKEW = timedelta(minutes=5)   # a recording time later than this ahead of now is not trusted
REASON_LIMIT = 500

REASON_REQUIRED = "Say why this medication record is being corrected."
WINDOW_PASSED = "The 24 hours to correct your own record have passed. Ask barn management to correct it."
NOT_YOURS = "Only the person who recorded this, within 24 hours, or barn management may correct it."


def _instant(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None   # a time with no zone can't be measured against 24 hours


def may_correct(user: Optional[Dict[str, Any]], *, recorded_by: Any, recorded_at: Any,
                now: Optional[datetime] = None) -> bool:
    return _refusal(user, recorded_by=recorded_by, recorded_at=recorded_at, now=now) is None


def _refusal(user, *, recorded_by, recorded_at, now) -> Optional[str]:
    if barn_scope.is_barn_management(user):
        return None
    uid = (user or {}).get("id")
    if not uid or not isinstance(recorded_by, str) or recorded_by != uid:
        return NOT_YOURS
    moment = _instant(recorded_at)
    if moment is None:
        return NOT_YOURS
    current = now or datetime.now(timezone.utc)
    if moment > current + CLOCK_SKEW:   # a future time would never run out, so it proves nothing
        return NOT_YOURS
    if current - moment > CORRECTION_WINDOW:
        return WINDOW_PASSED
    return None


def corrector_refusal(user: Optional[Dict[str, Any]], *, recorded_by: Any, recorded_at: Any,
                      now: Optional[datetime] = None) -> Optional[str]:
    """Why this person may not correct this dose (C59), or None: the question require_corrector asks, without raising,
    for a screen that offers the correction only where it would be allowed."""
    return _refusal(user, recorded_by=recorded_by, recorded_at=recorded_at, now=now)


def require_corrector(user: Optional[Dict[str, Any]], *, recorded_by: Any, recorded_at: Any,
                      now: Optional[datetime] = None) -> None:
    refusal = corrector_refusal(user, recorded_by=recorded_by, recorded_at=recorded_at, now=now)
    if refusal:
        raise HTTPException(403, refusal)


def require_reason(value: Any) -> str:
    reason = value.strip() if isinstance(value, str) else ""
    if not reason:
        raise HTTPException(422, REASON_REQUIRED)
    if len(reason) > REASON_LIMIT:
        raise HTTPException(422, f"Keep the reason under {REASON_LIMIT} characters.")
    return reason


# --- The correction record (FF-43-R004 PR 3f; core/corrections.py) ---------------------------------------------------
RECORD_KIND = "dose"
NOT_SAVED = {"code": "dose_correction_not_saved",
             "message": "The medication record correction wasn't saved. Try again."}
UNCONFIRMED = {"code": "dose_correction_unconfirmed",
               "message": "The medication record correction may have been saved. Check the record before you save it "
                          "again."}


def records_on() -> bool:
    """Whether a correction writes its record: the kind's switch and audit_context both on."""
    from core import corrections as records
    return records.kind_enabled(RECORD_KIND)


def unsaved_answer(error: Exception):
    """The answer to a store error from a dose correction's transaction (core.corrections.unsaved_answer)."""
    from core import corrections as records
    return records.unsaved_answer(error, not_saved=NOT_SAVED, unconfirmed=UNCONFIRMED, what="dose correction",
                                  log=logger)


def authority(user: Dict[str, Any], *, recorded_by: Any) -> Dict[str, str]:
    """What allowed a dose correction, as require_corrector checks it, for its correction record (FF-43-R004 PR 3f):
    barn management by its role, at any time; otherwise the person who recorded it, within the day. Management is
    named first, as the check reads it."""
    if barn_scope.is_barn_management(user):
        return {"kind": "barn_role", "ref": barn_scope.role_of(user)}
    uid = (user or {}).get("id")
    if not uid or not isinstance(recorded_by, str) or recorded_by != uid:
        raise HTTPException(403, NOT_YOURS)   # never names a self that didn't record it
    return {"kind": "self", "ref": uid}


def record_plan(user: Dict[str, Any], existing: Dict[str, Any], entry: Dict[str, Any], authority: Dict[str, str], *,
                audit_row_id: str, resource_type: str = "medication_administration_log") -> Dict[str, Any]:
    """The correction record of a dose correction (core/corrections.py, kind ``dose``), built and checked before
    anything is written: the entry this record's own history keeps (``corrections``), with its fields, their values
    before and after and its reason, and the backlog audit row that names it (``audit_row_id``). One that can't be
    completed raises core.corrections.CorrectionRecordInvalid (503), with nothing written."""
    from core import corrections as records
    return records.build(kind="dose", target={"resource_type": resource_type, "id": existing["id"],
                                              "barn_id": existing.get("barn_id")},
                         fields=list(entry["before"]), before=dict(entry["before"]), after=dict(entry["after"]),
                         reason={"text": entry["reason"]}, user=user, authority=authority, audit_action_id=audit_row_id)


def void_record_plan(user: Dict[str, Any], completion: Dict[str, Any], reason: str) -> Dict[str, Any]:
    """The correction record of a medication task's dose void (FF-43-R004 dose C; the owner's answers of 20 Dec, #1672
    7880560922, point 4): its task completion, ``fields: ["voided"]``, ``before: {voided: false}``, ``after: {voided:
    true}``, and its required reason, with what allowed it as require_corrector checks it. Built and checked before
    anything is written; one that can't be completed raises core.corrections.CorrectionRecordInvalid."""
    from core import corrections as records
    return records.build(kind=RECORD_KIND, target={"resource_type": "task_completion", "id": completion["id"],
                                                   "barn_id": completion.get("barn_id")},
                         fields=["voided"], before={"voided": False}, after={"voided": True}, reason={"text": reason},
                         user=user, authority=authority(user, recorded_by=completion.get("completed_by_user_id")))


def entry(before: Dict[str, Any], after: Dict[str, Any], user: Dict[str, Any], *, action: str, reason: str,
          at: str, keys: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """One correction, kept beside the record it changed: what each changed field held before and holds after."""
    names = list(keys) if keys is not None else list(after)
    return {"id": new_id(), "action": action, "reason": reason, "at": at, "by_user_id": user.get("id"),
            "before": {key: before.get(key) for key in names}, "after": {key: after.get(key) for key in names}}
