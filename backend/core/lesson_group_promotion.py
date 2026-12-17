"""Fill one cancelled group seat using the earliest waiting rider who can still join."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from fastapi import HTTPException

from core import billing_responsibility, lesson_group_bookings as groups, lesson_group_waitlist as waitlist
from core import lesson_group_vacancies as vacancies, lesson_notices, lesson_openings as lo
from core.active_barn import strict_membership_reads
from core.lesson_booking_requests import GUARDIAN_ACTS
from core.minor_safety import PUBLIC_CODE_STUDENT_WORKFLOW_BLOCKED


PROGRESS = "lesson_group_promotion_progress"
BATCH_SIZE = 12


class Ineligible(Exception):
    """The waitlisted rider definitively cannot take this vacancy."""


class _QueueChanged(Exception):
    """Another writer settled this vacancy/entry, or the cutoff passed during admission."""


def _start(vacancy):
    try:
        start = datetime.fromisoformat(vacancy["start_time"])
        if start.utcoffset() is None:
            raise ValueError()
        return start
    except (KeyError, TypeError, ValueError):
        raise waitlist._unavailable() from None


def _work(db, capacity_increase):
    return db[vacancies.CAPACITY_WORK] if capacity_increase else db.lessons


def _pending(barn, opening, day, capacity_increase=False):
    query = {"barn_id": barn, "group_opening_id": opening, "group_date": day, vacancies.PENDING: True}
    if not capacity_increase:
        query.update({"cancelled": True, "status": "cancelled", "deleted_at": {"$exists": False}})
    return query


def _progress_key(vacancy, capacity_increase):
    source = "capacity" if capacity_increase else "cancellation"
    return {"barn_id": vacancy["barn_id"], "vacancy_id": f"{source}:{vacancy['id']}"}


def _waiting(barn, opening, day):
    return {"barn_id": barn, "opening_id": opening, "date": day, "status": waitlist.WAITING}


async def _head(db, vacancy, capacity_increase, session):
    barn, opening, day = vacancy["barn_id"], vacancy["group_opening_id"], vacancy["group_date"]
    query = _waiting(barn, opening, day)
    key = _progress_key(vacancy, capacity_increase)
    progress = await db[PROGRESS].find_one(key, {"after_sequence": 1}, session=session)
    if progress is not None:
        if type(progress.get("after_sequence")) is not int or progress["after_sequence"] < 1:
            raise waitlist._unavailable()
        query["sequence"] = {"$gt": progress["after_sequence"]}
    entry = await db[waitlist.ENTRIES].find_one(query, sort=[("sequence", 1)], session=session)
    if entry is not None and (type(entry.get("sequence")) is not int or entry["sequence"] < 1
            or not all(isinstance(entry.get(k), str) and entry[k] for k in ("id", "rider_id", "enrolled_by_user_id"))):
        raise waitlist._unavailable()
    return entry


async def respect_queue(db, opening, day, start, session):
    """An ordinary family join must leave a released, queued seat to the admission worker."""
    if not vacancies.available() or start - lo._now() <= vacancies.CUTOFF:
        return
    barn, opening_id = opening["barn_id"], opening["id"]
    waiting = await db[waitlist.ENTRIES].find_one(_waiting(barn, opening_id, day), {"_id": 1}, session=session)
    if waiting is None:
        return
    if (await db.lessons.find_one(_pending(barn, opening_id, day), {"_id": 1}, session=session)
            or await db[vacancies.CAPACITY_WORK].find_one(_pending(barn, opening_id, day, True), {"_id": 1}, session=session)):
        raise groups._changed("group_waitlist_pending", "This place is being offered to the waitlist.")


@dataclass(frozen=True)
class _Admission:
    vacancy: dict
    entry: dict
    capacity_increase: bool
    opening_version: int

    @property
    def receipt_id(self):
        return "auto:" + lo._te()._digest([_progress_key(self.vacancy, self.capacity_increase), self.entry["id"]])

    def check_enabled_and_cutoff(self, start, now, notice_hours):
        if not vacancies.available():
            raise waitlist._unavailable()
        if start - now <= vacancies.CUTOFF:
            raise _QueueChanged()
        if start - now < timedelta(hours=notice_hours):
            raise _QueueChanged()

    async def claim(self, db, user, rider_id, opening, day, start, doc, session):
        """Consume exactly one cancelled seat in the transaction that inserts its replacement."""
        self.check_enabled_and_cutoff(start, lo._now(), opening["notice_hours"])
        if start != _start(self.vacancy):
            raise groups._changed("opening_changed", "The group lesson time changed.")
        barn, opening_id = opening["barn_id"], opening["id"]
        head = await _head(db, self.vacancy, self.capacity_increase, session)
        if (head is None or head["id"] != self.entry["id"] or head["rider_id"] != rider_id
                or head["enrolled_by_user_id"] != user["id"]):
            raise _QueueChanged()
        pending = {**_pending(barn, opening_id, day, self.capacity_increase), "id": self.vacancy["id"],
                   "start_time": self.vacancy["start_time"]}
        update = {"$unset": {vacancies.PENDING: ""}}
        if self.capacity_increase:
            remaining = self.vacancy["remaining"]
            pending["remaining"] = remaining
            update = {"$inc": {"remaining": -1}}
            if remaining == 1:
                update["$unset"] = {vacancies.PENDING: ""}
        updated = await _work(db, self.capacity_increase).update_one(pending, update, session=session)
        if updated.matched_count != 1:
            raise _QueueChanged()
        doc["group_waitlist_entry_id"] = self.entry["id"]
        # The worker initiates the booking. An eligible family member must receive
        # their notice in this transaction. The normal outbox completes the audience.
        owed = lesson_notices.entry("booked", doc["id"], None)
        recipient = await lesson_notices.notify_waitlisted_family(groups._SessionDB(db, session), doc, owed)
        if recipient is None:
            raise Ineligible()
        # The eligible login may differ from the enroller whose authority the join fences.
        await groups._fence_source(db, "users", {"id": recipient}, session, set())
        doc["notice_outbox"] = [owed]

    async def skip(self, db):
        """Advance only this vacancy. Preserve the family's standing for a different cancellation."""
        async def advance(session):
            if not vacancies.available():
                raise waitlist._unavailable()
            row = self.vacancy
            pending = {**_pending(row["barn_id"], row["group_opening_id"], row["group_date"], self.capacity_increase), "id": row["id"]}
            if not await _work(db, self.capacity_increase).find_one(pending, {"_id": 1}, session=session):
                return
            opening = await waitlist._fence_opening(db, row, row["group_opening_id"], session)
            if opening.get("version") != self.opening_version:
                return
            head = await _head(db, row, self.capacity_increase, session)
            if head is not None and head["id"] == self.entry["id"]:
                # Bounded private evidence: one cursor and last outcome per vacancy. No refusal reason or family detail.
                key = _progress_key(row, self.capacity_increase)
                await db[PROGRESS].update_one(key, {"$set": {"after_sequence": head["sequence"],
                    "last_entry_id": head["id"], "outcome": "rider_refused", "attempted_at": lo._now().isoformat()}},
                    upsert=True, session=session)

        await waitlist._transaction(db, advance)


