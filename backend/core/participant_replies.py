"""PIN02 first API slice: current explicit adult ordinary replies, in-app only.

Minor/unknown and domain-specific contact purposes remain held while their
coordinated authority-writer fences are implemented. Retained read is separate
from new contact. Database-only transaction retries never dispatch a channel.
"""
from __future__ import annotations

from datetime import datetime, timezone
from copy import deepcopy
import hashlib
import json
import logging

from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from pymongo.errors import PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core.communication_commands import request_key, fingerprint, require_active
from core import participant_inbox as inbox
from core.minor_safety import minor_status_for_student
from core.message_recipients import current_facility_memberships

ACTION = 'participant_reply'
logger = logging.getLogger(__name__)
MARKER = 'participant_reply_v1'
MAX_REPLIES = 200
SERIAL = 'participant_reply_authority_revision'


class ReplyIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: StrictStr = Field(min_length=6, max_length=128)
    parent_message_id: StrictStr = Field(min_length=1, max_length=256)
    expected_context_version: StrictStr = Field(min_length=64, max_length=64)
    body: StrictStr = Field(min_length=1, max_length=4000)
    attachment_ids: list[StrictStr] = Field(default_factory=list, max_length=20)


def held():
    raise HTTPException(409, 'A reply is unavailable in this conversation. Keep the private draft and review current access.', headers=inbox.PRIVATE_HEADERS)


async def unique(db, collection, query):
    rows = await db[collection].find(query).to_list(2)
    if len(rows) != 1:
        inbox.deny()
    return rows[0]


async def authority(db, user, context, root, *, live=None):
    """Effect-free, deliberately bounded fresh-contact guard.

    Explicit adult account evidence and explicit active memberships avoid
    relying on negative/absent guardian or fallback-membership query sets.
    Each positive authority row is write-fenced inside the reply transaction.

    G-096 (COMMS_FEATURES=provider_replies): a provider's own message about a
    horse, to this reader alone, may be answered; the provider is checked by
    core/provider_replies instead of a membership here. ``live`` is the
    database itself when ``db`` is the reply's snapshot store.
    """
    people, guards = await inbox.authorize_row(db, user, context, root)
    from core import provider_replies   # call time: harnesses stub other core modules
    provider = provider_replies.provider_of(user, root, people)
    contextual = ('student_profile_id', 'student_profile_ids', 'program_id') + (() if provider else ('horse_id', 'provider_user_id'))
    if guards or any(root.get(k) for k in contextual):
        held()
    rows, tokens = [], []
    facility = await unique(db, 'barns', {'id': context['barn_id']})
    rows.append(('barns', facility))
    provider_row = None
    for uid in sorted(people):
        try:
            person = await unique(db, 'users', {'id': uid})
            require_active(person)
        except HTTPException:
            if uid != provider:
                raise
            # G-096: a provider whose account is gone or no longer active is held, as the rest of their standing is.
            held()
        if str(person.get('role_status') or 'active').lower() != 'active' or minor_status_for_student(person) != 'adult':
            held()
        # The current authoritative account may point at a stricter profile.
        # Such a guarded/domain-purpose lane is outside this first slice.
        if person.get('student_profile_id'):
            held()
        if uid == provider:
            # A provider holds no membership here; their standing is their grant and Premium messaging, below.
            provider_row = person
            rows.append(('users', person))
            tokens.append([uid, {k: person.get(k) for k in ('minor_status','birthdate','status','account_status','disabled','role_status','role')}, []])
            continue
        member_rows = await db.account_memberships.find({'user_id': uid}).to_list(101)
        if not member_rows or len(member_rows) > 100:
            held()
        current = await current_facility_memberships(db, person, context['barn_id'])
        permitted = [r for r in current if uid != user['id'] or r.get('role') == user['role']]
        if not permitted:
            held()
        ids = {r.get('id') for r in permitted}
        actual = [r for r in member_rows if r.get('id') in ids]
        if not actual or any(not r.get('_id') for r in actual):
            held()
        rows.append(('users', person))
        rows.extend(('account_memberships', r) for r in actual)
        tokens.append([uid, {k: person.get(k) for k in ('minor_status','birthdate','status','account_status','disabled','role_status','student_profile_id')},
                       [{k: r.get(k) for k in ('id','user_id','barn_id','account_id','account_type','role','role_status','membership_status')} for r in sorted(actual,key=lambda x:x['id'])]])
    # Actual participant age records in another scope must not be bypassed.
    # Explicit adult account metadata is controlling only if the existing
    # current minor resolver agrees; no direct-minor path is added.
    if await inbox.minors.resolve_minor_recipients(db, barn_id=context['barn_id'], user_ids=sorted(people)):
        held()
    if provider:
        grant_rows, token = await provider_replies.standing(live if live is not None else db, db, user, context, root,
                                                           provider_row)
        rows.extend(grant_rows)
        tokens.append(token)
    return people, rows, fingerprint(tokens)


