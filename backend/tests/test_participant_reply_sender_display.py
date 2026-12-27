"""Actual reply callback with controlled current-authority/in-memory storage.

No JWT, Mongo, provider or real-authority claim: those existing integration
controls remain separate. These tests exercise the persisted legacy display
field and the actual existing-command branch without a send/network service.
"""
import asyncio
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException
from pydantic import ValidationError
import pytest

from core import participant_replies as replies
from core.communication_commands import request_key
from core.minor_communication import message_response_projection


@pytest.fixture(scope='session', autouse=True)
def keep_app_client_open():
    # This module has no app/Mongo fixture: do not prime a real app client for
    # controlled callback tests. Other modules retain the shared session guard.
    yield


class Collection:
    def __init__(self, rows=()):
        self.rows = deepcopy(list(rows))

    async def find_one(self, query, **kwargs):
        return next((deepcopy(row) for row in self.rows
                     if all(row.get(key) == value for key, value in query.items())), None)

    async def update_one(self, query, update, **kwargs):
        found = next((row for row in self.rows
                      if all(row.get(key) == value for key, value in query.items())), None)
        if found is not None:
            for key, value in update.get('$inc', {}).items():
                found[key] = found.get(key, 0) + value
        return SimpleNamespace(matched_count=int(found is not None))

    async def insert_one(self, row, **kwargs):
        assert not any(other['_id'] == row['_id'] for other in self.rows)
        self.rows.append(deepcopy(row))


class Store:
    def __init__(self, sources):
        self.collections = {name: Collection(rows) for name, rows in sources.items()}

    def __getitem__(self, name):
        return self.collections[name]

    def __getattr__(self, name):
        return self[name]


@pytest.fixture
def current_writer(monkeypatch):
    actor = {'_id': 'actor-db', 'id': 'owner', 'full_name': '  Current Owner  '}
    peer = {'_id': 'peer-db', 'id': 'trainer', 'full_name': 'Different recipient'}
    barn = {'_id': 'barn-db', 'id': 'barn'}
    root = {'_id': 'root-db', 'id': 'root', 'subject': 'Ordinary conversation'}
    # Put the recipient first: selecting an arbitrary users row is incorrect.
    guarded = [('users', peer), ('barns', barn), ('users', actor)]
    db = Store({'users': [peer, actor], 'barns': [barn], 'messages': [root],
                'message_send_commands': []})
    user = {'id': 'owner', 'barn_id': 'barn', 'role': 'horse_owner',
            'full_name': 'Stale caller display name'}
    payload = replies.ReplyIn(request_id='sender-name-fixed-intent',
        parent_message_id='root', expected_context_version='a' * 64,
        body='Controlled reply; no channel', attachment_ids=[]).model_dump()

    async def state(store, current_user, root_id):
        assert root_id == 'root' and current_user['id'] == 'owner'
        return {'barn_id': 'barn'}, deepcopy(root), {
            'context_version': 'a' * 64, 'capabilities': {'reply': True},
            'messages': [{'id': 'root'}]}

    async def authority(store, current_user, context, current_root, *, live=None):
        # As core/participant_replies.authority: the preflight passes no `live`; the in-transaction check passes the
        # live database beside its snapshot store (G-096, core/provider_replies), and never anything else.
        assert live is None or live is db
        return {'owner', 'trainer'}, guarded, 'guarded-authority-token'

    async def transact(store, callback):
        return await callback(object())

    async def receipt(store, current_user, root_id, request_id):
        claim = await db.message_send_commands.find_one({
            '_id': request_key(current_user, request_id, replies.ACTION)})
        assert claim and claim['root_id'] == root_id
        return replies.public_receipt(claim)

    monkeypatch.setattr(replies, 'state', state)
    monkeypatch.setattr(replies, 'authority', authority)
    monkeypatch.setattr(replies, 'transact', transact)
    monkeypatch.setattr(replies, 'get_receipt', receipt)
    return SimpleNamespace(db=db, user=user, payload=payload, actor=actor,
                           guarded=guarded)


def send(writer):
    return asyncio.run(replies.send(writer.db, writer.user, 'root', writer.payload))


def child(writer, receipt):
    return next(row for row in writer.db.messages.rows
                if row['id'] == receipt['result']['id'])


def test_new_reply_stores_current_guarded_actor_display_for_legacy_staff_dto(current_writer):
    writer = current_writer
    result = send(writer)
    stored = child(writer, result)
    assert stored['from_name'] == 'Current Owner'
    assert stored['from_user_id'] == 'owner' and stored['to_user_id'] == 'trainer'
    assert result['outcome'] == 'stored_in_app'
    assert result['notification']['status'] == 'not_emitted'
    assert stored['external_channels'] == 'not_requested'
    public = message_response_projection(stored)
    assert public['from_name'] == 'Current Owner'
    for private in ('_id', 'send_command_key', 'participant_user_ids', 'guardian_user_ids',
                    'student_profile_id', 'student_profile_ids', 'minor_recipient_policy',
                    'delivery_recipient_policy'):
        assert private not in public
    assert len(writer.db.messages.rows) == 2
    assert len(writer.db.message_send_commands.rows) == 1


@pytest.mark.parametrize('name', [None, '', ' \t ', 0, False, [], {},
                                  'private@example.invalid', '+1 555 555 0123'])
def test_missing_or_malformed_current_actor_name_uses_member_without_private_fallback(current_writer, name):
    writer = current_writer
    writer.actor['full_name'] = name
    writer.user['email'] = 'never-display-caller@example.invalid'
    result = send(writer)
    assert child(writer, result)['from_name'] == 'Member'


def test_original_request_replay_preserves_sender_snapshot_and_single_effect(current_writer):
    writer = current_writer
    first = send(writer)
    original = deepcopy(child(writer, first))
    claim = deepcopy(writer.db.message_send_commands.rows)
    writer.actor['full_name'] = 'Renamed current account'
    writer.user['full_name'] = 'Changed stale caller name'
    replay = send(writer)
    assert replay['replayed'] is True and replay['result'] == first['result']
    assert child(writer, replay) == original
    assert child(writer, replay)['from_name'] == 'Current Owner'
    assert writer.db.message_send_commands.rows == claim
    assert len(writer.db.messages.rows) == 2


@pytest.mark.parametrize('extra', [{'from_name': 'Impersonated'},
                                  {'from_user_id': 'another-user'},
                                  {'to_user_id': 'another-user'}])
def test_display_or_identity_cannot_be_supplied_in_reply_input(current_writer, extra):
    with pytest.raises(ValidationError):
        replies.ReplyIn.model_validate({**current_writer.payload, **extra})


def test_existing_current_authority_denial_has_no_new_display_or_message_effect(current_writer, monkeypatch):
    writer = current_writer
    before = deepcopy(writer.db.messages.rows)

    async def denied(*args, **kwargs):
        raise HTTPException(404, 'This conversation is unavailable.')

    monkeypatch.setattr(replies, 'authority', denied)
    with pytest.raises(HTTPException) as error:
        send(writer)
    assert error.value.status_code == 404
    assert writer.db.messages.rows == before
    assert writer.db.message_send_commands.rows == []
