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
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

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


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _held_by_anyone(db, row: Dict[str, Any], session) -> bool:
    """Whether a standing commitment holds the request's opening date, read in the given transaction."""
    from core import lesson_openings as lo
    day = row["date"]
    # Only commitments started by the day (as _holds requires), so later ones can't fill the cap (CodeRabbit, 17 Nov).
    found = await db[lo.COMMITMENTS].find(
        {"barn_id": row["barn_id"], "opening_id": row.get("opening_id"), "starts_on": {"$lte": day},
         "$or": [{"ends_on": None}, {"ends_on": {"$gte": day}}]},
        {"_id": 0}, session=session).to_list(100)
    return any(lo._holds(c, day) for c in found)


async def _lesson_begins(db, row: Dict[str, Any]):
    """When the lesson begins, as the family saw it (a start with no offset is read on the barn's clock), or None."""
    from core import lesson_leases
    return await lesson_leases.start_at(db, row.get("lesson_start_time"), row["barn_id"])


def settled_lesson_id(request_id: str) -> str:
    """The lesson_id an approved move holds: its own, naming no lesson (an approved booking's link is a lesson's id).
    Never shared, so no index on approved requests by lesson_id, this code's or older code's, sees two moves as one
    (CodeRabbit, 17 Nov: older code builds one on status alone, where two nulls would collide)."""
    return f"move:{request_id}"


def trainer_of(lesson: Dict[str, Any]) -> Any:
    """The lesson's trainer as the staff scope reads it (routes/operations._session_scope): trainer_id, else trainer_user_id."""
    return lesson.get("trainer_id") or lesson.get("trainer_user_id")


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
             and trainers.get(t["opening_id"]) == trainer_of(row)]
    return {"lesson_id": row["id"], "replacements": times, "barn_timezone": found["barn_timezone"]}


async def request_fields(db, user, rider: Dict[str, Any], body: Dict[str, Any], opening_fields: Dict[str, Any]) -> Dict[str, Any]:
    """What a move request adds to the opening date it names (already checked as an opening request is)."""
    lesson = await movable(db, user, body.get("lesson_id"))
    if lesson["rider_id"] != rider["id"]:
        raise HTTPException(422, "rider_id must be this lesson's rider.")
    if opening_fields["trainer_user_id"] != trainer_of(lesson):
        raise HTTPException(422, "Choose one of this lesson's trainer's open times.")
    if body.get("horse_id") is not None:  # a move keeps the lesson's own horse; one named here would never be used
        raise HTTPException(422, "A move keeps the lesson's own horse, so a request to move one names no horse.")
    from core import barn_clock
    from core.own_lessons import with_offset
    zone = await barn_clock.barn_zone(db, lesson["barn_id"])
    # The stored start, which approval checks the lesson still has, and the same instant with the barn's offset for the
    # screens (a start stored with no offset is the barn's wall clock, as GET /my-lessons shows it).
    return {**opening_fields, "kind": KIND, "move_lesson_id": lesson["id"], "lesson_start_time": lesson.get("start_time"),
            "moving_from": with_offset(lesson.get("start_time"), zone), "dedupe_key": f"{KIND}:{lesson['id']}",
            # The new time takes the opening's length (duration_min); the screens say when that changes it.
            "lesson_duration_min": lesson.get("duration_min")}


def _lesson_state(lesson: Optional[Dict[str, Any]], row: Dict[str, Any]) -> str:
    """Whether a waiting move's lesson is still as the family asked about it, so no screen says it stays booked when
    it doesn't, or offers an approval that would be refused."""
    if not lesson or lesson.get("deleted_at"):
        return "gone"
    if lesson.get("cancelled") or lesson.get("status") == "cancelled":
        return "cancelled"
    if lesson.get("completed"):
        return "completed"
    if lesson.get("start_time") != row.get("lesson_start_time"):
        return "moved"
    # Approval also refuses these (lesson_changed), so the lists say so too (CodeRabbit, 17 Nov).
    if (lesson.get("rider_id") != row.get("rider_id")
            or trainer_of(lesson) != row.get("trainer_user_id")
            or lesson.get("substitute_rider_id") not in (None, "", lesson.get("rider_id"))):
        return "changed"
    return "scheduled"