async def root_row(db, context, root_id):
    row = await unique(db, 'messages', {'id': root_id, 'barn_id': context['barn_id']})
    if row.get(MARKER):
        inbox.deny()
    return row


async def children(db, context, root):
    rows = await db.messages.find({'barn_id': context['barn_id'], MARKER: True, 'inbox_root_id': root['id']}).sort([('created_at',1),('id',1)]).to_list(MAX_REPLIES+1)
    if len(rows)>MAX_REPLIES:
        raise HTTPException(409, 'This conversation requires a bounded history review.', headers=inbox.PRIVATE_HEADERS)
    return rows


async def augment(db, user, context, root, result, *, scan_filter=True):
    """Append committed server-owned lineage only; no legacy thread guesses."""
    seen, versions = {root['id']}, []
    base_version = result['context_version']
    sources = {root['id']: {k:v for k,v in root.items() if k!='_id'}}
    original_people = inbox.audience(root)
    for row in await children(db, context, root):
        if row.get('inbox_parent_id') not in seen or inbox.audience(row) != original_people:
            inbox.deny()
        proof = await db.message_send_commands.find_one({'_id':row.get('send_command_key'), 'action':ACTION,
            'barn_id':context['barn_id'], 'root_id':root['id'], 'resource_id':row['id'], 'state':'completed'})
        if not proof:
            inbox.deny()
        child = await inbox.project(db, user, context, {k:v for k,v in row.items() if k!='_id'}, include_replies=False,
                                    scan_filter=scan_filter)
        item = child['messages'][0]
        item['parent_message_id'] = row['inbox_parent_id']
        result['messages'].append(item)
        result['capabilities']['acknowledge'] = result['capabilities']['acknowledge'] or child['capabilities']['acknowledge']
        versions.append(child['context_version']); seen.add(row['id'])
        sources[row['id']] = {k:v for k,v in row.items() if k!='_id'}
    try:
        _, _, token = await authority(db, user, context, root)
        result['capabilities']['reply'] = len(seen) <= MAX_REPLIES
    except HTTPException:
        token = 'reply_held'
        result['capabilities']['reply'] = False
    # Appending children and checking contact authority await new reads after
    # PIN01's root projection. Preserve its source-release boundary: neither
    # an old root nor an already-projected child may survive reclassification.
    fresh = await inbox.project(db,user,context,sources[root['id']],include_replies=False)
    if fresh['context_version'] != base_version:
        held()
    current = await db.messages.find({'barn_id':context['barn_id'],'id':{'$in':list(sources)}},{'_id':0}).to_list(MAX_REPLIES+2)
    if len(current)!=len(sources) or any(not isinstance(row.get('id'),str) or sources.get(row['id'])!=row for row in current):
        raise HTTPException(409,'This conversation changed. Reload the current Inbox.',headers=inbox.PRIVATE_HEADERS)
    result['context_version'] = fingerprint([result['context_version'], versions, token])
    if versions:
        result['lineage_kind'] = 'legacy_root_with_replies'
    return result


async def state(db, user, root_id, *, scan_filter=True):
    context = await inbox.current_context(db,user)
    if context is None:
        inbox.deny()
    root = await root_row(db,context,root_id)
    dto = await inbox.project(db,user,context,{k:v for k,v in root.items() if k!='_id'},scan_filter=scan_filter)
    # Private callers (receipt, recovery and assets) do not pass through the
    # GET route's final guard. They need the same current selected context.
    if await inbox.current_context(db,user) != context:
        inbox.deny(403)
    return context,root,dto


