"""Independent current-JWT/Mongo read probes. No messages sent or providers."""
import pytest
from test_participant_inbox_reads import seed, row, headers, list_body, guardian_record


def test_parent_visible_addressed_ordinary_record_is_not_silently_hidden(client, isolated_app_database):
    db = seed(isolated_app_database)
    db.messages.insert_one(row('parent-normal-visibility', 'guardian', visibility='parent_visible'))
    legacy = client.get('/api/messages', headers=headers('guardian', 'parent'))
    assert legacy.status_code == 200
    assert any(x['id'] == 'parent-normal-visibility' for x in legacy.json())
    response = client.get('/api/messages/conversations/parent-normal-visibility', headers=headers('guardian', 'parent'))
    assert response.status_code == 200, response.text


def test_row_becoming_internal_during_projection_is_not_released_as_old_ordinary_content(client, isolated_app_database, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection
    db = seed(isolated_app_database)
    original = AsyncIOMotorCollection.find
    changed = []
    class Cursor:
        def __init__(self, value): self.value = value
        async def to_list(self, *args, **kwargs):
            result = await self.value.to_list(*args, **kwargs)
            if not changed:
                changed.append(True)
                db.messages.update_one({'id':'incoming-owner'}, {'$set':{'visibility':'internal'}})
            return result
    def find(collection, query, *args, **kwargs):
        result = original(collection, query, *args, **kwargs)
        return Cursor(result) if collection.name == 'users' and isinstance(query.get('id'),dict) and '$in' in query['id'] else result
    monkeypatch.setattr(AsyncIOMotorCollection, 'find', find)
    response = client.get('/api/messages/conversations/incoming-owner', headers=headers())
    assert changed and db.messages.find_one({'id':'incoming-owner'})['visibility'] == 'internal'
    # A later read sees the current restriction; the response being assembled must not bypass it.
    later = client.get('/api/messages/conversations/incoming-owner', headers=headers())
    assert later.status_code == 404
    assert response.status_code in {403,404,409}, response.text
    assert 'Addressed content incoming-owner' not in response.text


def test_malformed_legacy_sort_values_cannot_break_next_page_before_valid_message(client, isolated_app_database):
    db = seed(isolated_app_database)
    db.messages.insert_many([row(f'held-{n:03}', 'owner', created_at='z'*5000) for n in range(100)])
    # Those oversized keys already fail ordinary eligibility. They must not
    # consume the bounded page or hide the eligible record behind a bad token.
    first = list_body(client)
    assert first['state'] == 'loaded'
    assert [x['conversation_id'] for x in first['items']] == ['incoming-owner']
    assert first['next_cursor'] is None
    assert db.messages.count_documents({'created_at': 'z'*5000}) == 100


@pytest.mark.parametrize('field,value', [('created_at', 'z'*129), ('id', 'z'*257), ('created_at', None), ('created_at', 17), ('id', ['not-a-string'])])
def test_ineligible_legacy_key_values_do_not_hide_current_addressed_records(client, isolated_app_database, field, value):
    db = seed(isolated_app_database)
    db.messages.insert_one(row('invalid-key', 'owner', **{field:value}))
    body = list_body(client)
    assert [item['conversation_id'] for item in body['items']] == ['incoming-owner']
    assert body['next_cursor'] is None
    assert db.messages.count_documents({}) == 4


@pytest.mark.parametrize('characters', ['\U0001f600', '\x00'])
def test_maximum_accepted_unicode_and_control_keys_generate_usable_bounded_cursors(client, isolated_app_database, characters):
    from core.participant_inbox import MAX_CURSOR
    db = seed(isolated_app_database)
    db.messages.delete_many({})
    ids = [characters*255 + suffix for suffix in 'XYZ']
    db.messages.insert_many([row(identity, 'owner', created_at=characters*128) for identity in ids])
    received, cursor, cursors = [], None, []
    for page in range(3):
        body = list_body(client, limit=1, **({'cursor':cursor} if cursor else {}))
        received.extend(item['conversation_id'] for item in body['items'])
        cursor = body['next_cursor']
        if cursor:
            cursors.append(cursor)
            assert len(cursor) <= MAX_CURSOR
    assert set(received) == set(ids) and len(received) == len(ids)
    assert cursor is None and len(cursors) == 2
    # A valid token remains bound to its reader/context and cannot be a raw
    # record hint or a grant to a peer who possesses it.
    response = client.get('/api/messages/inbox', headers=headers('peer','horse_owner'), params={'cursor':cursors[0]})
    assert response.status_code == 422
    changed = ('A' if cursors[0][0] != 'A' else 'B') + cursors[0][1:]
    assert client.get('/api/messages/inbox', headers=headers(), params={'cursor':changed}).status_code == 422


def test_held_rows_with_valid_keys_still_page_to_later_eligible_content(client, isolated_app_database):
    db = seed(isolated_app_database)
    db.messages.insert_many([row(f'held-{number:03}', 'owner', created_at='z'*128, visibility='internal') for number in range(100)])
    first = list_body(client)
    assert first['state'] == 'partial_page' and first['items'] == []
    assert first['next_cursor'] and len(first['next_cursor']) <= 4096
    second = list_body(client, cursor=first['next_cursor'])
    assert [item['conversation_id'] for item in second['items']] == ['incoming-owner']
    assert second['next_cursor'] is None


def test_parent_visible_does_not_bypass_address_or_guardian_authority(client, isolated_app_database):
    db = seed(isolated_app_database)
    guardian_record(db)
    db.messages.update_one({'id':'guarded'}, {'$set':{'visibility':'parent_visible'}})
    current = client.get('/api/messages/conversations/guarded', headers=headers('guardian','parent'))
    assert current.status_code == 200, current.text
    db.guardian_links.update_one({'guardian_user_id':'guardian'}, {'$set':{'status':'revoked'}})
    assert client.get('/api/messages/conversations/guarded', headers=headers('guardian','parent')).status_code == 404
    db.messages.insert_many([row('peer-parent', 'other-guardian', visibility='parent_visible'), row('unaddressed-parent', None, visibility='parent_visible')])
    for identity in ['peer-parent','unaddressed-parent']:
        assert client.get('/api/messages/conversations/'+identity, headers=headers('guardian','parent')).status_code == 404
    assert db.message_send_commands.count_documents({}) == 0


def test_source_change_during_final_guardian_authorization_is_held(client, isolated_app_database, monkeypatch):
    from core import participant_inbox
    db = seed(isolated_app_database)
    guardian_record(db)
    original = participant_inbox.authorize_row
    calls = []
    async def authorize(db_async, user, context, source):
        result = await original(db_async, user, context, source)
        calls.append(True)
        if len(calls) == 2:
            db.messages.update_one({'id':'guarded'}, {'$set':{'body':'Changed current source body'}})
        return result
    monkeypatch.setattr(participant_inbox, 'authorize_row', authorize)
    response = client.get('/api/messages/conversations/guarded', headers=headers('guardian','parent'))
    assert len(calls) == 2 and response.status_code == 409, response.text
    assert 'Addressed content guarded' not in response.text
    assert 'Changed current source body' not in response.text


@pytest.mark.parametrize('payload', [
    {'v':True,'at':'date','id':'record'},
    {'v':2,'at':'date','id':'record'},
    {'v':1,'at':'z'*129,'id':'record'},
    {'v':1,'at':'date','id':'z'*257},
    {'v':1,'at':None,'id':'record'},
    ['not-an-object'],
])
def test_encrypted_but_invalid_cursor_schema_is_rejected(client, isolated_app_database, payload):
    import base64
    import json
    from core.participant_inbox import cursor_cipher, cursor_aad
    from test_participant_inbox_reads import BARN
    seed(isolated_app_database)
    nonce = b'cursor-probe'
    value = json.dumps(payload, separators=(',',':')).encode()
    aad = cursor_aad({'id':'owner','role':'horse_owner'}, {'barn_id':BARN})
    token = base64.urlsafe_b64encode(nonce + cursor_cipher().encrypt(nonce,value,aad)).decode().rstrip('=')
    response = client.get('/api/messages/inbox', headers=headers(), params={'cursor':token})
    assert response.status_code == 422, response.text
    assert 'Addressed content' not in response.text
