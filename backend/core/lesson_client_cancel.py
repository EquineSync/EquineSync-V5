"""FF-15-R008 slice 1: a rider or guardian cancels a lesson (founder C87, 4 Nov 2026).

"Cancelation accepted at once." Under 24 hours before the lesson is a late cancel: a fixed rule, with no setting per
offering. The trainer is told, and the late mark is an actuals entry, which ``/lessons/{id}/actuals`` can correct with a
reason as any other. No screen reaches that route yet.

A cancel writes nothing to a credit. The trainer's decision on a late cancel (C53) waits for the Finance plan with FF-14,
so nothing the family reads says what happens to one.

Who may: the rule that lets a family ask for a lesson (lesson_booking_requests._asker), so a minor never acts alone, by
any record. Off unless ``TRAINING_FEATURES`` names ``client_cancel``, ``lessons`` and ``lesson_notices``: the screen says
the trainer is told, and with notices off nobody would be.

One lesson only: a series is its own row. A lesson another rider took over stays with the trainer: lesson prep, rider
history and leases read ``substitute_rider_id`` first, so it isn't the first family's to cancel.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from fastapi import HTTPException

from core.tenancy import barn_filter

logger = logging.getLogger(__name__)

LATE_NOTICE = timedelta(hours=24)
REASON = "Cancelled from My lessons"


def available() -> bool:
    from core import training_features as tf
    return all(tf.enabled(feature) for feature in (tf.LESSONS, tf.LESSON_NOTICES, tf.CLIENT_CANCEL))


def is_late(start: datetime, now: datetime) -> bool:
    return start - now < LATE_NOTICE


def _refused(code: str, message: str) -> HTTPException:
    return HTTPException(409, {"code": code, "message": message})


async def cancellable_rider_ids(db, user, rider_ids) -> list:
    """Which of these riders this person may cancel for, by the rule a cancel meets. The lesson's own state decides the rest."""
    from core.lesson_booking_requests import riders_they_may_ask_for
    return await riders_they_may_ask_for(db, user, rider_ids)


async def _family_lesson(db, user, lesson_id: str) -> Dict[str, Any]:
    from core import lesson_booking_requests as lbr
    row = await db.lessons.find_one(barn_filter(user, {"id": lesson_id}), {"_id": 0})
    if not row or row.get("deleted_at") or not row.get("rider_id"):
        raise HTTPException(404, "Lesson not found")
    await lbr._asker(db, user, row["rider_id"])  # through rider_profile._reader_rider, so visible_riders has decided too
    return row


async def _start(db, row: Dict[str, Any]) -> Optional[datetime]:
    from core import lesson_leases
    value = row.get("start_time")
    if not isinstance(value, str) or len(value) <= 10:  # a date alone is not a time
        return None
    return await lesson_leases.start_at(db, value, row.get("barn_id"))


async def _view(db, user, row: Dict[str, Any]) -> Dict[str, Any]:
    from core.own_lessons import family_lessons
    return {**(await family_lessons(db, user, [row]))[0], "late": row.get("cancel_late") is True}


async def _close_waiting_move(db, barn_id: Optional[str], lesson_id: str) -> None:
    """FF-15-R008 A2a: a move waiting on a cancelled lesson has nothing left to move, so it's withdrawn. The cancel is
    already done when this runs, so a failure here is logged and never fails it (independent review, 17 Nov); a retry
    of the same cancel tries again, and both request lists say the lesson was cancelled meanwhile."""
    from core import lesson_move_requests
    try:
        await lesson_move_requests.close_waiting(db, barn_id, lesson_id, "The lesson was cancelled.")
    except Exception:  # noqa: BLE001 - the cancel stands; the move is refused at approval anyway
        logger.exception("closing the move waiting on cancelled lesson %s failed; the cancel stands", lesson_id)