class _SessionCollection:
    def __init__(self,collection,session):self.collection,self.session=collection,session
    async def find_one(self,*args,**kwargs):return await self.collection.find_one(*args,**kwargs,session=self.session)
    def find(self,*args,**kwargs):return self.collection.find(*args,**kwargs,session=self.session)


class _SessionDB:
    """Read-only legacy resolvers are bound to the reply snapshot."""
    def __init__(self,db,session):self.db,self.session=db,session
    def __getitem__(self,name):return _SessionCollection(self.db[name],self.session)
    def __getattr__(self,name):return self[name]


async def transact(db,callback):
    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(callback,read_concern=ReadConcern('snapshot'),
                write_concern=WriteConcern('majority'),max_commit_time_ms=10000)
    except PyMongoError:
        raise HTTPException(503,{'code':'participant_reply_unknown','message':'The reply outcome needs confirmation. Check the original receipt; do not submit another reply.'},headers=inbox.PRIVATE_HEADERS) from None


STORED_ONLY = {'status':'not_emitted','reason':'participant_reply_stored_only'}
# FF-28-R001 PR 3: written with the reply while participant_reply_notices is on, until notify() has decided.
PENDING = {'status':'pending'}


def public_receipt(claim,*,replayed=False):
    # FF-28-R001 PR 3: what notify() decided for this reply, kept on its send command; stored only otherwise. One still
    # pending (its request ended before deciding, it failed before its event was queued, whether its event was queued
    # couldn't be read, or the decision couldn't be kept) may yet be sent by a later read of this receipt.
    notification=claim.get('notification') if isinstance(claim.get('notification'),dict) else STORED_ONLY
    if notification==PENDING:
        notification={'status':'not_emitted','reason':'notice_pending'}
    return {'state':'completed','result':{'id':claim['resource_id'],'conversation_id':claim['root_id'],'parent_message_id':claim['parent_id']},
            'replayed':replayed,'outcome':'stored_in_app','notification':dict(notification),'external_channels':'not_requested'}


async def notify(db,user,root_id,key,message_id):
    """FF-28-R001 PR 3 (COMMS_FEATURES=participant_reply_notices): a new reply tells the conversation's other readers
    in the app, through the one message notice path (core/message_notices.emit): one event per reply, readers asked of
    the read paths (the reply names everyone on the conversation but its sender), the bell only, and the bell opens the
    conversation. The decision is kept on the send command, so a replayed receipt says the same. It never undoes the
    stored reply. A failure raised before the event is queued (a read, or emit's own write) decides nothing: the notice
    stays pending (the receipt says notice_pending), and the next read of this reply's receipt tries again (section 2
    of #1701 comment 7667143793). The send reads its own receipt once more, so it tries twice; then the composer marks
    the reply's recovery draft complete, and the conversation's recovery listing (core/input_recovery), read on that
    page's next load and every later open, reads the receipt again. Retries have no cap: a failure that recurs is
    tried on each of those reads. A reader dropped by a read that swallows its own error is not a failure here.
    """
    from core import message_notices
    failed=False
    try:
        reply=await db.messages.find_one({'id':message_id,MARKER:True,'inbox_root_id':root_id},{'_id':0})
        sender=await db.users.find_one({'id':user['id']},{'_id':0,'full_name':1}) or {}
        queued=await message_notices.emit(db,reply,sender,conversation_id=root_id) if reply else None
    except Exception:
        logger.exception('participant reply notice not sent at once for %s',message_id)
        queued,failed=None,True
    if not queued:
        # Queued earlier (emit saves the event first, and a request can end before its decision is kept), or queued
        # here but not dispatched at once: either way the dispatcher's own passes deliver it.
        queued=await already_queued(db,message_id)
        if queued is None or (failed and not queued):
            # Unknown, or failed before queueing: left pending, so a later settle decides (emit adds nothing twice).
            return
    unsent={'status':'not_emitted','reason':'no_other_reader'}
    await keep(db,key,{'status':'emitted'} if queued else unsent,message_id)


