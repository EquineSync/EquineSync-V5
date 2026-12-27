"""PIN01: current-authority reads of ordinary explicitly addressed messages.

Each legacy message is its own immutable root. This adapter does not create
threads/replies, change seen/acknowledgment, open staff composition, or invoke
providers. Retained correspondence is not permission for future contact.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import Depends, HTTPException, Query
from fastapi.responses import JSONResponse

from core import minor_communication as minors
from core.communication_commands import require_active
from core.message_recipients import current_facility_memberships
from core.minor_safety import (
    WORKFLOW_MESSAGING, guardian_minor_workflow_gate,
    load_guardian_minor_authority_rows, minor_status_for_student,
)
from routes.admin_portal._helpers import _redact_stripe_in_string

PARTICIPANT_ROLES = frozenset({'horse_owner', 'rider', 'parent'})
PRIVATE_HEADERS = {'Cache-Control': 'no-store, private'}
CAPABILITIES = {'reply': False, 'acknowledge': False, 'download_attachments': False}
MAX_MESSAGE_ID = 256
MAX_CREATED_AT = 128
MAX_CURSOR = 4096

# G-096: a service provider's message about a horse, and an owner's question to a visit's provider. Like every row
# here they read only for someone they name, past the guardian rules (authorize_row), never by barn or role. They can't
# be replied to here, as replies hold any row with a horse (core/participant_replies.authority), except a provider's own
# message to its reader alone with COMMS_FEATURES=provider_replies on (core/provider_replies). Block is offered on a
# provider's message as on any other (core/contact_block_routes; decided 25 Dec 2026).
PROVIDER_VISIBILITY = 'provider'
HELD_CLASSES = ('announcement_id', 'broadcast_id', 'group_message_id',
                'protected_report_id', 'safeguarding_report_id', 'formal_notice_id')


def deny(status=404):
    raise HTTPException(status, 'This conversation is unavailable.', headers=PRIVATE_HEADERS)


def identifiers(value, most=50):
    if value is None:
        return []
    if not isinstance(value, list) or (most is not None and len(value) > most) or any(not isinstance(item, str) or not item.strip() for item in value):
        deny()
    return sorted(set(value))


def audience(row):
    participants = identifiers(row.get('participant_user_ids'))
    guardians = identifiers(row.get('guardian_user_ids'))
    sender, recipient = row.get('from_user_id'), row.get('to_user_id')
    if not isinstance(sender, str) or not sender or (recipient is not None and not isinstance(recipient, str)):
        deny()
    # Guardian metadata or a role/barn notice cannot manufacture a direct root.
    if not recipient and not set(participants) - {sender}:
        deny()
    return set(participants + guardians + [sender] + ([recipient] if recipient else []))


def provider_sent(row):
    """G-096: a service provider's own message, as core/provider_messaging.send_provider_message stores it. Only that
    writer sets provider_message: a client choosing visibility "provider" (POST /messages) makes no row this."""
    return row.get('visibility') == PROVIDER_VISIBILITY and row.get('provider_message') is True


def provider_row(row):
    """G-096: a provider's own message, or an owner's question to a visit's provider, as
    core/provider_service_closure.ask_question stores it (provider_visit_id: only that writer sets it on a message)."""
    visit = row.get('provider_visit_id')
    return provider_sent(row) or (row.get('visibility') == PROVIDER_VISIBILITY and isinstance(visit, str) and bool(visit))


def ordinary(row):
    return (isinstance(row.get('id'), str) and 1 <= len(row['id']) <= MAX_MESSAGE_ID
            and isinstance(row.get('created_at'), str) and 1 <= len(row['created_at']) <= MAX_CREATED_AT
            and isinstance(row.get('subject'), str) and isinstance(row.get('body'), str)
            and all(row.get(key) is None or isinstance(row[key], str) for key in ('status', 'visibility', 'communication_class', 'message_class', 'message_type'))
            and not row.get('to_role') and not row.get('deleted_at')
            and row.get('status') not in {'deleted', 'discarded', 'draft'}
            and (row.get('visibility') in {None, '', 'staff_only', 'owner_visible', 'parent_visible', 'private', 'direct'} or provider_row(row))
            and all(row.get(key) in {None, '', 'ordinary', 'ordinary_addressed', 'direct'} for key in ('communication_class', 'message_class', 'message_type'))
            and not any(row.get(key) for key in HELD_CLASSES))


async def current_context(db, user):
    require_active(user)
    if user.get('role') not in PARTICIPANT_ROLES:
        deny(403)
    fresh = await db.users.find_one({'id': user['id']}, {'_id': 0})
    if not fresh:
        deny(403)
    require_active(fresh)
    if str(fresh.get('role_status') or 'active').lower() != 'active':
        deny(403)
    barn = user.get('barn_id')
    if (not fresh.get('barn_id') or user.get('workspace') == 'private') and not user.get('active_membership_id'):
        return None
    current = await current_facility_memberships(db, user, barn)
    if not any(row.get('role') == user['role'] for row in current):
        # Explicit revoked/other-context rows dominate the stale home mirror.
        deny(403)
    facility = await db.barns.find_one({'id': barn}, {'_id': 0, 'status': 1, 'name': 1})
    if not facility or str(facility.get('status') or 'active').lower() in {'disabled', 'deleted', 'suspended', 'inactive'}:
        deny(403)
    # No new direct minor account lane at launch. Current guardian reads below
    # are separate from allowing a minor to open or initiate direct chat.
    if await minors.resolve_minor_recipients(db, barn_id=barn, user_ids=[user['id']]):
        deny(403)
    return {'barn_id': barn, 'label': safe_name(facility.get('name'), 'Selected facility')}


def safe_name(value, fallback='Member'):
    if not isinstance(value, str) or not value.strip() or '@' in value or re.search(r'\d[\d\s()+.-]{6,}\d', value):
        return fallback
    return _redact_stripe_in_string(value.strip())[:120]


def text(value):
    return _redact_stripe_in_string(value) if isinstance(value, str) else ''


def correction_lineage(row):
    """FF-28-R011: a corrected message shows every version, original first."""
    versions = row.get('correction_versions')
    if not isinstance(versions, list) or len(versions) < 2:
        return None
    return {'version': len(versions), 'corrected_at': text(row.get('corrected_at')),
            'versions': [{'version': v.get('version') if isinstance(v.get('version'), int) else index + 1,
                          'body': text(v.get('body')), 'at': text(v.get('at')), 'reason': text(v.get('reason')) or None}
                         for index, v in enumerate(versions) if isinstance(v, dict)]}


def version_source(row):
    """What a reply is bound to. A reader acknowledging a corrected message changes nothing another reader's reply was
    written against, so it can't strand one. Rows never corrected hash whole, as they always have: saved replies hold
    those versions."""
    # FF-28-R009 PR 2: a row stored asking for acknowledgment is new with that switch, so it has no saved version to
    # keep; acknowledging it never strands a reply either. The stored flag decides, never the switch.
    if not correction_lineage(row) and row.get('acknowledgment_required') is not True:
        return row
    return {key: value for key, value in row.items() if key not in ('read', 'read_by')}


async def minors_among(db, barn_id, people, known=None):
    """The minors among these people, by their own records. ``known`` keeps what one answer has read of each person, so a
    list of messages between the same people reads each person's age once. A read that fails is raised, never kept."""
    if known is None:
        return await minors.resolve_minor_recipients(db, barn_id=barn_id, user_ids=sorted(people))
    for person in sorted(people - known.keys()):
        known[person] = await minors.resolve_minor_recipients(db, barn_id=barn_id, user_ids=[person])
    return [item for person in sorted(people) for item in known[person]]


