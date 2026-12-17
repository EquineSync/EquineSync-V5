"""Binding of explicit care editor commands to existing domain handlers."""
import hashlib
import json
from contextlib import contextmanager
from fastapi import Depends, HTTPException, Response
from core import recovery_care_editors as recovery
from core.tenancy import resolve_barn_id


# Concurrency counters and claim markers other features set on the horse row. They say nothing about the horse, so a
# bump never makes a pending hay assignment look changed: Training's lesson completion and safety-stop raise
# (lesson_completion_authority_revision; lead, 3 Nov 2026, from #973), a horse life-fact write that leaves the life
# status and its basis fact as they were (life_rev; life_status and life_status_fact_id are kept), the AI care-handoff
# confirmation (_care_handoff_revision, core/ai_care_handoffs), and Finance's board-move claim (board_move_command,
# routes/recurring_charges.py): set while a board move or board charge is being recorded and cleared (None) when it
# finishes; a crashed move can leave it set until Finance reconciles it, with the board fields as they were, so the
# hash rightly stays the same. While set it carries that move's billing intent (catalog item, proration, recurring
# charge), which no hay assignment reads; the move's lasting result lands in board_item_id, board_level and
# board_since, and those stay in the hash (lead, 3 Nov 2026).
HORSE_FENCE_COUNTERS = frozenset({'lesson_completion_authority_revision', 'life_rev', '_care_handoff_revision',
                                  'board_move_command'})


def hay_horse_source_version(horse):
    """W1-only logical source: retain business/missing/null fields, exclude G1 and the fence counters above.

    Existing editor hash/CAS behavior is unchanged. The W1 consumer must also
    use the real Identity guard; this projection alone is no conflict fence.
    """
    from bson.int64 import Int64
    field = '_care_authority_guard_rev'
    if field in horse and (type(horse[field]) is not Int64 or not 0 <= horse[field] < 2**63):
        raise ValueError('Invalid technical horse guard revision')
    logical = {k: v for k, v in horse.items() if k not in {'_id', field, *HORSE_FENCE_COUNTERS}}
    return hashlib.sha256(json.dumps(logical, sort_keys=True, separators=(',', ':'),
                                    default=str, allow_nan=False).encode()).hexdigest()


async def source_snapshot(db, user, context):
    await recovery.authorize(db, user, context)
    name = context['adapter'].removeprefix('care_editor_')
    if name in recovery.TRANSITION_FORMS:
        from core.recovery_transition_editors import snapshot
        return await snapshot(db, user, context)
    if name.startswith('access_'):
        from core.recovery_access_editors import snapshot
        return await snapshot(db, user, context)
    subject, record, barn = context.get('subject_id'), context.get('record_id'), resolve_barn_id(user)
    evidence = {'role': user.get('role'), 'context': context}
    if name in {'community_task', 'task_evidence'}:
        evidence['task'] = await db.tasks.find_one({'id': subject, 'barn_id': barn}, {'_id': 0})
    elif name == 'miss': evidence['miss'] = await db.care_misses.find_one({'id': subject, 'barn_id': barn}, {'_id': 0})
    elif name == 'incident': evidence['incident'] = await db.incidents.find_one({'id': subject, 'barn_id': barn}, {'_id': 0})
    elif name == 'visibility_template': evidence['template'] = await db.horse_owner_visibility_templates.find_one({'barn_id': barn}, {'_id': 0})
    elif name in {'community_alert', 'community_review'}:
        evidence['settings'] = await db.community_help_settings.find({'barn_id': barn}, {'_id': 0}).sort('id', 1).to_list(1001)
        if len(evidence['settings']) > 1000: raise HTTPException(409, 'The scope inventory needs paging before this editor can open.')
        if name == 'community_review':
            for collection in ('community_help_reports', 'community_help_alerts'):
                evidence[collection] = await db[collection].find({'barn_id': barn}, {'_id': 0}).sort('id', 1).to_list(1001)
                if len(evidence[collection]) > 1000: raise HTTPException(409, 'The review source needs paging before this editor can open.')
    else:
        evidence['horse'] = await db.horses.find_one({'id': subject, 'barn_id': barn}, {'_id': 0})
        specs = {
            'profile': ('horse_care_profiles', {'horse_id': subject}),
            'plan_change': ('horse_care_profiles', {'horse_id': subject}),
            'equipment': ('horse_equipment', {'id': record, 'horse_id': subject}),
            'assignment': ('horse_provider_assignments', {'id': record, 'horse_id': subject}),
            'alert_close': ('horse_ledger_alerts', {'id': record, 'horse_id': subject}),
            'passport': ('horse_passports', {'horse_id': subject}),
            'visibility': ('horse_owner_visibility_policy', {'horse_id': subject}),
            'stall_start': ('stall_rest_orders', {'horse_id': subject, 'ended_at': None}),
            'stall_end': ('stall_rest_orders', {'horse_id': subject, 'ended_at': None}),
        }
        if name == 'owner_status':
            evidence['service_requests'] = await db.service_requests.find({'barn_id': barn, 'horse_id': subject, 'source': 'owner_care_ledger'}, {'_id': 0}).sort('id', 1).to_list(1001)
            if len(evidence['service_requests']) > 1000: raise HTTPException(409, 'The request inventory needs paging before this editor can open.')
        if name in specs:
            collection, query = specs[name]
            evidence['source'] = await db[collection].find_one({**query, 'barn_id': barn}, {'_id': 0})
    return evidence