async def already_queued(db,message_id):
    """Whether this reply's notice event exists. None when that can't be told."""
    from core import message_notices
    try:
        return bool(await db.task_events.find_one({'id':message_notices.event_id(message_id)},{'_id':0,'id':1}))
    except PyMongoError:
        logger.exception('participant reply notice queue not checked for %s',message_id)
        return None


async def keep(db,key,notification,message_id):
    """The notice decision, written only over pending, so the first one stands."""
    try:
        await db.message_send_commands.update_one({'_id':key,'notification':PENDING},{'$set':{'notification':notification}})
    except PyMongoError:
        # Left pending: the next replay or receipt read settles it again (emit adds nothing twice).
        logger.exception('participant reply notice decision not kept for %s',message_id)


async def settle(db,user,root_id,key):
    """A reply whose notice is still pending is told now: its request ended after the reply committed, it failed before
    its event was queued, whether its event was queued couldn't be read, or the decision couldn't be kept. get_receipt
    runs it, so on every send, replay and receipt read of a reply, and on the conversation's recovery listing, which
    reads a completed reply's receipt (core/input_recovery). It does nothing once notify() has decided or when the
    reply was stored with the switch off. With the switch off by then, the reply is kept as stored only, for good: the
    switch stops every notice not yet sent."""
    from core import comms_features
    claim=await db.message_send_commands.find_one({'_id':key})
    if not claim or claim.get('notification')!=PENDING:
        return
    if not comms_features.enabled(comms_features.PARTICIPANT_REPLY_NOTICES):
        # A notice already queued (its request ended before keeping the decision) is delivered all the same.
        queued=await already_queued(db,claim['resource_id'])
        if queued is not None:
            await keep(db,key,{'status':'emitted'} if queued else dict(STORED_ONLY),claim['resource_id'])
        return
    await notify(db,user,root_id,key,claim['resource_id'])