async def _next(db, key, capacity_increase):
    """Select by persisted enrollment order. Close an exhausted or full vacancy under the opening fence."""
    async def select(session):
        if not vacancies.available():
            raise waitlist._unavailable()
        work = _work(db, capacity_increase)
        vacancy = await work.find_one({**key, vacancies.PENDING: True}, session=session)
        if vacancy is None:
            return None
        barn, opening_id, day = vacancy["barn_id"], vacancy.get("group_opening_id"), vacancy.get("group_date")
        if not vacancies.is_group(vacancy):
            raise waitlist._unavailable()
        if capacity_increase:
            if type(vacancy.get("remaining")) is not int or vacancy["remaining"] < 1:
                raise waitlist._unavailable()
        elif vacancy.get("cancelled") is not True or vacancy.get("status") != "cancelled" or "deleted_at" in vacancy:
            raise waitlist._unavailable()
        start, now = _start(vacancy), lo._now()
        if start - now > vacancies.CUTOFF:
            opening = await waitlist._fence_opening(db, {"barn_id": barn}, opening_id, session)
            if opening.get("group") is not True or opening.get("status") != "active":
                raise waitlist._unavailable()
            scope = {"barn_id": barn, "group_opening_id": opening_id, "group_date": day}
            occupied = await db.lessons.count_documents({**scope, **groups.ACTIVE}, session=session)
            capacity = lo._int(opening.get("capacity"), "capacity", 2, lo.GROUP_CAPACITY_MAX)
            if occupied > capacity:
                raise waitlist._unavailable()
            notice = lo._int(opening.get("notice_hours"), "notice_hours", 0, 24 * 30)
            if occupied < capacity and start - now >= timedelta(hours=notice):
                entry = await _head(db, vacancy, capacity_increase, session)
                if entry is not None:
                    # A facility-wide refusal must not be recorded as a series of individual skips.
                    store = groups._SessionDB(db, session)
                    trainer = await lo.current_trainer(store, barn, opening["trainer_user_id"])
                    if not lo._active_person(trainer):
                        raise waitlist._unavailable()
                    slot, _, _ = await groups._slot(store, opening, day, now, joining=True)
                    if slot != start:
                        raise waitlist._unavailable()
                    return _Admission(vacancy, entry, capacity_increase, opening["version"])
        update = {"$unset": {vacancies.PENDING: ""}}
        if capacity_increase:
            update["$set"] = {"remaining": 0}
        await work.update_one({**key, vacancies.PENDING: True}, update, session=session)
        return None

    return await waitlist._transaction(db, select)