async def source_version(db, user, context):
    evidence = await source_snapshot(db, user, context)
    return hashlib.sha256(json.dumps(evidence, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()


def register_source(router, db, get_current_user, name):
    adapter = 'care_editor_' + name
    async def read_source(subject_id: str, response: Response, record_id: str = None, review: bool = False, user=Depends(get_current_user)):
        response.headers["Cache-Control"] = "no-store"
        context = {'adapter': adapter, 'subject_id': subject_id, 'record_id': record_id, 'source_version': recovery.SOURCE_VERSION}
        snapshot = await source_snapshot(db, user, context)
        version = hashlib.sha256(json.dumps(snapshot, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()
        result = {'source_version': version}
        if review:
            from core.care_editor_review import project
            if name == 'emergency' and snapshot.get('horse'):
                from core.emergency_vet_record import end_by_recorded_changes
                snapshot = {**snapshot, 'horse': await end_by_recorded_changes(db, snapshot['horse'])}
            result['review'] = project(snapshot, context)
        return result
    router.add_api_route('/editor-sources/' + adapter, read_source, methods=['GET'])


def register(router, db, get_current_user, name, action, execute, model=dict, project_result=None, validator=None, dependencies=None, reconcile=None,
             claim_record=None, recovery_authorize=None, repair=None, withdrawable=True):
    from core.editor_commands import register_editor_command, default_projection
    adapter = 'care_editor_' + name
    async def preflight(parsed, user, context, base_version):
        await validate_registered(db, name, action, parsed, user, context)
        if validator: await validator(parsed, user, context)
        snapshot = await source_snapshot(db, user, {**context, 'adapter': adapter})
        current_version = hashlib.sha256(json.dumps(snapshot, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()
        if base_version != current_version:
            raise HTTPException(409, {'code': 'editor_source_changed', 'message': 'The source changed. Keep your private input and review the current record before submitting.'})
    def guarded_rows(snapshot, context):
        mapping = {'horse': 'horses', 'task': 'tasks', 'incident': 'incidents', 'miss': 'care_misses', 'template': 'horse_owner_visibility_templates'}
        mapping['source'] = {'profile': 'horse_care_profiles', 'plan_change': 'horse_care_profiles', 'equipment': 'horse_equipment', 'assignment': 'horse_provider_assignments', 'alert_close': 'horse_ledger_alerts', 'passport': 'horse_passports', 'visibility': 'horse_owner_visibility_policy', 'stall_start': 'stall_rest_orders', 'stall_end': 'stall_rest_orders'}.get(name)
        rows = {}
        for key, row in snapshot.items():
            collection = mapping.get(key)
            if collection and isinstance(row, dict):
                rows[(collection, identity_value(collection, row))] = row
        if mapping.get('source') and snapshot.get('source') is None:
            rows[(mapping['source'], str(context.get('record_id') if name in {'equipment', 'assignment', 'alert_close'} else context.get('subject_id')))] = None
        if name == 'visibility_template' and snapshot.get('template') is None:
            rows[('horse_owner_visibility_templates', str(context.get('subject_id')))] = None
        for collection in ('community_help_reports', 'community_help_alerts', 'service_requests'):
            for row in snapshot.get(collection, []):
                rows[(collection, identity_value(collection, row))] = row
        for collection, docs in snapshot.get("_access_rows", {}).items():
            for row in docs: rows[(collection, identity_value(collection, row))] = row
        return rows
    async def authorize(db, user, context):
        await recovery.authorize(db, user, {**context, 'adapter': adapter})
    async def guarded_execute(parsed, request, user, context, base_version, request_id):
        # Acquire the exact baseline inside execution, after the receipt claim.
        # Preflight-only or replayed requests never leave ContextVar state behind.
        snapshot = await source_snapshot(db, user, {**context, 'adapter': adapter})
        version = hashlib.sha256(json.dumps(snapshot, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()
        if version != base_version:
            raise HTTPException(409, {'code': 'care_source_conflict', 'message': 'The record changed before this action could be applied. Check its saved action.'})
        token = _guard.set({'rows': guarded_rows(snapshot, context), 'command': {'adapter': adapter, 'action': action, 'request_id': request_id, 'context': context, 'base_version': base_version}})
        try: return await execute(parsed, request, user, context, base_version, request_id)
        finally: _guard.reset(token)
    register_editor_command(router, db=db, get_current_user=get_current_user, adapter=adapter, action=action, model=model,
                            authorize=authorize, execute=guarded_execute, preflight=preflight,
                            project_result=project_result or default_projection, dependencies=dependencies, reconcile=reconcile,
                            claim_record=claim_record, recovery_authorize=recovery_authorize, repair=repair,
                            withdrawable=withdrawable)

# The command carries the exact source projection loaded before mutation. The
# actual write matches that projection, closing the preflight-to-write race.
# Legacy routes use the same primitive with a fresh baseline, so they cannot
# overwrite a concurrent editor command after reading an older record.
from contextvars import ContextVar
from pymongo.errors import DuplicateKeyError
_guard = ContextVar('care_editor_source_guard', default=None)


@contextmanager
def postcommit_assessment_sources():
    """The guardian command has committed. Its assessment follow-up fences the current source rows."""
    token = _guard.set(None)
    try:
        yield
    finally:
        _guard.reset(token)


def snapshot_filter(query, before, updates):
    keys = set(before or {}) - {'_id'}
    for operation in ('$set', '$unset', '$inc', '$push', '$pull', '$addToSet'):
        keys.update(key.split('.')[0] for key in updates.get(operation, {}))
    exact = {key: (before[key] if key in (before or {}) else {'$exists': False}) for key in keys}
    return {'$and': [query, exact]}


def identity_value(collection, row):
    if collection in {'horse_care_profiles', 'horse_owner_visibility_policy', 'horse_passports'}:
        return str(row.get('horse_id'))
    if collection == 'horse_owner_visibility_templates': return str(row.get('barn_id'))
    return str(row.get('id') or row.get('horse_id') or row.get('barn_id'))


def current_command():
    """Server registration metadata only; never read command authority from data."""
    return (_guard.get() or {}).get('command')


def guarded_source(collection, row):
    """Expose a registered editor's exact row baseline to a domain transaction.

    Reading does not consume the guard, so transaction callback retries retain
    the same user-reviewed source. Legacy callers receive their current row.
    """
    rows = (_guard.get() or {}).get('rows', {})
    key = (collection, identity_value(collection, row or {}))
    expected = rows.get(key, row)
    clean = lambda value: {k: v for k, v in (value or {}).items() if k != '_id'}
    if clean(expected) != clean(row):
        raise HTTPException(409, {'code': 'care_source_conflict', 'message': 'The reviewed source changed. Keep the original action held.'})
    return expected


async def update_one(db, collection, query, updates, *, upsert=False):
    rows = (_guard.get() or {}).get('rows', {})
    before = await db[collection].find_one(query)
    # Every source document loaded during preflight must still match then;
    # use its exact fields in the Mongo write rather than relying on the read.
    key = (collection, identity_value(collection, before or query))
    if key in rows:
        expected = rows.pop(key)
        if expected is None and before is not None:
            raise HTTPException(409, {'code': 'care_source_conflict', 'message': 'A new record now exists. Check the saved action before continuing.'})
        before = expected
    if before is None and upsert:
        # Identity indexes prevent two absent-row writers from producing two
        # independent official records. They are existing domain identities.
        identity = [field for field in ('horse_id', 'barn_id', 'id') if field in query and not isinstance(query[field], dict)]
        if 'horse_id' in identity: identity = ['horse_id']
        elif 'id' in identity: identity = ['id']
        if identity:
            # Reuse the canonical startup index; Mongo rejects an equivalent
            # index requested under a different name even before the first row.
            options = {'name': 'hovt_barn_unique'} if collection == 'horse_owner_visibility_templates' else {}
            await db[collection].create_index([(field, 1) for field in identity], unique=True, **options)
    try:
        result = await db[collection].update_one(snapshot_filter(query, before, updates), updates, upsert=upsert and before is None)
    except DuplicateKeyError as error:
        raise HTTPException(409, {'code': 'care_source_conflict', 'message': 'The record changed while saving. Keep this action held and check its receipt.'}) from error
    if before is not None and result.matched_count == 0:
        raise HTTPException(409, {'code': 'care_source_conflict', 'message': 'The record changed while saving. Keep this action held and check its receipt.'})
    return result


def bind(router, db, get_current_user, name, action, callback, *, model=dict,
         arguments=None, body_transform=None, project_result=None, validator=None, dependencies=None,
         reconcile=None, claim_record=None, recovery_authorize=None, repair=None):
    """An explicit callback and explicit parameter map; no URL dispatch."""
    import inspect
    params = inspect.signature(callback).parameters
    async def execute(parsed, request, user, context, base_version, request_id):
        kwargs = {}
        if 'body' in params: kwargs['body'] = body_transform(parsed, context) if body_transform else parsed
        if 'request' in params: kwargs['request'] = request
        if 'user' in params: kwargs['user'] = user
        for key, source in (arguments or {}).items():
            kwargs[key] = context[source] if isinstance(source, str) else source(parsed, context)
        return await callback(**kwargs)
    register(router, db, get_current_user, name, action, execute, model=model,
             project_result=project_result, validator=validator, dependencies=dependencies,
             reconcile=reconcile, claim_record=claim_record, recovery_authorize=recovery_authorize, repair=repair)


NOT_YOURS_TO_RAISE = "This one isn't yours to report. Ask your guardian or the barn."


REPORT_DECIDED = "This report is no longer waiting for review. Refresh to see what was decided."
NOT_THIS_WAY = "Do not approve the report; say why it is not approved instead."


async def _approval_preflight(db, user, report, note):
    """What recording the task would refuse (task_engine.complete_task, core/turnout_recording), before the claim: refused
    after it, an approval stays unconfirmed and holds the reviewer's whole queue. One already half recorded is not asked
    for a review again: the route finishes it."""
    from core import care_instruction_reviews, community_help as ch, community_help_v2, recovery_turnout
    barn = resolve_barn_id(user)
    task = await db.tasks.find_one({'id': report.get('task_id'), 'barn_id': barn})
    turnout = (task or {}).get('category') in {'turnout_out', 'turnout_in'}
    if report.get('status') != ch.REPORT_PENDING:
        # The route answers the same turnout approval, asked for again, with what it recorded.
        if turnout and report.get('status') == ch.REPORT_APPROVED and report.get('reviewed_by_user_id') == user['id'] \
                and report.get('review_note') == ((note or '').strip() or None): return
        raise HTTPException(409, REPORT_DECIDED)
    if community_help_v2.gate_enabled() and not turnout and await community_help_v2.completion_gate(db, barn, report, task):
        return  # accepted as a report: no task is recorded
    if not task: raise HTTPException(404, 'Task not found')
    if turnout:
        if task.get('status') in ch.TERMINAL_TASK_STATUSES:
            raise HTTPException(409, f'This turnout task is already closed. {NOT_THIS_WAY}')
        try: await recovery_turnout.current_task(db, user, task['id'])
        except HTTPException as refused:   # its horse left, was archived, or is closed to this reviewer
            raise HTTPException(refused.status_code, f'This turnout can no longer be recorded for its horse. {NOT_THIS_WAY}') from refused
    if care_instruction_reviews.enabled() and not await db.task_completions.find_one(
            {'task_id': task['id'], 'barn_id': barn, 'client_completion_id': ch.COMMUNITY_COMPLETION_PREFIX + report['id']}, {'_id': 1}):
        await care_instruction_reviews.require_reviewed(db, user, barn, task.get('linked_horse_ids') or [], report.get('outcome') or 'done',
                                                        report.get('performed_at') or report.get('reported_at'), task)


async def _care_exception_preflight(db, user, incident_id, task_id):
    """FF-41-R002: the refusals routes/operations.record_care_exception would give, before the claim, so one never leaves
    the incident's editor held. A try already recorded or left half done passes: the route replays or finishes it."""
    from core import barn_scope
    from core.horse_scope import fenced_horse_ids
    from core.tenancy import barn_filter
    from task_engine import TERMINAL_TASK_STATUSES
    import re
    barn_scope.require_barn_staff(user)
    from core.horse_scope import fence_clause  # FD-27, as the route's own read of the incident
    fence = await fence_clause(db, user, "horse_id")
    incident = await db.incidents.find_one(barn_filter(user, {"id": incident_id, **fence}), {"_id": 0, "horse_id": 1, "status": 1})
    if not incident:
        raise HTTPException(404, "Incident not found")
    task = await db.tasks.find_one(barn_filter(user, {"id": task_id}), {"_id": 0})
    horse_ids = (task or {}).get("linked_horse_ids") or []
    if not task or set(horse_ids) & set(await fenced_horse_ids(db, user)):
        raise HTTPException(404, "Task not found")
    if incident.get("horse_id") and incident["horse_id"] not in horse_ids:
        raise HTTPException(409, "That task isn't for this incident's horse")
    if task.get("category") in ("turnout_out", "turnout_in"):
        raise HTTPException(409, "Record turnout on the turnout board, where the plan is checked")
    prefix = f"incident-{incident_id}-{task_id}-"
    live = await db.task_completions.find_one(barn_filter(user, {
        "task_id": task_id, "voided": {"$ne": True}, "client_completion_id": {"$regex": f"^{re.escape(prefix)}"}}),
        {"_id": 0, "id": 1, "outcome": 1})
    if live and await db.incident_care_exceptions.find_one({"_id": live["id"]}, {"_id": 1}):
        return  # recorded already: the route replays it
    if live and live.get("outcome") not in ("skipped", "refused"):
        raise HTTPException(409, "That task is already recorded")
    if incident.get("status") == "resolved":
        raise HTTPException(409, "A resolved incident can't take a care exception; report a new one")
    if not live and task.get("status") in TERMINAL_TASK_STATUSES:  # a half-done try is finished by the route
        raise HTTPException(409, "That task is already recorded")


# The care editor commands bound to the horse ledger's routes that write to a horse (routes/horse_ledger.py, bind), and
# starting stall rest (routes/care_lifecycle.py, whose route refuses it too). Ending stall rest is an ending: not listed.
MERGED_REFUSES = frozenset({'plan_change', 'profile', 'equipment', 'provider', 'assignment', 'visibility', 'owner_status',
                            'alert_close', 'stall_start'})
MERGED_THEN = {'provider': 'add the provider there', 'assignment': 'add the provider there',
               'stall_start': 'start stall rest there'}


# An owner's request that is still open: resolving it is the one decision a merged profile takes (see merged_ending).
OWNER_REQUEST_OPEN = frozenset({'new', 'in_progress'})
# An owner's request: the moves a decision may make, and the longest barn team note. One definition for the route
# (routes/horse_ledger.patch_owner_request) and the owner_status editor command, which refuses before its claim.
OWNER_REQUEST_TRANSITIONS = frozenset({('new', 'in_progress'), ('new', 'resolved'), ('in_progress', 'resolved'),
                                       ('in_progress', 'new'), ('resolved', 'in_progress')})
STAFF_NOTE_MAX = 500


def merged_ending(name, action, data, current=None):
    """An ending is never refused on a merged profile (lead, 11 Nov 2026): ending a provider's grant and closing an
    alert. The same bodies the routes in routes/horse_ledger.py let through.

    Resolving an owner's open request is one too (lead, 12 Nov 2026): with ``merge_moves_records`` off a merge moves
    nothing, so a request left on the old profile must still be decided. Only new or in progress to resolved, with a
    staff note allowed in the same call; ``current`` is the request's status now, read by the caller. Reopening, back to
    new, and a note on its own stay refused."""
    if name == 'assignment' and action == 'update':
        return data == {'status': 'archived'}
    if name == 'alert_close':
        return data.get('status') == 'closed' and set(data) <= {'status', 'resolution_note'}
    if name == 'owner_status' and action == 'update':
        return data.get('status') == 'resolved' and current in OWNER_REQUEST_OPEN and set(data) <= {'status', 'staff_note'}
    return False


async def validate_registered(db, name, action, parsed, user, context):
    """Reject ordinary validation errors before acquiring an uncertain claim."""
    data = parsed if isinstance(parsed, dict) else parsed.model_dump()
    def required(key):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise HTTPException(422, key.replace('_', ' ') + ' is required.')
    # FF-06-R005: the horse ledger's own rule (core.horse_scope.refuse_merged), here before the command is claimed so a
    # refusal is one the editor shows and releases (lead, 11 Nov 2026: two gates, one rule). authorize ran first, so a
    # person with no access never learns the profile was merged. Endings (a grant ended, an alert closed, an owner's open
    # request resolved) are let through.
    if name in MERGED_REFUSES:
        from core.horse_scope import horse_read_filter, refuse_merged
        horse = await db.horses.find_one(horse_read_filter(user, {'id': context.get('subject_id')}),
                                         {'_id': 0, 'lifecycle_state': 1, 'merged_into_horse_id': 1, 'barn_id': 1})
        if horse and horse.get('lifecycle_state') == 'merged':
            current = None
            if name == 'owner_status' and isinstance(data.get('request_id'), str):   # the route's own lookup
                row = await db.service_requests.find_one({'id': data['request_id'], 'horse_id': context.get('subject_id'),
                                                          'barn_id': horse.get('barn_id'), 'source': 'owner_care_ledger'},
                                                         {'_id': 0, 'status': 1})
                current = (row or {}).get('status')
            # The editor names its request in the data; the route's body never carries it.
            if not merged_ending(name, action, {k: v for k, v in data.items() if not (name == 'owner_status' and k == 'request_id')}, current):
                await refuse_merged(db, user, horse, then=MERGED_THEN.get(name, 'make the change there'))
    if name == 'visibility_template' and action == 'apply' and isinstance(data.get('horse_ids'), list) and data['horse_ids']:
        from core.horse_scope import horse_read_filter
        ids = [i for i in data['horse_ids'] if isinstance(i, str)]
        if ids and await db.horses.find_one(horse_read_filter(user, {'id': {'$in': ids}, 'lifecycle_state': 'merged'}), {'_id': 0, 'id': 1}):
            raise HTTPException(409, {'code': 'horse_merged', 'message': 'One of these profiles was merged into another horse; apply the template there.'})
    if name in {'miss', 'stall_start', 'stall_end', 'correction', 'reconcile'}: required('reason')
    if name == 'miss': required('action_taken')
    if name == 'stall_start':
        if data.get('turnout') not in {'none', 'hand_walk', 'small_paddock'}: raise HTTPException(422, 'Choose a supported turnout restriction.')
        if data.get('turnout') == 'hand_walk' and (data.get('hand_walk_minutes') is None or data['hand_walk_minutes'] <= 0): raise HTTPException(422, 'Hand walking requires positive minutes.')
    if name == 'stall_end' and data.get('outcome') not in {'returned_to_work', 'to_rehab'}: raise HTTPException(422, 'Choose the outcome.')
    if name == 'reconcile' and data.get('source_horse_id') == context['subject_id']: raise HTTPException(422, 'Choose a different duplicate horse.')
    if name == 'incident':
        if action == 'resolve': required('resolution')
        if action == 'evidence':
            if data.get('kind') == 'statement': required('text')
            elif data.get('kind') == 'link':
                if not str(data.get('url') or '').startswith(('http://', 'https://')): raise HTTPException(422, 'Provide an HTTP or HTTPS evidence link.')
            elif data.get('kind') == 'document': required('document_id')
            else: raise HTTPException(422, 'Choose a supported evidence kind.')
        if action == 'care_exception':
            required('task_id'); required('reason')
            await _care_exception_preflight(db, user, context['subject_id'], data['task_id'])
        if action == 'escalate' and data.get('level') not in {'manager', 'owner', 'vet', 'emergency_services'}: raise HTTPException(422, 'Choose an escalation level.')
    if name == 'provider':
        from core.onboarding_import_kinds import PROVIDER_CATEGORIES
        required('name')
        if data.get('category') not in PROVIDER_CATEGORIES: raise HTTPException(422, 'Choose a provider category.')
        if set(data) - recovery.FORMS['provider']: raise HTTPException(422, 'Unsupported provider editor field.')
    if name == 'equipment':
        if action == 'create' and data.get('category') not in {'saddle', 'bridle', 'blanket', 'boots', 'halter', 'bit', 'girth', 'other'}: raise HTTPException(422, 'Choose an equipment category.')
        if data.get('status') and data['status'] not in {'active', 'retired'}: raise HTTPException(422, 'Choose an equipment status.')
        if set(data) - recovery.FORMS['equipment']: raise HTTPException(422, 'Unsupported equipment editor field.')
    if name == 'assignment':
        if action == 'create':
            required('provider_id')
            if not await db.service_providers.find_one({'id': data['provider_id'], 'barn_id': resolve_barn_id(user)}): raise HTTPException(422, 'Select a current facility provider.')
        if data.get('interval_days') is not None and (not isinstance(data['interval_days'], (int, float)) or isinstance(data['interval_days'], bool) or data['interval_days'] < 0): raise HTTPException(422, 'The service interval must be a nonnegative number.')
        if set(data) - recovery.FORMS['assignment']: raise HTTPException(422, 'Unsupported provider assignment field.')
    if name == 'owner_status':
        required('request_id')
        status = data.get('status')
        if not isinstance(status, str) or status not in {'new', 'in_progress', 'resolved'}: raise HTTPException(422, 'Choose a request status.')
        # Everything the route would refuse is refused here first, in the route's words, so no refusal comes after the
        # receipt is claimed and leaves it pending: the note the binding passes on, an impossible move, no change.
        note = data.get('staff_note')
        if note is not None and not isinstance(note, str): raise HTTPException(422, 'staff_note must be string.')
        if isinstance(note, str) and len(note) > STAFF_NOTE_MAX: raise HTTPException(422, f'staff_note too long (max {STAFF_NOTE_MAX}).')
        request = await db.service_requests.find_one({'id': data['request_id'], 'horse_id': context['subject_id'], 'barn_id': resolve_barn_id(user), 'source': 'owner_care_ledger'}, {'_id': 0, 'status': 1})
        if not request: raise HTTPException(404, 'Owner request unavailable.')
        current = request.get('status')
        if status != current and (current, status) not in OWNER_REQUEST_TRANSITIONS: raise HTTPException(422, f'Invalid transition {current!r} → {status!r}.')
        if status == current and 'staff_note' not in data: raise HTTPException(422, 'No editable changes.')
    if name == 'community_review':
        required('record_id')
        # A note is checked before the receipt is claimed: recusal and
        # rejection both tell someone why (FF-23-R005).
        if action in {'recuse', 'reject'}: required('note')
        from core import audit, community_help as ch
        note = data.get('note')
        if note is not None and not isinstance(note, str): raise HTTPException(422, 'The note must be text.')
        if note and len(note) > ch.REVIEW_NOTE_MAX: raise HTTPException(422, f'Keep the note to {ch.REVIEW_NOTE_MAX} characters or fewer.')
        collection = 'community_help_alerts' if action == 'acknowledge' else 'community_help_reports'
        record = await db[collection].find_one({'id': data['record_id'], 'barn_id': resolve_barn_id(user)})
        if not record: raise HTTPException(404, 'Community record unavailable.')
        # Every trainer may see an alert and press Acknowledge. Refused after the claim, the action stays unconfirmed and
        # holds their whole queue; so here, with the denial the route records.
        if action == 'acknowledge' and not ch.may_acknowledge(user, record):
            await audit.record(action='community_help.denied', user=user, outcome='denied', status_code=403,
                               resource_type='community_help', resource_id='alert.acknowledge',
                               metadata={'what': 'alert.acknowledge', 'message': ch.ALERT_NOT_SENT_TO_YOU, 'alert_id': record['id']})
            raise HTTPException(403, ch.ALERT_NOT_SENT_TO_YOU)
        # The version proves the records have not moved since it was read, not that the rows on screen are that new.
        if action == 'acknowledge' and record.get('status') == ch.ALERT_ACKNOWLEDGED:
            raise HTTPException(409, 'This alert was already acknowledged. Refresh to see by whom.')
        if action in {'reject', 'recuse'} and record.get('status') != ch.REPORT_PENDING: raise HTTPException(409, REPORT_DECIDED)
        # One's own report is never offered, so it is left to the route, which records the denial of an approval.
        barred = ch.reviewer_barred(user, record) if action in {'approve', 'reject'} and record.get('reported_by_user_id') != user['id'] else None
        if barred: raise HTTPException(409, barred)
        from core import community_help_v2
        if community_help_v2.enabled(): await community_help_v2.check_review(db, resolve_barn_id(user), user, action, record)
        if action == 'approve': await _approval_preflight(db, user, record, note)
    if name == 'community_task' and action == 'report':
        from core import community_help as ch, community_help_programs as programs, community_help_v2
        barn = resolve_barn_id(user)
        task = await db.tasks.find_one({'id': context.get('subject_id'), 'barn_id': barn}, {'_id': 0})
        # The report's own gates, before the claim: a minor owner may read this task and not report it (C103).
        scope = await ch.resolve_member_scope(db, barn, user, writing=True)
        if not task or not ch.task_in_scope(scope, task):
            if task and ch.task_in_scope(await ch.resolve_member_scope(db, barn, user), task): raise HTTPException(403, NOT_YOURS_TO_RAISE)
            raise HTTPException(404, 'Task not found')
        if programs.enabled() and not programs.task_allowed(scope, task):
            raise HTTPException(403, 'This task needs a qualification your program has not given you')
        if community_help_v2.enabled():
            await community_help_v2.check_report_input(db, barn, user, task, data)
        # The route answers the same report, sent again, with the one it has; a closed task takes that for turnout only.
        sent = await db.community_help_reports.find_one({'barn_id': barn, 'task_id': task['id'], 'client_report_id': data.get('client_report_id')}, {'_id': 1})
        if task.get('status') in ch.TERMINAL_TASK_STATUSES and not (sent and task.get('category') in {'turnout_out', 'turnout_in'}):
            raise HTTPException(409, 'This task is already closed')
        if not sent and await db.community_help_reports.find_one({'barn_id': barn, 'task_id': task['id'], 'status': ch.REPORT_PENDING}, {'_id': 1}):
            raise HTTPException(409, 'A report on this task is already waiting for staff review')
    if name == 'community_alert' and action == 'alert':
        from core import community_help as ch
        barn, horse_id = resolve_barn_id(user), data.get('horse_id')
        if not ch.horse_in_scope(await ch.resolve_alert_scope(db, barn, user, writing=True), horse_id):
            if ch.horse_in_scope(await ch.resolve_alert_scope(db, barn, user), horse_id): raise HTTPException(403, NOT_YOURS_TO_RAISE)
            raise HTTPException(404, 'Horse not found')
        # A program open to every horse says nothing about one that has left.
        if not await db.horses.find_one({'id': horse_id, 'barn_id': barn}, {'_id': 1}): raise HTTPException(404, 'Horse not found')