async def send(db,user,root_id,payload):
    payload = dict(payload)
    if not payload['body'].strip() or any(not x or len(x)>256 for x in payload['attachment_ids']) or len(payload['attachment_ids'])!=len(set(payload['attachment_ids'])):
        raise HTTPException(422,'Review the reply text and attachment selection.',headers=inbox.PRIVATE_HEADERS)
    key=request_key(user,payload['request_id'],ACTION)
    # FF-28-R001 PR 3: with the switch on, the reply is stored with its notice pending (settle() decides it).
    from core import comms_features
    notices=comms_features.enabled(comms_features.PARTICIPANT_REPLY_NOTICES)
    digest=fingerprint({'root_id':root_id,**payload})
    message_id='reply_'+key[:32]
    timestamp=datetime.now(timezone.utc).isoformat()
    # FF-28-R001 Unread (the lead, #1978 comment 7689191370): committed later than its stamp, so no mark covers it until
    # it is marked visible after the transaction (core/message_unread.mark_visible).
    from core import message_unread
    visibility=message_unread.pending_visibility()
    # Preflight denied calls have no command, domain or asset effect.
    context,root,dto=await state(db,user,root_id)
    await authority(db,user,context,root)
    async def apply(session):
        store=_SessionDB(db,session)
        context,current,dto=await state(store,user,root_id)
        people,authority_rows,_=await authority(store,user,context,current,live=db)
        existing=await db.message_send_commands.find_one({'_id':key},session=session)
        if existing:
            if existing.get('fingerprint')!=digest or existing.get('actor_id')!=user['id'] or existing.get('root_id')!=root_id:
                raise HTTPException(409,'This request identifier belongs to different input.',headers=inbox.PRIVATE_HEADERS)
            saved=await db.messages.find_one({'id':existing.get('resource_id'),'send_command_key':key,'barn_id':context['barn_id'],MARKER:True,'inbox_root_id':root_id},session=session)
            if existing.get('state')!='completed' or not saved:
                held()
            return public_receipt(existing,replayed=True)
        if dto['context_version']!=payload['expected_context_version'] or not dto['capabilities']['reply']:
            held()
        allowed_parents={m['id'] for m in dto['messages']}
        if payload['parent_message_id'] not in allowed_parents:
            inbox.deny()
        # G-096 (provider_replies): a reply to a provider carries no files. A provider opens a message's files only in
        # their own barn, so a file here would never reach them (core/provider_replies).
        from core import provider_replies
        if payload['attachment_ids'] and provider_replies.provider_of(user,current,people):
            held()
        attachments=await attachment_rows(store,user,context,root_id,payload)
        # These writes conflict with concurrent current account, membership or
        # facility changes. A transaction retry reruns all authority guards;
        # the root revision also serializes competing replies/context changes.
        seen=set()
        for entry in [*authority_rows,('messages',current)]:
            collection,row=entry
            if isinstance(entry,provider_replies.ReportFence):
                # G-096: a protected report naming a guardian writes this for its student when it is filed, so one
                # filed while this reply is stored conflicts here, and the retry reads it (core/provider_replies).
                from core.safeguarding import advance_admission_fence
                await advance_admission_fence(db,row['barn_id'],row['student_profile_id'],session=session)
                continue
            identity=(collection,str(row['_id']))
            if identity in seen:continue
            seen.add(identity)
            changed=await db[collection].update_one({'_id':row['_id']},{'$inc':{SERIAL:1}},session=session)
            if changed.matched_count!=1:held()
            if isinstance(entry,provider_replies.PutBack):
                # G-096: the write above is what conflicts with the provider's side changing meanwhile. The row is put
                # back as it was in this transaction, so nothing that shows it (a share of the horse's ledger shows the
                # grants) changes for a reply.
                await db[collection].update_one({'_id':row['_id']},provider_replies.put_back(row),session=session)
        recipient=next((uid for uid in sorted(people) if uid!=user['id']),None)
        if not recipient:held()
        # FF-28-R008 (dormant, COMMS_FEATURES=contact_blocks): a new reply that would reach someone who has blocked
        # the sender gets the neutral refusal, and the transaction writes nothing. A completed reply still replays.
        # PR 2 (the acting lead's Cedar decision, #1817): the reply writes every participant's contact gate and reads
        # the block inside this transaction. A block committed after it began makes it retry and refuse; one that
        # comes after it waits on the gate.
        from core import contact_blocks
        await contact_blocks.gate_send(db,barn_id=context['barn_id'],user_ids=people,session=session)
        # G-096 (provider_replies): a block between the reader and the provider, either way round, holds the reply,
        # read in this transaction after the gate (decided 27 Dec 2026). It reads the snapshot the open view's own
        # check read; a block committed since conflicts on the gate above, and the retry reruns every check.
        provider=provider_replies.provider_of(user,current,people)
        if provider and await provider_replies.blocked(db,context['barn_id'],provider,user['id'],session=session):
            held()
        await contact_blocks.refuse_if_blocked(db,barn_id=context['barn_id'],sender_id=user['id'],recipient_ids=people,session=session)
        sender=next(row for collection,row in authority_rows if collection=='users' and row['id']==user['id'])
        # G-096 (provider_replies): a reply to a provider's message names its horse, as the provider's list shows it.
        horse={}
        if provider_replies.provider_of(user,current,people):
            horse={'horse_id':current['horse_id'],**({'horse_name':current['horse_name']} if isinstance(current.get('horse_name'),str) else {})}
        claim={'_id':key,'action':ACTION,'barn_id':context['barn_id'],'actor_id':user['id'],'root_id':root_id,
               'parent_id':payload['parent_message_id'],'source_version':payload['expected_context_version'],
               'fingerprint':digest,'request_id':payload['request_id'],'state':'completed','resource_id':message_id,'created_at':timestamp,
               **({'notification':dict(PENDING)} if notices else {})}
        doc={'_id':message_id,'id':message_id,'barn_id':context['barn_id'],'from_user_id':user['id'],'from_name':inbox.safe_name(sender.get('full_name')),'to_user_id':recipient,
             'participant_user_ids':sorted(people),'subject':current['subject'],'body':payload['body'],'visibility':'direct',
             'communication_class':'ordinary_addressed','created_at':timestamp,'read':False,'read_by':[],
             MARKER:True,'inbox_root_id':root_id,'inbox_parent_id':payload['parent_message_id'],'send_command_key':key,
             'attachments':[{k:r[k] for k in ('id','filename','mime_type','byte_size')} for r in attachments],
             'in_app_state':'stored','external_channels':'not_requested',**horse,**visibility}
        await db.message_send_commands.insert_one(deepcopy(claim),session=session)
        await db.messages.insert_one(deepcopy(doc),session=session)
        for row in attachments:
            from core import attachment_scan
            changed=await db.message_attachments.update_one({'_id':row['_id'],'message_id':None,'status':'uploaded',**attachment_scan.clean_clause()},
                {'$set':{'message_id':message_id}},session=session)
            if changed.matched_count!=1:
                file_row=await db.message_attachments.find_one({'_id':row['_id']},session=session)
                if not attachment_scan.is_clean(file_row):
                    raise HTTPException(422,attachment_scan.NOT_CLEAN,headers=inbox.PRIVATE_HEADERS)
                held()
            await accept_attachment(db,user,row,message_id,session)
        return public_receipt(claim)
    # FF-28-R008 PR 2 (dormant, COMMS_FEATURES=contact_blocks): the contact gate's index is made before the
    # transaction that writes gates (nothing while the switch is off; 503 if it can't be).
    from core import contact_blocks
    await contact_blocks.prepare(db)
    result=await transact(db,apply)
    await message_unread.mark_visible(db,{'send_command_key':key,MARKER:True},visibility)
    # FF-28-R001 PR 3: settled before the receipt is read, so a sender who loses access in between (the receipt read
    # refused) still leaves the others told. With the switch off nothing is read here, as before; a replay of a reply
    # still pending from earlier is settled by get_receipt, which reads its command anyway.
    if notices:
        await settle(db,user,root_id,key)
    # A read-only completed-command replay performs no conflicting writes.
    # Even a new reply can lose actor access after commit. Revalidate outside
    # that historical transaction snapshot before releasing any result IDs.
    receipt=await get_receipt(db,user,root_id,payload['request_id'])
    if receipt.get('state')!='completed' or receipt.get('result')!=result['result']:
        raise HTTPException(503,{'code':'participant_reply_unknown','message':'The reply outcome needs confirmation. Check the original receipt; do not submit another reply.'},headers=inbox.PRIVATE_HEADERS)
    return {**receipt,'replayed':result['replayed']}


