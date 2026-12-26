"""An adult horse owner starts a conversation about their own horse (founder, 4 Nov 2026).

Behind ``COMMS_FEATURES=owner_conversations``: off, every route here answers 404.
Staff composing is untouched, and ``/messages/ordinary`` (staff writing to an owner)
stays held. On the founder's decision this is a new way to start a root in the owner
direction. It writes through ``compose_message`` with the same read-then-insert checks
as a staff horse message, not the coordinated protocol that hold waits for.

``POST /messages`` with no horse is older and separate. Someone who isn't barn staff
only replies there (core.provider_messaging.may_write_back), so a conversation starts here.

The horse's trainer, barn management and assigned care staff are offered, under the
same resolver and gates a staff send runs. Other owners are not, and neither is anyone
the minor rules route through a guardian: an owner's message reaches adults directly,
so no minor is named to them (founder C103: the communication restrictions remain).
A minor, or an account with no adult age on file, starts nothing: the box never shows
and the send is refused.
"""
from __future__ import annotations

import re
from typing import Optional

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from core import comms_features, message_recipients as contacts, ordinary_owner_messages as ordinary, participant_inbox as inbox
from core.communication_commands import send_message_once
from core.helpers import new_id
from core.horse_scope import NOT_MERGED, horse_read_filter
from core.leasee_grants import is_owner_of, owner_clause

OWNER_ROLE = 'horse_owner'
# Stored so both sides read it: the owner's inbox and the addressed staff.
VISIBILITY = 'owner_visible'


def enabled() -> bool:
    return comms_features.enabled(comms_features.OWNER_CONVERSATIONS)


async def owner_context(db, user):
    """A current adult owner in a current barn. ``current_context`` turns a minor away; ``adult`` also wants positive age evidence."""
    if not enabled():
        raise HTTPException(404, 'Not found')
    if user.get('role') != OWNER_ROLE:
        inbox.deny(403)
    context = await inbox.current_context(db, user)
    if context is None:
        inbox.deny(403)
    await ordinary.adult(db, user['id'], context['barn_id'], OWNER_ROLE)
    return context


async def own_horses(db, user, *, horse_id=None, search=None):
    query = horse_read_filter(user, {**owner_clause(user['id']), **NOT_MERGED,
                                     'archived_at': {'$in': [None, '']}, 'deleted_at': {'$in': [None, '']}})
    if horse_id:
        query['id'] = horse_id
    if search and str(search).strip():
        query['name'] = {'$regex': re.escape(str(search).strip()[:80]), '$options': 'i'}
    rows = await db.horses.find(query, {'_id': 0}).to_list(201)
    return [row for row in rows if is_owner_of(user, row)][:200], len(rows) > 200


async def owner_scope(db, user, horse_id):
    await owner_context(db, user)
    horses, _truncated = await own_horses(db, user, horse_id=horse_id)
    horse = next((row for row in horses if row.get('id') == horse_id), None)
    if not horse:
        inbox.deny()
    scope = await contacts.scope_for_horse(db, user, horse, include_owners=False)
    return {**scope, 'contacts': [item for item in scope['contacts']
                                  if item['routing_rule'] == 'direct' and not item['guardian_user_ids']]}


class OwnerConversationIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: StrictStr = Field(min_length=6, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    horse_id: StrictStr = Field(min_length=1, max_length=100)
    # Forty-nine, so the sender plus everyone chosen stays within what the inbox reads (participant_inbox.identifiers).
    selected_recipient_ids: list[StrictStr] = Field(min_length=1, max_length=49)
    recipient_context_version: StrictStr = Field(min_length=64, max_length=64)
    subject: StrictStr = Field(min_length=1, max_length=160)
    body: StrictStr = Field(min_length=1, max_length=4000)
    # FF-27 D5 (PROVIDER_FEATURES=directory_shares): the directory listing this message shares.
    shared_listing_id: Optional[StrictStr] = Field(None, max_length=64)


async def start(db, user, payload, request):
    await owner_context(db, user)
    if not payload['subject'].strip() or not payload['body'].strip():
        raise HTTPException(422, 'Add a subject and message before sending.', headers=inbox.PRIVATE_HEADERS)
    from core import directory_shares  # call time: harnesses stub core modules
    directory_shares.take(payload)   # FF-27 D5 (switched): no listing shared adds nothing, so fingerprints stay as they were

    async def compose(db_, user_, doc, request_, *, new_id):
        from core.provider_messaging import compose_message  # call time: harnesses stub core modules
        scope = await owner_scope(db_, user_, doc['horse_id'])
        return await compose_message(db_, user_, contacts.address_to_scope(doc, user_, scope), request_, new_id=new_id)
    return await send_message_once(db, user, {**payload, 'visibility': VISIBILITY}, request, new_id=new_id, compose=compose)


def register_routes(router, db, get_current_user):
    @router.get('/messages/owner-conversations/horses')
    async def owner_conversation_horses(q: str = Query('', max_length=80), user=Depends(get_current_user)):
        await owner_context(db, user)
        horses, truncated = await own_horses(db, user, search=q)
        return JSONResponse({'horses': [{'id': row['id'], 'name': row.get('name') or 'Horse'} for row in horses],
                             'truncated': truncated}, headers=inbox.PRIVATE_HEADERS)

    @router.get('/messages/owner-conversations/recipients')
    async def owner_conversation_recipients(horse_id: str = Query(min_length=1, max_length=100), user=Depends(get_current_user)):
        return JSONResponse(contacts.public_scope(await owner_scope(db, user, horse_id)), headers=inbox.PRIVATE_HEADERS)

    @router.post('/messages/owner-conversations')
    async def owner_conversation_start(body: OwnerConversationIn, request: Request, user=Depends(get_current_user)):
        return JSONResponse(await start(db, user, body.model_dump(), request), headers=inbox.PRIVATE_HEADERS)