async def lesson_states(db, rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """For each waiting move among these requests (by request id), its lesson's state and length now: a staff reschedule
    can change the length while a move waits (CodeRabbit, 17 Nov)."""
    waiting = [r for r in rows if r.get("kind") == KIND and r.get("status") == "pending" and r.get("move_lesson_id")]
    if not waiting:
        return {}
    ids = sorted({r["move_lesson_id"] for r in waiting})
    lessons = {(l["barn_id"], l["id"]): l async for l in db.lessons.find(
        {"id": {"$in": ids}}, {"_id": 0, "id": 1, "barn_id": 1, "start_time": 1, "cancelled": 1, "status": 1, "completed": 1,
                                "deleted_at": 1, "rider_id": 1, "trainer_id": 1, "trainer_user_id": 1,
                                "substitute_rider_id": 1, "duration_min": 1})}
    out = {}
    for r in waiting:
        lesson = lessons.get((r["barn_id"], r["move_lesson_id"]))
        # The length now, or none: the length when asked is never shown as today's, nor a gone lesson's (CodeRabbit, 17 Nov).
        state = _lesson_state(lesson, r)
        out[r["id"]] = {"lesson_state": state, "lesson_duration_min": None if state == "gone" else lesson.get("duration_min")}
    return out


async def waiting_for(db, barn_id: str, lesson_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """The move waiting on each of these lessons, if any: shown on its row in My lessons instead of "Ask to move it"."""
    if not lesson_ids:
        return {}
    rows = await db.lesson_booking_requests.find(
        {"barn_id": barn_id, "kind": KIND, "status": "pending", "move_lesson_id": {"$in": lesson_ids}}, {"_id": 0}).to_list(500)
    return {r["move_lesson_id"]: {"request_id": r["id"], "start_time": r.get("start_time"), "trainer_name": r.get("trainer_name")}
            for r in rows}


async def close_waiting(db, barn_id: str, lesson_id: str, reason: str) -> None:
    """Withdraw a move still waiting on a lesson that has just been cancelled: there's nothing left to move."""
    from core.training_events import _now as now_text
    await db.lesson_booking_requests.update_many(
        {"barn_id": barn_id, "kind": KIND, "status": "pending", "move_lesson_id": lesson_id},
        {"$set": {"status": "withdrawn", "decision_reason": reason, "decided_at": now_text()}, "$inc": {"version": 1}})


async def approve(db, user, row: Dict[str, Any], body: Dict[str, Any], request_id: str, body_hash: str, *,
                  request, operations_router) -> Dict[str, Any]:
    """Move the lesson by the staff move, with the request settling in the same transaction."""
    from core import lesson_booking_requests as lbr
    if not available():
        raise _refused("moves_unavailable", "Moving a lesson on request is turned off. Decline it with a reason.")
    if body.get("lesson"):
        raise HTTPException(422, "Approving a move keeps the lesson as it is: send no lesson details.")
    # The open time is read again (traced 17 Nov): a day off takes it, and the opening may have been archived or changed
    # so it no longer runs then. Another rider's standing hold is read inside the move's transaction (settle below), the
    # one check of holds, where a hold made at any point before the write is seen.
    from core import lesson_openings as lo
    opening = await db[lo.OPENINGS].find_one({"barn_id": row["barn_id"], "id": row.get("opening_id")}, {"_id": 0})
    at = await lo.occurrence(db, opening, row["date"]) if opening and opening.get("status") == "active" else None
    if (not at or not at["runs"] or at["blackout"]
            or at["start"] != datetime.fromisoformat(row["start_time"])):  # the opening's time changed since the ask
        raise _refused("time_taken", "That time is no longer open. Decline the request with a reason.")
    writer = getattr(operations_router, ATTRIBUTE, None) if operations_router is not None else None
    if writer is None:  # fail closed: never a move that skipped the lesson checks
        raise HTTPException(503, "Moving lessons is unavailable. Try again shortly.")
    settled: Dict[str, Any] = {}

    async def settle(session):
        # Inside the move's transaction, after its last read, the one check of the clock: a family's move is only ever
        # to a time still ahead, of a lesson not yet begun. A past time would be a correction to the staff move, which
        # skips its conflict checks (independent review, 17 Nov); refusing here aborts the move, so a start that passes
        # at any point before the write leaves the lesson unmoved (CodeRabbit, 17 Nov). The request's start carries
        # its offset.
        # The opening's holders again, in the transaction (CodeRabbit, 17 Nov): a hold committed after the re-read above is
        # seen here. A commitment's write bumps the trainer's fence, as this move does, so the two can't both commit.
        if await _held_by_anyone(db, row, session):
            raise _refused("time_taken", "That time is no longer open. Decline the request with a reason.")
        # The lookup first, then the clock, so nothing is awaited between reading the time and both comparisons
        # (CodeRabbit, 17 Nov: a start could pass during the lookup).
        begins = await _lesson_begins(db, row)
        now = _now()
        if datetime.fromisoformat(row["start_time"]) <= now:
            raise _refused("time_passed", "That time has passed. Decline the request with a reason.")
        if begins is None or begins <= now:
            raise _refused("lesson_started", "This lesson has already started. Decline the request with a reason.")
        settled["view"] = await lbr._settle(db, user, row, body, request_id, body_hash,
                                            {"status": lbr.APPROVED, "lesson_id": settled_lesson_id(row["id"])},
                                            staff=True, session=session)

    # The lesson as the family asked about it: its start, rider and trainer, checked again on the row the move reads.
    seen = {"start_time": row.get("lesson_start_time"), "rider_id": row["rider_id"], "trainer_id": row["trainer_user_id"]}
    _moved, warnings = await writer(row["move_lesson_id"], seen, row["start_time"], row["duration_min"], REASON, request, user, settle)
    return {**settled["view"], "conflict_warnings": warnings} if warnings else settled["view"]