async def attachment_rows(db,user,context,root_id,payload):
    rows=[]
    from core.recovery_disposition import require_current_policy
    for identity in payload['attachment_ids']:
        row=await unique(db,'message_attachments',{'id':identity,'uploader_user_id':user['id'],'barn_id':context['barn_id']})
        if row.get('status')!='uploaded' or row.get('message_id') is not None or row.get('inbox_root_id')!=root_id or row.get('inbox_parent_id')!=payload['parent_message_id'] or row.get('inbox_context_version')!=payload['expected_context_version']:
            held()
        if row.get('storage_provider')!='protected_recovery':held()
        draft=await unique(db,'private_input_recovery',{'draft_id':row.get('private_draft_id'),'user_id':user['id'],'barn_id':context['barn_id'],'state':'active'})
        item=await unique(db,'private_recovery_attachments',{'draft_id':draft['draft_id'],'attachment_id':row.get('private_attachment_id'),'user_id':user['id'],'state':'ready'})
        require_current_policy(draft)
        if draft.get('adapter')!='participant_reply' or (draft.get('subject_id'),draft.get('record_id'),draft.get('source_version'))!=(root_id,payload['parent_message_id'],payload['expected_context_version']):held()
        if item.get('state')!='ready' or row.get('mime_type') not in {'application/pdf','image/jpeg','image/png'}:held()
        row['_draft_source']=draft;row['_file_source']=item;rows.append(row)
    return rows


