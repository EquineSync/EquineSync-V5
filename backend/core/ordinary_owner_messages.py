"""PIN03 prerequisite reads and an explicit held ordinary initialization.

No command/message/notice is written here. New initialization stays held until
the common composer's guarded-source writers have a coordinated protocol.
Existing contextual drafts and the participant reply adapter are unchanged.
"""
from __future__ import annotations

from fastapi import Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr, StrictBool
from typing import Literal
from pymongo.errors import PyMongoError
from pymongo.read_concern import ReadConcern

from core import attachment_scan, barn_scope, message_recipients as contacts, participant_inbox as inbox
from core.communication_commands import fingerprint, require_active, request_key
from core.minor_safety import minor_status_for_student
from core import participant_replies as replies
from core.account_context import normalize_memberships_for_user

HELD_CODE = 'ordinary_initialization_authority_pending'
POLICY_FIELDS = ('id', 'barn_id', 'role', 'full_name', 'role_status', 'status', 'account_status',
                 'disabled', 'minor_status', 'birthdate', 'student_profile_id')
LINK_FIELDS = ('user_id', 'rider_user_id', 'minor_user_id', 'student_user_id', 'linked_user_id')


def held():
    raise HTTPException(409, {'code': HELD_CODE,
        'message': 'Starting an ordinary conversation is not available yet. Keep this private draft; nothing was sent.'},
        headers=inbox.PRIVATE_HEADERS)


def adult_evidence(person, explicit, profiles, riders, barn_id, role):
    """Same canonical membership normalization over a complete read snapshot."""
    require_active(person)
    # Keep canonical Mongo equality matches as held evidence. A malformed
    # matching account/member identity must not be omitted or coerced into
    # a positive scalar adult association.
    if not isinstance(person.get('id'), str) or not person['id'] or any(
            row.get('user_id') != person['id'] for row in explicit):
        inbox.deny()
    if (str(person.get('role_status') or 'active').lower() != 'active'
            or minor_status_for_student(person) != 'adult' or person.get('student_profile_id')):
        inbox.deny()
    if not explicit or len(explicit) > 100:
        inbox.deny()
    current = [row for row in normalize_memberships_for_user(explicit, person)
               if row.get('account_type') == 'facility'
               and (row.get('barn_id') or row.get('account_id')) == barn_id
               and row.get('membership_status') == 'active'
               and str(row.get('role_status') or 'active').lower() == 'active'
               and row.get('role') == role]
    if not current:
        inbox.deny()
    # Contradictory or linked student evidence does not become adult merely
    # because an account mirror says adult. This prerequisite opens no
    # student/guardian-purpose lane, even when such a profile is adult.
    if profiles:
        inbox.deny()
    if len(riders) > 2 or any(row.get('student_profile_id') or minor_status_for_student(row) != 'adult' for row in riders):
        inbox.deny()
    for row in riders:
        if any(row.get(key) is not None and not isinstance(row.get(key), str) for key in (*LINK_FIELDS, 'id', 'account_user_id')):
            inbox.deny()
        linked = {row.get(key) for key in (*LINK_FIELDS, 'account_user_id') if isinstance(row.get(key), str) and row.get(key)}
        if linked and linked != {person['id']}:
            inbox.deny()
    return fingerprint([
        {key: person.get(key) for key in POLICY_FIELDS},
        sorted(current, key=lambda row: str(row.get('id'))),
        [{key: row.get(key) for key in (*POLICY_FIELDS, *LINK_FIELDS, 'account_user_id')} for row in riders],
    ])


async def adult(db, uid, barn_id, role):
    """Positive account/current membership evidence; never age-by-role."""
    person = await replies.unique(db, 'users', {'id': uid})
    explicit = await db.account_memberships.find({'user_id': uid}, {'_id': 0}).to_list(101)
    profiles = await db.student_profiles.find({'$or': [{field: uid} for field in LINK_FIELDS]}).to_list(3)
    riders = await db.riders.find({'$or': [{field: uid} for field in (*LINK_FIELDS, 'id', 'account_user_id')]}).to_list(3)
    return adult_evidence(person, explicit, profiles, riders, barn_id, role)


