"""Atomic arena writers share a facility revision fence, without a leased lock.

The fence and current reservations are read/written in one Mongo transaction.
Callbacks contain database effects only; retries cannot send notices/providers.
"""
import logging
from copy import deepcopy

from fastapi import HTTPException
from pymongo.errors import CollectionInvalid, DuplicateKeyError, OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core.editor_commands import version

FENCES = 'arena_admission_revisions'
BLOCKS = 'arena_schedule_blocks'


async def transaction(db, barn_id, callback):
    try:
        # Empty namespaces and the permanent fence identity are bookkeeping.
        # No reservation, request state or receipt is written outside apply.
        for name in (FENCES, BLOCKS, 'service_requests'):
            try:
                await db.create_collection(name, check_exists=False)
            except CollectionInvalid:
                pass
            except OperationFailure as error:
                if error.code != 48:
                    raise
        try:
            await db[FENCES].update_one({'_id': barn_id}, {'$setOnInsert': {'barn_id': barn_id, 'revision': 0}}, upsert=True)
        except DuplicateKeyError:
            # A concurrent first admission created the same permanent identity.
            pass
        # FF-19-R005: the bookings-by-lesson index is built here, before the transaction, never inside it:
        # an index build waits for a transaction holding the collection, and that transaction would be waiting on it.
        from core import arena_requests
        if arena_requests.enabled():
            try:
                await arena_requests.ensure_indexes(db)
            except PyMongoError:
                # The index only speeds up lesson views; a failed build never blocks a booking (retried next time).
                logging.getLogger(__name__).warning("arena lesson index not built yet; retried on the next admission")

        async def apply(session):
            touched = await db[FENCES].update_one({'_id': barn_id}, {'$inc': {'revision': 1}}, session=session)
            if touched.matched_count != 1:
                raise HTTPException(503, 'Arena admission revision is unavailable; review the current schedule before retrying.')
            return await callback(session)

        async with await db.client.start_session() as session:
            return await session.with_transaction(apply, read_concern=ReadConcern('snapshot'),
                write_concern=WriteConcern('majority'), max_commit_time_ms=10000)
    except PyMongoError:
        raise HTTPException(503, {'code': 'arena_admission_unavailable',
            'message': 'Reservation outcome needs confirmation. Review the current schedule and the same action receipt before starting another reservation.'}) from None


def admission_query(barn_id, day, *, exclude_record_id=None, source_request_id=None):
    """The current reservations an admission on this day is compared with."""
    query = {'barn_id': barn_id, 'archived_at': {'$exists': False}, 'data.date': day}
    if barn_id == 'primary':
        # The existing startup backfill assigns all null/missing arena barn
        # IDs to primary. Count them before/during that identity-only stamp,
        # so a rolling worker cannot temporarily hide existing occupancy.
        query.pop('barn_id')
        query['$or'] = [{'barn_id': barn_id}, {'barn_id': None}]
    if exclude_record_id is not None:
        query['id'] = {'$ne': exclude_record_id}
    if source_request_id is not None:
        query['data.source_request_id'] = {'$ne': source_request_id}
    return query


def refusal_text(conflict):
    """What the person reads. It says what is true and tells nobody to change times, because a row on the board can't.
    It never names the other block: this text reaches people who see that block only as Unavailable."""
    reason, capacity = conflict.get('reason'), conflict.get('capacity') or {}
    overlaps = conflict.get('overlaps') or []
    if reason == 'times_unknown':
        if any(row.get('times_unknown') for row in overlaps):
            return "Another block in this arena that day has no usable times, so this one can't be checked."
        return "This block's start or end time is missing or out of order."
    if reason == 'capacity_not_configured':
        return 'This overlaps another block, and this arena has no usable limit for sharing.'
    if capacity.get('peak_count', 0) > capacity.get('limit', float('inf')):
        return f"This goes over this arena's limit of {capacity['limit']}."
    unchecked = "this arena's limit can't be checked because a count or a time is missing."
    if capacity.get('unknown_count'):
        return f'This overlaps another block, and {unchecked}' if overlaps else unchecked[0].upper() + unchecked[1:]
    return 'This overlaps another block in this arena.' if overlaps else "This goes over this arena's limit."


def refused(conflict):
    return HTTPException(409, {'code': 'calendar_conflict_review_required', 'message': refusal_text(conflict), **conflict})