async def accept_attachment(db,user,row,message_id,session):
    for collection,source in [('private_input_recovery',row['_draft_source']),('private_recovery_attachments',row['_file_source'])]:
        changed=await db[collection].update_one({'_id':source['_id'],'state':source['state']},{'$inc':{SERIAL:1}},session=session)
        if changed.matched_count!=1:held()
    await db.private_recovery_attachments.update_one({'_id':row['_file_source']['_id']},{'$addToSet':{'dependencies':{
        'kind':'message_attachment','target_id':row['id'],'message_id':message_id,'state':'accepted','policy':'official_record_controls'}}},session=session)


async def get_receipt(db,user,root_id,request_id):
    context,root,_=await state(db,user,root_id)
    key=request_key(user,request_id,ACTION)
    claim=await db.message_send_commands.find_one({'_id':key,'actor_id':user['id'],'barn_id':context['barn_id'],'root_id':root_id,'action':ACTION})
    if not claim:
        await state(db,user,root_id)
        return {'state':'unknown','request_id':request_id,'message':'No confirmed reply receipt is available. Do not automatically resend.'}
    row=await db.messages.find_one({'send_command_key':key,'id':claim.get('resource_id'),'barn_id':context['barn_id'],MARKER:True,'inbox_root_id':root_id})
    if claim.get('state')!='completed' or not row:
        await state(db,user,root_id)
        return {'state':'unknown','request_id':request_id}
    # FF-28-R001 PR 3: a pending notice is settled first, so the access checks below come after any wait it has
    # (the others are told even if this reader is then refused).
    if claim.get('notification')==PENDING:
        await settle(db,user,root_id,key)
        claim=await db.message_send_commands.find_one({'_id':key}) or claim
    await inbox.authorize_row(db,user,context,row)
    _,_,current=await state(db,user,root_id)
    if claim['resource_id'] not in {message['id'] for message in current['messages']}:inbox.deny()
    return public_receipt(claim,replayed=True)


async def authorize_recovery(db,user,context):
    scope,root,dto=await state(db,user,context.get('subject_id'))
    if context.get('record_id') not in {m['id'] for m in dto['messages']}:inbox.deny()
    # A completed own send can retain only its private receipt/recovery input;
    # this is never permission to make another send at the old version.
    if context.get('source_version')!=dto['context_version']:
        own=await db.message_send_commands.find_one({'action':ACTION,'actor_id':user['id'],'barn_id':scope['barn_id'],
             'root_id':root['id'],'parent_id':context.get('record_id'),'source_version':context.get('source_version'),'state':'completed'})
        if not own or not await db.messages.find_one({'id':own.get('resource_id'),'send_command_key':own['_id'],'barn_id':scope['barn_id'],MARKER:True,'inbox_root_id':root['id'],'from_user_id':user['id']}):held()
        # Resolving an own historical command/message awaits new source reads.
        # Completion is evidence of one past effect, never a current key grant.
        await state(db,user,root['id'])
        return
    await authority(db,user,scope,root)
    _,_,fresh=await state(db,user,root['id'])
    if fresh['context_version']!=context.get('source_version') or not fresh['capabilities']['reply']:
        held()


def register_reply_routes(router,db,get_current_user):
    @router.post('/messages/conversation/replies',status_code=201)
    @router.post('/messages/conversations/{conversation_id}/replies',status_code=201)
    async def participant_reply(conversation_id:str,body:ReplyIn,user=Depends(get_current_user)):
        return JSONResponse(await send(db,user,conversation_id,body.model_dump()),status_code=201,headers=inbox.PRIVATE_HEADERS)

    @router.get('/messages/conversation/reply-receipts')
    @router.get('/messages/conversations/{conversation_id}/reply-receipts/{request_id}')
    async def participant_reply_receipt(conversation_id:str,request_id:str,user=Depends(get_current_user)):
        return JSONResponse(await get_receipt(db,user,conversation_id,request_id),headers=inbox.PRIVATE_HEADERS)