async def staff_context(db, user):
    if user.get('role') not in barn_scope.BARN_STAFF_ROLES or not user.get('barn_id') or user.get('workspace') == 'private':
        inbox.deny(403)
    await adult(db, user['id'], user['barn_id'], user['role'])
    context = await replies.staff_asset_context(db, user)
    return context


async def contact_snapshot(db, user):
    """Exact current permitted graph only; no users/owners directory query."""
    context = await staff_context(db, user)
    actor_token = await adult(db, user['id'], context['barn_id'], user['role'])
    horses, truncated = await contacts.authorized_horses(db, user)
    choices, target_tokens = {}, {}
    for horse in sorted(horses, key=lambda row: str(row.get('id'))):
        scope = await contacts.recipient_scope(db, user, horse['id'])
        for person in scope['contacts']:
            recipient_id = person['user_id']
            if person['relation'] != 'owner' or person['role'] != 'horse_owner' or recipient_id in choices:
                continue
            if person.get('guardian_user_ids') or person.get('student_profile_ids'):
                continue
            if len(choices) >= 100:
                truncated = True
                continue
            if recipient_id not in target_tokens:
                try:
                    target_tokens[recipient_id] = await adult(db, recipient_id, context['barn_id'], 'horse_owner')
                except HTTPException as error:
                    if error.status_code not in {403, 404, 409}:
                        raise
                    target_tokens[recipient_id] = None
            target_token = target_tokens[recipient_id]
            if target_token is None:
                continue
            version = fingerprint([user['id'], user['role'], context, recipient_id,
                                   actor_token, target_token, scope['context_version']])
            task = None
            if user['role'] not in barn_scope.BARN_MANAGEMENT_ROLES and user['role'] != 'trainer':
                # The shared discovery projection intentionally omits task IDs.
                # Select a positive source witness with the same current task
                # predicate so the final snapshot can verify that exact task.
                task_rows = await db.tasks.find({
                    'barn_id': context['barn_id'], 'linked_horse_ids': horse['id'],
                    'status': {'$in': contacts.OPEN_TASK_STATES},
                    'archived_at': {'$in': [None, '']}, 'deleted_at': {'$in': [None, '']},
                    '$or': [{'assignee_user_id': user['id']},
                            {'assignee_user_id': {'$in': [None, '']}, 'assignee_role': user['role']}],
                }, {'_id': 0}).sort('id', 1).to_list(2)
                task = next((row for row in task_rows if isinstance(row.get('id'), str) and row['id']), None)
                if task is None:
                    continue
            choices[recipient_id] = {'recipient_id': recipient_id, 'name': inbox.safe_name(person['name']),
                                     'position': 'Horse Owner', 'contact_version': version,
                                     '_witness': {'horse': horse, 'task_id': task.get('id') if task else None,
                                                  'actor_token': actor_token, 'target_token': target_token}}
    if await staff_context(db, user) != context:
        inbox.deny(403)
    return choices, truncated


async def contact_scope(db, user, recipient_id):
    choices, truncated = await contact_snapshot(db, user)
    if recipient_id in choices:
        # No send uses this discovery token; initialization remains held.
        return choices[recipient_id], truncated
    inbox.deny()


async def recipient_choices(db, user, q='', position=''):
    context = await staff_context(db, user)
    if position.strip().lower().replace(' ', '_') not in {'', 'horse_owner'}:
        return {'scope': 'current_adult_horse_owner_contacts', 'state': 'empty',
                'recipients': [], 'truncated': False, 'can_initiate': False, 'hold_code': HELD_CODE}
    discovered, truncated = await contact_snapshot(db, user)
    choices = [choice for choice in discovered.values()
               if q.strip().casefold() in (choice['name'] + ' ' + choice['position']).casefold()]
    choices.sort(key=lambda row: (row['name'].casefold(), row['recipient_id']))
    truncated = truncated or len(choices) > 25
    choices = choices[:25]
    # Revalidate every returned choice after all discovery awaits; any change
    # asks for fresh review rather than releasing a former contact token.
    current, more = await contact_snapshot(db, user)
    truncated = truncated or more
    for choice in choices:
        if current.get(choice['recipient_id']) != choice:
            raise HTTPException(409, 'The available contacts changed. Refresh the current context.', headers=inbox.PRIVATE_HEADERS)
    await validate_contacts_snapshot(db, user, context, choices)
    return {'scope': 'current_adult_horse_owner_contacts',
            'state': 'loaded' if choices else 'partial_page' if truncated else 'empty',
            'recipients': [{key: value for key, value in choice.items() if not key.startswith('_')} for choice in choices],
            'truncated': truncated, 'can_initiate': False, 'hold_code': HELD_CODE}


