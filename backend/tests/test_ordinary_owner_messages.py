"""PIN03 prerequisite normal-JWT/real loopback Mongo; no UI/provider proof."""
import pytest
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import OperationFailure
from core import ordinary_owner_messages as ordinary

from test_participant_inbox_reads import seed, headers, BARN


def setup(db):
    seed(db)
    db.horses.insert_one({'id': 'ordinary-owner-horse', 'barn_id': BARN,
                         'name': 'Synthetic contact horse', 'owner_id': 'owner',
                         'trainer_id': 'trainer', 'status': 'active'})
    return db


def recipients(client, **params):
    return client.get('/api/messages/ordinary-recipients', headers=headers('trainer', 'trainer'), params=params)


def payload(choice, request_id='ordinary-owner-command-001'):
    return {'intent': 'new_ordinary', 'request_id': request_id, 'recipient_id': choice['recipient_id'],
            'expected_contact_version': choice['contact_version'], 'subject': 'Synthetic ordinary conversation',
            'body': 'A new ordinary question, not a converted horse-care draft.', 'confirmed': True}


def snapshot(db):
    return {name: list(db[name].find({})) for name in (
        'messages', 'message_send_commands', 'notifications', 'audit_events', 'users',
        'account_memberships', 'barns', 'horses', 'tasks', 'student_profiles', 'riders')}


def canonical_root(client, request_id='legacy-root-request-001'):
    # Existing authenticated canonical API fixture, not the new held intent
    # and not a normal staff UI initiation proof.
    response = client.post('/api/messages', headers=headers('trainer', 'trainer'), json={
        'request_id': request_id, 'to_user_id': 'owner', 'subject': 'Existing ordinary root',
        'body': 'Synthetic existing canonical root.', 'visibility': 'staff_only'})
    assert response.status_code == 200, response.text
    return response.json()['id']


def staff_read(client, root, actor=('trainer', 'trainer')):
    return client.get('/api/messages/staff-conversation', headers=headers(*actor), params={'conversation_id': root})


def test_graph_lookup_and_explicit_held_init_never_write_official_effects(client, isolated_app_database):
    db = setup(isolated_app_database)
    before = snapshot(db)
    response = recipients(client, q='Owner', position='Horse Owner')
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['can_initiate'] is False and data['truncated'] is False
    assert [item['recipient_id'] for item in data['recipients']] == ['owner']
    choice = data['recipients'][0]
    assert set(choice) == {'recipient_id', 'name', 'position', 'contact_version'}
    assert len(choice['contact_version']) == 64
    for _ in range(2):
        held = client.post('/api/messages/ordinary', headers=headers('trainer', 'trainer'), json=payload(choice))
        assert held.status_code == 409 and held.json()['detail']['code'] == ordinary.HELD_CODE, held.text
    receipt = client.get('/api/messages/ordinary-send-receipts/ordinary-owner-command-001', headers=headers('trainer', 'trainer'))
    assert receipt.status_code == 200 and receipt.json()['state'] == 'not_attempted'
    assert 'result' not in receipt.json() and receipt.json()['outcome'] == 'not_sent'
    assert snapshot(db) == before


def test_existing_canonical_root_owner_reply_exact_staff_read_is_read_adapter_only(client, isolated_app_database):
    db = setup(isolated_app_database)
    root = canonical_root(client)
    current = client.get('/api/messages/conversations/' + root, headers=headers())
    assert current.status_code == 200 and current.json()['capabilities']['reply'] is True, current.text
    sent = client.post('/api/messages/conversations/' + root + '/replies', headers=headers(), json={
        'request_id': 'owner-existing-root-reply', 'parent_message_id': root,
        'expected_context_version': current.json()['context_version'], 'body': 'Synthetic existing adult owner reply.', 'attachment_ids': []})
    assert sent.status_code == 201, sent.text
    before = snapshot(db)
    result = staff_read(client, root)
    assert result.status_code == 200, result.text
    dto = result.json()
    assert [m['id'] for m in dto['messages']] == [root, sent.json()['result']['id']]
    assert dto['messages'][1]['parent_message_id'] == root
    assert dto['capabilities'] == {'reply': False, 'acknowledge': False, 'download_attachments': False}
    assert snapshot(db) == before