async def validate_recovery_fields(db,user,context,payload):
    form=payload.get('form') or {}
    body=form.get('body','')
    selected=form.get('attachment_ids',[])
    if not isinstance(body,str) or len(body)>4000 or not isinstance(selected,list) or len(selected)>20 or any(not isinstance(x,str) or not x or len(x)>256 for x in selected) or len(set(selected))!=len(selected):
        raise HTTPException(422,'Review the private reply fields.',headers=inbox.PRIVATE_HEADERS)
    for identity in selected:
        row=await unique(db,'message_attachments',{'id':identity,'uploader_user_id':user['id'],'barn_id':context['barn_id']})
        if (row.get('inbox_root_id'),row.get('inbox_parent_id'),row.get('inbox_context_version'))!=(context['subject_id'],context['record_id'],context['source_version']):held()
        if row.get('message_id') is None:
            await attachment_rows(db,user,{'barn_id':context['barn_id']},context['subject_id'],{
                'attachment_ids':[identity],'parent_message_id':context['record_id'],'expected_context_version':context['source_version']})
        else:
            message=await unique(db,'messages',{'id':row['message_id'],'barn_id':context['barn_id'],MARKER:True,'inbox_root_id':context['subject_id'],'from_user_id':user['id']})
            await authorize_asset_read(db,user,message,row,scan_filter=False)
    # _response validates after decrypting the private snapshot. Recheck even
    # an empty draft before releasing a key or accepting its newer snapshot.
    await authorize_recovery(db,user,context)


async def authorize_asset_read(db,user,message,attachment,*,scan_filter=True):
    """The existing download path must not bypass new reply/root authority.

    FF-31-R002 PR B: ``scan_filter=False`` only from a person's own draft check, which asks whether their sent file
    belongs to the message, whatever its scan says, and releases nothing. The download keeps the default, so a
    participant's download is checked for clean here as well as by the download's own lookup."""
    if message.get('barn_id')!=user.get('barn_id') or attachment.get('inbox_root_id')!=message.get('inbox_root_id'):
        inbox.deny()
    if user.get('role') in inbox.PARTICIPANT_ROLES:
        context,root,dto=await state(db,user,message.get('inbox_root_id'),scan_filter=scan_filter)
    else:
        context=await staff_asset_context(db,user)
        root=await root_row(db,context,message.get('inbox_root_id'))
        dto=await inbox.project(db,user,context,{k:v for k,v in root.items() if k!='_id'})
    target=next((m for m in dto['messages'] if m['id']==message.get('id')),None)
    # FF-31-R002 PR C: a placeholder names a withheld file, and never opens it.
    if not target or not any(a.get('id')==attachment.get('id') and not a.get('withheld') for a in target['attachments']):
        inbox.deny()
    await inbox.authorize_row(db,user,context,message)
    current_message=await unique(db,'messages',{'id':message['id'],'barn_id':context['barn_id']})
    current_attachment=await unique(db,'message_attachments',{'id':attachment['id'],'message_id':message['id'],'barn_id':context['barn_id']})
    if ({k:v for k,v in current_message.items() if k!='_id'}!={k:v for k,v in message.items() if k!='_id'}
        or {k:v for k,v in current_attachment.items() if k!='_id'}!={k:v for k,v in attachment.items() if k!='_id'}):
        held()
    current_context=(await inbox.current_context(db,user) if user.get('role') in inbox.PARTICIPANT_ROLES
                     else await staff_asset_context(db,user))
    if current_context!=context:inbox.deny()


async def staff_asset_context(db,user):
    """Recheck existing staff download scope at the release boundary."""
    from core import barn_scope
    if not barn_scope.is_barn_staff(user):inbox.deny()
    person=await unique(db,'users',{'id':user['id']});require_active(person)
    if str(person.get('role_status') or 'active').lower()!='active':inbox.deny()
    if await inbox.minors.resolve_minor_recipients(db,barn_id=user['barn_id'],user_ids=[user['id']]):inbox.deny()
    if not any(r.get('role')==user.get('role') for r in await current_facility_memberships(db,person,user.get('barn_id'))):inbox.deny()
    facility=await unique(db,'barns',{'id':user['barn_id']})
    if str(facility.get('status') or 'active').lower() in {'disabled','deleted','suspended','inactive'}:inbox.deny()
    return {'barn_id':user['barn_id'],'label':inbox.safe_name(facility.get('name'),'Selected facility')}
