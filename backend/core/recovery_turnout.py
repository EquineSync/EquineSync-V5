"""Private turnout input and minimal canonical outcome discovery.

Recovery neither moves a horse nor changes the standing plan. Current task,
facility, staff and horse access are checked before every private key release.
"""
import hashlib
import json
from fastapi import HTTPException
from core import barn_scope
from core.horse_scope import horse_read_filter
from core.tenancy import resolve_barn_id

SOURCE_VERSION = 'engine-turnout:v1'
FIELDS = {'engine_turnout': {'form', 'submission'}}
FORM_FIELDS = {'engine_turnout': {'mode', 'results', 'determination', 'action', 'reason', 'note', 'contact'}}
# FF-09-R004: a horse held inside, and the manager contacted directly, as the screen keeps them before they are sent.
RESULT_FIELDS = {'moved', 'gear', 'held', 'heldReason'}
CONTACT_FIELDS = {'recorded', 'method', 'name', 'at', 'outcome'}
CATEGORIES = {'turnout_out', 'turnout_in'}
SOURCE_FIELDS = ('id', 'tenant_id', 'barn_id', 'category', 'title', 'scheduled_at',
                 'linked_horse_ids', 'linked_location_id', 'assignee_user_id',
                 'assignee_role', 'payload', 'notes')