@pytest.mark.parametrize('actor', [('owner', 'horse_owner'), ('rider', 'rider'), ('guardian', 'parent'), ('teen', 'rider')])
def test_participants_do_not_gain_staff_lookup_read_or_new_intent(client, isolated_app_database, actor):
    db = setup(isolated_app_database)
    root = canonical_root(client)
    before = snapshot(db)
    for path in ['/api/messages/ordinary-recipients', '/api/messages/staff-conversation?conversation_id=' + root,
                 '/api/messages/ordinary-send-receipts/ordinary-owner-command-001']:
        denied = client.get(path, headers=headers(*actor))
        assert denied.status_code in {403, 404}, denied.text
    attempt = client.post('/api/messages/ordinary', headers=headers(*actor), json=payload({'recipient_id': 'owner', 'contact_version': '0' * 64}))
    assert attempt.status_code in {403, 404}, attempt.text
    assert snapshot(db) == before


@pytest.mark.parametrize('change', ['owner_revoked', 'owner_disabled', 'owner_unknown', 'owner_minor_birthdate',
                                     'linked_student', 'foreign_linked_student', 'contradictory_rider', 'actor_removed', 'trainer_unassigned'])
def test_unavailable_contact_not_returned_from_existing_graph(client, isolated_app_database, change):
    db = setup(isolated_app_database)
    if change == 'owner_revoked':
        db.account_memberships.update_one({'user_id': 'owner'}, {'$set': {'membership_status': 'revoked'}})
    elif change == 'owner_disabled':
        db.users.update_one({'id': 'owner'}, {'$set': {'disabled': True}})
    elif change == 'owner_unknown':
        db.users.update_one({'id': 'owner'}, {'$set': {'minor_status': 'unknown'}})
    elif change == 'owner_minor_birthdate':
        db.users.update_one({'id': 'owner'}, {'$set': {'birthdate': '2014-01-01'}})
    elif change in {'linked_student', 'foreign_linked_student'}:
        db.student_profiles.insert_one({'id': 'contradictory-profile', 'barn_id': BARN if change == 'linked_student' else 'other-barn',
                                        'user_id': 'owner', 'minor_status': 'under_13'})
    elif change == 'contradictory_rider':
        db.riders.insert_one({'id': 'contradictory-rider', 'account_user_id': 'owner', 'minor_status': 'under_13'})
    elif change == 'actor_removed':
        db.horses.update_one({}, {'$set': {'removed_custodian_user_ids': ['trainer']}})
    else:
        db.horses.update_one({}, {'$set': {'trainer_id': 'another-trainer'}})
    before = snapshot(db)
    result = recipients(client)
    assert result.status_code == 200, result.text
    assert result.json()['recipients'] == []
    assert snapshot(db) == before


@pytest.mark.parametrize('field,value', [('horse_id', 'ordinary-owner-horse'), ('student_profile_id', 'secret'),
                                       ('from_user_id', 'peer'), ('participant_user_ids', ['peer']),
                                       ('attachment_ids', []), ('visibility', 'staff_only'), ('confirmed', False)])
def test_new_intent_does_not_convert_context_or_accept_override(client, isolated_app_database, field, value):
    db = setup(isolated_app_database)
    choice = recipients(client).json()['recipients'][0]
    doc = payload(choice); doc[field] = value
    before = snapshot(db)
    response = client.post('/api/messages/ordinary', headers=headers('trainer', 'trainer'), json=doc)
    assert response.status_code == 422, response.text
    assert snapshot(db) == before


def test_held_receipt_never_relabels_or_releases_existing_legacy_command(client, isolated_app_database):
    db = setup(isolated_app_database)
    root = canonical_root(client, 'ordinary-owner-command-001')
    before = snapshot(db)
    response = client.get('/api/messages/ordinary-send-receipts/ordinary-owner-command-001', headers=headers('trainer', 'trainer'))
    assert response.status_code == 200 and response.json()['state'] == 'not_attempted'
    assert root not in response.text and 'result' not in response.json()
    db.account_memberships.update_one({'user_id': 'trainer'}, {'$set': {'membership_status': 'revoked'}})
    denied = client.get('/api/messages/ordinary-send-receipts/ordinary-owner-command-001', headers=headers('trainer', 'trainer'))
    assert denied.status_code in {403, 404} and root not in denied.text
    assert db.messages.count_documents({}) == len(before['messages'])
    assert db.message_send_commands.count_documents({}) == len(before['message_send_commands'])