def lookup(collection, pipeline, alias, variables=None):
    value = {'from': collection, 'pipeline': pipeline, 'as': alias}
    if variables is not None:
        value['let'] = variables
    return {'$lookup': value}


def policy_lookups(ids):
    """Bounded joined authority data in one snapshot command, no directory."""
    variables = {'people': ids}
    def match(fields, *, include_ambiguous_arrays=False):
        terms = []
        for field in fields:
            scalar = {'$in': ['$' + field, '$$people']}
            # Existing resolver queries can match array-valued malformed
            # linkage. Include it as held evidence; do not let aggregation
            # scalar equality silently remove a stricter source row.
            terms.append({'$cond': [{'$isArray': '$' + field},
                {'$gt': [{'$size': {'$setIntersection': ['$' + field, '$$people']}}, 0]},
                scalar]} if include_ambiguous_arrays else scalar)
        return {'$match': {'$expr': {'$or': terms}}}
    people = lookup('users', [match(('id',), include_ambiguous_arrays=True), {'$project': {'_id': 0, **{key: 1 for key in POLICY_FIELDS}}}, {'$limit': 102}], '_people', variables)
    members = lookup('account_memberships', [match(('user_id',), include_ambiguous_arrays=True), {'$project': {'_id': 0}}, {'$limit': 5101}], '_members', variables)
    profiles = lookup('student_profiles', [match(LINK_FIELDS, include_ambiguous_arrays=True), {'$project': {'_id': 0, **{key: 1 for key in (*POLICY_FIELDS, *LINK_FIELDS)}}}, {'$limit': 3}], '_profiles', variables)
    riders = lookup('riders', [match((*LINK_FIELDS, 'id', 'account_user_id'), include_ambiguous_arrays=True), {'$project': {'_id': 0, **{key: 1 for key in (*POLICY_FIELDS, *LINK_FIELDS, 'account_user_id')}}}, {'$limit': 154}], '_riders', variables)
    return [people, members, profiles, riders]


async def snapshot_rows(collection, pipeline):
    try:
        # A single snapshot aggregation supplies the final release inputs.
        # There are no later source awaits before DTO release. Unsupported
        # topology/read concern is a hold, never a sequential read fallback.
        return await collection.with_options(read_concern=ReadConcern('snapshot')).aggregate(pipeline).to_list(2)
    except PyMongoError:
        raise HTTPException(503, 'The current conversation context could not be verified. Refresh later; nothing was sent.', headers=inbox.PRIVATE_HEADERS) from None


def snapshot_person(blob, uid, barn_id, role):
    def linked(row, fields):
        return any(row.get(field) == uid or (isinstance(row.get(field), list) and uid in row[field]) for field in fields)
    rows = [row for row in blob['_people'] if linked(row, ('id',))]
    if len(rows) != 1 or rows[0].get('id') != uid:
        inbox.deny()
    profiles = [row for row in blob['_profiles'] if linked(row, LINK_FIELDS)]
    riders = [row for row in blob['_riders'] if linked(row, (*LINK_FIELDS, 'id', 'account_user_id'))]
    members = [row for row in blob['_members'] if linked(row, ('user_id',))]
    return adult_evidence(rows[0], members, profiles, riders, barn_id, role)


def available_facility(row):
    if str(row.get('status') or 'active').lower() in {'disabled', 'deleted', 'suspended', 'inactive'}:
        inbox.deny(403)


