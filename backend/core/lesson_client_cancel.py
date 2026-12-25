"""FF-15-R008 slice 1: a rider or guardian cancels a lesson (founder C87, 4 Nov 2026).

"Cancelation accepted at once." Under 24 hours before the lesson is a late cancel: a fixed rule, with no setting per
offering. The trainer is told, and the late mark is an actuals entry, which ``/lessons/{id}/actuals`` can correct with a
reason as any other. No screen reaches that route yet.

A late cancel uses what the completed lesson would have used (FF-14-R002 and R007, EX5), when ``allowance_counting``
is on: an agreement's unit, or with no unit left and ``packages`` on too, a package credit (core/package_late_cancel).
The trainer may return either. The cancel itself is never refused for either: a use that needs review is marked for the
trainer. A group lesson's late cancel uses only its group allowance, and only when the rider is the last one booked
(GP6b). An early cancel, and a trainer's cancel, use nothing. A no-show is the trainer's decision each time (C53).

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


def _clock() -> datetime:
    """The cancel's own clock, outside a group lesson (a group cancel reads lesson_openings._now)."""
    return datetime.now(timezone.utc)


def is_late(start: datetime, now: datetime) -> bool:
    return start - now < LATE_NOTICE


class _TurnedLate(Exception):
    """An ordinary (early) cancel found the lesson inside the late window before writing anything (FF-14-R002)."""


def _is_cancelled(row: Dict[str, Any]) -> bool:
    return bool(row.get("cancelled") or row.get("status") == "cancelled")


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


async def _apply_cancel(db, row, user, op, request, *, session=None, group=None, fenced=False, early_only=False):
    """``group``: the group-lesson checks and the family authority fence, on by default in a transaction (the group
    path). ``fenced``: the caller holds the trainer's coverage transaction (FF-14-R002), so a late cancel may use an
    agreement's allowance unit; the family authority fence binds there too, the start is read again before the write,
    and individual cancels return the audit entry for the caller to record after commit. ``early_only`` sends
    a late cancel to the coverage fence before any cancellation write."""
    from core import audit, lesson_allowance as allowance, lesson_group_vacancies as vacancies, lesson_notices
    from core import lesson_group_bookings as groups, lesson_op_identity as op_identity, lesson_openings as lo
    from core.finance_editor_commands import assert_source_record, proven_update

    group = session is not None if group is None else group
    lesson_id = row["id"]
    assert_source_record("lessons", row)
    if group or fenced:
        await groups._family_authority(db, user, row["rider_id"], session)
    cancelled = _is_cancelled(row)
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
    if group:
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
    moment = lo._now() if group else _clock()
    if start <= moment:
        raise _refused("lesson_started", "This lesson has already started, so ask your trainer about it.")
    late = is_late(start, moment)
    if group:
        grace = bool(row.get("group_waitlist_entry_id")) and moment <= start - vacancies.CUTOFF
        late = late and other is None and not grace
    if early_only and late:
        raise _TurnedLate()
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
    if late and fenced and "late_cancel" in allowance.USES:
        # FF-14-R002, AQ2 "AQ2 yes, and the trainer can return it" (22 Nov 2026 00:38:55Z; EX5): a late cancel uses a
        # unit as a completed lesson does. The cancel itself is never refused for the count: agreements that can't be
        # resolved, or a lesson whose parties were substituted (another trainer's lesson now: completion refuses those
        # too), are marked for the trainer to review.
        from core.lesson_coverage_safety import parties_review
        decision = allowance.REVIEW if parties_review(row) else await allowance.decide(db, user, row, session)
        if decision.state == "use":
            sets.update(await allowance.allocate(db, user, row, decision, "late_cancel", at=now, session=session))
        elif decision.state == "review":
            sets["allowance_state"] = "review_required"
        else:
            sets.update(allowance.outcome(decision))
        # FF-14-R007-b: with no unit, the package credit the lesson would have used (an individual lesson only).
        from core import package_late_cancel
        sets.update(await package_late_cancel.use_credit(db, user, row, decision, now, session))
    if fenced and (lo._now() if group else _clock()) >= start:
        # The allowance work ran after ``moment``: a cancel reaching its write after the start is refused, and the
        # transaction keeps nothing from this attempt.
        raise _refused("lesson_started", "This lesson has already started, so ask your trainer about it.")
    match = {"id": lesson_id, "barn_id": row["barn_id"],
             **{key: row[key] if key in row else {"$exists": False} for key in op_identity.CANCEL_FENCE}}
    txn = {"session": session} if session is not None else {}
    changed = await db.lessons.update_one(match, proven_update(
        lesson_notices.with_owed(update, "cancelled_late" if late else "cancelled", lesson_id, user["id"])), **txn)
    if changed.matched_count != 1:
        raise _refused("lesson_changed", "This lesson changed. Refresh it before cancelling.")
    await db.lesson_training_events.insert_one({
        "id": str(uuid.uuid4()), "barn_id": row["barn_id"], "collection": "lessons", "record_id": lesson_id,
        "event_type": "lesson.cancelled", "metadata": {"reason": REASON, "cancelled_at": now, "late": late,
            **({"trainer_package_purchase_id": sets["package_credit_purchase_id"],
                "package_credit_event_id": sets["package_credit_event_id"]} if sets.get("package_credit_event_id") else {})},
        "created_at": now, "created_by_user_id": user["id"]}, **txn)
    audit_fields = dict(action="lesson.cancelled_by_family", user=user, request=request, resource_type="lesson",
                       resource_id=lesson_id, outcome="success", status_code=200, metadata={"late": late})
    if fenced and not group:
        return audit_fields
    if session is None:
        await audit.record(**audit_fields, _db=db)
    else:
        await db.audit_log.insert_one(audit.build_entry(**audit_fields), session=session)