@pytest.mark.parametrize('change', ['root_internal', 'unproven_child', 'foreign_proof', 'other_staff', 'actor_revoked'])
def test_staff_exact_read_requires_current_authority_and_committed_lineage(client, isolated_app_database, change):
    db = setup(isolated_app_database)
    root = canonical_root(client)
    actor = ('trainer', 'trainer')
    if change == 'root_internal':
        db.messages.update_one({'id': root}, {'$set': {'communication_class': 'internal'}})
    elif change == 'unproven_child':
        db.messages.insert_one({'id': 'unproved-child', 'barn_id': BARN, 'from_user_id': 'owner', 'to_user_id': 'trainer',
            'participant_user_ids': ['owner', 'trainer'], 'subject': 'Existing ordinary root', 'body': 'PRIVATE UNPROVED',
            'created_at': '2026-10-19T23:00:00Z', 'visibility': 'direct', 'participant_reply_v1': True,
            'inbox_root_id': root, 'inbox_parent_id': root, 'send_command_key': 'missing'})
    elif change == 'foreign_proof':
        db.message_send_commands.update_one({'resource_id': root}, {'$set': {'actor_id': 'peer'}})
    elif change == 'other_staff':
        db.users.update_one({'id': 'peer'}, {'$set': {'role': 'barn_manager'}})
        db.account_memberships.update_one({'user_id': 'peer'}, {'$set': {'role': 'barn_manager'}})
        actor = ('peer', 'barn_manager')
    else:
        db.account_memberships.update_one({'user_id': 'trainer'}, {'$set': {'membership_status': 'revoked'}})
    before = snapshot(db)
    denied = staff_read(client, root, actor)
    assert denied.status_code in {403, 404, 409}, denied.text
    assert 'PRIVATE UNPROVED' not in denied.text
    assert snapshot(db) == before


def test_final_snapshot_sees_contact_revocation_after_discovery(client, isolated_app_database, monkeypatch):
    db = setup(isolated_app_database)
    original = ordinary.validate_contacts_snapshot
    reached = []
    async def interleave(*args, **kwargs):
        reached.append(True)
        db.account_memberships.update_one({'user_id': 'owner'}, {'$set': {'membership_status': 'revoked'}})
        return await original(*args, **kwargs)
    monkeypatch.setattr(ordinary, 'validate_contacts_snapshot', interleave)
    denied = recipients(client)
    assert reached and denied.status_code in {403, 404, 409}, denied.text
    assert 'Owner' not in denied.text
    assert db.message_send_commands.count_documents({}) == 0


def test_snapshot_unsupported_is_hold_not_sequential_fallback(client, isolated_app_database, monkeypatch):
    db = setup(isolated_app_database)
    root = canonical_root(client)
    before = snapshot(db)
    def unavailable(*args, **kwargs):
        raise OperationFailure('Synthetic unsupported snapshot read concern')
    monkeypatch.setattr(AsyncIOMotorCollection, 'with_options', unavailable)
    denied = staff_read(client, root)
    assert denied.status_code == 503, denied.text
    assert snapshot(db) == before


def test_same_subject_distinct_roots_and_reserved_query_key_remain_exact(client, isolated_app_database):
    db = setup(isolated_app_database)
    first = canonical_root(client, 'separate-root-request-one')
    second = canonical_root(client, 'separate-root-request-two')
    weird = '根 /?&#% \x00 exact'
    db.messages.update_one({'id': second}, {'$set': {'id': weird}})
    db.message_send_commands.update_one({'resource_id': second}, {'$set': {'resource_id': weird}})
    before = snapshot(db)
    a = staff_read(client, first); b = staff_read(client, weird)
    assert a.status_code == 200 and b.status_code == 200, (a.text, b.text)
    assert [m['id'] for m in a.json()['messages']] == [first]
    assert [m['id'] for m in b.json()['messages']] == [weird]
    assert b.json()['conversation_id'] == weird
    assert snapshot(db) == before



