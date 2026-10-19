"""Atomic application only for the source-bound turnout form.

Permanent facility revision, snapshot reads and majority commit follow the
reviewed arena-admission pattern. Legacy/unbound task commands are unchanged.
No provider/notification delivery or non-database callback effects are used.
"""
from copy import deepcopy
import hashlib
import json
from uuid import uuid4
from fastapi import HTTPException
from pymongo.errors import CollectionInvalid, DuplicateKeyError, OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern
from core import audit, community_help as ch, recovery_turnout as rt
from core.tenancy import resolve_barn_id

FENCES = 'turnout_record_revisions'


async def transaction(db, barn_id, callback):
    try:
        for name in (FENCES, 'tasks', 'task_completions', 'task_events', ch.REPORTS_COLLECTION, 'notifications', 'audit_log'):
            try:
                await db.create_collection(name, check_exists=False)
            except CollectionInvalid:
                pass
            except OperationFailure as error:
                if error.code != 48: raise
        try:
            await db[FENCES].update_one({'_id': barn_id}, {'$setOnInsert': {'barn_id': barn_id, 'revision': 0}}, upsert=True)
        except DuplicateKeyError:
            pass
        async def apply(session):
            changed = await db[FENCES].update_one({'_id': barn_id}, {'$inc': {'revision': 1}}, session=session)
            if changed.matched_count != 1:
                raise HTTPException(503, 'Turnout revision unavailable; check the original action receipt before retrying.')
            return await callback(session)
        async with await db.client.start_session() as session:
            return await session.with_transaction(apply, read_concern=ReadConcern('snapshot'), write_concern=WriteConcern('majority'), max_commit_time_ms=10000)
    except PyMongoError:
        raise HTTPException(503, {'code': 'turnout_record_unknown', 'message': 'The original turnout outcome needs confirmation. Check its exact saved receipt before retrying.'}) from None


