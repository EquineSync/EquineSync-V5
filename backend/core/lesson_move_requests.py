"""FF-15-R008 A2a: "Ask to move it" from My lessons (lead, 17 Nov 2026).

Behind ``TRAINING_FEATURES=lesson_series_scope``, which needs ``client_cancel`` (and so ``lessons`` and
``lesson_notices``).

A family asks to move one booked lesson to one of the same trainer's open times for its rider. The replacements are
Find a lesson time's own (core/lesson_openings.find), so notice, horizon, others' standing holds and the trainer's
schedule have already decided them. Who may ask, and which lessons may move, follow the rule a cancel meets
(core/lesson_client_cancel).

The request is a lesson booking request (core/lesson_booking_requests) of kind ``reschedule``. It names the lesson in
``move_lesson_id``, apart from ``lesson_id``, which is an approved booking's link and unique per lesson. It also keeps
the start the family saw, ``lesson_start_time``. One move waits per lesson.

The lesson stays booked until the trainer approves. Asking isn't a cancellation, so it's never a late cancel, whenever
it's asked (lead, 17 Nov; a default the founder may change).

Approving moves the same lesson row by the staff move (routes/operations._move_lesson), with its conflict check. The
move is attached to the operations router, as the booking writer is (core/lesson_booking_writer). The request settles
in the move's own transaction, so a failed settle leaves the lesson unmoved. A lesson moved, cancelled or completed
since the request is not moved. Declining leaves the lesson as it was.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Tuple

from fastapi import HTTPException

ATTRIBUTE = "_lesson_move_writer"
KIND = "reschedule"
REASON = "Moved at the family's request"


def available() -> bool:
    from core import lesson_client_cancel, training_features as tf
    return lesson_client_cancel.available() and tf.enabled(tf.LESSON_SERIES_SCOPE)


def attach(router, move: Callable[..., Awaitable[Tuple[Dict[str, Any], Any]]]) -> None:
    setattr(router, ATTRIBUTE, move)


def _refused(code: str, message: str) -> HTTPException:
    return HTTPException(409, {"code": code, "message": message})


async def movable(db, user, lesson_id: Any) -> Dict[str, Any]:
    """The family's lesson, if it may move now. Its own state decides, as for a cancel."""
    from core import lesson_client_cancel as lcc
    from core.training_events import _id
    row = await lcc._family_lesson(db, user, _id(lesson_id, "lesson_id"))
    if row.get("cancelled") or row.get("status") == "cancelled":
        raise _refused("lesson_cancelled", "This lesson is cancelled.")
    if row.get("completed"):
        raise _refused("lesson_completed", "This lesson is already recorded as completed.")
    if row.get("substitute_rider_id") not in (None, "", row["rider_id"]):
        raise _refused("lesson_substituted", "Another rider has taken this lesson, so ask your trainer about it.")
    start = await lcc._start(db, row)
    if start is None:
        raise _refused("start_unknown", "This lesson's start time can't be read, so ask your trainer to move it.")
    if start <= datetime.now(timezone.utc):
        raise _refused("lesson_started", "This lesson has already started, so ask your trainer about it.")
    return row


async def replacements(db, user, lesson_id: str) -> Dict[str, Any]:
    """The open times this lesson may move to: its own trainer's, offered to its rider, as Find a lesson time lists them."""
    from core import lesson_openings as lo
    row = await movable(db, user, lesson_id)
    found = await lo.find(db, user, lo.DAYS_MAX)
    ids = sorted({t["opening_id"] for t in found["times"]})
    trainers = {o["id"]: o.get("trainer_user_id") async for o in db[lo.OPENINGS].find(
        {"barn_id": row["barn_id"], "id": {"$in": ids}}, {"_id": 0, "id": 1, "trainer_user_id": 1})}
    times = [{key: t[key] for key in ("opening_id", "trainer_name", "date", "start_time", "duration_min")}
             for t in found["times"]
             if t["standing_for_rider_id"] is None and row["rider_id"] in t["for_rider_ids"]
             and trainers.get(t["opening_id"]) == row.get("trainer_id")]
    return {"lesson_id": row["id"], "replacements": times, "barn_timezone": found["barn_timezone"]}


async def request_fields(db, user, rider: Dict[str, Any], body: Dict[str, Any], opening_fields: Dict[str, Any]) -> Dict[str, Any]:
    """What a move request adds to the opening date it names (already checked as an opening request is)."""
    lesson = await movable(db, user, body.get("lesson_id"))
    if lesson["rider_id"] != rider["id"]:
        raise HTTPException(422, "rider_id must be this lesson's rider.")
    if opening_fields["trainer_user_id"] != lesson.get("trainer_id"):
        raise HTTPException(422, "Choose one of this lesson's trainer's open times.")
    from core import barn_clock
    from core.own_lessons import with_offset
    zone = await barn_clock.barn_zone(db, lesson["barn_id"])
    # The stored start, which approval checks the lesson still has, and the same instant with the barn's offset for the
    # screens (a start stored with no offset is the barn's wall clock, as GET /my-lessons shows it).
    return {**opening_fields, "kind": KIND, "move_lesson_id": lesson["id"], "lesson_start_time": lesson.get("start_time"),
            "moving_from": with_offset(lesson.get("start_time"), zone), "dedupe_key": f"{KIND}:{lesson['id']}"}


async def approve(db, user, row: Dict[str, Any], body: Dict[str, Any], request_id: str, body_hash: str, *,
                  request, operations_router) -> Dict[str, Any]:
    """Move the lesson by the staff move, with the request settling in the same transaction."""
    from core import lesson_booking_requests as lbr
    if not available():
        raise _refused("moves_unavailable", "Moving a lesson on request is turned off. Decline it with a reason.")
    if body.get("lesson"):
        raise HTTPException(422, "Approving a move keeps the lesson as it is: send no lesson details.")
    writer = getattr(operations_router, ATTRIBUTE, None) if operations_router is not None else None
    if writer is None:  # fail closed: never a move that skipped the lesson checks
        raise HTTPException(503, "Moving lessons is unavailable. Try again shortly.")
    settled: Dict[str, Any] = {}

    async def settle(session):
        settled["view"] = await lbr._settle(db, user, row, body, request_id, body_hash, {"status": lbr.APPROVED},
                                            staff=True, session=session)

    _moved, warnings = await writer(row["move_lesson_id"], row.get("lesson_start_time"), row["start_time"], row["duration_min"],
                                    REASON, request, user, settle)
    return {**settled["view"], "conflict_warnings": warnings} if warnings else settled["view"]
