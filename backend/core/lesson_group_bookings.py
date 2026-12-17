"""FF-15-R003: family group dates and one transactional join per rider/date.

Both lessons and group_lessons must be on. Operations owns the transaction;
its before hook owns the opening fence and admission checks, and its also
hook settles any waitlist entry and records the booking audit beside the lesson.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict

from fastapi import HTTPException

from core import audit, barn_clock, lesson_openings as lo
from core.tenancy import barn_filter, resolve_barn_id

RECEIPTS = "lesson_group_join_receipts"
ACTIVE = {"cancelled": {"$ne": True}, "status": {"$ne": "cancelled"}, "deleted_at": {"$exists": False}}
JOIN_FIELDS = frozenset({"request_id", "opening_id", "date", "rider_id"})


class _SessionCollection:
    """Bind the authority reads and automatic booking notice writes to the booking transaction."""
    def __init__(self, collection, session):
        self.collection, self.session = collection, session

    async def find_one(self, *args, **kwargs):
        return await self.collection.find_one(*args, **{**kwargs, "session": self.session})

    def find(self, *args, **kwargs):
        return self.collection.find(*args, **{**kwargs, "session": self.session})

    def aggregate(self, *args, **kwargs):
        return self.collection.aggregate(*args, **{**kwargs, "session": self.session})

    async def update_one(self, *args, **kwargs):
        return await self.collection.update_one(*args, **{**kwargs, "session": self.session})

    async def insert_one(self, *args, **kwargs):
        return await self.collection.insert_one(*args, **{**kwargs, "session": self.session})


class _SessionDB:
    def __init__(self, db, session):
        self.db, self.session = db, session

    def __getitem__(self, name):
        return _SessionCollection(self.db[name], self.session)

    def __getattr__(self, name):
        return self[name]


def _on():
    if not lo._group_on():
        raise HTTPException(404, "Not found")


def _changed(code, words):
    return lo._te()._changed(code, words)


def _listed(opening, rider_id, *, automatic=False):
    entries = opening.get("eligible")
    if not isinstance(entries, list):
        raise _changed("group_unavailable", "The group's eligible list needs review.")
    if automatic:
        # A corrupt list is a group-wide problem; it cannot establish a rider-specific refusal.
        ids = set()
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) - {"rider_id", "starts_on"}:
                raise _changed("group_unavailable", "The group's eligible list needs review.")
            listed_id = lo._te()._id(entry.get("rider_id"), "eligible.rider_id")
            if listed_id in ids:
                raise _changed("group_unavailable", "The group's eligible list needs review.")
            ids.add(listed_id)
            lo._date(entry.get("starts_on"), "starts_on", required=False)
    found = [entry for entry in entries if isinstance(entry, dict) and entry.get("rider_id") == rider_id]
    if not found and automatic:
        from core.lesson_group_promotion import Ineligible
        raise Ineligible()
    if len(found) != 1:
        raise HTTPException(404, "Opening not found")
    starts_on = lo._date(found[0].get("starts_on"), "starts_on", required=False)
    return starts_on


async def _slot(db, opening, day, now, *, joining):
    """Date/time limits and the trainer's blackouts; use a session-bound db in the join."""
    on = date.fromisoformat(lo._date(day, "date"))
    zone = await barn_clock.barn_zone(db, opening["barn_id"])
    hh, mm = (int(part) for part in lo._start(opening.get("start")).split(":"))
    duration = lo._int(opening.get("duration_min"), "duration_min", 15, 480)
    notice = lo._int(opening.get("notice_hours"), "notice_hours", 0, 24 * 30)
    horizon = lo._int(opening.get("horizon_days"), "horizon_days", 1, 365)
    try:
        local_start = datetime.combine(on, time(hh, mm), tzinfo=zone)
        start = local_start.astimezone(timezone.utc)
        if start.astimezone(zone).replace(tzinfo=None) != local_start.replace(tzinfo=None):
            raise _changed("group_unavailable", "The group's local time does not occur on that date.")
        end = start + timedelta(minutes=duration)
        first_day = start.astimezone(zone).date()
        last_day = (end - timedelta(microseconds=1)).astimezone(zone).date()
        used_days = {(first_day + timedelta(days=offset)).isoformat()
                     for offset in range((last_day - first_day).days + 1)}
    except (TypeError, ValueError, OverflowError):
        raise _changed("group_unavailable", "The group's time needs review.") from None
    runs = (on.weekday() == opening["weekday"] and opening["valid_from"] <= day
            and (not opening.get("valid_to") or day <= opening["valid_to"]))
    if not runs:
        raise HTTPException(422, "The opening does not run on that date.")
    if start <= now:
        raise HTTPException(422, "That time has passed.")
    if used_days & (await lo.trainer_blackouts(db, opening["barn_id"], [opening["trainer_user_id"]])).get(opening["trainer_user_id"], set()):
        raise _changed("blackout", "The trainer has blocked out that date.")
    if not now + timedelta(hours=notice) <= start <= now + timedelta(days=horizon):
        raise _changed("outside_limits", "That date is outside the group's joining window.")
    return start, end, zone


