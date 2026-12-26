"""One outcome per lesson, derived from what the lesson already records (FF-15-R010 slice 4, lead 3 Nov).

No new collection and no new writes: each part is read from the fields today's routes keep.

* ``booking``: ``scheduled``, ``cancelled``, ``stopped`` (cancelled by a safety stop) or ``completed``.
* ``attendance``: ``attended``, ``no_show``, ``late_cancel`` or ``not_recorded``, for the lesson's current start
  only. The actuals route keys each record to the start time it belongs to, so a rescheduled lesson reads
  ``not_recorded`` until its new occurrence is recorded (the stored ``attendance`` field is not cleared by a move).
* ``allocation`` (staff): the package credit state lesson_coverage_safety.completion_state derives.
* ``notice`` (staff): ``not_sent``, ``owed`` or ``sent`` (slice 5, core/lesson_notices.py).

Staff read every part, with ``substituted`` and ``rescheduled``. A family reads the booking state and attendance only
(lead, 3 Nov: a no-show or a late cancel can carry a charge under C53, so the family sees it); a stopped lesson shows
``stopped`` and never its reason, and the package internals stay with the allowances.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

ATTENDANCE = ("attended", "no_show", "late_cancel", "not_recorded")
NOT_SENT = "not_sent"


def booking(row: Dict[str, Any]) -> str:
    cancelled = bool(row.get("cancelled")) or row.get("status") == "cancelled"
    if cancelled:
        return "stopped" if row.get("safety_stop") is True else "cancelled"
    return "completed" if row.get("completed") else "scheduled"


def current_actuals(row: Dict[str, Any]) -> Dict[str, Any]:
    """The latest actuals record for the lesson's current start ({} if none): a move doesn't clear the stored fields."""
    current = [entry for entry in row.get("actuals_history") or []
               if isinstance(entry, dict) and entry.get("lesson_start_time") == row.get("start_time")]
    return current[-1] if current else {}


# Attendance that means the rider didn't ride the lesson.
NOT_RIDDEN_ATTENDANCE = ("no_show", "late_cancel")


def attendance(row: Dict[str, Any]) -> str:
    value = current_actuals(row).get("attendance")
    return value if value in ATTENDANCE else "not_recorded"


def ridden_horse(row: Dict[str, Any]) -> Optional[str]:
    """The lesson's horse: the one recorded as used for its current start, else the substitute, else the planned one.
    None while no horse is chosen (a new group booking has none)."""
    return current_actuals(row).get("actual_horse_id") or row.get("substitute_horse_id") or row.get("horse_id") or None


def notice(row: Dict[str, Any]) -> str:
    """Slice 5 (core/lesson_notices.py): ``owed`` while a notice is still to be delivered, ``sent`` once the lesson's
    notices were delivered (or skipped, with a reason, for everyone), ``not_sent`` when none was ever owed."""
    if row.get("notice_outbox"):
        return "owed"
    return "sent" if row.get("notice_deliveries") else NOT_SENT


def outcome(row: Dict[str, Any], completion_state: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The staff outcome of a lesson."""
    return {"booking": booking(row), "substituted": row.get("substitution_state") == "substituted",
            "rescheduled": bool(row.get("rescheduled_at")), "attendance": attendance(row),
            "allocation": (completion_state or {}).get("allocation"), "notice": notice(row)}


def family_outcome(row: Dict[str, Any]) -> Dict[str, str]:
    """What a family reads of the outcome: the booking state and attendance. After a rider substitution the one
    attendance a lesson records is not known to be this family's rider's (it can carry a charge under C53, and
    completion holds a substituted lesson for review), so it reads not_recorded here; staff still see it."""
    substituted = row.get("substitute_rider_id") and row.get("substitute_rider_id") != row.get("rider_id")
    return {"booking": booking(row), "attendance": "not_recorded" if substituted else attendance(row)}
