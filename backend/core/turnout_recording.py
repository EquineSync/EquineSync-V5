"""Atomic application for every supported turnout completion and void writer.

Permanent facility revision, snapshot reads and majority commit follow the
reviewed arena-admission pattern. Non-turnout task commands remain unchanged.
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
        for name in (FENCES, 'tasks', 'task_completions', 'task_events', ch.REPORTS_COLLECTION, 'notifications', 'audit_log', 'task_evidence', 'turnout_void_receipts', 'turnout_completion_effects', 'registered_editor_command_receipts'):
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


def command_hash(body):
    return hashlib.sha256(json.dumps(body.model_dump(), sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def event(task, user, event_id, timestamp, kind, payload):
    return {'id': event_id, 'tenant_id': 'default', 'barn_id': task['barn_id'], 'event_type': kind,
        'task_id': task['id'], 'category': task['category'], 'actor_user_id': user['id'],
        'subject_horse_ids': list(task.get('linked_horse_ids') or []), 'location_id': task.get('linked_location_id'),
        'occurred_at': timestamp, 'payload_snapshot': {'title': task.get('title'), 'priority': task.get('priority'),
        'scheduled_at': task.get('scheduled_at'), 'payload': task.get('payload'), **payload}}


def same_command(existing, body, user):
    if existing.get('completed_by_user_id') != user['id']: return False
    if existing.get('turnout_command_hash'): return existing['turnout_command_hash'] == command_hash(body)
    # Older canonical rows have no fingerprint. Never guess past changed input.
    return (all(existing.get(key) == getattr(body, key) for key in ('outcome', 'payload_actual', 'notes', 'evidence_attachments'))
        and (not body.completed_at or existing.get('completed_at') == body.completed_at)
        and existing.get('media_ids', []) == list(dict.fromkeys([*body.media_ids, *(body.payload_actual.get('media_ids') or [])])))


def check_review(report, user):
    if not ch.is_reviewer_role(user): raise HTTPException(403, 'Trainer or Barn Manager access required')
    if report.get('reported_by_user_id') == user['id']: raise HTTPException(403, 'You cannot approve your own community report')
    if user['id'] in (report.get('recused_reviewer_ids') or []): raise HTTPException(409, 'You recused yourself from this report')
    if (report.get('appeal') or {}).get('previous_reviewer_user_id') == user['id']: raise HTTPException(409, 'An appeal requires a different reviewer')


async def record(engine, task_id, body, user, tenant_id, *, review=None):
    from core import recovery_attachments as attachments, care_editor_commands
    registered = care_editor_commands.current_command() if review else None
    db, barn_id = engine.db, resolve_barn_id(user)
    if tenant_id != 'default': raise HTTPException(409, 'Turnout context unavailable')
    source = await rt.current_task(db, user, task_id)
    expected_source = body.turnout_source_version or rt.source_version(source)
    is_review = body.client_completion_id.startswith(ch.COMMUNITY_COMPLETION_PREFIX)
    if is_review and (not review or body.client_completion_id != ch.COMMUNITY_COMPLETION_PREFIX + review['source']['id']):
        raise HTTPException(403, 'Community approval requires its authorized review action')
    if review and not is_review: raise HTTPException(409, 'Community review command does not match this task')
    completion = engine._build_completion_doc(task_id, body, user, tenant_id, barn_id)
    completion.update(turnout_record_version=rt.SOURCE_VERSION, turnout_source_version=expected_source, turnout_command_hash=command_hash(body))
    from core import care_instruction_versions_seen  # FF-09-R003 / C3: the versions in force, never compared or refused on
    completion[care_instruction_versions_seen.FIELD] = await care_instruction_versions_seen.read(db, source, barn_id)
    event_id, duplicate_event_id, timestamp = str(uuid4()), str(uuid4()), completion['server_received_at']
    completion['turnout_event_id'] = event_id
    prior = await db.task_completions.find_one({'task_id': task_id, 'tenant_id': tenant_id, 'barn_id': barn_id, 'client_completion_id': body.client_completion_id}, {'_id': 0, 'id': 1})
    from core import turnout_exceptions  # FF-09-R004: each horse's result is checked, an approved member's report
    held_ids = []
    if not prior and turnout_exceptions.enabled():  # too (it carries the member's payload_actual); a retry replays
        contact = await turnout_exceptions.check(db, barn_id, source, body)
        if contact is not None:
            completion['turnout_contact'] = contact
        held_ids = turnout_exceptions.held_horse_ids(body)
    prepared_evidence = [] if prior else await attachments.prepare_turnout_references(db, user, task_id, body.evidence_attachments)
    evidence_rows = []
    for media in completion['media_ids']:
        if media: evidence_rows.append({'id': str(uuid4()), 'evidence_type': 'media', 'media_id': media})
    for item in body.evidence_attachments:
        if isinstance(item, dict): evidence_rows.append({'id': str(uuid4()), 'evidence_type': item.get('type') or 'attachment',
            **{key: item.get(key) for key in ('document_id', 'document_url', 'label')}, 'metadata': item.get('metadata') or {}})
    for row in evidence_rows:
        row.update(tenant_id=tenant_id, barn_id=barn_id, task_id=task_id, completion_id=completion['id'], source='task_completion',
            created_at=timestamp, created_by_user_id=user['id'], linked_horse_ids=list(source.get('linked_horse_ids') or []))
    pending = [] if is_review else await db[ch.REPORTS_COLLECTION].find({'barn_id': barn_id, 'task_id': task_id, 'status': ch.REPORT_PENDING}, {'_id': 0}).to_list(length=None)
    reports = {}
    for report in pending:
        entry = audit.build_entry(action='community_help.report.superseded', user=user, barn_id=barn_id, resource_type='community_help_report', resource_id=report['id'], metadata={'task_id': task_id, 'completion_id': completion['id'], 'reported_by_user_id': report.get('reported_by_user_id'), 'outcome': report.get('outcome'), 'actual_outcome': body.outcome})
        entry['ts'] = timestamp
        reports[report['id']] = {'source': deepcopy(report), 'notice_id': str(uuid4()), 'audit': entry}
    review_notice, review_audit = str(uuid4()), None
    if review:
        check_review(review['source'], user)
        review_audit = audit.build_entry(action='community_help.report.approved', user=user, request=review.get('request'), barn_id=barn_id,
            resource_type='community_help_report', resource_id=review['source']['id'], metadata={'task_id': task_id, 'completion_id': completion['id'], 'outcome': body.outcome, 'reported_by_user_id': review['source'].get('reported_by_user_id'), 'superseded_by_staff_completion': False})
        review_audit['ts'] = timestamp

    async def apply(session):
        task = await rt.current_task(db, user, task_id, session=session)
        active = await rt.active_receipts(db, task, session=session)
        existing = await db.task_completions.find_one({'task_id': task_id, 'tenant_id': tenant_id, 'barn_id': barn_id, 'client_completion_id': body.client_completion_id}, {'_id': 0}, session=session)
        if existing:
            if not same_command(existing, body, user): raise HTTPException(409, 'Different input or actor uses this turnout command identity')
            state = await rt.receipt_state(db, task, existing, active, session=session)
            if state not in {'recorded', 'duplicate_recorded'}: raise HTTPException(409, 'The original turnout outcome needs review; its complete application is not confirmed')
            result = {'task': task, 'completion': active[0], 'deduped': True}
            if state == 'duplicate_recorded': result.update(submission_receipt=existing, duplicate_note_appended=True)
            if review:
                report = await db[ch.REPORTS_COLLECTION].find_one({'id': review['source']['id'], 'barn_id': barn_id}, {'_id': 0}, session=session)
                check_review(report or {}, user)
                if not report or report.get('status') != ch.REPORT_APPROVED or report.get('completion_id') != active[0]['id'] or report.get('reviewed_by_user_id') != user['id'] or report.get('review_note') != review.get('note'):
                    raise HTTPException(409, 'The original community approval is not confirmed')
                result['turnout_report'] = report
                await complete_registered_receipt(db, registered, user, {'ok': True, 'id': report['id'], 'status': report['status']}, session, timestamp, ('care_editor_community_review', 'approve'))
            return result
        if prior: raise HTTPException(409, 'The original turnout receipt changed before reconciliation')
        if rt.source_version(task) != expected_source or task.get('status') == 'cancelled':
            raise HTTPException(409, 'The turnout source changed. Review the original input before recording work')
        if active:
            if body.turnout_source_version is not None or review or not await rt.confirmed(db, task, active, session=session):
                raise HTTPException(409, 'The current turnout outcome needs review before another record can be accepted')
            # Preserve legacy duplicate attribution, never another active move.
            canonical = active[0]
            duplicate = {**completion, 'voided': True, 'voided_reason': 'duplicate_concurrent_completion', 'turnout_duplicate_of': canonical['id'], 'turnout_duplicate_event_id': duplicate_event_id}
            await attachments.apply_turnout_references(db, user, task_id, duplicate['id'], prepared_evidence, session, accept=False)
            await db.task_completions.insert_one(deepcopy(duplicate), session=session)
            also_at = body.completed_at or completion['completed_at']
            extra = f"Also marked {body.outcome} by {user.get('full_name', 'user')} @ {also_at}"
            notes = ((canonical.get('notes') or '') + ('\n' if canonical.get('notes') else '') + extra)[:2000]
            await db.task_completions.update_one({'id': canonical['id'], 'voided': {'$ne': True}, 'barn_id': barn_id}, {'$set': {'notes': notes}}, session=session)
            await db.task_events.insert_one(event(task, user, duplicate_event_id, timestamp, 'task.duplicate_recorded', {'completion_id': duplicate['id'], 'canonical_completion_id': canonical['id'], 'outcome': body.outcome, 'notes': extra}), session=session)
            return {'task': task, 'completion': {**canonical, 'notes': notes}, 'submission_receipt': duplicate, 'deduped': False, 'duplicate_note_appended': True}
        if task.get('status') in {'completed', 'skipped'}: raise HTTPException(409, 'The existing turnout status has no confirmed canonical receipt')
        report = None
        if review:
            report = await db[ch.REPORTS_COLLECTION].find_one({'id': review['source']['id'], 'barn_id': barn_id}, {'_id': 0}, session=session)
            check_review(report or {}, user)
            if report != review['source'] or report.get('status') != ch.REPORT_PENDING or report.get('task_id') != task_id:
                raise HTTPException(409, 'The community report changed before approval')
        current_reports = [] if is_review else await db[ch.REPORTS_COLLECTION].find({'barn_id': barn_id, 'task_id': task_id, 'status': ch.REPORT_PENDING}, {'_id': 0}, session=session).to_list(length=None)
        if any(item['id'] not in reports or reports[item['id']]['source'] != item for item in current_reports): raise HTTPException(409, 'Pending care reports changed')
        await attachments.apply_turnout_references(db, user, task_id, completion['id'], prepared_evidence, session)
        await db.task_completions.insert_one(deepcopy(completion), session=session)
        for row in evidence_rows: await db.task_evidence.insert_one(deepcopy(row), session=session)
        new_status = engine._outcome_to_status(body.outcome)
        values = {'status': new_status, 'updated_at': timestamp, 'client_completion_id': body.client_completion_id}
        if review: values['community_review_state'] = 'approved'
        update = {'$set': values}
        if current_reports: update['$unset'] = {'community_review_state': '', 'community_report_id': ''}
        condition = {'id': task_id, 'tenant_id': tenant_id, 'barn_id': barn_id, **{key: task.get(key) for key in (*rt.SOURCE_FIELDS, 'status')}}
        changed = await db.tasks.update_one(condition, update, session=session)
        if changed.matched_count != 1: raise HTTPException(409, 'The turnout source changed before application')
        superseded = []
        for item in current_reports:
            await db[ch.REPORTS_COLLECTION].update_one({'id': item['id'], 'barn_id': barn_id, 'status': ch.REPORT_PENDING}, {'$set': {'status': ch.REPORT_SUPERSEDED, 'superseded_at': timestamp, 'superseded_by_user_id': user['id'], 'superseded_by_name': ch._name(user), 'completion_id': completion['id'], 'updated_at': timestamp}}, session=session)
            if item.get('reported_by_user_id'):
                from core import in_app_notices  # C47: the one in-app notice writer (call time)
                await in_app_notices.insert_one(db, notice(reports[item['id']]['notice_id'], item, timestamp, 'community_help.report_superseded', f"Recorded by staff: {item.get('task_title')}", f"{ch._name(user)} recorded this as {body.outcome} before your report was reviewed; your report is closed"), session=session)
            await db.audit_log.insert_one(deepcopy(reports[item['id']]['audit']), session=session); superseded.append(item['id'])
        approved = None
        if review:
            values_report = {'status': ch.REPORT_APPROVED, 'reviewed_at': timestamp, 'reviewed_by_user_id': user['id'], 'reviewed_by_name': ch._name(user), 'review_note': review.get('note'), 'completion_id': completion['id'], 'superseded_by_staff_completion': False, 'updated_at': timestamp}
            await db[ch.REPORTS_COLLECTION].update_one({'id': report['id'], 'barn_id': barn_id, 'status': ch.REPORT_PENDING}, {'$set': values_report}, session=session)
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            await in_app_notices.insert_one(db, notice(review_notice, report, timestamp, 'community_help.report_approved', f"Approved: {report.get('task_title')}", f"{ch._name(user)} approved your report; it is now on the official record"), session=session)
            await db.audit_log.insert_one(deepcopy(review_audit), session=session)
            approved = {**report, **values_report}
            await complete_registered_receipt(db, registered, user, {'ok': True, 'id': report['id'], 'status': ch.REPORT_APPROVED}, session, timestamp, ('care_editor_community_review', 'approve'))
        # completed_at: when the note was typed (a device, or a member's report), which dates it for owners (T4).
        snapshot = {'outcome': body.outcome, 'completion_id': completion['id'], 'notes': body.notes, 'completed_at': completion.get('completed_at'), 'media_ids': completion['media_ids'], 'evidence_attachment_count': len(body.evidence_attachments)}
        if superseded: snapshot['community_reports_superseded'] = superseded
        if review: snapshot['community_report_approved'] = report['id']
        if held_ids: snapshot[turnout_exceptions.HELD_FIELD] = held_ids  # FF-09-R004: read per horse by owners
        await db.task_events.insert_one(event(task, user, event_id, timestamp, 'task.skipped' if new_status == 'skipped' else 'task.completed', snapshot), session=session)
        recorded = {**task, **values}
        if current_reports: recorded.pop('community_review_state', None); recorded.pop('community_report_id', None)
        if body.turnout_source_version is None:
            await db.turnout_completion_effects.insert_one({'_id': f"analytics:{completion['id']}", 'completion_id': completion['id'], 'task_id': task_id, 'barn_id': barn_id,
                'actor_user_id': user['id'], 'event_name': f'task.{body.outcome}', 'category': task['category'], 'state': 'pending', 'created_at': timestamp}, session=session)
        result = {'task': recorded, 'completion': deepcopy(completion), 'deduped': False}
        if approved: result['turnout_report'] = approved
        return result
    result = await transaction(db, barn_id, apply)
    if body.turnout_source_version is None:
        await dispatch_existing_analytics(engine, result['completion']['id'])
    return result


async def dispatch_existing_analytics(engine, completion_id):
    """Existing optional handler, outside callbacks; no uncertain auto replay.

    This is an invocation receipt, not an assertion of provider delivery.
    A failed/interrupted claimed invocation remains uncertain for review.
    """
    from task_engine import iso, now_utc
    key = {'_id': f'analytics:{completion_id}', 'state': 'pending'}
    try:
        claimed = await engine.db.turnout_completion_effects.find_one_and_update(key, {'$set': {'state': 'attempting', 'attempted_at': iso(now_utc())}})
    except Exception: return
    if not claimed: return
    try:
        result = engine._track(claimed['event_name'], {'task_id': claimed['task_id'], 'category': claimed['category']}, claimed['actor_user_id'])
        if hasattr(result, '__await__'): await result
        await engine.db.turnout_completion_effects.update_one({'_id': claimed['_id'], 'state': 'attempting'}, {'$set': {'state': 'handler_returned', 'returned_at': iso(now_utc())}})
    except Exception:
        # Do not repeat an invocation that may have reached a configured sink.
        try: await engine.db.turnout_completion_effects.update_one({'_id': claimed['_id'], 'state': 'attempting'}, {'$set': {'state': 'uncertain'}})
        except Exception: pass


def notice(identity, report, timestamp, kind, title, summary):
    return {'id': identity, 'user_id': report['reported_by_user_id'], 'event_id': report['id'], 'event_type': kind, 'category': 'community_help', 'title': title, 'summary': summary, 'task_id': report['task_id'], 'subject_horse_ids': list(report.get('linked_horse_ids') or []), 'occurred_at': timestamp, 'read_at': None, 'created_at': timestamp}


async def void(engine, task_id, reason, user, tenant_id, *, client_void_id=None, expected_completion_id=None):
    from task_engine import parse_iso, iso, now_utc
    db, barn = engine.db, resolve_barn_id(user)
    if not isinstance(reason, str) or len(reason) > 2000: raise HTTPException(422, 'Provide a short textual reason for voiding this record')
    if expected_completion_id is not None and (not isinstance(expected_completion_id, str) or not 1 <= len(expected_completion_id) <= 128): raise HTTPException(422, 'Use the exact completion identity to void')
    source = await rt.current_task(db, user, task_id)
    target = await rt.active_receipts(db, source)
    target_id = expected_completion_id or (target[0]['id'] if len(target) == 1 else None)
    operation_id, event_id, timestamp = client_void_id or str(uuid4()), str(uuid4()), iso(now_utc())
    if not isinstance(operation_id, str) or not 6 <= len(operation_id) <= 128: raise HTTPException(422, 'Use a stable void identity of 6 to 128 characters')
    operation_key = hashlib.sha256(json.dumps([barn, task_id, user['id'], operation_id]).encode()).hexdigest()
    async def apply(session):
        task = await rt.current_task(db, user, task_id, session=session)
        previous = await db.turnout_void_receipts.find_one({'_id': operation_key}, {'_id': 0}, session=session)
        if previous:
            if previous['reason'] != (reason or 'voided') or (expected_completion_id and previous['voided_completion_id'] != expected_completion_id) or not await void_confirmed(db, previous, user, session=session):
                raise HTTPException(409, 'The original void receipt needs review')
            return {'ok': True, 'voided_completion_id': previous['voided_completion_id'], 'void_receipt_id': operation_id, 'deduped': True}
        active = await rt.active_receipts(db, task, session=session)
        if not active: raise HTTPException(404, 'No active completion to void')
        if rt.source_version(task) != rt.source_version(source) or len(active) != 1 or active[0]['id'] != target_id or not await rt.confirmed(db, task, active, session=session):
            raise HTTPException(409, 'The turnout outcome changed before the void could be applied')
        receipt = active[0]
        await db.task_completions.update_one({'id': target_id, 'barn_id': barn, 'voided': {'$ne': True}}, {'$set': {'voided': True, 'voided_by_user_id': user['id'], 'voided_reason': reason or 'voided', 'voided_at': timestamp}}, session=session)
        status = engine._derive_status({**task, 'status': 'scheduled'}, parse_iso(timestamp))
        await db.tasks.update_one({'id': task_id, 'barn_id': barn, 'client_completion_id': receipt['client_completion_id']}, {'$set': {'status': status, 'client_completion_id': None, 'updated_at': timestamp}}, session=session)
        proof = {'_id': operation_key, 'id': operation_id, 'task_id': task_id, 'barn_id': barn, 'actor_user_id': user['id'], 'voided_completion_id': target_id, 'reason': reason or 'voided', 'occurred_at': timestamp, 'event_id': event_id}
        await db.turnout_void_receipts.insert_one(deepcopy(proof), session=session)
        await db.task_events.insert_one(event(task, user, event_id, timestamp, 'task.voided', {'reason': proof['reason'], 'voided_completion_id': target_id, 'void_receipt_id': operation_id}), session=session)
        return {'ok': True, 'voided_completion_id': target_id, 'void_receipt_id': operation_id}
    return await transaction(db, barn, apply)


async def read_void_receipt(db, task_id, operation_id, user):
    await rt.current_task(db, user, task_id)
    barn = resolve_barn_id(user)
    key = hashlib.sha256(json.dumps([barn, task_id, user['id'], operation_id]).encode()).hexdigest()
    proof = await db.turnout_void_receipts.find_one({'_id': key}, {'_id': 0})
    if not proof: raise HTTPException(404, 'The original void has no available receipt; retain its original identity for review')
    recorded = await void_confirmed(db, proof, user)
    return {'state': 'recorded' if recorded else 'held', 'receipt': proof}


class _ReadSessionCollection:
    def __init__(self, collection, session): self.collection, self.session = collection, session
    async def find_one(self, *args, **kwargs): return await self.collection.find_one(*args, **kwargs, session=self.session)
    def find(self, *args, **kwargs): return self.collection.find(*args, **kwargs, session=self.session)


class _ReadSessionDB:
    """Bind existing read-only community scope resolvers to the transaction.

    No mutation API or fallback is exposed; legacy resolver behavior is reused.
    """
    def __init__(self, db, session): self.db, self.session = db, session
    def __getitem__(self, name): return _ReadSessionCollection(self.db[name], self.session)
    def __getattr__(self, name): return self[name]


async def submit_member_report(db, task, body, member, scope, request=None, performed_at=None):
    from core import care_editor_commands
    source = care_editor_commands.guarded_source('tasks', task)
    registered = care_editor_commands.current_command()
    barn = resolve_barn_id(member)
    report = ch.build_report_doc(task=task, member=member, client_report_id=body.client_report_id, outcome=body.outcome, notes=body.notes, payload_actual=body.payload_actual)
    if performed_at:
        report['performed_at'] = performed_at  # FF-23-R004 (community_help_v2)
    reviewers = await ch.report_reviewer_ids(db, barn, task)
    notices = {uid: str(uuid4()) for uid in reviewers}
    entry = audit.build_entry(action='community_help.report.submitted', user=member, request=request, barn_id=barn, resource_type='community_help_report', resource_id=report['id'], metadata={'task_id': task['id'], 'outcome': body.outcome})
    entry['ts'] = report['created_at']
    async def apply(session):
        current = await db.tasks.find_one({'id': task['id'], 'barn_id': barn}, {'_id': 0}, session=session)
        current_scope = await ch.resolve_member_scope(_ReadSessionDB(db, session), barn, member, writing=True)
        if not ch.is_member_role(member) or member.get('disabled') or not current or not ch.scope_is_active(current_scope) or not ch.task_in_scope(current_scope, current) or not ch.is_community_help_eligible(current): raise HTTPException(403, 'This routine care report is no longer available')
        current_reviewers = await ch.report_reviewer_ids(_ReadSessionDB(db, session), barn, current)
        if set(current_reviewers) != set(reviewers): raise HTTPException(409, 'The review recipients changed before this report was saved')
        existing = await db[ch.REPORTS_COLLECTION].find_one({'barn_id': barn, 'task_id': task['id'], 'client_report_id': body.client_report_id}, {'_id': 0}, session=session)
        if existing:
            if existing.get('reported_by_user_id') != member['id'] or existing.get('outcome') != body.outcome or existing.get('notes') != ((body.notes or '').strip() or None) or existing.get('payload_actual') != body.payload_actual: raise HTTPException(409, 'Different input or actor uses the original report identity')
            await complete_registered_receipt(db, registered, member, {'id': existing['id'], 'status': existing['status']}, session, report['created_at'], ('care_editor_community_task', 'report'))
            return {'report': existing, 'deduped': True}
        if current != source or current.get('status') in ch.TERMINAL_TASK_STATUSES: raise HTTPException(409, 'The routine care task changed or closed before this report was saved')
        pending = await db[ch.REPORTS_COLLECTION].find_one({'barn_id': barn, 'task_id': task['id'], 'status': ch.REPORT_PENDING}, {'_id': 0}, session=session)
        if pending: raise HTTPException(409, {'code': 'community_review_pending', 'report_id': pending['id'], 'message': 'A report is already waiting for review'})
        await db[ch.REPORTS_COLLECTION].insert_one(deepcopy(report), session=session)
        updated = await db.tasks.update_one(care_editor_commands.snapshot_filter({'id': task['id'], 'barn_id': barn}, current, {'$set': {'community_review_state': 'pending', 'community_report_id': report['id'], 'updated_at': report['created_at']}}), {'$set': {'community_review_state': 'pending', 'community_report_id': report['id'], 'updated_at': report['created_at']}}, session=session)
        if updated.matched_count != 1: raise HTTPException(409, 'The task changed before this report could be preserved')
        for uid, identity in notices.items():
            item = notice(identity, report, report['created_at'], 'community_help.report_submitted', f"Community report: {task.get('title')}", f"{report['reported_by_name']} reported {body.outcome}; waiting for your review")
            item['user_id'] = uid
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            await in_app_notices.insert_one(db, item, session=session)
        await db.audit_log.insert_one(deepcopy(entry), session=session)
        await complete_registered_receipt(db, registered, member, {'id': report['id'], 'status': report['status']}, session, report['created_at'], ('care_editor_community_task', 'report'))
        return {'report': report, 'deduped': False}
    return await transaction(db, barn, apply)


async def reconcile_reports(db, task, completion, actor, now=None):
    """Turnout-only read-side repair uses the same fence and no new completion."""
    from task_engine import iso, now_utc
    barn, timestamp = task['barn_id'], iso(now or now_utc())
    if str(completion.get('client_completion_id') or '').startswith(ch.COMMUNITY_COMPLETION_PREFIX): return []
    pending = await db[ch.REPORTS_COLLECTION].find({'barn_id': barn, 'task_id': task['id'], 'status': ch.REPORT_PENDING}, {'_id': 0}).to_list(length=None)
    prepared = {}
    for report in pending:
        entry = audit.build_entry(action='community_help.report.superseded', user=actor, barn_id=barn, resource_type='community_help_report', resource_id=report['id'], metadata={'task_id': task['id'], 'completion_id': completion['id'], 'reported_by_user_id': report.get('reported_by_user_id'), 'outcome': report.get('outcome'), 'actual_outcome': completion.get('outcome')})
        entry['ts'] = timestamp
        prepared[report['id']] = {'report': report, 'notice_id': str(uuid4()), 'audit': entry}
    if not prepared: return []
    async def apply(session):
        current = await db.tasks.find_one({'id': task['id'], 'barn_id': barn, 'tenant_id': 'default'}, {'_id': 0}, session=session)
        if not current: return []
        active = await rt.active_receipts(db, current, session=session)
        if len(active) != 1 or active[0]['id'] != completion['id'] or not await rt.confirmed(db, current, active, session=session): return []
        closed = []
        for identity, values in prepared.items():
            report = await db[ch.REPORTS_COLLECTION].find_one({'id': identity, 'barn_id': barn}, {'_id': 0}, session=session)
            if not report or report.get('status') != ch.REPORT_PENDING or report != values['report']: continue
            await db[ch.REPORTS_COLLECTION].update_one({'id': identity, 'barn_id': barn, 'status': ch.REPORT_PENDING}, {'$set': {'status': ch.REPORT_SUPERSEDED, 'superseded_at': timestamp, 'superseded_by_user_id': actor['id'], 'superseded_by_name': ch._name(actor), 'completion_id': completion['id'], 'updated_at': timestamp}}, session=session)
            if report.get('reported_by_user_id'):
                from core import in_app_notices  # C47: the one in-app notice writer (call time)
                await in_app_notices.insert_one(db, notice(values['notice_id'], report, timestamp, 'community_help.report_superseded', f"Recorded by staff: {report.get('task_title')}", f"{ch._name(actor)} recorded this as {completion.get('outcome')}; your report is closed"), session=session)
            await db.audit_log.insert_one(deepcopy(values['audit']), session=session); closed.append(identity)
        remains = await db[ch.REPORTS_COLLECTION].find_one({'barn_id': barn, 'task_id': task['id'], 'status': ch.REPORT_PENDING}, {'id': 1}, session=session)
        if closed and not remains: await db.tasks.update_one({'id': task['id'], 'barn_id': barn}, {'$unset': {'community_review_state': '', 'community_report_id': ''}, '$set': {'updated_at': timestamp}}, session=session)
        return closed
    return await transaction(db, barn, apply)


async def void_confirmed(db, proof, user, *, session=None):
    options = {'session': session} if session is not None else {}
    receipts = await db.task_completions.find({'id': proof['voided_completion_id'], 'task_id': proof['task_id'], 'barn_id': proof['barn_id']}, {'_id': 0}, **options).to_list(length=2)
    events = await db.task_events.find({'id': proof['event_id'], 'task_id': proof['task_id'], 'barn_id': proof['barn_id'], 'actor_user_id': user['id'], 'event_type': 'task.voided',
        'payload_snapshot.void_receipt_id': proof['id'], 'payload_snapshot.voided_completion_id': proof['voided_completion_id']}, {'_id': 0}, **options).to_list(length=2)
    return bool(len(receipts) == len(events) == 1 and receipts[0].get('voided') and receipts[0].get('voided_by_user_id') == user['id'] and receipts[0].get('voided_reason') == proof['reason'])


async def complete_registered_receipt(db, command, user, result, session, timestamp, expected):
    """Join only an already claimed, server-registered turnout community action.

    Clients cannot supply this ContextVar, change its adapter/action or bypass
    the existing fingerprint/source/authorization claim in editor_commands.
    """
    if command is None: return
    from core import editor_commands
    if (command['adapter'], command['action']) != expected:
        raise HTTPException(409, 'The registered action does not match this turnout operation')
    key = editor_commands.identity(user, command['adapter'], command['action'], command['request_id'])
    row = await db[editor_commands.COLLECTION].find_one(key, session=session)
    if not row or row.get('state') != 'pending' or row.get('context') != command['context'] or row.get('base_version') != command['base_version']:
        raise HTTPException(409, 'The original registered action claim changed before application')
    safe = editor_commands.validate_projection(result)
    changed = await db[editor_commands.COLLECTION].update_one({**key, 'state': 'pending', 'fingerprint': row['fingerprint']}, {'$set': {'state': 'completed', 'result': safe, 'completed_at': timestamp, 'domain_receipt_kind': 'atomic_turnout'}}, session=session)
    if changed.matched_count != 1: raise HTTPException(409, 'The registered action acknowledgement is not confirmed')