async def record(engine, task_id, body, user, tenant_id):
    db, barn_id = engine.db, resolve_barn_id(user)
    if tenant_id != 'default': raise HTTPException(409, 'Turnout context unavailable')
    # This existing movement form never offered media capture. Those remain
    # on the existing task-evidence surface, without inventing file effects.
    if body.media_ids or body.evidence_attachments or body.payload_actual.get('media_ids'):
        raise HTTPException(422, 'Use the existing task evidence surface for attachments; this movement form records outcomes and notes.')
    await rt.current_task(db, user, task_id)
    completion = engine._build_completion_doc(task_id, body, user, tenant_id, barn_id)
    command_hash = hashlib.sha256(json.dumps(body.model_dump(), sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    completion.update(turnout_record_version=rt.SOURCE_VERSION, turnout_source_version=body.turnout_source_version, turnout_command_hash=command_hash)
    event_id, timestamp = str(uuid4()), completion['server_received_at']
    completion['turnout_event_id'] = event_id
    pending = [] if body.client_completion_id.startswith(ch.COMMUNITY_COMPLETION_PREFIX) else await db[ch.REPORTS_COLLECTION].find({'barn_id': barn_id, 'task_id': task_id, 'status': ch.REPORT_PENDING}, {'_id': 0}).to_list(length=None)
    # Dependent inbox/audit identities are also fixed before retry callbacks.
    reports = {}
    for report in pending:
        entry = audit.build_entry(action='community_help.report.superseded', user=user, barn_id=barn_id, resource_type='community_help_report', resource_id=report['id'], metadata={'task_id': task_id, 'completion_id': completion['id'], 'reported_by_user_id': report.get('reported_by_user_id'), 'outcome': report.get('outcome'), 'actual_outcome': body.outcome})
        entry['ts'] = timestamp
        reports[report['id']] = {'source': deepcopy(report), 'notice_id': str(uuid4()), 'audit': entry}

    async def apply(session):
        task = await rt.current_task(db, user, task_id, session=session)
        active = await rt.active_receipts(db, task, session=session)
        existing = await db.task_completions.find_one({'task_id': task_id, 'tenant_id': tenant_id, 'barn_id': barn_id, 'client_completion_id': body.client_completion_id}, {'_id': 0}, session=session)
        if existing:
            if existing.get('turnout_command_hash') != command_hash or not await rt.confirmed(db, task, active, body.client_completion_id, session=session):
                raise HTTPException(409, 'The original turnout record needs review; its complete application is not confirmed.')
            return {'task': task, 'completion': existing, 'deduped': True}
        if active or task.get('status') in {'completed', 'skipped', 'cancelled'} or rt.source_version(task) != body.turnout_source_version:
            raise HTTPException(409, 'The turnout source or outcome changed. Review the current task before recording more work.')
        current_reports = [] if not reports and body.client_completion_id.startswith(ch.COMMUNITY_COMPLETION_PREFIX) else await db[ch.REPORTS_COLLECTION].find({'barn_id': barn_id, 'task_id': task_id, 'status': ch.REPORT_PENDING}, {'_id': 0}, session=session).to_list(length=None)
        for report in current_reports:
            if report['id'] not in reports or reports[report['id']]['source'] != report:
                raise HTTPException(409, 'The pending care reports changed. Review the current task before recording work.')
        saved = deepcopy(completion)
        await db.task_completions.insert_one(saved, session=session)
        new_status = engine._outcome_to_status(body.outcome)
        condition = {'id': task_id, 'tenant_id': tenant_id, 'barn_id': barn_id, **{key: task.get(key) for key in (*rt.SOURCE_FIELDS, 'status')}}
        update = {'$set': {'status': new_status, 'updated_at': timestamp, 'client_completion_id': body.client_completion_id}}
        if current_reports: update['$unset'] = {'community_review_state': '', 'community_report_id': ''}
        changed = await db.tasks.update_one(condition, update, session=session)
        if changed.matched_count != 1:
            raise HTTPException(409, 'The turnout source changed before application. Keep the original input for review.')
        superseded = []
        for report in current_reports:
            await db[ch.REPORTS_COLLECTION].update_one({'id': report['id'], 'barn_id': barn_id, 'status': ch.REPORT_PENDING}, {'$set': {'status': ch.REPORT_SUPERSEDED, 'superseded_at': timestamp, 'superseded_by_user_id': user['id'], 'superseded_by_name': ch._name(user), 'completion_id': completion['id'], 'updated_at': timestamp}}, session=session)
            if report.get('reported_by_user_id'):
                await db.notifications.insert_one({'id': reports[report['id']]['notice_id'], 'user_id': report['reported_by_user_id'], 'event_id': report['id'], 'event_type': 'community_help.report_superseded', 'category': 'community_help', 'title': f"Recorded by staff: {report.get('task_title')}", 'summary': f"{ch._name(user)} recorded this as {body.outcome} before your report was reviewed; your report is closed", 'task_id': task_id, 'subject_horse_ids': list(report.get('linked_horse_ids') or []), 'occurred_at': timestamp, 'read_at': None, 'created_at': timestamp}, session=session)
            await db.audit_log.insert_one(deepcopy(reports[report['id']]['audit']), session=session)
            superseded.append(report['id'])
        snapshot = {'title': task.get('title'), 'priority': task.get('priority'), 'scheduled_at': task.get('scheduled_at'), 'payload': task.get('payload'), 'outcome': body.outcome, 'completion_id': completion['id'], 'notes': body.notes, 'media_ids': [], 'evidence_attachment_count': 0}
        if superseded: snapshot['community_reports_superseded'] = superseded
        await db.task_events.insert_one({'id': event_id, 'tenant_id': tenant_id, 'barn_id': barn_id, 'event_type': 'task.skipped' if new_status == 'skipped' else 'task.completed', 'task_id': task_id, 'category': task['category'], 'actor_user_id': user['id'], 'subject_horse_ids': list(task.get('linked_horse_ids') or []), 'location_id': task.get('linked_location_id'), 'occurred_at': timestamp, 'payload_snapshot': snapshot}, session=session)
        recorded_task = {**task, 'status': new_status, 'updated_at': timestamp, 'client_completion_id': body.client_completion_id}
        if current_reports:
            recorded_task.pop('community_review_state', None)
            recorded_task.pop('community_report_id', None)
        return {'task': recorded_task, 'completion': deepcopy(completion), 'deduped': False}
    return await transaction(db, barn_id, apply)
