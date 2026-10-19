"""New-link target eligibility, real JWT/loopback Mongo; no contact sends."""
import pytest

from core.minor_safety import GUARDIAN_AUTHORITY_SCOPES
from routes import student_guardians
from test_guardian_authority_transactions import setup, snapshot, create_guardian
from test_participant_inbox_reads import BARN
from test_participant_replies import counts


@pytest.mark.parametrize('mode', ['legacy_no_rows', 'explicit_other_home', 'explicit_parent_relationship', 'explicit_missing_home_role'])
def test_new_guardian_preserves_current_parent_and_existing_compatibility_modes(client, isolated_app_database, mode):
    db = setup(isolated_app_database)
    if mode == 'legacy_no_rows':
        db.account_memberships.delete_many({'user_id': 'extra-parent'})
    elif mode == 'explicit_other_home':
        db.users.update_one({'id': 'extra-parent'}, {'$set': {'barn_id': 'other-home', 'role': 'trainer'}})
    elif mode == 'explicit_parent_relationship':
        db.users.update_one({'id': 'extra-parent'}, {'$set': {'role': 'trainer'}})
        db.account_memberships.update_one({'user_id': 'extra-parent'}, {'$set': {'role': 'trainer', 'relationship_type': 'parent'}})
    else:
        db.users.update_one({'id': 'extra-parent'}, {'$unset': {'role': ''}})
    response = create_guardian(client)
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'active'
    assert set(response.json()['authority_scopes']) == GUARDIAN_AUTHORITY_SCOPES
    assert db.guardian_links.count_documents({'guardian_user_id': 'extra-parent'}) == 1
    assert db.student_profiles.find_one({'id': 'student-teen'})['guardian_safeguarding_version'] == 1
    assert counts(db) == {'messages': 4, 'message_send_commands': 0, 'notifications': 0}


@pytest.mark.parametrize('role', [None, ''])
def test_no_row_compatibility_does_not_invent_guardian_role(client, isolated_app_database, role):
    db = setup(isolated_app_database)
    db.account_memberships.delete_many({'user_id': 'extra-parent'})
    db.users.update_one({'id': 'extra-parent'}, {'$set': {'role': role}})
    before = snapshot(db)
    response = create_guardian(client)
    assert response.status_code in {403, 404, 409}, response.text
    assert snapshot(db) == before


@pytest.mark.parametrize('change', ['disabled', 'account_suspended', 'status_deleted', 'membership_role_inactive'])
def test_inactive_target_never_receives_new_active_link_or_fence(client, isolated_app_database, change):
    db = setup(isolated_app_database)
    if change == 'disabled':
        db.users.update_one({'id': 'extra-parent'}, {'$set': {'disabled': True}})
    elif change == 'account_suspended':
        db.users.update_one({'id': 'extra-parent'}, {'$set': {'account_status': 'suspended'}})
    elif change == 'status_deleted':
        db.users.update_one({'id': 'extra-parent'}, {'$set': {'status': 'deleted'}})
    else:
        db.account_memberships.update_one({'user_id': 'extra-parent'}, {'$set': {'role_status': 'suspended'}})
    before = snapshot(db)
    response = create_guardian(client)
    assert response.status_code in {403, 404, 409}, response.text
    assert snapshot(db) == before


@pytest.mark.parametrize('change', ['non_parent_role', 'only_other_facility'])
def test_explicit_rows_override_stale_parent_home_role_and_facility(client, isolated_app_database, change):
    db = setup(isolated_app_database)
    update = {'role': 'trainer', 'relationship_type': 'staff'} if change == 'non_parent_role' else {'barn_id': 'other-barn', 'account_id': 'other-barn'}
    db.account_memberships.update_one({'user_id': 'extra-parent'}, {'$set': update})
    before = snapshot(db)
    response = create_guardian(client)
    assert response.status_code in {403, 404, 409}, response.text
    assert snapshot(db) == before


@pytest.mark.parametrize('change', ['membership_revoked', 'account_disabled'])
def test_target_authority_loss_inside_transaction_rolls_back_new_link_and_fences(client, isolated_app_database, monkeypatch, change):
    db = setup(isolated_app_database)
    original = student_guardians._user_is_guardian_candidate
    reached = []

    async def interleave(store, user_id, barn_id):
        result = await original(store, user_id, barn_id)
        if getattr(store, '_student_contact_transaction', None) is True and not reached:
            reached.append(True)
            if change == 'membership_revoked':
                db.account_memberships.update_one({'user_id': 'extra-parent'}, {'$set': {'membership_status': 'revoked'}})
            else:
                db.users.update_one({'id': 'extra-parent'}, {'$set': {'disabled': True}})
        return result

    monkeypatch.setattr(student_guardians, '_user_is_guardian_candidate', interleave)
    response = create_guardian(client)
    assert reached and response.status_code in {403, 404, 409}, response.text
    assert db.guardian_links.count_documents({'guardian_user_id': 'extra-parent'}) == 0
    assert 'guardian_safeguarding_version' not in db.student_profiles.find_one({'id': 'student-teen'})
    for collection in ['users', 'barns', 'account_memberships']:
        assert db[collection].count_documents({'student_contact_authority_revision': {'$exists': True}}) == 0
    assert counts(db) == {'messages': 4, 'message_send_commands': 0, 'notifications': 0}