async def classify(db, barn_id, data, session, *, exclude_record_id=None, source_request_id=None, previous=None):
    from routes.backlog import _classify_arena_conflicts
    query = admission_query(barn_id, data.get('date'), exclude_record_id=exclude_record_id,
                            source_request_id=source_request_id)
    rows = await db[BLOCKS].find(query, {'_id': 0}, session=session).to_list(10001)
    if len(rows) > 10000:
        raise HTTPException(409, 'Arena inventory requires a bounded review before admission')
    from core import arena_requests, arena_resources
    if arena_requests.enabled():
        data = await arena_requests.link_lesson(db, barn_id, data, session, previous=previous)  # FF-19-R005
    else:
        data = arena_requests.strip_derived(data)  # the lesson start is never the client's, even with the switch off
    if arena_resources.enabled():
        # FF-19-R001/R007: the arena's record sets mode and limit for this
        # booking and the rows it is compared with; local times must exist.
        data = await arena_resources.check_local_times(db, barn_id, data)
        data = await arena_resources.apply_resource(db, barn_id, data, session)
        rows = arena_resources.with_resource_limit(rows, data)
    conflict = _classify_arena_conflicts(data, rows, exclude_record_id=exclude_record_id)
    if conflict['requires_review']:
        raise refused(conflict)
    return {**data, 'conflict_state': conflict['state'], 'conflict_details': conflict}


async def create(db, doc):
    # The caller generates this domain identity once, before a retrying callback.
    async def apply(session):
        saved = deepcopy(doc)
        saved['data'] = await classify(db, doc['barn_id'], saved['data'], session)
        await db[BLOCKS].insert_one(saved, session=session)
        return {key: value for key, value in saved.items() if key != '_id'}
    return await transaction(db, doc['barn_id'], apply)


async def update(db, current, fields):
    barn_id = current['barn_id']
    async def apply(session):
        key = {'id': current['id'], 'barn_id': barn_id}
        latest = await db[BLOCKS].find_one(key, {'_id': 0}, session=session)
        if not latest or latest.get('archived_at') or version(latest) != version(current):
            from core import arena_requests
            if latest and arena_requests.enabled():
                # FF-19-R010: say what changed, and show the current booking.
                raise HTTPException(409, {'code': 'reservation_changed',
                    'message': 'The reservation changed. Review the current record before acting.',
                    'changed_fields': arena_requests.changed_fields(current, latest),
                    'current': {**latest, 'record_version': version(latest)}})
            raise HTTPException(409, 'The reservation changed. Review the current record before acting.')
        saved = deepcopy(fields)
        if 'data' in saved:
            saved['data'] = await classify(db, barn_id, saved['data'], session, exclude_record_id=current['id'],
                                           previous=latest.get('data') or {})
        expected = {**key, **latest}
        for field in saved:
            if field not in latest:
                expected[field] = {'$exists': False}
        changed = await db[BLOCKS].update_one(expected, {'$set': saved}, session=session)
        if changed.matched_count != 1:
            raise HTTPException(409, 'The reservation changed. Review the current record before acting.')
        return {**latest, **saved}
    return await transaction(db, barn_id, apply)


async def approve_request(db, current, fields, projection):
    barn_id = current['barn_id']
    async def apply(session):
        key = {'id': current['id'], 'barn_id': barn_id}
        latest = await db.service_requests.find_one(key, {'_id': 0}, session=session)
        if not latest or latest.get('status') != 'pending' or version(latest) != version(current):
            raise HTTPException(409, 'The arena request changed before approval')
        block = deepcopy(projection['block'])
        block['data'] = await classify(db, barn_id, block['data'], session)
        saved_projection = {'state': 'complete', 'block': block}
        changed = await db.service_requests.update_one({**key, 'status': 'pending'},
            {'$set': {**fields, 'arena_projection': saved_projection}}, session=session)
        if changed.matched_count != 1:
            raise HTTPException(409, 'The arena request changed before approval')
        await db[BLOCKS].insert_one(block, session=session)
        return 'approved'
    return await transaction(db, barn_id, apply)


async def repair_request(db, row):
    barn_id = row['barn_id']
    async def apply(session):
        key = {'id': row['id'], 'barn_id': barn_id}
        latest = await db.service_requests.find_one(key, session=session)
        if not latest:
            return None
        projection = latest.get('arena_projection') or {}
        if projection.get('state') == 'review_required':
            return 'reservation_review_required'
        existing = await db[BLOCKS].find_one({'barn_id': barn_id, 'data.source_request_id': row['id']}, session=session)
        if existing:
            return 'approved'  # existing history is not a newly admitted reservation
        if latest.get('status') != 'approved' or projection.get('state') != 'pending':
            return None
        block = deepcopy(projection['block'])
        try:
            block['data'] = await classify(db, barn_id, block['data'], session)
        except HTTPException as error:
            if error.status_code != 409:
                raise
            await db.service_requests.update_one({**key, 'arena_projection.state': 'pending',
                'recovery_decision': latest.get('recovery_decision')}, {'$set': {'status': 'pending',
                'arena_projection.state': 'review_required', 'last_approval_outcome': 'reservation_review_required'}}, session=session)
            return 'reservation_review_required'
        await db[BLOCKS].update_one({'_id': block['_id']}, {'$setOnInsert': block}, upsert=True, session=session)
        await db.service_requests.update_one({**key, 'arena_projection.state': 'pending'},
            {'$set': {'arena_projection.state': 'complete'}}, session=session)
        return 'approved'
    return await transaction(db, barn_id, apply)
