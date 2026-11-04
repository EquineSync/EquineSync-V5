"""FF-15-R002: lesson booking requests in approval mode, and extra-lesson requests.

Behind ``TRAINING_FEATURES=lessons``. A request is only a request until the trainer approves
it. Approving books the lesson for it (FF-15-R010 slice 3b) by the path ``POST /lessons``
takes, with its guardian, safety-stop and record checks (core/lesson_booking_writer.py),
and the request settles in the same transaction as the lesson insert: a request that
changed, was withdrawn or was answered meanwhile leaves no lesson.

* **For an opening's date** (core/lesson_openings.py): the rider must be in the opening's
  audience and the date one the opening runs. A blackout date, a date another rider's
  standing commitment holds, a time already on the trainer's schedule, or a past time is
  refused. A date outside the opening's notice or horizon is still accepted as a request,
  marked ``outside_limits``; it never books.
* **An extra lesson** at a time the family proposes, with a current trainer in the barn:
  always a request for the trainer to approve.

Who may ask: the family member who may act for the rider (core/rider_profile's reader):
an adult rider themself, an adult's account holder, or a minor's verified guardian. A
minor's own login cannot ask, nor read requests, which carry the trainer's reasons. One
pending request per rider for each opening date, and for each extra time. A blackout
on any of the trainer's openings blocks that trainer's date for extra requests too.
Requests reach at most a year ahead.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core.tenancy import barn_filter, resolve_barn_id

REQUESTS = "lesson_booking_requests"
PENDING, APPROVED, DECLINED, WITHDRAWN = "pending", "approved", "declined", "withdrawn"
NOTE_LIMIT = 500
# What the approver adds to the lesson an approval books; the rider, trainer, time and length are the request's.
LESSON_FIELDS = ("horse_id", "focus", "notes", "student_profile_id", "guardian_guard_scope_reference", "guardian_state_token")
AHEAD_MAX = timedelta(days=365)


def _te():
    from core import training_events as te
    return te


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _role(user) -> str:
    return (user.get("role") or "").strip().lower()


def _view(row: Dict[str, Any], *, staff: bool) -> Dict[str, Any]:
    keys = ("id", "version", "kind", "status", "rider_id", "opening_id", "date", "start_time", "duration_min", "trainer_name",
            "outside_limits", "note", "decision_reason", "lesson_id", "created_at", "decided_at", "horse_id", "horse_name")
    view = {k: row.get(k) for k in keys}
    if staff:
        view.update({"trainer_user_id": row.get("trainer_user_id"), "requested_by_user_id": row.get("requested_by_user_id")})
    return view


async def _indexes(db) -> None:
    await db[REQUESTS].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True, name="lesson_booking_requests_create_once")
    await db[REQUESTS].create_index([("barn_id", 1), ("dedupe_key", 1)], unique=True, name="lesson_booking_requests_one_pending",
                                    partialFilterExpression={"status": PENDING})
    await db[REQUESTS].create_index([("barn_id", 1), ("lesson_id", 1)], unique=True, name="lesson_booking_requests_one_lesson",
                                    partialFilterExpression={"status": APPROVED})


async def _asker(db, user, rider_id: Any) -> Dict[str, Any]:
    """The rider, when this family member may ask for them; a minor's own login may not."""
    from core import rider_profile
    from core import training_event_guardians as guardians
    if not isinstance(rider_id, str) or not rider_id:
        raise HTTPException(422, "rider_id is required.")
    rider, relation = await rider_profile._reader_rider(db, user, rider_id)
    if relation == "staff":
        raise HTTPException(403, "Staff book lessons directly; requests come from riders and their families.")
    if relation == "self" and guardians.band(await guardians.student_for_rider(db, user, rider)) != "adult":
        raise HTTPException(403, "A guardian asks for a lesson for a rider who is a minor, or whose age is not recorded.")
    return rider


async def riders_they_may_ask_for(db, user, rider_ids: List[str]) -> List[str]:
    """Which of these riders this person may ask for, by the rule a request meets, so nothing is offered only to be refused."""
    allowed = []
    for rider_id in rider_ids:
        try:
            await _asker(db, user, rider_id)
        except HTTPException:
            continue
        allowed.append(rider_id)
    return allowed


def _instant(value: Any, zone) -> Optional[datetime]:
    from core.lesson_openings import _instant as instant
    return instant(value, zone)


