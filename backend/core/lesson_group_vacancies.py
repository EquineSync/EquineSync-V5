"""Durable work for group places released by a cancellation or capacity increase."""
import asyncio
import logging
from contextvars import Context
from datetime import date, datetime, time, timedelta, timezone

from core import barn_clock, lesson_notices, lesson_openings

logger = logging.getLogger(__name__)
CUTOFF = timedelta(hours=2)
PENDING = "group_waitlist_promotion_pending"
LAST_TRY = "group_waitlist_promotion_last_try"
CAPACITY_WORK = "lesson_group_capacity_vacancies"


def available():
    return lesson_openings._group_on() and lesson_notices.on()


def is_group(row):
    if not isinstance(row.get("group_opening_id"), str) or not row["group_opening_id"]:
        return False
    try:
        return date.fromisoformat(row["group_date"]).isoformat() == row["group_date"]
    except (KeyError, ValueError, TypeError):
        return False


def mark(row):
    """Add this to the cancellation update. Only a new, enabled group vacancy creates work."""
    if row.get("completed") or row.get("cancelled") or row.get("status") in ("completed", "cancelled") or row.get("deleted_at"):
        return {}
    return {PENDING: True} if is_group(row) and available() else {}


async def fence_existing(db, row, session):
    """An orphaned lesson can still be cancelled or stopped even if its opening is gone."""
    result = await db[lesson_openings.OPENINGS].update_one(
        {"barn_id": row["barn_id"], "id": row["group_opening_id"], "group": True},
        {"$inc": {"group_join_revision": 1}}, session=session)
    return result.matched_count == 1


async def prepare_capacity_work(db):
    # Create the collection and its lookup index before opening the edit transaction.
    await db[CAPACITY_WORK].create_index(
        [("barn_id", 1), ("group_opening_id", 1), ("group_date", 1)], name="group_capacity_occurrence")


async def record_increase(db, opening, extra, today, request_id, session):
    """Only dates with existing waitlists need a job. The opening edit serializes against enrollment."""
    from core import lesson_group_bookings as groups, lesson_group_waitlist as waitlist
    from core.tenancy import find_barn_doc
    barn, opening_id = opening["barn_id"], opening["id"]
    queue = {"barn_id": barn, "opening_id": opening_id, "status": waitlist.WAITING, "date": {"$gte": today}}
    dates = db[waitlist.ENTRIES].aggregate([{"$match": queue}, {"$group": {"_id": "$date"}}], session=session)
    settings = await find_barn_doc(groups._SessionDB(db, session), barn, {"timezone": 1})
    zone = barn_clock.zone_for((settings or {}).get("timezone"))
    local_time = time.fromisoformat(lesson_openings._start(opening["start"]))
    async for item in dates:
        day = item["_id"]
        start = datetime.combine(date.fromisoformat(day), local_time, zone).astimezone(timezone.utc)
        if start - lesson_openings._now() <= CUTOFF:
            continue
        work_id = "capacity:" + lesson_openings._te()._digest([barn, opening_id, day, request_id])
        await db[CAPACITY_WORK].insert_one({"_id": work_id, "id": work_id, "barn_id": barn,
            "group_opening_id": opening_id, "group_date": day, "start_time": start.isoformat(), PENDING: True,
            "remaining": extra, "edit_request_id": request_id}, session=session)


async def transaction(db, apply):
    from fastapi import HTTPException
    from pymongo.errors import PyMongoError
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern

    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                                 write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except PyMongoError:
        raise HTTPException(503, "Cancellation could not be confirmed. Refresh the lesson before trying again.") from None


async def reconcile_safely(db, lesson, operations_router, *, capacity_increase=False):
    """The cancellation already committed. A failed booking leaves its marker for the worker."""
    if operations_router is None or not is_group(lesson) or not available():
        return False
    from core import lesson_group_promotion
    collection = db[CAPACITY_WORK] if capacity_increase else db.lessons
    key = {"barn_id": lesson["barn_id"], "id": lesson["id"], PENDING: True}
    try:
        pending = await collection.find_one(key, {"_id": 0})
        if not pending:
            return True
        # This system booking must not inherit the cancelling user's editor command or request context.
        options = {"capacity_increase": True} if capacity_increase else {}
        result = await asyncio.create_task(
            lesson_group_promotion.fill_vacancy(db, pending, operations_router=operations_router, **options), context=Context())
        if result:
            return True
    except Exception:
        logger.exception("Automatic group booking failed for vacancy %s", lesson.get("id"))
    # Put a temporarily blocked vacancy behind its peers on the next bounded sweep.
    try:
        await collection.update_one(key, {"$set": {LAST_TRY: lesson_openings._now().isoformat()}})
    except Exception:
        logger.exception("Could not record the group booking retry for vacancy %s", lesson.get("id"))
    return False


async def _drain(db, operations_router, query, *, capacity_increase, limit):
    collection = db[CAPACITY_WORK] if capacity_increase else db.lessons
    fields = {"_id": 0, "id": 1, "barn_id": 1, "group_date": 1, "group_opening_id": 1}
    rows = await collection.find({PENDING: True, **query}, fields).sort([(LAST_TRY, 1), ("id", 1)]).limit(limit).to_list(limit)
    failures = 0
    for row in rows:
        if not await reconcile_safely(db, row, operations_router, capacity_increase=capacity_increase):
            failures += 1
    return failures


async def after_increase(db, router, barn, opening_id, request_id):
    if available() and router is not None:
        try:
            await _drain(db, router, {"barn_id": barn, "group_opening_id": opening_id, "edit_request_id": request_id},
                         capacity_increase=True, limit=4)
        except Exception:
            logger.exception("Capacity bookings for opening %s will be retried", opening_id)


async def sweep(db, operations_router, *, limit=40):
    if operations_router is None or not available():
        return 0
    cancellations = await _drain(db, operations_router, {}, capacity_increase=False, limit=limit)
    return cancellations + await _drain(db, operations_router, {}, capacity_increase=True, limit=limit)


async def prepare_sweep(db):
    for collection in (db.lessons, db[CAPACITY_WORK]):
        await collection.create_index([(LAST_TRY, 1), ("id", 1)], name="lesson_pending_group_vacancies",
                                      partialFilterExpression={PENDING: True})
