"""One-date family waitlist intents and transactional booking settlement.

Intents meet the existing opening and trainer schedule fences. A bounded write
on the actual occupied lessons establishes full against concurrent cancels and
substitutions. Existing-row authority fences retain the canonical join's limits:
they do not protect against newly inserted authority-source phantoms.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import CollectionInvalid, DuplicateKeyError, OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core import audit, lesson_group_bookings as groups, lesson_openings as lo, schedule_fences
from core.tenancy import barn_filter, resolve_barn_id

ENTRIES = "lesson_group_waitlist"
RECEIPTS = "lesson_group_waitlist_receipts"
WAITING, WITHDRAWN, BOOKED = "waiting", "withdrawn", "booked"
ENROLL_FIELDS = frozenset({"request_id", "opening_id", "date", "rider_id"})
VIEW_FIELDS = ("id", "opening_id", "date", "rider_id", "status")


def _unavailable():
    return HTTPException(503, {"code": "group_waitlist_unavailable", "message":
        "The waitlist outcome could not be confirmed. Refresh and retry with the same request id."})


def _view(row):
    return {key: row[key] for key in VIEW_FIELDS}


async def _indexes(db):
    await db[ENTRIES].create_index([("barn_id", 1), ("id", 1)], unique=True,
                                   name="lesson_group_waitlist_id")
    await db[ENTRIES].create_index([("barn_id", 1), ("rider_id", 1), ("opening_id", 1), ("date", 1)],
                                   unique=True, partialFilterExpression={"status": WAITING},
                                   name="lesson_group_waitlist_one_waiting")
    await db[ENTRIES].create_index([("barn_id", 1), ("opening_id", 1), ("date", 1), ("status", 1), ("sequence", 1)],
                                   name="lesson_group_waitlist_fifo")
    await db[RECEIPTS].create_index([("barn_id", 1), ("request_id", 1)], unique=True,
                                    name="lesson_group_waitlist_request_once")
    try:
        await db.create_collection("audit_log", check_exists=False)
    except CollectionInvalid:
        pass
    except OperationFailure as error:
        if error.code != 48:
            raise


async def _transaction(db, callback):
    # A different opening/actor can race a unique request identity. A fresh
    # snapshot after DuplicateKey finds its committed receipt or active intent.
    # Unknown commit outcomes stay unconfirmed; clients retry the same identity.
    try:
        for attempt in range(2):
            try:
                async with await db.client.start_session() as session:
                    return await session.with_transaction(callback, read_concern=ReadConcern("snapshot"),
                        write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
            except DuplicateKeyError:
                if attempt:
                    raise
    except PyMongoError:
        raise _unavailable() from None


async def _receipt(db, key, body_hash, user, rider_id, method, session):
    receipt = await db[RECEIPTS].find_one(key, {"_id": 0}, session=session)
    if receipt is None:
        return None
    if receipt.get("body_hash") != body_hash:
        raise groups._changed("request_id_reused", "This request id was already used for something else.")
    result = receipt.get("result")
    if (receipt.get("actor_user_id") != user["id"] or receipt.get("method") != method
            or receipt.get("rider_id") != rider_id or not isinstance(result, dict)
            or set(result) != set(VIEW_FIELDS) or result.get("id") != receipt.get("entry_id")
            or result.get("rider_id") != rider_id):
        raise _unavailable()
    current = await db[ENTRIES].find_one({"barn_id": key["barn_id"], "id": result["id"]}, session=session)
    if not current or any(current.get(field) != result.get(field) for field in VIEW_FIELDS if field != "status"):
        raise _unavailable()
    return result  # the historical operation result, not mutable current status


async def _save_receipt(db, key, body_hash, user, row, method, session):
    result = _view(row)
    await db[RECEIPTS].insert_one({**key, "body_hash": body_hash, "actor_user_id": user["id"],
        "method": method, "rider_id": row["rider_id"], "entry_id": row["id"], "result": result}, session=session)
    return result


async def _audit(db, user, row, action, request, session):
    entry = audit.build_entry(action=action, user=user, request=request, resource_type="lesson_group_waitlist",
        resource_id=row["id"], outcome="success", status_code=200,
        metadata={key: row.get(key) for key in ("opening_id", "date", "rider_id", "status", "lesson_id")})
    await db.audit_log.insert_one(entry, session=session)


async def _fence_opening(db, user, opening_id, session, *, enqueue=False):
    increments = {"group_join_revision": 1}
    if enqueue:
        increments["group_waitlist_sequence"] = 1
    row = await db[lo.OPENINGS].find_one_and_update(barn_filter(user, {"id": opening_id}),
        {"$inc": increments}, return_document=ReturnDocument.AFTER, session=session)
    if row is None:
        raise groups._changed("opening_changed", "This opening changed. Refresh and try again.")
    return row


async def _fence_occupied(db, user, opening, day, occupied, session):
    """Meet cancellations/substitutions on only the at-most-capacity full proof.

    The private counter leaves business fields, public versions/timestamps,
    stored proofs and operation results intact. Overcapacity refuses first.
    """
    if any("_id" not in row for row in occupied):
        raise _unavailable()
    ids = [row["_id"] for row in occupied]
    result = await db.lessons.update_many({"_id": {"$in": ids}, "barn_id": resolve_barn_id(user),
        "group_opening_id": opening["id"], "group_date": day, **groups.ACTIVE},
        {"$inc": {"lesson_group_waitlist_revision": 1}}, session=session)
    if result.matched_count != len(occupied):
        raise groups._changed("group_changed", "This group date changed. Refresh and try again.")


async def _replay_enrollment(db, user, rider_id, key, body_hash):
    async def replay(session):
        groups._on()
        result = await _receipt(db, key, body_hash, user, rider_id, "enroll", session)
        if result is not None:
            await groups._family_authority(db, user, rider_id, session)
        return result
    return await _transaction(db, replay)


async def enroll(db, user, body: Dict[str, Any], *, request=None):
    from core import lesson_booking_requests as requests
    groups._on()
    if not isinstance(body, dict) or set(body) != ENROLL_FIELDS:
        raise HTTPException(422, "Waitlist one date with request_id, opening_id, date and rider_id only.")
    te = lo._te()
    request_id = te.request_id_of(body.get("request_id"))
    opening_id = te._id(body.get("opening_id"), "opening_id")
    rider_id = te._id(body.get("rider_id"), "rider_id")
    day = lo._date(body.get("date"), "date")
    key = {"barn_id": resolve_barn_id(user), "request_id": request_id}
    body_hash = te._digest(["group_waitlist_enroll", user["id"], body])
    try:
        await requests._asker(db, user, rider_id)
        await _indexes(db)
        if await db[RECEIPTS].find_one(key, {"_id": 1}):
            replay = await _replay_enrollment(db, user, rider_id, key, body_hash)
            if replay is not None:
                return replay
        opening, _ = await groups._group(db, user, opening_id)
        trainer_fence = [("trainers", opening["trainer_user_id"])]
        await schedule_fences.prepare_subject_fences(db, user, trainer_fence)

        async def apply(session):
            groups._on()
            result = await _receipt(db, key, body_hash, user, rider_id, "enroll", session)
            if result is not None:
                await groups._family_authority(db, user, rider_id, session)
                return result
            current = await _fence_opening(db, user, opening_id, session, enqueue=True)
            if (current.get("version") != opening.get("version")
                    or current.get("trainer_user_id") != opening["trainer_user_id"]
                    or current.get("group") is not True or current.get("status") != "active"):
                raise groups._changed("opening_changed", "This opening changed. Refresh and try again.")
            await schedule_fences.bump_subject_fences(db, user, trainer_fence, session)
            store, actor, _rider, _student, seen = await groups._family_authority(db, user, rider_id, session)
            await groups._trainer_authority(db, store, user, current, session, seen)
            now = lo._now()
            starts_on = groups._listed(current, rider_id)
            _, _, zone = await groups._slot(store, current, day, now, joining=True)
            if starts_on and starts_on > now.astimezone(zone).date().isoformat():
                raise groups._changed("group_not_started", f"You can join this group from {starts_on}.")
            scope = {"barn_id": key["barn_id"], "opening_id": opening_id, "date": day, "rider_id": rider_id}
            if await db[ENTRIES].find_one({**scope, "status": WAITING}, session=session):
                raise groups._changed("group_already_waitlisted", "This rider is already on this group date's waitlist.")
            capacity = lo._int(current.get("capacity"), "capacity", 2, lo.GROUP_CAPACITY_MAX)
            occupied = await db.lessons.find({"barn_id": key["barn_id"], "group_opening_id": opening_id,
                "group_date": day, **groups.ACTIVE}, {"_id": 1, "rider_id": 1, "substitute_rider_id": 1},
                session=session).sort("_id", 1).limit(capacity + 1).to_list(capacity + 1)
            if len(occupied) > capacity:
                raise groups._changed("group_capacity_inconsistent", "This group date's bookings need review.")
            if any((row.get("substitute_rider_id") or row.get("rider_id")) == rider_id for row in occupied):
                raise groups._changed("group_already_joined", "This rider is already booked on this group date.")
            if len(occupied) < capacity:
                raise groups._changed("group_not_full", "This group date has a place. Join the date instead.")
            await _fence_occupied(db, user, current, day, occupied, session)
            sequence = current.get("group_waitlist_sequence")
            if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 1:
                raise _unavailable()
            moment = now.isoformat()
            row = {**scope, "id": te._new("lgw"), "status": WAITING, "sequence": sequence,
                "enrolled_by_user_id": actor["id"], "created_at": moment, "updated_at": moment}
            await db[ENTRIES].insert_one(dict(row), session=session)
            await _audit(db, actor, row, "lesson_group.waitlisted", request, session)
            return await _save_receipt(db, key, body_hash, user, row, "enroll", session)

        return await _transaction(db, apply)
    except HTTPException:
        # A committed concurrent same-key result may outlive now-refused terms.
        # Its replay still requires the current family relationship.
        recovered = await _replay_enrollment(db, user, rider_id, key, body_hash)
        if recovered is not None:
            return recovered
        raise
    except PyMongoError:
        raise _unavailable() from None


async def _entry(db, user, entry_id, session=None):
    from core import lesson_booking_requests as requests
    row = await db[ENTRIES].find_one(barn_filter(user, {"id": entry_id}), session=session)
    if row is not None:
        try:
            await requests._asker(groups._SessionDB(db, session) if session is not None else db, user, row["rider_id"])
        except HTTPException as refused:
            if refused.status_code not in (403, 404):
                raise
        else:
            return row
    raise HTTPException(404, "Waitlist entry not found")


async def withdraw(db, user, entry_id, body: Dict[str, Any], *, request=None):
    groups._on()
    if not isinstance(body, dict) or set(body) != {"request_id"}:
        raise HTTPException(422, "Withdraw with request_id only.")
    te = lo._te()
    entry_id = te._id(entry_id, "entry_id")
    request_id = te.request_id_of(body.get("request_id"))
    key = {"barn_id": resolve_barn_id(user), "request_id": request_id}
    body_hash = te._digest(["group_waitlist_withdraw", user["id"], entry_id, body])
    try:
        await _entry(db, user, entry_id)
        await _indexes(db)

        async def apply(session):
            groups._on()
            row = await _entry(db, user, entry_id, session=session)
            _store, actor, _rider, _student, _seen = await groups._family_authority(db, user, row["rider_id"], session)
            result = await _receipt(db, key, body_hash, user, row["rider_id"], "withdraw", session)
            if result is not None:
                return result
            if row.get("status") == BOOKED:
                raise groups._changed("group_waitlist_booked", "This waitlist entry has already become a lesson.")
            if row.get("status") == WITHDRAWN:
                return await _save_receipt(db, key, body_hash, user, row, "withdraw", session)
            if row.get("status") != WAITING:
                raise _unavailable()
            await _fence_opening(db, user, row["opening_id"], session)
            moment = lo._now().isoformat()
            changed = await db[ENTRIES].find_one_and_update({"_id": row["_id"], "status": WAITING},
                {"$set": {"status": WITHDRAWN, "withdrawn_at": moment, "withdrawn_by_user_id": actor["id"],
                          "updated_at": moment}}, return_document=ReturnDocument.AFTER, session=session)
            if changed is None:
                raise groups._changed("group_changed", "This waitlist entry changed. Refresh and try again.")
            await _audit(db, actor, changed, "lesson_group.waitlist_withdrawn", request, session)
            return await _save_receipt(db, key, body_hash, user, changed, "withdraw", session)

        return await _transaction(db, apply)
    except PyMongoError:
        raise _unavailable() from None


async def settle_booked(db, user, doc, *, session, request=None, expected_entry_id=None):
    """Settle the effective rider's waiting entry in the booking or substitution transaction."""
    groups._on()
    moment = lo._now().isoformat()
    entry_filter = {"barn_id": resolve_barn_id(user), "opening_id": doc["group_opening_id"],
        "date": doc["group_date"], "rider_id": doc.get("substitute_rider_id") or doc["rider_id"], "status": WAITING}
    if expected_entry_id is not None:
        entry_filter["id"] = expected_entry_id
    row = await db[ENTRIES].find_one_and_update(entry_filter,
        {"$set": {"status": BOOKED, "lesson_id": doc["id"], "booked_at": moment, "updated_at": moment}},
        return_document=ReturnDocument.AFTER, session=session)
    if row is None and expected_entry_id is not None:
        raise _unavailable()
    if row is not None:
        await _audit(db, user, row, "lesson_group.waitlist_booked", request, session)


async def family_entries(db, user):
    """Recover this family's waiting entries even after an opening's eligibility or dates change."""
    from core import lesson_booking_requests as requests
    from core.own_lessons import visible_riders

    groups._on()
    actor = await groups.current_family_actor(db, user)
    visible = await visible_riders(db, actor)
    query = barn_filter(actor, {"rider_id": {"$in": [r["id"] for r in visible]}, "status": WAITING})
    fields = {"_id": 0, **dict.fromkeys(VIEW_FIELDS, 1)}
    rows = await db[ENTRIES].find(query, fields).sort([("date", 1), ("id", 1)]).to_list(None)
    if not rows:
        return {"entries": []}
    # Recheck the family relationship after the read, as on the ordinary My Lessons page.
    actor = await groups.current_family_actor(db, user)
    allowed = set(await requests.riders_they_may_ask_for(db, actor, sorted({row["rider_id"] for row in rows})))
    groups._on()
    return {"entries": [row for row in rows if row["rider_id"] in allowed]}