def test_care_assignment_revoked_after_discovery_does_not_release_contact(client, isolated_app_database, monkeypatch):
    db = setup(isolated_app_database)
    db.users.update_one({'id': 'trainer'}, {'$set': {'role': 'groom'}})
    db.account_memberships.update_one({'user_id': 'trainer'}, {'$set': {'role': 'groom'}})
    db.tasks.insert_one({'id': 'current-care-task', 'barn_id': BARN, 'status': 'due',
                        'linked_horse_ids': ['ordinary-owner-horse'], 'assignee_user_id': 'trainer'})
    original = ordinary.validate_contacts_snapshot
    reached = []
    async def interleave(*args, **kwargs):
        reached.append(True)
        db.tasks.update_one({'id': 'current-care-task'}, {'$set': {'status': 'cancelled'}})
        return await original(*args, **kwargs)
    monkeypatch.setattr(ordinary, 'validate_contacts_snapshot', interleave)
    denied = client.get('/api/messages/ordinary-recipients', headers=headers('trainer', 'groom'))
    assert reached and denied.status_code in {403, 404, 409}, denied.text
    assert 'Owner' not in denied.text
    assert db.message_send_commands.count_documents({}) == 0


def test_literal_identity_starting_dollar_remains_an_identity_not_an_expression(client, isolated_app_database):
    db = setup(isolated_app_database)
    db.users.update_one({'id': 'owner'}, {'$set': {'id': '$owner'}})
    db.account_memberships.update_one({'user_id': 'owner'}, {'$set': {'user_id': '$owner'}})
    db.horses.update_one({}, {'$set': {'owner_id': '$owner'}})
    before = snapshot(db)
    result = recipients(client)
    assert result.status_code == 200, result.text
    assert [item['recipient_id'] for item in result.json()['recipients']] == ['$owner']
    assert snapshot(db) == before

@pytest.mark.parametrize('role', ['admin', 'barn_owner', 'barn_manager', 'trainer', 'groom', 'working_student'])
def test_each_current_adult_staff_role_uses_its_existing_contact_graph(client, isolated_app_database, role):
    db = setup(isolated_app_database)
    db.users.update_one({'id': 'trainer'}, {'$set': {'role': role}})
    db.account_memberships.update_one({'user_id': 'trainer'}, {'$set': {'role': role}})
    if role in {'groom', 'working_student'}:
        db.tasks.insert_one({'id': 'current-role-care-task', 'barn_id': BARN, 'status': 'due',
                            'linked_horse_ids': ['ordinary-owner-horse'], 'assignee_role': role})
    before = snapshot(db)
    response = client.get('/api/messages/ordinary-recipients', headers=headers('trainer', role))
    assert response.status_code == 200, response.text
    assert [item['recipient_id'] for item in response.json()['recipients']] == ['owner']
    denied = client.post('/api/messages/ordinary', headers=headers('trainer', role), json=payload(response.json()['recipients'][0]))
    assert denied.status_code == 409 and denied.json()['detail']['code'] == ordinary.HELD_CODE
    assert snapshot(db) == before


@pytest.mark.parametrize('change', ['actor_under13', 'actor_unknown', 'actor_wrong_membership_role', 'actor_pending',
                                     'owner_wrong_membership_role', 'owner_ambiguous_adult_rider',
                                     'owner_elsewhere', 'horse_archived'])
