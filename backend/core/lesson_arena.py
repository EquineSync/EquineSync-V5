"""The arena a lesson is booked in, read from Facilities' arena bookings (FF-15-R007 hand-off).

Moving a lesson between arenas is Facilities' FF-19 booking change, and the lesson keeps
its approval (founder, 31 Oct 2026). The booking changes; the lesson's own
``location_name`` does not. So a family reading an upcoming scheduled lesson is shown the
booked arena when current bookings name that lesson at its current start, and is asked
to confirm with the trainer when that can't be said for certain (see booked_arenas).
A lesson no booking names keeps its own ``location_name``.

Only with ``FACILITY_FEATURES=arena_requests`` on, and only bookings that carry a
``lesson_start``, the lesson's start that core/arena_requests.link_lesson copies when it
checks a link. Only the arena's name leaves this module, never a booking's title,
notes, owner or horse.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, Optional

BLOCKS = "arena_schedule_blocks"
# A booking that holds the arena. "requested" is not approved yet, "open" is free
# time and "maintenance" is not a lesson; a staff block with no status still holds it.
HOLDS = {"reserved", "lesson", "private", None, ""}
LIMIT = 500
# A lesson that started this long ago is history; where it met no longer needs reading.
PAST = timedelta(hours=12)


async def booked_arenas(db, barn_id: str, lessons: Iterable[Dict[str, Any]]) -> Dict[str, Optional[str]]:
    """Lesson id -> booked arena name, for upcoming scheduled lessons that bookings name.

    None means "ask the trainer" rather than showing either value: the bookings name
    different arenas, or one was linked at another start (the lesson was rescheduled and
    the link not renewed), or the lesson's bookings were past the read limit. A booking
    with no ``lesson_start`` was never checked and is not counted. A lesson whose start
    has no time zone is not looked up, as lesson preparation treats that time as unknown.
    """
    from core import arena_requests
    now = datetime.now(timezone.utc)
    starts = {row["id"]: row["start_time"] for row in lessons
              if row.get("id") and _scheduled(row) and _upcoming(row.get("start_time"), now)}
    if not starts or not arena_requests.enabled():
        return {}
    rows = await db[BLOCKS].find(
        {"barn_id": barn_id, "archived_at": {"$exists": False},
         "data.lesson_id": {"$in": list(starts), "$not": {"$type": "array"}}},  # free-form data: only a plain id is a link
        {"_id": 0, "id": 1, "data.lesson_id": 1, "data.lesson_start": 1, "data.arena_name": 1, "data.status": 1},
    ).sort([("data.lesson_id", 1), ("id", 1)]).to_list(LIMIT + 1)
    unread = set()
    if len(rows) > LIMIT:  # read in lesson order: only the last lesson read, and those after it, are incomplete
        cut = rows[LIMIT]["data"]["lesson_id"]
        unread = {lesson_id for lesson_id in starts if lesson_id >= cut}
        rows = [row for row in rows[:LIMIT] if row["data"]["lesson_id"] < cut]
    found: Dict[str, Dict[str, str]] = {}
    unsure = set(unread)
    for row in rows:
        data = row.get("data") or {}
        lesson_id, name = data.get("lesson_id"), " ".join(str(data.get("arena_name") or "").split())
        if lesson_id not in starts or data.get("status") not in HOLDS or not name or not data.get("lesson_start"):
            continue
        if data["lesson_start"] != starts[lesson_id]:
            unsure.add(lesson_id)  # even beside a current link: the old booking may still be the one staff use
            continue
        names = found.setdefault(lesson_id, {})  # "Indoor" and "indoor" are one arena; the first spelling by id is shown
        names.setdefault(name.casefold(), name)
    out = {lesson_id: (next(iter(names.values())) if len(names) == 1 else None) for lesson_id, names in found.items()}
    return {**out, **dict.fromkeys(unsure)}


def _scheduled(row: Dict[str, Any]) -> bool:
    """As lesson preparation reads a lesson's status."""
    return not (row.get("cancelled") or row.get("status") == "cancelled" or row.get("completed")
                or row.get("status") == "completed" or row.get("deleted_at"))


def _upcoming(start: Any, now: datetime) -> bool:
    if not isinstance(start, str):
        return False
    try:
        at = datetime.fromisoformat(start.replace("Z", "+00:00"))
    except ValueError:
        return False
    return at.tzinfo is not None and at >= now - PAST


def location(row: Dict[str, Any], arenas: Dict[str, Optional[str]], recorded: Optional[str]):
    """The meeting place shown for a lesson, and where it came from."""
    if row.get("id") in arenas:
        name = arenas[row["id"]]
        return name, ("arena_booking" if name else "arena_unconfirmed")
    return recorded, ("lesson" if recorded else None)