async def _apply_cancel(db, row, user, op, request, *, session=None):
    from core import audit, lesson_group_vacancies as vacancies, lesson_notices, lesson_op_identity as op_identity
    from core import lesson_group_bookings as groups, lesson_openings as lo
    from core.finance_editor_commands import assert_source_record, proven_update

    lesson_id = row["id"]
    assert_source_record("lessons", row)
    if session is not None:
        await groups._family_authority(db, user, row["rider_id"], session)
    cancelled = bool(row.get("cancelled") or row.get("status") == "cancelled")
    if op_identity.replayed(row, "cancel", op, user, outcome_holds=cancelled):
        return
    if cancelled:
        raise _refused("lesson_cancelled", "This lesson is already cancelled.")
    if row.get("completed"):
        raise _refused("lesson_completed", "This lesson is already recorded as completed.")
    if row.get("substitute_rider_id") not in (None, "", row["rider_id"]):
        raise _refused("lesson_substituted", "Another rider has taken this lesson, so ask your trainer about it.")
    store = groups._SessionDB(db, session) if session is not None else db
    start = await _start(store, row)
    if start is None:
        raise _refused("start_unknown", "This lesson's start time can't be read, so ask your trainer to cancel it.")
    other = None
    opening_exists = False
    if session is not None:
        opening_exists = await vacancies.fence_existing(db, row, session)
        different_rider = {"$nin": [None, "", row["rider_id"]], "$exists": True}
        other = await db.lessons.find_one({"barn_id": row["barn_id"], "group_opening_id": row["group_opening_id"],
            "group_date": row["group_date"], "id": {"$ne": lesson_id}, **groups.ACTIVE,
            "$or": [{"substitute_rider_id": different_rider},
                    {"substitute_rider_id": {"$in": [None, ""]}, "rider_id": different_rider}]},
            {"_id": 1}, session=session)
        if other and not opening_exists:
            # Even without the shared opening row, a cancellation of our last fellow rider must conflict.
            await db.lessons.update_one({"_id": other["_id"]}, {"$inc": {"lesson_group_waitlist_revision": 1}}, session=session)
    moment = lo._now() if session is not None else datetime.now(timezone.utc)
    if start <= moment:
        raise _refused("lesson_started", "This lesson has already started, so ask your trainer about it.")
    late = is_late(start, moment)
    if session is not None:
        grace = bool(row.get("group_waitlist_entry_id")) and moment <= start - vacancies.CUTOFF
        late = late and other is None and not grace
    now = moment.isoformat()
    sets: Dict[str, Any] = {"status": "cancelled", "cancelled": True, "cancelled_at": now, "cancelled_by_user_id": user["id"],
                            "cancel_reason": REASON, "cancel_late": late, "cancel_request": op_identity.stamp(op, user) or None,
                            "updated_at": now}
    if opening_exists:
        sets.update(vacancies.mark(row))
    update: Dict[str, Any] = {"$set": sets}
    if late:
        sets["attendance"] = "late_cancel"
        update["$push"] = {"actuals_history": {"$each": [{
            "request_id": op["id"] if op else None, "actual_horse_id": None, "attendance": "late_cancel", "reason": None, "previous": None,
            "lesson_start_time": row.get("start_time"), "by_user_id": user["id"], "at": now}], "$slice": -50}}
    match = {"id": lesson_id, "barn_id": row["barn_id"],
             **{key: row[key] if key in row else {"$exists": False} for key in op_identity.CANCEL_FENCE}}
    txn = {"session": session} if session is not None else {}
    changed = await db.lessons.update_one(match, proven_update(
        lesson_notices.with_owed(update, "cancelled_late" if late else "cancelled", lesson_id, user["id"])), **txn)
    if changed.matched_count != 1:
        raise _refused("lesson_changed", "This lesson changed. Refresh it before cancelling.")
    await db.lesson_training_events.insert_one({
        "id": str(uuid.uuid4()), "barn_id": row["barn_id"], "collection": "lessons", "record_id": lesson_id,
        "event_type": "lesson.cancelled", "metadata": {"reason": REASON, "cancelled_at": now, "late": late},
        "created_at": now, "created_by_user_id": user["id"]}, **txn)
    audit_fields = dict(action="lesson.cancelled_by_family", user=user, request=request, resource_type="lesson",
                       resource_id=lesson_id, outcome="success", status_code=200, metadata={"late": late})
    if session is None:
        await audit.record(**audit_fields, _db=db)
    else:
        await db.audit_log.insert_one(audit.build_entry(**audit_fields), session=session)


async def cancel(db, user, lesson_id: str, body: Any, request: Any, *, operations_router=None) -> Dict[str, Any]:
    from core import lesson_group_vacancies as vacancies, lesson_notices, lesson_op_identity as op_identity
    row = await _family_lesson(db, user, lesson_id)
    op = op_identity.request_of("cancel", lesson_id, body)
    if vacancies.is_group(row) and vacancies.available():
        async def apply(session):
            fresh = await db.lessons.find_one({"barn_id": row["barn_id"], "id": lesson_id}, {"_id": 0}, session=session)
            if not fresh or fresh.get("deleted_at") or fresh.get("rider_id") != row["rider_id"] or not vacancies.is_group(fresh):
                raise _refused("lesson_changed", "This lesson changed. Refresh it before cancelling.")
            await _apply_cancel(db, fresh, user, op, request, session=session)
        await vacancies.transaction(db, apply)
    else:
        await _apply_cancel(db, row, user, op, request)
    await _close_waiting_move(db, row["barn_id"], lesson_id)
    await lesson_notices.deliver_safely(db, lesson_id, row["barn_id"])
    await vacancies.reconcile_safely(db, row, operations_router)
    return await _view(db, user, await db.lessons.find_one({"id": lesson_id, "barn_id": row["barn_id"]}, {"_id": 0}))