def _rider_refused(error):
    """Only a definite rider-specific refusal permits passing over a family for this vacancy."""
    # A canonical family projection hides underlying authority errors behind "Rider not found".
    # A wrapped refusal could be a facility-wide failure and cannot advance this family's cursor.
    if error.__context__ is not None:
        return False
    detail = error.detail
    if isinstance(detail, dict):
        return error.status_code == 409 and detail.get("code") in {
            "rider_busy", "group_not_started", PUBLIC_CODE_STUDENT_WORKFLOW_BLOCKED}
    if not isinstance(detail, str):
        return False
    return (error.status_code, detail) in {
        (404, "Rider not found"), (403, GUARDIAN_ACTS), (403, "Your lesson workspace is unavailable in this context"),
        (403, "Staff book lessons directly; requests come from riders and their families."),
        (409, "Safety Stop blocks lesson/training participation"),
    }


async def fill_vacancy(db, cancelled_lesson, *, operations_router, capacity_increase=False):
    """True means filled, expired, full or exhausted. An unconfirmed admission stays pending for retry."""
    if not vacancies.available():
        return False
    key = {field: cancelled_lesson.get(field) for field in ("barn_id", "id")}
    if not all(isinstance(value, str) and value for value in key.values()):
        return False
    await db[PROGRESS].create_index([("barn_id", 1), ("vacancy_id", 1)], unique=True, name="lesson_group_promotion_cursor")
    for _ in range(BATCH_SIZE):
        admission = await _next(db, key, capacity_increase)
        if admission is None:
            return True
        entry = admission.entry
        try:
            with strict_membership_reads():
                actor = await billing_responsibility.member_in_context(db, key, entry["enrolled_by_user_id"])
        except HTTPException as error:
            if error.status_code != 409 or error.detail != "The account is unavailable in this facility":
                raise
            await admission.skip(db)
            continue
        try:
            # The automatic join receives its own private receipt identity from the cancelled vacancy.
            body = {"opening_id": entry["opening_id"], "date": entry["date"], "rider_id": entry["rider_id"],
                    "request_id": entry["id"]}
            with strict_membership_reads():
                await groups.join(db, actor, body, operations_router=operations_router, promotion=admission)
            if not capacity_increase or admission.vacancy["remaining"] == 1:
                return True
        except _QueueChanged:
            continue
        except Ineligible:
            await admission.skip(db)
        except HTTPException as error:
            if _rider_refused(error):
                await admission.skip(db)
            elif isinstance(error.detail, dict) and error.detail.get("code") == "group_full":
                continue  # recheck capacity and settle the marker in one snapshot
            else:
                raise
    return False  # The next bounded sweep resumes at the durable cursor.