async def ask(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    from core import barn_clock
    from core import lesson_openings as lo
    te = _te()
    await _indexes(db)
    request_id = te.request_id_of(body.get("request_id"))
    barn_id = resolve_barn_id(user)
    body_hash = te._digest(["ask", user.get("id"), body])
    prior = await db[REQUESTS].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
    if prior:
        if prior.get("create_body_hash") != body_hash:
            raise te._changed("request_id_reused", "This request id was already used for something else.")
        return _view(prior, staff=False)
    rider = await _asker(db, user, body.get("rider_id"))
    note = te._text(body.get("note"), "note", NOTE_LIMIT)
    kind = body.get("kind")
    now = _now()
    row: Dict[str, Any] = {"id": te._new("lbr"), "barn_id": barn_id, "version": 1, "status": PENDING, "rider_id": rider["id"],
                           "note": note, "requested_by_user_id": user.get("id"), "created_at": te._now(),
                           "create_request_id": request_id, "create_body_hash": body_hash, "request_log": []}
    if kind == "opening":
        opening = await lo._opening(db, user, body.get("opening_id"))
        trainer = await db.users.find_one({"id": opening["trainer_user_id"], "barn_id": barn_id, "role": "trainer"},
                                          {"_id": 0, "id": 1, "account_status": 1, "status": 1, "disabled": 1})
        if opening["status"] != "active" or not lo._includes(opening.get("audience") or {}, rider["id"]) or not lo._active_person(trainer):
            raise HTTPException(404, "Opening not found")  # as Find a lesson time: a departed trainer's openings are gone
        day = lo._date(body.get("date"), "date")
        if day > (now + AHEAD_MAX).astimezone(await barn_clock.barn_zone(db, barn_id)).date().isoformat():
            raise HTTPException(422, "A request can reach at most a year ahead.")
        at = await lo.occurrence(db, opening, day)
        if not at["runs"]:
            raise HTTPException(422, "The opening does not run on that date.")
        if at["blackout"]:
            raise te._changed("blackout", "The trainer has blocked out that date. A request cannot override it.")
        if at["start"] <= now:
            raise HTTPException(422, "That time has passed.")
        if at["holders"] or at["trainer_busy"]:
            raise te._changed("time_taken", "That time is no longer open.")
        earliest = now + timedelta(hours=opening.get("notice_hours") or 0)
        latest = now + timedelta(days=opening.get("horizon_days") or 1)
        row.update({"kind": "opening", "opening_id": opening["id"], "date": day, "trainer_user_id": opening["trainer_user_id"],
                    "trainer_name": opening.get("trainer_name"), "start_time": at["start"].astimezone(at["zone"]).isoformat(),
                    "duration_min": opening["duration_min"], "outside_limits": not earliest <= at["start"] <= latest,
                    "dedupe_key": f"opening:{opening['id']}:{day}:{rider['id']}"})
    elif kind == "extra":
        trainer_id = body.get("trainer_user_id")
        trainer = await db.users.find_one({"id": trainer_id, "barn_id": barn_id, "role": "trainer"},
                                          {"_id": 0, "id": 1, "full_name": 1, "account_status": 1, "status": 1, "disabled": 1}
                                          ) if isinstance(trainer_id, str) and trainer_id else None
        if not lo._active_person(trainer):
            raise HTTPException(422, "trainer_user_id must be a current trainer in this barn.")
        zone = await barn_clock.barn_zone(db, barn_id)
        raw = body.get("start_time")
        start = _instant(raw, zone) if isinstance(raw, str) and "T" in raw and "0001" < raw[:4] < "9999" else None
        if not start:
            raise HTTPException(422, "start_time must be a date and time.")
        if start <= now:
            raise HTTPException(422, "That time has passed.")
        if start > now + AHEAD_MAX:
            raise HTTPException(422, "A request can reach at most a year ahead.")
        local_day = start.astimezone(zone).date().isoformat()
        if local_day in (await lo.trainer_blackouts(db, barn_id, [trainer["id"]])).get(trainer["id"], set()):
            raise te._changed("blackout", "The trainer has blocked out that date. A request cannot override it.")
        duration = lo._int(body.get("duration_min"), "duration_min", 15, 480)
        row.update({"kind": "extra", "trainer_user_id": trainer["id"], "trainer_name": trainer.get("full_name"),
                    "date": start.astimezone(zone).date().isoformat(), "start_time": start.astimezone(zone).isoformat(),
                    "duration_min": duration, "outside_limits": False,
                    "dedupe_key": f"extra:{trainer['id']}:{start.isoformat()}:{rider['id']}"})
    else:
        raise HTTPException(422, 'kind must be "opening" or "extra".')
    if body.get("horse_id") is not None:  # FF-15-R004: a horse from the rider's approved list with this trainer
        from core import lesson_horse_choice, training_features
        if not training_features.enabled(training_features.LESSON_HORSE_CHOICE):
            raise HTTPException(422, "A lesson request names no horse; the trainer assigns one.")
        horse = await lesson_horse_choice.requested_horse(db, barn_id, rider["id"], row["trainer_user_id"], body["horse_id"])
        row.update({"horse_id": horse["id"], "horse_name": horse["name"]})
    from pymongo.errors import DuplicateKeyError
    try:
        await db[REQUESTS].insert_one(dict(row))
    except DuplicateKeyError:
        winner = await db[REQUESTS].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
        if winner and winner.get("create_body_hash") == body_hash:
            return _view(winner, staff=False)
        if winner:
            raise te._changed("request_id_reused", "This request id was already used for something else.") from None
        raise te._changed("already_requested", "This rider already has a request waiting for that time.") from None
    return _view(row, staff=False)


async def _request(db, user, request_id_path: str) -> Dict[str, Any]:
    row = await db[REQUESTS].find_one(barn_filter(user, {"id": _te()._id(request_id_path, "booking_request_id")}), {"_id": 0})
    if not row:
        raise HTTPException(404, "Request not found")
    return row


async def family_list(db, user) -> Dict[str, Any]:
    from core import rider_profile
    from core import training_event_guardians as guardians
    from core.own_lessons import visible_riders
    riders = []
    for rider in await visible_riders(db, user):
        # A minor's own login reads no requests: they carry the trainer's reasons and the guardian's notes.
        if await rider_profile._own_profile(db, user, rider) and guardians.band(await guardians.student_for_rider(db, user, rider)) != "adult":
            continue
        riders.append(rider["id"])
    rows = await db[REQUESTS].find(barn_filter(user, {"rider_id": {"$in": riders}}), {"_id": 0}
                                   ).sort([("created_at", -1), ("id", 1)]).to_list(200)
    return {"requests": [_view(r, staff=False) for r in rows],
            "note": "A request is not a booking. The trainer confirms by booking the lesson."}


async def withdraw(db, user, booking_request_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    row = await _request(db, user, booking_request_id)
    await _asker(db, user, row["rider_id"])  # the family member who may ask for this rider
    request_id = te.request_id_of(body.get("request_id"))
    body_hash = te._digest(["withdraw", body])
    if te._logged(row, request_id, body_hash):
        return _view(row, staff=False)
    return await _settle(db, user, row, body, request_id, body_hash, {"status": WITHDRAWN}, staff=False)


def _still_pending(row, body, *, staff: bool) -> None:
    te = _te()
    if te._version(body) != row["version"]:
        raise te._changed("request_changed", "This request changed. Review it again.", _view(row, staff=staff))
    if row["status"] != PENDING:
        raise te._changed("request_settled", "This request has already been answered or withdrawn.", _view(row, staff=staff))


async def _settle(db, user, row, body, request_id, body_hash, sets, *, staff: bool, session=None) -> Dict[str, Any]:
    te = _te()
    _still_pending(row, body, staff=staff)
    result = await db[REQUESTS].update_one(
        {"id": row["id"], "barn_id": row["barn_id"], "version": row["version"], "status": PENDING},
        {"$set": {**sets, "decided_at": te._now(), "decided_by_user_id": user.get("id")}, "$inc": {"version": 1},
         "$push": te._push_log(te._log_entry(request_id, sets["status"], user, body_hash))}, session=session)
    if result.modified_count != 1:
        raise te._changed("request_changed", "This request changed. Review it again.")
    return _view(await db[REQUESTS].find_one({"id": row["id"], "barn_id": row["barn_id"]}, {"_id": 0}, session=session), staff=staff)


def _require_trainer_or_management(user, row=None) -> None:
    from core.lesson_openings import MANAGEMENT_ROLES
    from core.permissions import require_permission
    require_permission(user, "training:write")
    role = _role(user)
    if role in MANAGEMENT_ROLES:
        return
    if role == "trainer" and (row is None or row.get("trainer_user_id") == user.get("id")):
        return
    raise HTTPException(403, "Only barn management or the requested trainer answer a lesson request.")


async def staff_list(db, user, status: str = PENDING) -> Dict[str, Any]:
    from core.lesson_openings import MANAGEMENT_ROLES
    _require_trainer_or_management(user)
    if status not in (PENDING, APPROVED, DECLINED, WITHDRAWN):
        raise HTTPException(422, "status must be pending, approved, declined or withdrawn.")
    query = barn_filter(user, {"status": status})
    if _role(user) not in MANAGEMENT_ROLES:
        query["trainer_user_id"] = user.get("id")
    rows = await db[REQUESTS].find(query, {"_id": 0}).sort([("start_time", 1), ("id", 1)]).to_list(500)
    return {"requests": [_view(r, staff=True) for r in rows]}


async def decide(db, user, booking_request_id: str, body: Dict[str, Any], *, request=None, operations_router=None) -> Dict[str, Any]:
    """Approve by booking the lesson for it, in one transaction with the request settling; or decline with a reason.

    A retry with the same request_id answers the request as it stands (with the lesson it booked)."""
    te = _te()
    row = await _request(db, user, booking_request_id)
    _require_trainer_or_management(user, row)
    request_id = te.request_id_of(body.get("request_id"))
    body_hash = te._digest(["decide", user.get("id"), body])
    if te._logged(row, request_id, body_hash):
        return _view(row, staff=True)
    decision = body.get("decision")
    if decision == "decline":
        reason = te._text(body.get("reason"), "reason", NOTE_LIMIT, required=True)
        return await _settle(db, user, row, body, request_id, body_hash, {"status": DECLINED, "decision_reason": reason}, staff=True)
    if decision != "approve":
        raise HTTPException(422, 'decision must be "approve" or "decline".')
    if "lesson_id" in body:
        raise HTTPException(422, "Approving books the lesson for this request: send its details (lesson), not a lesson_id.")
    lesson = body.get("lesson", {})
    if not isinstance(lesson, dict) or set(lesson) - set(LESSON_FIELDS):
        raise HTTPException(422, f"lesson may carry only {', '.join(LESSON_FIELDS)}; the rest is the request's.")
    _still_pending(row, body, staff=True)  # before the lesson checks run; the settle compares again in the transaction
    from core import lesson_openings as lo
    trainer = await db.users.find_one({"id": row["trainer_user_id"], "barn_id": row["barn_id"], "role": "trainer"},
                                      {"_id": 0, "id": 1, "account_status": 1, "status": 1, "disabled": 1})
    if not lo._active_person(trainer):  # as when it was asked: never a lesson with a trainer who has left
        raise te._changed("trainer_unavailable", "The requested trainer is no longer current in this barn. Decline it with a reason.")
    await _indexes(db)
    from core import lesson_booking_writer
    fields = {**lesson, "rider_id": row["rider_id"], "trainer_id": row["trainer_user_id"],
              "start_time": row["start_time"], "duration_min": row["duration_min"]}
    if row.get("horse_id") and "horse_id" not in lesson:
        # FF-15-R004: the horse the family chose, while it is still one of the rider's current approved horses with this
        # trainer (and the option is still on), unless the approver assigns another or none. The booking's own checks
        # (safety stop, lease, overlaps) still decide.
        from core import lesson_horse_choice, training_features
        try:
            if not training_features.enabled(training_features.LESSON_HORSE_CHOICE):
                raise HTTPException(409)
            await lesson_horse_choice.requested_horse(db, row["barn_id"], row["rider_id"], row["trainer_user_id"], row["horse_id"])
        except HTTPException:
            raise te._changed("horse_no_longer_approved",
                              "The horse this request names is no longer one of the rider's lesson horses. Assign a horse, "
                              "or none, to approve it.", _view(row, staff=True)) from None
        fields["horse_id"] = row["horse_id"]

    async def settle(session, booked):
        return await _settle(db, user, row, body, request_id, body_hash, {"status": APPROVED, "lesson_id": booked["id"]},
                             staff=True, session=session)

    lesson, view = await lesson_booking_writer.book(operations_router, fields, request, user, settle)
    return {**view, "overlaps": lesson["overlaps"]} if lesson["overlaps"] else view  # "unknown" only: a warning