async def authorize_minors(db, user, context, row, people, *, ended_adults=False, known=None):
    """What a message asks of its reader because it names a minor, among `people` or as its student: each student's record
    is current, the guardians that messaging requires are all on the message, and a reader who is on it only as a guardian,
    or signs in as a parent, is one of them. A message that names no student asks nothing. Returns those guardians and the
    guard tokens. Also asked outside this inbox (participant_message_reads), where a rider known to be an adult asks nothing
    once their record has ended either (``ended_adults``), and a list reads each person's age once (``known``)."""
    explicit_students = identifiers(row.get('student_profile_ids'))
    singular = row.get('student_profile_id')
    if singular:
        if not isinstance(singular, str):
            deny()
        explicit_students = sorted(set([*explicit_students, singular]))
    resolved = await minors_among(db, context['barn_id'], people, known)
    student_ids, resolved_statuses = set(explicit_students), {}
    for item in resolved:
        student_id = item.get('student_profile_id')
        if not student_id:
            # Legacy user age metadata can omit the user->student mirror.
            # Resolve its exact current user link, never a name or household.
            matches = await db.student_profiles.find({'barn_id': context['barn_id'], '$or': [
                {field: item['user_id']} for field in ('user_id', 'rider_user_id', 'minor_user_id', 'student_user_id')
            ]}, {'_id': 0}).to_list(2)
            if len(matches) != 1 or not matches[0].get('id'):
                deny()
            student_id = matches[0]['id']
        student_ids.add(student_id)
        resolved_statuses[student_id] = minors._stricter(resolved_statuses.get(student_id), item.get('minor_status'))
    guarded, guard_tokens, qualified = [], [], set()
    for student_id in sorted(student_ids):
        student = await db.student_profiles.find_one({'id': student_id, 'barn_id': context['barn_id']}, {'_id': 0})
        if student and student_id in resolved_statuses:
            student = {**student, 'minor_status': minors._stricter(student.get('minor_status'), resolved_statuses[student_id])}
        adult = bool(student) and minor_status_for_student(student) == 'adult'
        if adult and ended_adults:
            continue
        if not student or student.get('deleted_at') or student.get('archived_at') or student.get('status') in {'deleted', 'inactive', 'archived'}:
            deny()
        if adult:
            continue
        guarded.append(student)
        links, consents = await load_guardian_minor_authority_rows(db, barn_id=context['barn_id'], student_profile_ids=[student_id], workflow=WORKFLOW_MESSAGING)
        gate = guardian_minor_workflow_gate(workflow=WORKFLOW_MESSAGING, students=[student], guardian_links=links,
            workflow_consents=consents, barn_id=context['barn_id'], consent_required=False,
            require_guardian_participant=False, scope_reference=row.get('id'), action='read')
        if gate['decision'] != 'allow':
            deny()
        from core.safeguarding import guardian_notice_exceptions
        withheld = await guardian_notice_exceptions(db, student_id)
        if withheld & people:
            deny()
        required = set(gate['qualifying_guardian_user_ids']) - withheld
        if not required or not required <= people:
            deny()
        # A newly linked guardian gets no silent grant to old conversations.
        qualified |= required
        guard_tokens.append(gate['state_token'])
    if guarded and user['id'] not in qualified and (user.get('role') == 'parent' or not on_it_themselves(user, row)):
        deny()
    return qualified, guard_tokens


