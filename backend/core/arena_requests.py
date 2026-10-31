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
  ``lesson_start`` is the lesson start the booking was set for. It is derived
  here, never taken from the client (Training trusts a booking only while it
  equals the lesson's current start, core/lesson_arena.py). It is renewed when
  staff move the booking (its date or start time) while the lesson is still
  current, so a rescheduled lesson gets a renewed link; otherwise it is kept, so
  a later cancellation never locks the booking and an unrelated edit never
  claims the booking was moved to a rescheduled lesson's new time.
"""
from __future__ import annotations

from typing import Any, Dict, List

from fastapi import HTTPException

FEATURE = "arena_requests"
BLOCKS = "arena_schedule_blocks"
# A booking is "moved" when one of these changes: then its lesson link is checked again.
MOVE_FIELDS = ("date", "start_time")
_indexed: set = set()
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


async def ensure_indexes(db) -> None:
    """Bookings by the lesson they name (core/lesson_arena.py reads them on each lesson view). Called before an
    admission transaction opens (core/arena_admission.transaction), never inside one."""
    if id(db) in _indexed:
        return
    await db[BLOCKS].create_index([("barn_id", 1), ("data.lesson_id", 1)], name="arena_block_lesson")
    _indexed.add(id(db))


def strip_derived(data: Dict[str, Any]) -> Dict[str, Any]:
    """With the switch off nothing checks a lesson link, so the derived start is never stored from the client."""
    out = dict(data)
    out.pop("lesson_start", None)
    return out


async def _current_lesson(db, barn_id: str, lesson_id: str, session=None) -> Dict[str, Any]:
    lesson = await db.lessons.find_one({"id": lesson_id, "barn_id": barn_id}, {"_id": 0, "start_time": 1, "status": 1, "cancelled": 1},
                                       session=session)
    if not lesson or lesson.get("cancelled") or str(lesson.get("status") or "").lower() in {"cancelled", "canceled"}:
        return None
    return lesson


async def link_lesson(db, barn_id: str, data: Dict[str, Any], session=None, *, previous: Dict[str, Any] = None) -> Dict[str, Any]:
    """Check a newly named lesson; renew a kept link when the booking is moved; clearing the link (empty or
    null) removes it. ``lesson_start`` is always derived here, never the client's."""
    out = strip_derived(data)
    lesson_id = data.get("lesson_id")
    if not lesson_id:
        out.pop("lesson_id", None)
        return out
    if previous is not None and previous.get("lesson_id") == lesson_id:
        moved = any(data.get(f) != previous.get(f) for f in MOVE_FIELDS)
        if moved:
            lesson = await _current_lesson(db, barn_id, lesson_id, session)
            if lesson is not None:
                out["lesson_start"] = lesson.get("start_time")  # staff moved it for the lesson as it is now
                return out
        # Not moved, or the lesson is no longer current: the link stays as it was (never locks the booking).
        if previous.get("lesson_start") is not None:
            out["lesson_start"] = previous["lesson_start"]
        return out
    if not isinstance(lesson_id, str) or len(lesson_id) > 100:
        raise HTTPException(422, "lesson_id names a lesson in this barn.")
    lesson = await _current_lesson(db, barn_id, lesson_id, session)
    if lesson is None:
        raise HTTPException(422, {"code": "lesson_unavailable", "message": "That lesson is not a current lesson in this barn."})
    out["lesson_start"] = lesson.get("start_time")
    return out