def source_version(task):
    source = {key: task.get(key) for key in SOURCE_FIELDS}
    return hashlib.sha256(json.dumps(source, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()


async def current_task(db, user, task_id, *, session=None):
    options = {"session": session} if session is not None else {}
    if not user.get('id') or user.get('disabled') or any(str(user.get(key) or '').lower() in {'disabled', 'suspended', 'deleted'} for key in ('status', 'account_status')):
        raise HTTPException(403, 'Turnout access unavailable')
    barn_scope.require_barn_staff(user)
    task = await db.tasks.find_one({'id': task_id, 'tenant_id': 'default', 'barn_id': resolve_barn_id(user)}, {'_id': 0}, **options)
    if not task or task.get('category') not in CATEGORIES:
        raise HTTPException(404, 'Turnout task unavailable')
    for horse_id in task.get('linked_horse_ids') or []:
        horse = await db.horses.find_one(horse_read_filter(user, {'id': horse_id}), {'_id': 0, 'id': 1, 'status': 1, 'deleted_at': 1}, **options)
        if not horse or horse.get('deleted_at') or horse.get('status') in {'deleted', 'inactive', 'archived'}:
            raise HTTPException(404, 'Turnout task unavailable')
    barn = await db.barns.find_one({'id': resolve_barn_id(user)}, {'_id': 0, 'status': 1}, **options)
    if barn and barn.get('status') in {'disabled', 'deleted', 'suspended'}:
        raise HTTPException(403, 'Facility unavailable')
    return task


async def authorize(db, user, context):
    if context.get('source_version') != SOURCE_VERSION:
        raise HTTPException(422, 'Invalid turnout recovery context')
    task = await current_task(db, user, context.get('subject_id'))
    if context.get('record_id') != source_version(task):
        raise HTTPException(409, 'The turnout instructions changed. Review the current task before reopening this draft.')


def invalid():
    raise HTTPException(422, 'Invalid private turnout input')


def validate_payload(adapter, payload, context=None):
    form = payload.get('form', {})
    if not isinstance(form, dict) or set(form) - FORM_FIELDS[adapter]: invalid()
    for key in ('mode', 'determination', 'action', 'reason', 'note'):
        if key in form and (not isinstance(form[key], str) or len(form[key]) > 1500): invalid()
    results = form.get('results', {})
    if not isinstance(results, dict) or len(results) > 500: invalid()
    for horse_id, value in results.items():
        if not isinstance(horse_id, str) or not isinstance(value, dict) or set(value) - RESULT_FIELDS: invalid()
        for flag in ('moved', 'held'):
            if flag in value and not isinstance(value[flag], bool): invalid()
        for text in ('gear', 'heldReason'):
            if text in value and (not isinstance(value[text], str) or len(value[text]) > 1500): invalid()
    contact = form.get('contact', {})
    if not isinstance(contact, dict) or set(contact) - CONTACT_FIELDS: invalid()
    if 'recorded' in contact and not isinstance(contact['recorded'], bool): invalid()
    for key in CONTACT_FIELDS - {'recorded'}:
        if key in contact and (not isinstance(contact[key], str) or len(contact[key]) > 1500): invalid()
    command = payload.get('submission')
    if command is not None:
        if not isinstance(command, dict) or set(command) != {'kind', 'state', 'body'} or command['state'] != 'unknown' or command['kind'] not in {'complete', 'skip'}: invalid()
        from task_engine import CompleteBody, SkipBody
        model = CompleteBody if command['kind'] == 'complete' else SkipBody
        try:
            if set(command['body']) - model.model_fields.keys(): invalid()
            parsed = model.model_validate(command['body'])
            if not 1 <= len(parsed.client_completion_id) <= 128: invalid()
            if context and parsed.turnout_source_version != context.get('record_id'): invalid()
        except (ValueError, TypeError, AttributeError): invalid()


def applied(task, receipts, expected_id=None):
    if len(receipts) != 1:
        return False
    receipt = receipts[0]
    command = receipt.get('client_completion_id')
    status = 'skipped' if receipt.get('outcome') in {'skipped', 'refused'} else 'completed' if receipt.get('outcome') in {'done', 'partial', 'issue'} else None
    return bool(not receipt.get('voided') and command and task.get('client_completion_id') == command
                and task.get('status') == status and (expected_id is None or command == expected_id))


def event_applied(task, receipt, events):
    """The new lane acknowledges only its exact atomically committed triple.

    Legacy canonical receipts predate this event binding. They remain recorded
    movement evidence, without claiming the new per-horse gear attestation.
    """
    if not receipt.get('turnout_record_version'):
        return True
    if receipt.get('turnout_record_version') != SOURCE_VERSION or receipt.get('turnout_source_version') != source_version(task) or len(events) != 1:
        return False
    event = events[0]
    expected_type = 'task.skipped' if task.get('status') == 'skipped' else 'task.completed'
    return bool(receipt.get('turnout_event_id') and event.get('id') == receipt['turnout_event_id']
        and event.get('task_id') == task['id'] and event.get('barn_id') == task['barn_id']
        and event.get('tenant_id') == 'default' and event.get('event_type') == expected_type
        and event.get('actor_user_id') == receipt.get('completed_by_user_id')
        and event.get('payload_snapshot', {}).get('completion_id') == receipt['id']
        and event.get('payload_snapshot', {}).get('outcome') == receipt.get('outcome'))


async def confirmed(db, task, receipts, expected_id=None, *, session=None):
    if not applied(task, receipts, expected_id):
        return False
    options = {'session': session} if session is not None else {}
    receipt = receipts[0]
    events = await db.task_events.find({'task_id': task['id'], 'barn_id': task['barn_id'],
        'tenant_id': 'default', 'payload_snapshot.completion_id': receipt['id']}, {'_id': 0}, **options).to_list(length=2) if receipt.get('turnout_record_version') else []
    return event_applied(task, receipt, events)


async def receipt_state(db, task, receipt, active, *, session=None):
    if not receipt.get('voided') and await confirmed(db, task, active, receipt.get('client_completion_id'), session=session):
        return 'recorded'
    options = {'session': session} if session is not None else {}
    if (receipt.get('voided') and receipt.get('voided_reason') == 'duplicate_concurrent_completion'
        and receipt.get('turnout_duplicate_of') and len(active) == 1
        and receipt['turnout_duplicate_of'] == active[0]['id'] and await confirmed(db, task, active, session=session)):
        events = await db.task_events.find({'task_id': task['id'], 'barn_id': task['barn_id'], 'tenant_id': 'default',
            'payload_snapshot.completion_id': receipt['id'], 'event_type': 'task.duplicate_recorded'}, {'_id': 0}, **options).to_list(length=2)
        if len(events) == 1 and events[0]['id'] == receipt.get('turnout_duplicate_event_id') and events[0].get('actor_user_id') == receipt.get('completed_by_user_id') and events[0]['payload_snapshot'].get('canonical_completion_id') == active[0]['id']:
            return 'duplicate_recorded'
    return 'held'


async def active_receipts(db, task, *, session=None):
    options = {"session": session} if session is not None else {}
    return await db.task_completions.find({'task_id': task['id'], 'tenant_id': 'default',
        'barn_id': task['barn_id'], 'voided': {'$ne': True}}, {'_id': 0}, **options).to_list(length=2)


async def decorate(db, user, tasks):
    """Batch discovery stays inside the exact already-authorized facility list."""
    turnout = [task for task in tasks if task.get('category') in CATEGORIES]
    if not turnout:
        return tasks
    barn_scope.require_barn_staff(user)
    barn_id = resolve_barn_id(user)
    barn = await db.barns.find_one({'id': barn_id}, {'_id': 0, 'status': 1})
    if barn and barn.get('status') in {'disabled', 'deleted', 'suspended'}:
        return [task for task in tasks if task.get('category') not in CATEGORIES]
    horse_ids = list({horse_id for task in turnout for horse_id in task.get('linked_horse_ids') or []})
    horses = await db.horses.find(horse_read_filter(user, {'id': {'$in': horse_ids}}),
        {'_id': 0, 'id': 1, 'status': 1, 'deleted_at': 1}).to_list(length=None) if horse_ids else []
    allowed = {horse['id'] for horse in horses if not horse.get('deleted_at') and horse.get('status') not in {'deleted', 'inactive', 'archived'}}
    permitted = [task for task in turnout if set(task.get('linked_horse_ids') or []) <= allowed]
    completions = await db.task_completions.find({
        'task_id': {'$in': [task['id'] for task in permitted]}, 'tenant_id': 'default',
        'barn_id': barn_id, 'voided': {'$ne': True}},
        {'_id': 0, 'id': 1, 'task_id': 1, 'outcome': 1, 'payload_actual': 1, 'notes': 1,
         'completed_at': 1, 'server_received_at': 1, 'client_completion_id': 1, 'completed_by_user_id': 1,
         'turnout_record_version': 1, 'turnout_source_version': 1, 'turnout_event_id': 1,
         'turnout_contact': 1}).to_list(length=None) if permitted else []
    from core import turnout_exceptions  # FF-09-R004: the screen offers "held inside" only while the server checks it
    offered = turnout_exceptions.enabled()
    from core import turnout_written_instructions as written_  # FF-09-R005: each horse's written instructions
    written = await written_.by_horse(db, (horse_id for task in permitted for horse_id in task.get('linked_horse_ids') or [])) \
        if written_.enabled() else None
    grouped = {}
    for completion in completions:
        grouped.setdefault(completion['task_id'], []).append(completion)
    bound_ids = [row['id'] for row in completions if row.get('turnout_record_version')]
    events = await db.task_events.find({'tenant_id': 'default', 'barn_id': barn_id,
        'payload_snapshot.completion_id': {'$in': bound_ids}}, {'_id': 0}).to_list(length=None) if bound_ids else []
    event_groups = {}
    for event in events:
        event_groups.setdefault(event.get('payload_snapshot', {}).get('completion_id'), []).append(event)
    visible = []
    permitted_ids = {task['id'] for task in permitted}
    for task in tasks:
        if task.get('category') in CATEGORIES:
            if task['id'] not in permitted_ids:
                continue
            task['turnout_source_version'] = source_version(task)
            if offered:
                task['turnout_held_offered'] = True
            if written is not None:
                task['turnout_written_instructions'] = written_.for_task(task, written)
            matches = grouped.get(task['id'], [])
            exact = applied(task, matches) and event_applied(task, matches[0], event_groups.get(matches[0]['id'], []))
            task['execution'] = matches[0] if exact else None
        visible.append(task)
    return visible


async def completion_summary(db, user, since):
    """Keep turnout summary counts on the same canonical rule as task reads.

    This does not redefine other task types or convert event-history counts
    into actual duration. Ambiguous historical receipts stay in storage and
    are disclosed separately instead of certifying another completed task.
    """
    scope = {'tenant_id': 'default', 'barn_id': resolve_barn_id(user)}
    rows = await db.task_completions.find(
        {**scope, 'voided': {'$ne': True}, 'completed_at': {'$gte': since}},
        {'_id': 0, 'id': 1, 'task_id': 1, 'turnout_record_version': 1},
    ).to_list(length=None)
    task_ids = list({row.get('task_id') for row in rows if row.get('task_id')})
    tasks = await db.tasks.find(
        {**scope, 'id': {'$in': task_ids}, 'category': {'$in': list(CATEGORIES)}},
        {'_id': 0},
    ).to_list(length=None) if task_ids else []
    turnout_ids = {task['id'] for task in tasks}
    turnout_rows = [row for row in rows if row.get('task_id') in turnout_ids or 'turnout_record_version' in row]
    discovered = await decorate(db, user, tasks)
    accepted = {task['execution']['id'] for task in discovered if task.get('execution')}
    excluded = [row for row in turnout_rows if row.get('id') not in accepted]
    return len(rows) - len(excluded), {
        'turnout_receipts_excluded': len(excluded),
        'turnout_tasks_needing_review': len({row['task_id'] for row in excluded if row.get('task_id')}),
    }