def on_it_themselves(user, row):
    """Whether the reader wrote the message, was sent it or takes part in it, not only as somebody's guardian."""
    return (row.get('from_user_id') == user['id'] or row.get('to_user_id') == user['id']
            or user['id'] in identifiers(row.get('participant_user_ids'), most=None))


async def authorize_row(db, user, context, row):
    if not row or row.get('barn_id') != context['barn_id'] or not ordinary(row):
        deny()
    people = audience(row)
    if user['id'] not in people:
        deny()
    qualified, guard_tokens = await authorize_minors(db, user, context, row, people)
    if not on_it_themselves(user, row) and user['id'] not in qualified:
        deny()
    return people, guard_tokens


async def project(db, user, context, row, *, include_replies=True, scan_filter=True):
    """``scan_filter`` (FF-31-R002 PR B): with the gate on, list only clean files. A caller that only checks whether
    a file belongs to the conversation, and releases nothing, passes False."""
    if include_replies and row.get("participant_reply_v1"):
        deny()
    originals = await db.messages.find({'id': row['id'], 'barn_id': context['barn_id']}, {'_id': 0}).to_list(2)
    if len(originals) != 1:
        deny()
    if originals[0] != row:
        raise HTTPException(409, 'This conversation changed. Reload the current Inbox.', headers=PRIVATE_HEADERS)
    people, guards = await authorize_row(db, user, context, row)
    users = await db.users.find({'id': {'$in': sorted(people)}}, {'_id': 0, 'id': 1, 'full_name': 1}).to_list(50)
    labels = {person['id']: safe_name(person.get('full_name')) for person in users}
    attachments = []
    refs = row.get('attachments')
    if isinstance(refs, list):
        requested = [item['id'] for item in refs[:50] if isinstance(item, dict) and isinstance(item.get('id'), str)]
        from core import attachment_scan
        # FF-31-R002 PR C (attachment_read_recheck): every file as it stands now. A withheld one shows as a placeholder
        # (attachment_scan.placeholder: never its own name, type or size); a file that isn't readable yet is left out,
        # as PR B leaves it.
        recheck = scan_filter and attachment_scan.recheck_enabled()
        scan = attachment_scan.clean_clause() if scan_filter and not recheck else {}
        assets = await db.message_attachments.find({'id': {'$in': requested}, 'message_id': row['id'], 'barn_id': context['barn_id'], 'status': 'uploaded', **scan}, {'_id': 0, 'id': 1, 'filename': 1, 'mime_type': 1, 'byte_size': 1, 'scan_state': 1, 'scan_legacy': 1, 'withheld': 1, 'scan_result.evidence.bound': 1}).to_list(None if recheck else 50)
        # A file is judged once, by id, whatever copies it has (review 1): any withheld copy withholds it. With the
        # recheck every copy is read first (4972799303: at most 50 ids on one message, but legacy duplicates of one id
        # must not push another file out), and the files shown are one per id, so never more than the 50 asked for.
        held = await attachment_scan.withheld_ids(db, requested) if recheck else set()
        attachments, shown = [], set()
        for asset in assets:
            ident = asset.get('id')
            if recheck and (not isinstance(ident, str) or ident in shown):
                continue
            if recheck and (ident in held or attachment_scan.withheld(asset)):
                attachments.append(attachment_scan.placeholder(asset))
                shown.add(ident)
            elif ((not recheck or attachment_scan.readable(asset))
                  and isinstance(asset.get('filename'), str) and isinstance(asset.get('mime_type'), str)
                  and type(asset.get('byte_size')) is int and asset['byte_size'] >= 0):
                attachments.append({key: asset.get(key) for key in ('id', 'filename', 'mime_type', 'byte_size')})
                shown.add(ident)
    # Labels/assets and guardian checks await other source reads. Re-read the
    # persisted message before releasing content; a stale local row cannot
    # preserve an audience or ordinary classification that has since changed.
    current_rows = await db.messages.find({'id': row['id'], 'barn_id': context['barn_id']}, {'_id': 0}).to_list(2)
    if len(current_rows) != 1:
        deny()
    current_row = current_rows[0]
    current_people, current_guards = await authorize_row(db, user, context, current_row)
    if current_people != people or current_guards != guards:
        deny()
    if current_row != row:
        raise HTTPException(409, 'This conversation changed. Reload the current Inbox.', headers=PRIVATE_HEADERS)
    # Authorizing a guarded row itself awaits current relationship evidence.
    # Hold if the source changed during those reads as well.
    final_rows = await db.messages.find({'id': row['id'], 'barn_id': context['barn_id']}, {'_id': 0}).to_list(2)
    if len(final_rows) != 1 or final_rows[0] != current_row:
        raise HTTPException(409, 'This conversation changed. Reload the current Inbox.', headers=PRIVATE_HEADERS)
    message = {'id': row['id'], 'author': {'name': labels.get(row['from_user_id'], 'Member'), 'is_self': row['from_user_id'] == user['id']},
               'subject': text(row.get('subject')), 'body': text(row.get('body')), 'created_at': row['created_at'], 'state': 'stored', 'attachments': attachments}
    from core import directory_shares  # FF-27 D5 (switched): the listing it shares, as the directory shows it now
    shared = await directory_shares.card_for(db, row)
    if shared:
        message[directory_shares.CARD] = shared
    correction = correction_lineage(row)
    capabilities = dict(CAPABILITIES)
    if correction:
        from core.provider_messaging import acknowledged_current  # call time: harnesses stub other core modules
        message['correction'] = {**correction, 'acknowledged': acknowledged_current(row, user['id'])}
        # Only a corrected message, and only a reader's (or, below, one that asks for it).
        capabilities['acknowledge'] = row['from_user_id'] != user['id']
    from core import message_ack_required  # FF-28-R009 PR 2 (switched): a message that asks for acknowledgment
    # Only of a reader it counted as asked when it was sent; anyone else, the author included, reads a plain message.
    if await message_ack_required.asked(db, row, user['id']):
        from core.provider_messaging import acknowledged_current
        message['acknowledgment'] = {'requested': True, 'acknowledged': acknowledged_current(row, user['id'])}
        capabilities['acknowledge'] = row['from_user_id'] != user['id']
    version = hashlib.sha256(json.dumps([user['id'], user['role'], context['barn_id'], version_source(row), guards], sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()
    result = {'conversation_id': row['id'], 'root_message_id': row['id'], 'lineage_kind': 'legacy_message_root',
            'context': dict(context), 'context_version': version,
            'participants': [{'name': labels.get(uid, 'Member'), 'is_self': uid == user['id']} for uid in sorted(people)],
            'messages': [message], 'capabilities': capabilities}
    if include_replies:
        from core.participant_replies import augment
        return await augment(db, user, context, row, result, scan_filter=scan_filter)
    return result


def cursor_cipher():
    from core.auth import JWT_SECRET
    return AESGCM(hashlib.sha256(b'EquineSync participant inbox cursor v1\0' + JWT_SECRET.encode()).digest())


def cursor_aad(user, context):
    return json.dumps([user['id'], user['role'], context['barn_id']], separators=(',', ':')).encode()


def encode_cursor(user, context, row):
    nonce = os.urandom(12)
    value = json.dumps({'v': 1, 'at': row['created_at'], 'id': row['id']}, ensure_ascii=False, separators=(',', ':')).encode()
    cursor = base64.urlsafe_b64encode(nonce + cursor_cipher().encrypt(nonce, value, cursor_aad(user, context))).decode().rstrip('=')
    if len(cursor) > MAX_CURSOR:
        raise HTTPException(409, 'This Inbox page changed. Reload the current Inbox.', headers=PRIVATE_HEADERS)
    return cursor


def decode_cursor(user, context, value):
    try:
        if len(value) > MAX_CURSOR:
            raise ValueError()
        raw = base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))
        data = json.loads(cursor_cipher().decrypt(raw[:12], raw[12:], cursor_aad(user, context)))
        if (not isinstance(data, dict) or set(data) != {'v', 'at', 'id'} or type(data['v']) is not int or data['v'] != 1
                or not isinstance(data['id'], str) or not 1 <= len(data['id']) <= MAX_MESSAGE_ID
                or not isinstance(data['at'], str) or not 1 <= len(data['at']) <= MAX_CREATED_AT):
            raise ValueError()
        return data
    except Exception:
        raise HTTPException(422, 'This Inbox page is unavailable. Reload the current Inbox.', headers=PRIVATE_HEADERS) from None


