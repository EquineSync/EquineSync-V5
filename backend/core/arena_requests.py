"""Arena bookings: change detail and lesson links (FF-19-R005/R010).

Behind ``FACILITY_FEATURES=arena_requests``.

* **R010.** Adding a block already has an operation id: the Quick Add
  receipt (``X-Editor-Request-ID``, core/quick_add_commands.py) replays a
  resent add once. What was missing is the change detail: when a booking
  changed under an edit, the 409 names the fields that changed and returns
  the current record.
* **R005 lesson link.** A booking may name the lesson it is for
  (``lesson_id``); the lesson must exist in this barn and not be cancelled.
  Suitability (surface, discipline) is not checked: there is no rule.
"""
from __future__ import annotations

from typing import Any, Dict, List

from fastapi import HTTPException

FEATURE = "arena_requests"
# Fields admission adds; a difference in them is not a change anyone made.
DERIVED = {"conflict_state", "conflict_details", "resource_configured", "resource_id", "start_instant", "end_instant",
           "timezone", "timezone_configured", "lesson_start"}


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def changed_fields(before: Dict[str, Any], after: Dict[str, Any]) -> List[str]:
    a, b = before.get("data") or {}, after.get("data") or {}
    fields = sorted(k for k in set(a) | set(b) if k not in DERIVED and a.get(k) != b.get(k))
    if bool(before.get("archived_at")) != bool(after.get("archived_at")):
        fields.append("archived")
    return fields


async def link_lesson(db, barn_id: str, data: Dict[str, Any], session=None, *, previous: Dict[str, Any] = None) -> Dict[str, Any]:
    """Check a newly named lesson. A link already on the booking is kept as
    it is, so a later cancellation never locks the booking; clearing the
    link (empty or null) removes it."""
    out = dict(data)
    lesson_id = data.get("lesson_id")
    if not lesson_id:
        out.pop("lesson_id", None)
        out.pop("lesson_start", None)
        return out
    if previous is not None and previous.get("lesson_id") == lesson_id:
        if previous.get("lesson_start") is not None:
            out["lesson_start"] = previous["lesson_start"]
        return out
    out.pop("lesson_start", None)
    if not isinstance(lesson_id, str) or len(lesson_id) > 100:
        raise HTTPException(422, "lesson_id names a lesson in this barn.")
    lesson = await db.lessons.find_one({"id": lesson_id, "barn_id": barn_id}, {"_id": 0, "start_time": 1, "status": 1, "cancelled": 1},
                                       session=session)
    if not lesson or lesson.get("cancelled") or str(lesson.get("status") or "").lower() in {"cancelled", "canceled"}:
        raise HTTPException(422, {"code": "lesson_unavailable", "message": "That lesson is not a current lesson in this barn."})
    out["lesson_start"] = lesson.get("start_time")
    return out
