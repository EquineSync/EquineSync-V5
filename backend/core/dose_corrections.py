"""core/dose_corrections.py — who may correct a dose record, and what a correction keeps (FF-10-R003).

Founder C59 (3 Nov 2026): the person who recorded a dose may correct or void it within 24 hours, and barn management
at any time. A reason is always required and the original record is kept.

One rule for both dose stores: ``medication_logs`` (``/medication-logs`` in routes/care.py) and the Health Care Logs
store, ``medication_administration_logs`` (the ``medication-logs`` feature module in routes/backlog.py). A record that
doesn't say who recorded it, or when, can be corrected by barn management only: a missing stamp never widens who may
change a clinical record.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, Optional

from fastapi import HTTPException

from core import barn_scope
from core.helpers import new_id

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


def require_corrector(user: Optional[Dict[str, Any]], *, recorded_by: Any, recorded_at: Any,
                      now: Optional[datetime] = None) -> None:
    refusal = _refusal(user, recorded_by=recorded_by, recorded_at=recorded_at, now=now)
    if refusal:
        raise HTTPException(403, refusal)


def require_reason(value: Any) -> str:
    reason = value.strip() if isinstance(value, str) else ""
    if not reason:
        raise HTTPException(422, REASON_REQUIRED)
    if len(reason) > REASON_LIMIT:
        raise HTTPException(422, f"Keep the reason under {REASON_LIMIT} characters.")
    return reason


def entry(before: Dict[str, Any], after: Dict[str, Any], user: Dict[str, Any], *, action: str, reason: str,
          at: str, keys: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """One correction, kept beside the record it changed: what each changed field held before and holds after."""
    names = list(keys) if keys is not None else list(after)
    return {"id": new_id(), "action": action, "reason": reason, "at": at, "by_user_id": user.get("id"),
            "before": {key: before.get(key) for key in names}, "after": {key: after.get(key) for key in names}}