async def validate_contacts_snapshot(db, user, context, choices):
    ids = [user['id'], *[choice['recipient_id'] for choice in choices]]
    horse_ids = [choice['_witness']['horse']['id'] for choice in choices]
    task_ids = [choice['_witness']['task_id'] for choice in choices if choice['_witness']['task_id']]
    pipeline = [{'$match': {'id': context['barn_id']}}, {'$limit': 2}, *policy_lookups({'$literal': ids}),
        lookup('horses', [{'$match': {'id': {'$in': horse_ids}, 'barn_id': context['barn_id']}}, {'$project': {'_id': 0}}, {'$limit': 51}], '_horses'),
        lookup('tasks', [{'$match': {'id': {'$in': task_ids}, 'barn_id': context['barn_id']}}, {'$project': {'_id': 0}}, {'$limit': 51}], '_tasks')]
    rows = await snapshot_rows(db.barns, pipeline)
    if len(rows) != 1:
        inbox.deny(403)
    source = rows[0]
    available_facility(source)
    actor = snapshot_person(source, user['id'], context['barn_id'], user['role'])
    if inbox.safe_name(source.get('name'), 'Selected facility') != context['label']:
        inbox.deny()
    for choice in choices:
        target = snapshot_person(source, choice['recipient_id'], context['barn_id'], 'horse_owner')
        witness = choice['_witness']
        current = [row for row in source['_horses'] if row.get('id') == witness['horse']['id']]
        if len(current) != 1 or current[0] != witness['horse'] or actor != witness['actor_token'] or target != witness['target_token']:
            inbox.deny()
        if witness['task_id']:
            tasks = [row for row in source['_tasks'] if row.get('id') == witness['task_id']]
            if len(tasks) != 1:
                inbox.deny()
            task = tasks[0]
            if (task.get('status') not in contacts.OPEN_TASK_STATES or task.get('archived_at') or task.get('deleted_at')
                    or witness['horse']['id'] not in (task.get('linked_horse_ids') or [])
                    or not (task.get('assignee_user_id') == user['id'] or (
                        not task.get('assignee_user_id') and task.get('assignee_role') == user['role']))):
                inbox.deny()


class OrdinaryIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    intent: Literal['new_ordinary']
    request_id: StrictStr = Field(min_length=6, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    recipient_id: StrictStr = Field(min_length=1, max_length=100)
    expected_contact_version: StrictStr = Field(min_length=64, max_length=64)
    subject: StrictStr = Field(min_length=1, max_length=160)
    body: StrictStr = Field(min_length=1, max_length=4000)
    confirmed: StrictBool


async def initialize(db, user, payload):
    if payload['confirmed'] is not True:
        raise HTTPException(422, 'Confirm the reviewed conversation.', headers=inbox.PRIVATE_HEADERS)
    if not payload['subject'].strip() or not payload['body'].strip():
        raise HTTPException(422, 'Review the subject and text.', headers=inbox.PRIVATE_HEADERS)
    request_key(user, payload['request_id'], 'message')
    choice, _ = await contact_scope(db, user, payload['recipient_id'])
    if choice['contact_version'] != payload['expected_contact_version']:
        raise HTTPException(409, 'The available contact changed. Keep the private draft and review the recipient.', headers=inbox.PRIVATE_HEADERS)
    # No canonical writer is called before its required source protocols are
    # coordinated. A matching token is not consent or a completed send.
    held()


async def initialization_receipt(db, user, request_id):
    context = await staff_context(db, user)
    request_key(user, request_id, 'message')
    # This tranche cannot create an ordinary-init command. In particular, a
    # legacy command under the same id is not proof of this new typed intent.
    # Do not release an old/foreign root ID from the unscoped legacy receipt.
    if await staff_context(db, user) != context:
        inbox.deny(403)
    return {'state': 'not_attempted', 'request_id': request_id, 'hold_code': HELD_CODE,
            'outcome': 'not_sent', 'notification': {'status': 'not_emitted'},
            'external_channels': 'not_requested'}


async def staff_read(db, user, root_id):
    context = await staff_context(db, user)
    pipeline = [{'$match': {'id': root_id, 'barn_id': context['barn_id']}}, {'$limit': 2},
        *policy_lookups(['$from_user_id', '$to_user_id']),
        lookup('barns', [{'$match': {'id': context['barn_id']}}, {'$limit': 2}], '_facility'),
        lookup('message_send_commands', [{'$match': {'$expr': {'$eq': ['$_id', '$$key']}}}, {'$limit': 2}], '_root_proof', {'key': '$send_command_key'}),
        lookup('messages', [{'$match': {'$expr': {'$and': [{'$eq': ['$barn_id', {'$literal': context['barn_id']}]}, {'$eq': ['$inbox_root_id', '$$root']}, {'$eq': ['$participant_reply_v1', True]}]}}},
                            {'$sort': {'created_at': 1, 'id': 1}}, {'$limit': replies.MAX_REPLIES + 1}], '_children', {'root': '$id'}),
        lookup('message_send_commands', [{'$match': {'$expr': {'$in': ['$_id', '$$keys']}}}, {'$limit': replies.MAX_REPLIES + 1}], '_child_proofs', {'keys': '$_children.send_command_key'}),
        # FF-31-R002 PR C: with the recheck on, every file is read as it stands, and judged below.
        lookup('message_attachments', [{'$match': {'$expr': {'$in': ['$message_id', '$$keys']}, 'barn_id': context['barn_id'], 'status': 'uploaded', **({} if attachment_scan.recheck_enabled() else attachment_scan.clean_clause())}},
                                     {'$project': {'_id': 0, 'id': 1, 'message_id': 1, 'filename': 1, 'mime_type': 1, 'byte_size': 1, 'scan_state': 1, 'scan_legacy': 1, 'withheld': 1, 'scan_result.evidence.bound': 1}}, {'$limit': 1001}], '_assets',
               {'keys': {'$concatArrays': [['$id'], '$_children.id']}})]
    rows = await snapshot_rows(db.messages, pipeline)
    if len(rows) != 1:
        inbox.deny()
    source = rows[0]
    root = {key: value for key, value in source.items() if key not in {'_people', '_members', '_profiles', '_riders', '_facility', '_root_proof', '_children', '_child_proofs', '_assets'}}
    if (root.get('from_user_id') != user['id'] or root.get(replies.MARKER)
            or not barn_scope.message_visible_to(user, root) or not inbox.ordinary(root)
            or any(root.get(key) for key in ('horse_id', 'student_profile_id', 'student_profile_ids', 'program_id', 'provider_user_id'))):
        inbox.deny()
    people = inbox.audience(root)
    if len(people) != 2 or user['id'] not in people or len(source['_facility']) != 1:
        inbox.deny()
    available_facility(source['_facility'][0])
    context = {'barn_id': context['barn_id'], 'label': inbox.safe_name(source['_facility'][0].get('name'), 'Selected facility')}
    target = next(uid for uid in people if uid != user['id'])
    actor_token = snapshot_person(source, user['id'], context['barn_id'], user['role'])
    target_token = snapshot_person(source, target, context['barn_id'], 'horse_owner')
    if len(source['_root_proof']) != 1:
        inbox.deny()
    proof = source['_root_proof'][0]
    if (proof.get('state') != 'completed' or proof.get('actor_id') != user['id']
            or proof.get('resource_id') != root_id or proof.get('barn_id') != context['barn_id']
            or proof.get('action') not in {None, 'message'}):
        inbox.deny()
    if len(source['_children']) > replies.MAX_REPLIES or len(source['_assets']) > 1000:
        raise HTTPException(409, 'This conversation needs a bounded history review.', headers=inbox.PRIVATE_HEADERS)
    messages, seen = [], {root_id}
    # FF-31-R002 PR C: a file is judged once, by id, whatever copies it has (review 1).
    recheck = attachment_scan.recheck_enabled()
    held = await attachment_scan.withheld_ids(db, [item.get('id') for item in source['_assets']]) if recheck else set()
    labels = {row['id']: inbox.safe_name(row.get('full_name')) for row in source['_people']}
    from core import directory_shares  # call time: harnesses stub core modules
    for row in [root, *source['_children']]:
        if (not inbox.ordinary(row) or inbox.audience(row) != people
                or any(row.get(key) for key in ('horse_id', 'student_profile_id', 'student_profile_ids', 'program_id', 'provider_user_id'))):
            inbox.deny()
        if row is not root:
            proofs = [item for item in source['_child_proofs'] if item.get('_id') == row.get('send_command_key')]
            if len(proofs) != 1 or row.get('inbox_parent_id') not in seen:
                inbox.deny()
            command = proofs[0]
            if (command.get('action') != replies.ACTION or command.get('state') != 'completed'
                    or command.get('barn_id') != context['barn_id'] or command.get('root_id') != root_id
                    or command.get('resource_id') != row.get('id') or command.get('actor_id') != row.get('from_user_id')
                    or command.get('parent_id') != row.get('inbox_parent_id')):
                inbox.deny()
        refs = row.get('attachments') or []
        requested = {item['id'] for item in refs[:50] if isinstance(item, dict) and isinstance(item.get('id'), str)} if isinstance(refs, list) else set()
        assets, shown = [], set()
        for item in source['_assets']:
            if item.get('message_id') != row['id'] or item.get('id') not in requested:
                continue
            if recheck and item['id'] in shown:
                continue
            if recheck and (item['id'] in held or attachment_scan.withheld(item)):   # a placeholder, never its own name
                assets.append(attachment_scan.placeholder(item))
                shown.add(item['id'])
            elif (attachment_scan.readable(item) and isinstance(item.get('filename'), str)
                  and isinstance(item.get('mime_type'), str) and type(item.get('byte_size')) is int
                  and item['byte_size'] >= 0):
                assets.append({key: item.get(key) for key in ('id', 'filename', 'mime_type', 'byte_size')})
                shown.add(item['id'])
        item = {'id': row['id'], 'author': {'name': labels.get(row['from_user_id'], 'Member'), 'is_self': row['from_user_id'] == user['id']},
                'subject': inbox.text(row['subject']), 'body': inbox.text(row['body']), 'created_at': row['created_at'], 'state': 'stored', 'attachments': assets}
        if row is not root:
            item['parent_message_id'] = row['inbox_parent_id']
        shared = await directory_shares.card_for(db, row)   # FF-27 D5 (switched): the listing it shares, as shown now
        if shared:
            item[directory_shares.CARD] = shared
        correction = inbox.correction_lineage(row)
        if correction:
            item['correction'] = correction
        messages.append(item)
        seen.add(row['id'])
    return {'conversation_id': root_id, 'root_message_id': root_id,
            'lineage_kind': 'legacy_root_with_replies' if source['_children'] else 'legacy_message_root',
            'context': context, 'context_version': fingerprint([user['id'], user['role'], root, source['_children'], actor_token, target_token]),
            'participants': [{'name': labels.get(uid, 'Member'), 'is_self': uid == user['id']} for uid in sorted(people)],
            'messages': messages, 'capabilities': dict(inbox.CAPABILITIES)}


def register_routes(router, db, get_current_user):
    @router.get('/messages/ordinary-recipients')
    async def ordinary_recipient_choices(q: str = Query('', max_length=80), position: str = Query('', max_length=40), user=Depends(get_current_user)):
        return JSONResponse(await recipient_choices(db, user, q, position), headers=inbox.PRIVATE_HEADERS)

    @router.post('/messages/ordinary', status_code=201)
    async def ordinary_initialize(body: OrdinaryIn, user=Depends(get_current_user)):
        return JSONResponse(await initialize(db, user, body.model_dump()), status_code=201, headers=inbox.PRIVATE_HEADERS)

    @router.get('/messages/ordinary-send-receipts/{request_id}')
    async def ordinary_receipt(request_id: str, user=Depends(get_current_user)):
        return JSONResponse(await initialization_receipt(db, user, request_id), headers=inbox.PRIVATE_HEADERS)

    @router.get('/messages/staff-conversation')
    async def ordinary_staff_conversation(conversation_id: str = Query(min_length=1, max_length=256), user=Depends(get_current_user)):
        return JSONResponse(await staff_read(db, user, conversation_id), headers=inbox.PRIVATE_HEADERS)