def test_discovery_holds_current_account_ambiguity_and_stale_graph(client, isolated_app_database, change):
    db = setup(isolated_app_database)
    if change == 'actor_under13':
        db.users.update_one({'id': 'trainer'}, {'$set': {'birthdate': '2016-01-01'}})
    elif change == 'actor_unknown':
        db.users.update_one({'id': 'trainer'}, {'$unset': {'minor_status': ''}})
    elif change == 'actor_wrong_membership_role':
        db.account_memberships.update_one({'user_id': 'trainer'}, {'$set': {'role': 'horse_owner'}})
    elif change == 'actor_pending':
        db.account_memberships.update_one({'user_id': 'trainer'}, {'$set': {'membership_status': 'pending_review'}})
    elif change == 'owner_wrong_membership_role':
        db.account_memberships.update_one({'user_id': 'owner'}, {'$set': {'role': 'trainer'}})
    elif change == 'owner_ambiguous_adult_rider':
        db.riders.insert_one({'id': 'linked-adult-rider', 'user_id': 'owner', 'account_user_id': 'teen', 'minor_status': 'adult'})
    elif change == 'owner_elsewhere':
        db.account_memberships.update_one({'user_id': 'owner'}, {'$set': {'barn_id': 'other-barn', 'account_id': 'other-barn'}})
    else:
        db.horses.update_one({}, {'$set': {'archived_at': '2026-10-19T00:00:00Z'}})
    before = snapshot(db)
    result = recipients(client)
    if change.startswith('actor_'):
        assert result.status_code in {403, 404}, result.text
    else:
        assert result.status_code == 200 and result.json()['recipients'] == [], result.text
    assert snapshot(db) == before


def test_a_listed_owner_stays_a_contact_even_on_the_removed_list(client, isolated_app_database):
    db = setup(isolated_app_database)
    db.horses.update_one({}, {'$set': {'removed_custodian_user_ids': ['owner']}})
    result = recipients(client)
    assert result.status_code == 200, result.text
    assert [item['recipient_id'] for item in result.json()['recipients']] == ['owner']


@pytest.mark.parametrize('value', [1, 'true', None])
def test_confirmation_is_strict_not_coerced(client, isolated_app_database, value):
    db = setup(isolated_app_database)
    doc = payload(recipients(client).json()['recipients'][0]); doc['confirmed'] = value
    before = snapshot(db)
    result = client.post('/api/messages/ordinary', headers=headers('trainer', 'trainer'), json=doc)
    assert result.status_code == 422, result.text
    assert snapshot(db) == before


@pytest.mark.parametrize('change', ['actor_revoked', 'target_under13', 'root_internal', 'proof_foreign', 'facility_inactive'])
def test_staff_single_release_snapshot_observes_current_mutations(client, isolated_app_database, monkeypatch, change):
    db = setup(isolated_app_database)
    root = canonical_root(client)
    original = ordinary.snapshot_rows
    reached = []
    async def interleave(collection, pipeline):
        reached.append(True)
        if change == 'actor_revoked':
            db.account_memberships.update_one({'user_id': 'trainer'}, {'$set': {'membership_status': 'revoked'}})
        elif change == 'target_under13':
            db.users.update_one({'id': 'owner'}, {'$set': {'birthdate': '2016-01-01'}})
        elif change == 'root_internal':
            db.messages.update_one({'id': root}, {'$set': {'communication_class': 'internal'}})
        elif change == 'proof_foreign':
            db.message_send_commands.update_one({'resource_id': root}, {'$set': {'actor_id': 'peer'}})
        else:
            db.barns.update_one({'id': BARN}, {'$set': {'status': 'inactive'}})
        return await original(collection, pipeline)
    monkeypatch.setattr(ordinary, 'snapshot_rows', interleave)
    denied = staff_read(client, root)
    assert reached and denied.status_code in {403, 404, 409}, denied.text
    assert 'Synthetic existing canonical root.' not in denied.text
    assert db.messages.count_documents({}) == 4 and db.message_send_commands.count_documents({}) == 1


def test_safe_read_dto_does_not_release_private_attachment_or_source_fields(client, isolated_app_database):
    db = setup(isolated_app_database)
    root = canonical_root(client)
    db.messages.update_one({'id': root}, {'$set': {
        'attachments': [{'id': 'official-file'}, {'id': 'foreign-file'}],
        'private_note': 'PRIVATE RAW SOURCE', 'delivery_provider_response': {'secret': 'PRIVATE PROVIDER'},
    }})
    db.message_attachments.insert_many([
        {'id': 'official-file', 'message_id': root, 'barn_id': BARN, 'status': 'uploaded',
         'filename': 'Synthetic.txt', 'mime_type': 'text/plain', 'byte_size': 9,
         'storage_key': 'PRIVATE STORAGE KEY', 'uploader_id': 'trainer'},
        {'id': 'foreign-file', 'message_id': 'another-message', 'barn_id': BARN, 'status': 'uploaded',
         'filename': 'PRIVATE FOREIGN', 'mime_type': 'text/plain', 'byte_size': 9},
    ])
    before = snapshot(db)
    result = staff_read(client, root)
    assert result.status_code == 200, result.text
    item = result.json()['messages'][0]
    assert item['attachments'] == [{'id': 'official-file', 'filename': 'Synthetic.txt', 'mime_type': 'text/plain', 'byte_size': 9}]
    assert all(secret not in result.text for secret in ['PRIVATE RAW SOURCE', 'PRIVATE PROVIDER', 'PRIVATE STORAGE KEY', 'PRIVATE FOREIGN', 'send_command_key', 'minor_status'])
    assert result.json()['capabilities']['download_attachments'] is False
    assert snapshot(db) == before