async def _group(db, user, opening_id, session=None):
    row = await lo._opening(db, user, opening_id, session=session)
    if row.get("group") is not True or row.get("status") != "active":
        raise HTTPException(404, "Opening not found")
    trainer = await lo.current_trainer(_SessionDB(db, session) if session is not None else db,
                                       row["barn_id"], row["trainer_user_id"])
    if not lo._active_person(trainer):
        raise HTTPException(404, "Opening not found")
    return row, trainer


async def _indexes(db):
    from pymongo.errors import CollectionInvalid, OperationFailure
    await db[RECEIPTS].create_index([("barn_id", 1), ("request_id", 1)], unique=True, name="lesson_group_join_once")
    await db.lessons.create_index([("barn_id", 1), ("group_opening_id", 1), ("group_date", 1)], name="lessons_by_group_date")
    try:
        await db.create_collection("audit_log", check_exists=False)
    except CollectionInvalid:
        pass
    except OperationFailure as error:
        if error.code != 48:
            raise


async def _receipt(db, key, body_hash, session=None):
    row = await db[RECEIPTS].find_one(key, {"_id": 0}, session=session)
    if row is None:
        return None
    if row.get("body_hash") != body_hash:
        raise _changed("request_id_reused", "This request id was already used for something else.")
    lesson = await db.lessons.find_one({"barn_id": key["barn_id"], "id": row.get("lesson_id")}, {"_id": 0}, session=session)
    result = row.get("result")
    if not lesson or not isinstance(result, dict) or result.get("lesson_id") != lesson.get("id"):
        raise HTTPException(503, "Join not confirmed. Refresh your lessons before joining again.")
    from core.lesson_booking_writer import BookingReplay
    return BookingReplay(lesson=lesson, result=result)