def register_read_routes(router, db, get_current_user):
    @router.get('/messages/inbox')
    async def participant_inbox(cursor: str | None = None, limit: int = Query(25, ge=1, le=50), view: str | None = None,
                                user=Depends(get_current_user)):
        # FF-28-R001 Unread (switched): only the conversations with a message this reader was sent and hasn't opened.
        # The view is answered first, so a reader with no facility gets the same 404 or 422 as everyone else.
        from core import message_unread
        unread = message_unread.wanted(view)
        context = await current_context(db, user)
        if context is None:
            return JSONResponse({'scope': 'ordinary_addressed', 'state': 'context_required', 'items': [], 'next_cursor': None}, headers=PRIVATE_HEADERS)
        # Pagination keys must satisfy the same bounds ordinary() already
        # requires. Invalid legacy keys are never eligible conversations and
        # must not generate an unusable cursor before later valid messages.
        # The conditional string input also keeps malformed BSON values safe
        # regardless of Mongo's predicate evaluation order.
        query = {'barn_id': context['barn_id'], 'participant_reply_v1': {'$exists': False}, 'id': {'$type': 'string', '$ne': ''}, 'created_at': {'$type': 'string', '$ne': ''},
                 '$expr': {'$and': [
                     {'$eq': [{'$type': '$id'}, 'string']},
                     {'$eq': [{'$type': '$created_at'}, 'string']},
                     {'$lte': [{'$strLenCP': {'$cond': [{'$eq': [{'$type': '$id'}, 'string']}, '$id', '']}}, MAX_MESSAGE_ID]},
                     {'$lte': [{'$strLenCP': {'$cond': [{'$eq': [{'$type': '$created_at'}, 'string']}, '$created_at', '']}}, MAX_CREATED_AT]},
                 ]},
                 '$or': [{'from_user_id': user['id']}, {'to_user_id': user['id']}, {'participant_user_ids': user['id']}, {'guardian_user_ids': user['id']}]}
        if cursor:
            previous = decode_cursor(user, context, cursor)
            query = {'$and': [query, {'$or': [{'created_at': {'$lt': previous['at']}}, {'created_at': previous['at'], 'id': {'$lt': previous['id']}}]}]}
        # Unread: when this list was read, for Mark all as read; then the reader's mark, read once. After a mark, only the
        # conversations it may leave open are read, so a long history all marked reads as nothing unread.
        as_of = message_unread.read_time() if unread else None
        mark = await message_unread.read_mark(db, context['barn_id'], user['id']) if unread else None
        if mark is not None:
            after = await message_unread.conversations_after(db, context['barn_id'], user['id'], mark)
            if after is not None:
                query = {'$and': [query, {'id': {'$in': after}}]}
        rows = await db.messages.find(query, {'_id': 0}).sort([('created_at', -1), ('id', -1)]).to_list(101)
        # Unread: a conversation with nothing unread in what it shows is skipped before the cost of projecting it. The
        # whole page is decided at once (its replies, then the opened record), not per conversation.
        unread_roots = await message_unread.unread_conversations(db, context['barn_id'], user['id'], rows[:100], mark) if unread else None
        scanned, items = [], []
        for row in rows[:100]:
            scanned.append(row)
            if unread and row.get('id') not in unread_roots:
                continue
            try:
                item = await project(db, user, context, row)
            except HTTPException as error:
                if error.status_code != 404:
                    raise
                continue
            items.append(item)
            if len(items) == limit:
                break
        more = bool(scanned and (len(scanned) < len(rows)))
        next_cursor = encode_cursor(user, context, scanned[-1]) if more else None
        # A bounded page containing held rows does not assert the whole Inbox
        # is empty. Cursor internals are encrypted, not private record hints.
        state = 'loaded' if items else 'partial_page' if next_cursor else 'empty'
        if await current_context(db, user) != context:
            deny(403)
        body = {'scope': 'ordinary_addressed', 'state': state, 'items': items, 'next_cursor': next_cursor}
        if unread:
            body['unread_as_of'] = as_of
        return JSONResponse(body, headers=PRIVATE_HEADERS)

    # Query alias transports opaque legacy ids containing slashes unchanged.
    # Both routes share the exact same current-authority resolver.
    @router.get('/messages/conversation')
    @router.get('/messages/conversations/{conversation_id}')
    async def participant_conversation(conversation_id: str, user=Depends(get_current_user)):
        context = await current_context(db, user)
        if context is None:
            deny()
        rows = await db.messages.find({'id': conversation_id, 'barn_id': context['barn_id']}, {'_id': 0}).to_list(2)
        if len(rows) != 1:
            deny()
        result = await project(db, user, context, rows[0])
        from core import message_opens  # call time: harnesses stub other core modules
        await message_opens.mark_reader_view(db, user, context['barn_id'], result)   # FF-28-R009 PR 1 (dormant)
        from core import contact_block_routes  # FF-28-R008 (dormant): Block on the messages you received
        await contact_block_routes.mark_thread(db, user, context, result)
        if await current_context(db, user) != context:
            deny(403)
        return JSONResponse(result, headers=PRIVATE_HEADERS)