def _trainer(row: Dict[str, Any]) -> Optional[str]:
    return row.get("trainer_id") or row.get("trainer_user_id")


async def _counted_cancel(db, user, row, op, request, *, group=False) -> None:
    """FF-14-R002: with allowance_counting on, a cancel that may be late runs in the trainer's coverage transaction (the
    fence completion and every agreement writer increment), so a late cancel's use is counted against the uses already
    recorded."""
    from core import audit, lesson_allowance as allowance, lesson_coverage_safety as coverage
    from core import lesson_group_bookings as groups, lesson_group_vacancies as vacancies
    from core import lesson_op_identity as op_identity
    trainer = _trainer(row)
    recorded: list = []

    async def apply(session):
        recorded.clear()  # with_transaction may run this again
        fresh = await db.lessons.find_one({"barn_id": row["barn_id"], "id": row["id"]}, {"_id": 0}, session=session)
        if not fresh or fresh.get("deleted_at") or fresh.get("rider_id") != row["rider_id"]:
            raise _refused("lesson_changed", "This lesson changed. Refresh it before cancelling.")
        # This request's own cancel, committed after the family's read: answered as it stands, nothing written
        # (CodeRabbit on #1642). This id with other terms is refused there (request_id_reused); another id goes on below.
        if op_identity.replayed(fresh, "cancel", op, user, outcome_holds=_is_cancelled(fresh)):
            if group:
                # The group check in the first transaction rolled back at the late handoff.
                await groups._family_authority(db, user, fresh["rider_id"], session)
            return
        if (_trainer(fresh) != trainer
                # the lesson as the family read it, by the ordinary path's own fence fields
                or any((key in fresh, fresh.get(key)) != (key in row, row.get(key)) for key in op_identity.CANCEL_FENCE)
                or not (allowance.on() if group else allowance.counts(fresh))):
            raise _refused("lesson_changed", "This lesson changed. Refresh it before cancelling.")
        if group and (not vacancies.is_group(fresh) or not vacancies.available()
                      or fresh["group_opening_id"] != row["group_opening_id"] or fresh["group_date"] != row["group_date"]):
            raise _refused("lesson_changed", "This lesson changed. Refresh it before cancelling.")
        fields = await _apply_cancel(db, fresh, user, op, request, session=session, group=group, fenced=True)
        if fields:
            recorded.append(fields)
    # Families read these refusals: the coverage machinery's own wording (completion, undo) never reaches them.
    try:
        await allowance.prepare_collection(db)  # best-effort
        await coverage.transaction(db, user, trainer, apply)
    except HTTPException as error:
        if error.status_code == 503:
            raise HTTPException(503, "Cancellation could not be confirmed. Refresh the lesson before trying again.") from None
        # The coverage review, and the family authority fence's own (group joining) wording.
        if isinstance(error.detail, dict) and error.detail.get("code") in (allowance.REVIEW_CODE, "group_authority_changed"):
            raise _refused("lesson_changed", "This lesson changed. Refresh it before cancelling.") from None
        raise
    for fields in recorded:  # after the commit, fail-open, as on the ordinary path
        await audit.record(**fields, _db=db)


async def cancel(db, user, lesson_id: str, body: Any, request: Any, *, operations_router=None) -> Dict[str, Any]:
    from core import lesson_allowance as allowance, lesson_group_vacancies as vacancies, lesson_notices
    from core import lesson_op_identity as op_identity
    row = await _family_lesson(db, user, lesson_id)
    op = op_identity.request_of("cancel", lesson_id, body)
    if vacancies.is_group(row) and vacancies.available():
        can_count = allowance.on() and bool(_trainer(row))

        async def apply(session):
            fresh = await db.lessons.find_one({"barn_id": row["barn_id"], "id": lesson_id}, {"_id": 0}, session=session)
            if not fresh or fresh.get("deleted_at") or fresh.get("rider_id") != row["rider_id"] or not vacancies.is_group(fresh):
                raise _refused("lesson_changed", "This lesson changed. Refresh it before cancelling.")
            await _apply_cancel(db, fresh, user, op, request, session=session, early_only=can_count)

        # Let the group rules classify the cancel. Repeat those checks under the coverage
        # fence before writing a cancellation that can spend an allowance.
        try:
            await vacancies.transaction(db, apply)
        except _TurnedLate:
            await _counted_cancel(db, user, row, op, request, group=True)
    elif allowance.counts(row) and _trainer(row) and not op_identity.replayed(
            row, "cancel", op, user, outcome_holds=_is_cancelled(row)):
        # FF-14-R002: only a late cancel can use a unit. One early when asked, or with a start that can't be read or has
        # passed (refused there, as today), keeps today's ordinary path; one late by its write goes to the fenced path,
        # as does one late when asked. A committed cancel's retry takes the ordinary path below, without a write.
        start, now = await _start(db, row), _clock()
        if start is None or start <= now or not is_late(start, now):
            try:
                await _apply_cancel(db, row, user, op, request, early_only=True)
            except _TurnedLate:
                await _counted_cancel(db, user, row, op, request)
        else:
            await _counted_cancel(db, user, row, op, request)
    else:
        await _apply_cancel(db, row, user, op, request)
    await _close_waiting_move(db, row["barn_id"], lesson_id)
    await lesson_notices.deliver_safely(db, lesson_id, row["barn_id"])
    await vacancies.reconcile_safely(db, row, operations_router)
    latest = await _family_lesson(db, user, lesson_id)
    if latest["rider_id"] != row["rider_id"] or latest.get("substitute_rider_id") not in (None, "", row["rider_id"]):
        raise HTTPException(404, "Lesson not found")
    return await _view(db, user, latest)