async def _replay_receipt(db, user, rider_id, key, body_hash, *, required=False):
    """Confirm a historical result with current family authority, never new booking terms."""
    from pymongo.errors import PyMongoError
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern

    async def read_receipt(session):
        _on()
        current = await _receipt(db, key, body_hash, session=session)
        if current is None:
            if required:
                raise HTTPException(503, "Join receipt changed. Refresh your lessons before trying again.")
            return None
        await _family_authority(db, user, rider_id, session)
        return current.result

    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(read_receipt, read_concern=ReadConcern("snapshot"),
                                                   write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except PyMongoError:
        raise HTTPException(503, "Join receipt could not be confirmed. Refresh your lessons before trying again.") from None


async def _fence_source(db, collection, query, session, seen):
    """Fence existing positive source rows without changing their public version/updated_at.

    This conflicts with changes to these rows. It does not fence newly inserted
    identity/authority records that a resolver did not read.
    """
    rows = await db[collection].find(query, session=session).to_list(2)
    if len(rows) != 1 or "_id" not in rows[0]:
        raise _changed("group_authority_changed", "The current joining authority needs review.")
    row = rows[0]
    key = (collection, row["_id"])
    if key not in seen:
        answer = await db[collection].update_one({"_id": row["_id"]}, {"$inc": {"lesson_group_authority_revision": 1}}, session=session)
        if answer.matched_count != 1:
            raise _changed("group_authority_changed", "The joining authority changed. Refresh and try again.")
        seen.add(key)
    return row


async def _fence_facility(db, store, user, session, seen):
    """Fence the existing rows used by the canonical facility/profile reader.

    Existing-row fences meet updates/deletes of those rows. They do not fence
    a new platform/profile row inserted after an absent-source snapshot read.
    Current family access still comes from the canonical family readers.
    """
    from core.tenancy import BARN_PROFILE_FLAG
    barn_id = resolve_barn_id(user)
    platform = await store.barns.find_one({"id": barn_id}, {"_id": 0})
    legacy = None
    if platform:
        await _fence_source(db, "barns", {"id": barn_id}, session, seen)
    if not platform or not platform.get(BARN_PROFILE_FLAG):
        legacy = await store.barn.find_one({"id": barn_id}, {"_id": 0})
        if legacy:
            await _fence_source(db, "barn", {"id": barn_id}, session, seen)
    if not platform and not legacy:
        raise _changed("group_authority_changed", "The current facility needs review.")


async def current_family_actor(db, user):
    """Resolve the current account in the requested barn before serving group lesson requests."""
    from core import billing_responsibility as br
    from core.auth import pending_account_blocked
    from core.barn_members import person_is_current
    from core.config import user_verification_ok
    actor = await br.member_in_context(db, user, user["id"])
    if (actor.get("role") != user.get("role") or not person_is_current(actor)
            or pending_account_blocked(actor, "/api/my-lessons/group-lessons/join") or not user_verification_ok(actor)):
        raise HTTPException(403, "Your lesson workspace is unavailable in this context")
    try:
        if int(actor.get("session_version") or 0) != int(user.get("session_version") or 0):
            raise HTTPException(403, "This lesson session changed; sign in again")
    except (TypeError, ValueError):
        raise HTTPException(403, "This lesson session is unavailable") from None
    return actor


async def _family_authority(db, user, rider_id, session):
    """Current family relationship for a new join or historical receipt, without current booking terms."""
    from core import lesson_booking_requests as requests, minor_communication, training_event_guardians as guardians
    from core.minor_safety import load_verified_guardian_linked_students
    store, seen = _SessionDB(db, session), set()
    actor = await current_family_actor(store, user)
    rider = await requests._asker(store, actor, rider_id)  # C103 and the current family relationship
    await _fence_source(db, "users", {"id": actor["id"]}, session, seen)
    if actor.get("active_membership_id"):
        await _fence_source(db, "account_memberships", {"id": actor["active_membership_id"], "user_id": actor["id"]}, session, seen)
    await _fence_facility(db, store, user, session, seen)
    rider = await _fence_source(db, "riders", barn_filter(user, {"id": rider_id}), session, seen)
    if rider.get("deleted_at") or rider.get("status") in {"deleted", "inactive", "archived"}:
        raise HTTPException(404, "Rider not found")
    student = await guardians.student_for_rider(store, actor, rider)
    if rider.get("student_profile_id"):
        await _fence_source(db, "student_profiles", barn_filter(user, {"id": rider["student_profile_id"]}), session, seen)
    # Fence the existing age records used by C103, without changing how its resolver decides.
    own_riders = await db.riders.find({"$or": [{key: actor["id"]} for key in minor_communication._RIDER_USER_FIELDS]}, session=session).to_list(None)
    profile_ids = {value for value in [actor.get("student_profile_id"), *(row.get("student_profile_id") for row in own_riders)] if isinstance(value, str) and value}
    profiles = await db.student_profiles.find({"$or": [{key: actor["id"]} for key in minor_communication._STUDENT_USER_FIELDS]
                                                + [{"id": {"$in": sorted(profile_ids)}}]}, session=session).to_list(None)
    behind = await db.riders.find({"student_profile_id": {"$in": [row["id"] for row in profiles if isinstance(row.get("id"), str)]}}, session=session).to_list(None)
    for collection, rows in (("riders", own_riders + behind), ("student_profiles", profiles)):
        for row in rows:
            if requests._live(row):
                await _fence_source(db, collection, {"_id": row["_id"]}, session, seen)
    for pair in await load_verified_guardian_linked_students(store, barn_id=resolve_barn_id(user), guardian_user_id=actor["id"]):
        if pair["student"].get("id") == student.get("id"):
            link = pair["guardian_link"]
            if not link.get("id"):
                raise _changed("group_authority_changed", "The current guardian authority needs review.")
            await _fence_source(db, "guardian_links", {"id": link.get("id")}, session, seen)
    return store, actor, rider, student, seen


async def _trainer_authority(db, store, user, opening, session, seen):
    """Resolve and fence the same current home/guest trainer for joins and intents."""
    from core import billing_responsibility as br
    trainer = await lo.current_trainer(store, opening["barn_id"], opening["trainer_user_id"])
    if not lo._active_person(trainer):
        raise HTTPException(404, "Opening not found")
    trainer_actor = await store.users.find_one({"id": trainer["id"]}, {"_id": 0})
    # The canonical member reader treats a missing home barn as primary; keep that legacy rule here too.
    if resolve_barn_id(trainer_actor) != opening["barn_id"]:
        trainer_actor = await br.member_in_context(store, user, trainer["id"])
    await _fence_source(db, "users", {"id": trainer["id"]}, session, seen)
    if trainer_actor.get("active_membership_id"):
        await _fence_source(db, "account_memberships", {"id": trainer_actor["active_membership_id"], "user_id": trainer["id"]}, session, seen)
    return trainer


async def _authority(db, user, opening, rider_id, doc, session):
    from core import training_event_guardians as guardians
    from core.minor_safety import (DECISION_ALLOW, MINOR_STATUS_ADULT, WORKFLOW_LESSON_READY,
        guardian_minor_public_error_detail, guardian_minor_workflow_gate, load_guardian_minor_authority_rows)
    store, actor, rider, student, seen = await _family_authority(db, user, rider_id, session)
    await _trainer_authority(db, store, user, opening, session, seen)
    flag, suitability = rider.get("safety_stop_active"), rider.get("suitability_status")
    if (flag is not None and type(flag) is not bool) or (suitability is not None and not isinstance(suitability, str)):
        raise HTTPException(409, "Safety status is unavailable. Refresh the horse and rider records before scheduling.")
    if flag is True or (suitability or "").strip().lower() in {"blocked", "not_suitable", "safety_stop"}:
        raise HTTPException(409, "Safety Stop blocks lesson/training participation")
    links, consents = ([], []) if guardians.band(student) == MINOR_STATUS_ADULT else await load_guardian_minor_authority_rows(
        store, barn_id=opening["barn_id"], student_profile_ids=[student["id"]], workflow=WORKFLOW_LESSON_READY)
    gate = guardian_minor_workflow_gate(workflow=WORKFLOW_LESSON_READY, students=[student], guardian_links=links,
        workflow_consents=consents, barn_id=opening["barn_id"], scope_reference=doc["guardian_guard_scope_reference"],
        policy_version="lesson-ready-v1", expected_state_token=doc.get("guardian_guard_state_token"), action="lesson.create")
    if gate["decision"] != DECISION_ALLOW:
        raise HTTPException(409, guardian_minor_public_error_detail(gate))
    for collection, rows in (("guardian_links", links), ("guardian_workflow_consents", consents)):
        for row in rows:
            if not row.get("id"):
                raise _changed("group_authority_changed", "The current guardian authority needs review.")
            await _fence_source(db, collection, {"id": row["id"]}, session, seen)
    doc["guardian_guard_state_token"] = gate.get("state_token")


async def join(db, user, body: Dict[str, Any], *, request=None, operations_router=None, promotion=None):
    from core import lesson_booking_requests as requests, lesson_booking_writer, lesson_group_promotion
    _on()
    if set(body) - JOIN_FIELDS:
        raise HTTPException(422, "Join one date with request_id, opening_id, date and rider_id only.")
    te = lo._te()
    request_id = te.request_id_of(body.get("request_id"))
    opening_id = te._id(body.get("opening_id"), "opening_id")
    rider_id = te._id(body.get("rider_id"), "rider_id")
    day = lo._date(body.get("date"), "date")
    await requests._asker(db, user, rider_id)
    key = {"barn_id": resolve_barn_id(user), "request_id": request_id if promotion is None else promotion.receipt_id}
    body_hash = te._digest(["group_join", user.get("id"), body])
    replay = await _receipt(db, key, body_hash) if promotion is None else None
    if replay is not None:
        return await _replay_receipt(db, user, rider_id, key, body_hash, required=True)
    try:
        opening, _trainer = await _group(db, user, opening_id)
        starts_on = _listed(opening, rider_id, automatic=promotion is not None)
        now = lo._now()
        start, _, zone = await _slot(db, opening, day, now, joining=True)
        if starts_on and starts_on > now.astimezone(zone).date().isoformat():
            raise _changed("group_not_started", f"You can join this group from {starts_on}.")
        await _indexes(db)
        fields = {"rider_id": rider_id, "trainer_id": opening["trainer_user_id"], "start_time": start.isoformat(),
                  "duration_min": opening["duration_min"]}

        async def before(session, doc):
            _on()
            replayed = await _receipt(db, key, body_hash, session=session) if promotion is None else None
            if replayed is not None:
                await _family_authority(db, user, rider_id, session)
                return replayed
            # This write meets both other joins and change_opening's existing write on the same document.
            bumped = await db[lo.OPENINGS].update_one({"id": opening_id, "barn_id": key["barn_id"]},
                                                     {"$inc": {"group_join_revision": 1}}, session=session)
            if bumped.matched_count != 1:
                raise _changed("opening_changed", "This opening changed. Review it again.")
            current = await lo._opening(db, user, opening_id, session=session)
            if (current["version"] != opening["version"] or current.get("group") is not True
                    or current.get("status") != "active"):
                raise _changed("opening_changed", "This opening changed. Review it again.")
            current_start, _, current_zone = await _slot(_SessionDB(db, session), current, day, lo._now(), joining=True)
            if (current_start.isoformat(), current["duration_min"], current["trainer_user_id"]) != (fields["start_time"], fields["duration_min"], fields["trainer_id"]):
                raise _changed("opening_changed", "This opening changed. Review it again.")
            eligible_from = _listed(current, rider_id, automatic=promotion is not None)
            if eligible_from and eligible_from > lo._now().astimezone(current_zone).date().isoformat():
                raise _changed("group_not_started", f"You can join this group from {eligible_from}.")
            capacity = lo._int(current.get("capacity"), "capacity", 2, lo.GROUP_CAPACITY_MAX)
            occupied = await db.lessons.count_documents({"barn_id": key["barn_id"], "group_opening_id": opening_id,
                                                        "group_date": day, **ACTIVE}, session=session)
            if occupied >= capacity:
                raise _changed("group_full", "This group date is full.")
            if promotion is None:
                await lesson_group_promotion.respect_queue(db, current, day, current_start, session)
            else:
                await promotion.claim(db, user, rider_id, current, day, current_start, doc, session)
            await _authority(db, user, current, rider_id, doc, session)
            doc.update({"group_opening_id": opening_id, "group_date": day})
            return None

        async def also(session, doc):
            from core import lesson_group_waitlist
            await lesson_group_waitlist.settle_booked(db, user, doc, session=session, request=request,
                expected_entry_id=promotion.entry["id"] if promotion is not None else None)
            result = {"lesson_id": doc["id"], "opening_id": opening_id, "date": day, "rider_id": rider_id,
                      "start_time": doc["start_time"], "duration_min": doc["duration_min"], "trainer_name": doc.get("trainer_name")}
            await db[RECEIPTS].insert_one({**key, "body_hash": body_hash, "actor_user_id": user["id"], "lesson_id": doc["id"], "result": result}, session=session)
            entry = audit.build_entry(action="lesson_group.joined", user=user, request=request, resource_type="lesson",
                                      resource_id=doc["id"], outcome="success", status_code=200,
                                      metadata={"opening_id": opening_id, "date": day, "rider_id": rider_id, "lesson_id": doc["id"]})
            await db.audit_log.insert_one(entry, session=session)
            if promotion is not None:
                promotion.check_enabled_and_cutoff(start, lo._now(), opening["notice_hours"])
            return result

        _, result = await lesson_booking_writer.book(operations_router, fields, request, user, also, before=before, group_join=True)
        return result
    except HTTPException:
        if promotion is not None:
            raise
        # A concurrent identical join may have committed after our first receipt read.
        # Even booking preparation can refuse before the transactional before hook.
        recovered = await _replay_receipt(db, user, rider_id, key, body_hash)
        if recovered is not None:
            return recovered
        raise



async def check_opening_edit(db, user, opening, merged, changes, today, session):
    """Protect booked future dates in the same opening transaction that a join fences."""
    if opening.get("group") is not True:
        return
    counts = {}
    async for row in db.lessons.find({"barn_id": opening["barn_id"], "group_opening_id": opening["id"],
                                      "group_date": {"$gte": today}, **ACTIVE}, {"_id": 0, "group_date": 1}, session=session):
        day = row["group_date"]
        counts[day] = counts.get(day, 0) + 1
    if not counts:
        return
    if (any(key in changes for key in lo.FIXED) or changes.get("status") == "archived"
            or any(merged["valid_from"] > day or (merged.get("valid_to") and day > merged["valid_to"]) for day in counts)):
        raise _changed("group_has_bookings", "Riders are booked on this group. Cancel those lessons before changing their time or dates.")
    if "capacity" in changes and changes["capacity"] < max(counts.values()):
        raise _changed("capacity_below_booked", "The capacity cannot be below the number already booked on a date.")


async def _trainer_available(db, user, opening, day, start, end, zone):
    """Advisory family discovery; only exact same-group lessons may share the trainer."""
    from core import schedule_fences, schedule_participant_availability as availability
    doc = {"trainer_id": opening["trainer_user_id"], "start_time": start.isoformat(), "duration_min": opening["duration_min"]}
    span = schedule_fences.window(doc["start_time"], doc["duration_min"], zone)
    checked = await availability.assess(db, user, doc, span, explain=True,
                                        lesson_filter=availability.group_lesson_rows_filter())
    state = checked["view"]["subjects"]["trainer"]["state"]
    if state != availability.CONFLICT:
        return True  # an unrecorded time/day warns at booking, as it does on the existing path
    material = checked["version_material"]
    if material.get("truncated") or material.get("elsewhere"):
        return False
    participants = availability.effective_participants(doc)
    for collection, row in material.get("rows", []):
        hits, verdict = availability._verdict(collection, row, (start, end), start.astimezone(zone).date(), participants, zone,
                                             (end - timedelta(microseconds=1)).astimezone(zone).date())
        if "trainer" not in hits:
            continue
        if verdict == availability.UNKNOWN or collection != "lessons":
            return False
        actual = await db.lessons.find_one({"id": row.get("id"), "barn_id": opening["barn_id"]}, {"_id": 0})
        if (not actual or actual.get("group_opening_id") != opening["id"] or actual.get("group_date") != day
                or availability.effective_participants(actual).get("trainer") != opening["trainer_user_id"]
                or type(actual.get("duration_min")) is not int or not 1 <= actual["duration_min"] <= 480
                or availability._row_time("lessons", actual, zone).get("window") != (start, end)):
            return False
    return True


async def _family_rider_ids(db, user):
    from core import lesson_booking_requests as requests
    from core.own_lessons import visible_riders
    riders = await visible_riders(db, user)
    return await requests.riders_they_may_ask_for(db, user, [row["id"] for row in riders])


async def family_dates(db, user, days=14):
    _on()
    days = lo._int(days, "days", 1, lo.DAYS_MAX)
    user = await current_family_actor(db, user)
    mine = await _family_rider_ids(db, user)
    if not mine:
        return {"dates": []}
    barn = resolve_barn_id(user)
    zone, now = await barn_clock.barn_zone(db, barn), lo._now()
    today, last = now.astimezone(zone).date(), (now + timedelta(days=days)).astimezone(zone).date()
    rows = await db[lo.OPENINGS].find({"barn_id": barn, "group": True, "status": "active", "eligible.rider_id": {"$in": mine},
                                      "valid_from": {"$lte": last.isoformat()},
                                      "$or": [{"valid_to": None}, {"valid_to": {"$gte": today.isoformat()}}]},
                                       {"_id": 0}).sort([("weekday", 1), ("start", 1), ("id", 1)]).to_list(501)
    if len(rows) > 500:
        raise HTTPException(503, "Too many group openings match this date range. Ask your trainer to review the published group openings.")
    dates = []
    for opening in rows:
        trainer = await lo.current_trainer(db, barn, opening["trainer_user_id"])
        if not lo._active_person(trainer):
            continue
        eligible = {rid: _listed(opening, rid) for rid in mine if any(entry.get("rider_id") == rid for entry in opening["eligible"])}
        on = max(today, date.fromisoformat(opening["valid_from"]))
        if on > last or (opening.get("valid_to") and opening["valid_to"] < today.isoformat()):
            continue
        advance = (opening["weekday"] - on.weekday()) % 7
        if advance > (last - on).days:
            continue
        on += timedelta(days=advance)
        for offset in range(0, (last - on).days + 1, 7):
            day = (on + timedelta(days=offset)).isoformat()
            if opening.get("valid_to") and day > opening["valid_to"]:
                break
            try:
                start, end, _ = await _slot(db, opening, day, now, joining=False)
            except HTTPException as refused:
                if refused.status_code in (409, 422):
                    continue
                raise
            if not await _trainer_available(db, user, opening, day, start, end, zone):
                continue
            booked = await db.lessons.find({"barn_id": barn, "group_opening_id": opening["id"], "group_date": day, **ACTIVE},
                                           {"_id": 0, "rider_id": 1, "substitute_rider_id": 1}).to_list(None)
            joined = {row.get("substitute_rider_id") or row.get("rider_id") for row in booked}
            pending = {rid: starts for rid, starts in eligible.items() if starts and starts > today.isoformat() and rid not in joined}
            entry = {"opening_id": opening["id"], "trainer_name": trainer.get("full_name"), "date": day,
                     "start_time": start.isoformat(), "duration_min": opening["duration_min"], "capacity": opening["capacity"],
                     "places_left": max(0, opening["capacity"] - len(booked)),
                     "for_rider_ids": sorted(set(eligible) - joined - set(pending)), "joined_rider_ids": sorted(set(eligible) & joined)}
            if pending:  # GL4: visible before the start date, with no premature Join offer
                entry["joining_from"] = pending
            dates.append(entry)
    # The scan above may span several trainers/weeks. Do not return a date based on a revoked
    # family relationship or an opening which was edited or archived while the scan was in flight.
    if dates:
        user = await current_family_actor(db, user)
        allowed = set(await _family_rider_ids(db, user))
        ids = {entry["opening_id"] for entry in dates}
        versions = {row["id"]: row.get("version") for row in rows if row["id"] in ids}
        current = {row["id"] async for row in db[lo.OPENINGS].find(
            {"barn_id": barn, "group": True, "status": "active", "id": {"$in": list(ids)}}, {"_id": 0, "id": 1, "version": 1})
            if row.get("version") == versions[row["id"]]}
        dates = [entry for entry in dates if entry["opening_id"] in current and allowed.issuperset(
            entry["for_rider_ids"] + entry["joined_rider_ids"] + list(entry.get("joining_from", {})))]
    _on()
    dates.sort(key=lambda entry: (entry["start_time"], entry["opening_id"]))
    return {"dates": dates}