def test_literal_actor_dollar_and_empty_position_query_never_enumerate_directory(client, isolated_app_database):
    db = setup(isolated_app_database)
    db.users.update_one({'id': 'trainer'}, {'$set': {'id': '$trainer'}})
    db.account_memberships.update_one({'user_id': 'trainer'}, {'$set': {'user_id': '$trainer'}})
    db.horses.update_one({}, {'$set': {'trainer_id': '$trainer'}})
    before = snapshot(db)
    response = client.get('/api/messages/ordinary-recipients', headers=headers('$trainer', 'trainer'))
    assert response.status_code == 200 and [item['recipient_id'] for item in response.json()['recipients']] == ['owner'], response.text
    empty = client.get('/api/messages/ordinary-recipients', headers=headers('$trainer', 'trainer'), params={'position': 'Trainer'})
    assert empty.status_code == 200 and empty.json()['recipients'] == []
    assert snapshot(db) == before

@pytest.mark.parametrize('boundary', ['children', 'assets'])
def test_exact_read_holds_over_bound_history_instead_of_truncating(client, isolated_app_database, boundary):
    db = setup(isolated_app_database)
    root = canonical_root(client)
    if boundary == 'children':
        db.messages.insert_many([{'id': 'bounded-child-' + str(i), 'barn_id': BARN,
            'participant_reply_v1': True, 'inbox_root_id': root, 'created_at': '2026-10-19T23:00:00Z'}
            for i in range(ordinary.replies.MAX_REPLIES + 1)])
    else:
        db.message_attachments.insert_many([{'id': 'bounded-asset-' + str(i), 'message_id': root,
            'barn_id': BARN, 'status': 'uploaded'} for i in range(1001)])
    before = snapshot(db)
    response = staff_read(client, root)
    assert response.status_code == 409 and 'bounded history' in response.text, response.text
    assert 'Synthetic existing canonical root.' not in response.text
    assert snapshot(db) == before


def test_graph_filtered_empty_is_not_a_directory_and_stale_choice_never_sends(client, isolated_app_database):
    db = setup(isolated_app_database)
    choice = recipients(client).json()['recipients'][0]
    before = snapshot(db)
    for query in [{'q': 'Peer'}, {'position': 'Trainer'}, {'q': 'name not present'}]:
        response = recipients(client, **query)
        assert response.status_code == 200 and response.json()['recipients'] == []
    stale = payload(choice); stale['expected_contact_version'] = '0' * 64
    response = client.post('/api/messages/ordinary', headers=headers('trainer', 'trainer'), json=stale)
    assert response.status_code == 409 and 'contact changed' in response.text
    assert snapshot(db) == before


@pytest.mark.parametrize('kind', ['student_profile', 'rider'])
def test_array_link_authority_does_not_disappear_from_final_snapshot(client, isolated_app_database, kind):
    db = setup(isolated_app_database)
    root = canonical_root(client)
    if kind == 'student_profile':
        db.student_profiles.insert_one({'id': 'array-linked-student', 'barn_id': BARN,
            'user_id': ['owner', 'teen'], 'minor_status': 'under_13'})
    else:
        db.riders.insert_one({'id': 'array-linked-rider', 'barn_id': BARN,
            'account_user_id': ['owner', 'teen'], 'minor_status': 'adult'})
    before = snapshot(db)
    result = staff_read(client, root)
    assert result.status_code in {403,404,409}, result.text
    assert 'Synthetic existing canonical root.' not in result.text
    assert snapshot(db) == before
