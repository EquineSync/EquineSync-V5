"""FF-04-R014: a stale access editor cannot overwrite a newer restriction.

Two ways a restriction reaches an open editor:

* It changes a row the editor's source version covers (a wider guardian
  restriction, a sharing change, another manager's revoke of the same grant).
  The stale command is refused before any write and the private draft is
  kept. The editor must be reopened on the current record; deciding again
  from there is a new, informed decision (the positive control), which is
  what R014 asks for: no silent overwrite, a safe correction path.
* It changes something outside that version: the grantee's own account ends.
  The version is unchanged, so the handler itself must re-read the grantee at
  commit and refuse. Owner horse grants stop only for an ended account;
  suspension does not stop them (founder decision, 25 Oct 2026).

Each refusal has a positive control (the same command on a current version,
or with the grantee current, succeeds), so a 409 here is that cause alone.
"""
import httpx
import pytest
from test_care_editor_recovery import run_db, quiet_audit  # noqa: F401  (autouse fixture)
from test_input_recovery import config, encrypted  # noqa: F401  (autouse fixture)
from test_access_editor_recovery import access_seed, access_app
from core.recovery_care_editors import SOURCE_VERSION

MANAGER = {'id': 'manager', 'barn_id': 'barn', 'role': 'barn_manager'}
OWNER = {'id': 'owner', 'barn_id': 'barn', 'role': 'horse_owner'}
PARENT = {'id': 'parent', 'barn_id': 'barn', 'role': 'parent'}


def _context(subject):
    return {'subject_id': subject, 'record_id': None, 'source_version': SOURCE_VERSION}


async def _version(client, prefix, name, subject):
    response = await client.get(prefix + '/editor-sources/care_editor_' + name, params={'subject_id': subject})
    assert response.status_code == 200, response.text
    return response.json()['source_version']


async def _with_review(client, path, body):
    """FF-07-R003: a ledger share carries the version of its review; other routes are unchanged."""
    if not path.endswith('/ledger-access'):
        return body
    r = await client.post(path + '/review', json=body)
    return {**body, 'projection_version': r.json().get('projection_version')} if r.status_code == 200 else body


async def _command(client, prefix, name, action, subject, version, data, request_id):
    if name == 'access_ledger' and action == 'create':
        data = await _with_review(client, prefix + '/horses/' + subject + '/ledger-access', data)
    body = {'request_id': request_id, 'context': _context(subject), 'base_version': version, 'data': data}
    return await client.post(prefix + '/editor-commands/care_editor_' + name + '/' + action, json=body)


async def _restricted_link(db):
    await db.guardian_links.update_one({'id': 'guardian'}, {'$set': {'restricted_scopes': ['LESSON_PARTICIPATION'], 'version': 2}})


# name, action, subject, user, prefix, data, setup, concurrent restriction, restriction still holds
IN_VERSION = [
    ('guardian_lift_after_wider_restriction', 'access_guardian', 'lift', 'student', MANAGER, '/student-profiles',
     {'link_id': 'guardian', 'reason': 'Synthetic lift'}, _restricted_link,
     lambda db: db.guardian_links.update_one({'id': 'guardian'}, {'$set': {
         'restricted_scopes': ['LESSON_PARTICIPATION', 'COMMUNICATIONS'], 'version': 3}}),
     lambda link: link.get('restricted_scopes') == ['LESSON_PARTICIPATION', 'COMMUNICATIONS']),
    ('contact_after_guardian_restricted', 'access_contact', 'create', 'student', PARENT, '',
     {'student_profile_id': 'student', 'scope': 'adult', 'adult_user_id': 'trainer', 'reason': 'Synthetic reason'}, None,
     lambda db: db.guardian_links.update_one({'id': 'guardian'}, {'$set': {
         'restricted_scopes': ['COMMUNICATIONS'], 'version': 2}}),
     None),
    ('sharing_after_narrower_save', 'access_sharing', 'save', 'horse', OWNER, '', {'care': True}, None,
     lambda db: db.horses.update_one({'id': 'horse'}, {'$set': {'member_sharing': {'care': False}}}),
     None),
    ('lease_after_manager_revoke', 'access_lease', 'create', 'horse', OWNER, '', {'user_id': 'rider'}, None,
     lambda db: db.horse_access_grants.insert_one({
         'id': 'old-lease', 'barn_id': 'barn', 'horse_id': 'horse', 'grant_type': 'leasee', 'grantee_user_id': 'rider',
         'status': 'revoked', 'revoked_by_user_id': 'manager', 'revoke_reason': 'Synthetic restriction'}),
     None),
    ('ledger_after_manager_revoke', 'access_ledger', 'create', 'horse', OWNER, '',
     {'category': 'provider', 'user_id': 'vet', 'redactions': [], 'purpose': 'Synthetic share purpose'}, None,
     lambda db: db.horse_access_grants.insert_one({
         'id': 'old-ledger', 'barn_id': 'barn', 'horse_id': 'horse', 'grant_type': 'ledger_viewer', 'category': 'provider',
         'grantee_user_id': 'vet', 'status': 'revoked', 'revoked_by_user_id': 'manager'}),
     None),
    ('delegation_after_revoke', 'access_delegation', 'grant', 'barn', MANAGER, '',
     {'to_user_id': 'trainer', 'capabilities': ['training:write'], 'starts_at': '2026-10-14T00:00:00Z',
      'ends_at': '2026-10-20T00:00:00Z', 'reason': 'Synthetic coverage'}, None,
     lambda db: db.delegations.insert_one({
         'id': 'old-delegation', 'barn_id': 'barn', 'from_user_id': 'manager', 'to_user_id': 'trainer',
         'capabilities': ['training:write'], 'status': 'revoked', 'revoke_reason': 'Synthetic restriction'}),
     None),
    ('invoice_authority_after_revoke', 'access_barn', 'invoice', 'barn', MANAGER, '', {'trainer_user_id': 'trainer'}, None,
     lambda db: db.barn_privilege_grants.insert_one({
         'id': 'old-invoice', 'barn_id': 'barn', 'kind': 'invoice_authority', 'grantor_user_id': 'manager',
         'grantee_user_id': 'trainer', 'status': 'revoked'}),
     None),
]


@pytest.mark.requires_mongo
@pytest.mark.parametrize('case,name,action,subject,user,prefix,data,setup,concurrent,holds', IN_VERSION, ids=[c[0] for c in IN_VERSION])
def test_stale_editor_cannot_overwrite_a_restriction_it_did_not_see(_require_mongo, case, name, action, subject, user, prefix, data, setup, concurrent, holds):
    async def check(db):
        await access_seed(db)
        if setup:
            await setup(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db, dict(user))), base_url='http://test') as client:
            stale = await _version(client, prefix, name, subject)
            await concurrent(db)
            before = {c: await db[c].find({}, {'_id': 0}).sort('id', 1).to_list(100)
                      for c in ('horses', 'guardian_links', 'horse_access_grants', 'delegations', 'barn_privilege_grants', 'minor_contact_restrictions')}
            refused = await _command(client, prefix, name, action, subject, stale, data, 'r014-stale-' + case)
            assert refused.status_code == 409, refused.text
            # Refused in preflight, before any receipt claim or domain write.
            assert refused.json()['detail']['code'] == 'editor_command_rejected', refused.text
            assert 'source changed' in refused.json()['detail']['message'], refused.text
            assert await db.registered_editor_command_receipts.count_documents({}) == 0
            for collection, rows in before.items():
                assert await db[collection].find({}, {'_id': 0}).sort('id', 1).to_list(100) == rows, collection
            if holds:
                assert holds(await db.guardian_links.find_one({'id': 'guardian'}, {'_id': 0}))
            # Positive control: reviewed against the current record, the same
            # decision is an ordinary, deliberate one and goes through.
            current = await _version(client, prefix, name, subject)
            assert current != stale
            if name == 'access_contact':
                return  # a restricted guardian is refused at commit as well; covered below
            accepted = await _command(client, prefix, name, action, subject, current, data, 'r014-current-' + case)
            assert accepted.status_code == 200, accepted.text
            assert accepted.json()['state'] == 'completed', accepted.text
    run_db(check)


@pytest.mark.requires_mongo
def test_refused_stale_command_keeps_the_private_draft(_require_mongo):
    async def check(db):
        await access_seed(db)
        await _restricted_link(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db, dict(MANAGER))), base_url='http://test') as client:
            ctx = {'adapter': 'care_editor_access_guardian', **_context('student')}
            opened = await client.post('/recovery-drafts/open', json=ctx)
            assert opened.status_code == 200, opened.text
            draft = {'form': {'liftId': 'guardian', 'liftReason': 'raw private lift note'}, 'baseVersion': 'stale', 'pendingCreate': None}
            saved = await client.put('/recovery-drafts/' + opened.json()['draft_id'], json=encrypted(opened.json(), draft))
            assert saved.status_code == 200, saved.text
            stale = await _version(client, '/student-profiles', 'access_guardian', 'student')
            await db.guardian_links.update_one({'id': 'guardian'}, {'$set': {'restricted_scopes': ['LESSON_PARTICIPATION', 'COMMUNICATIONS'], 'version': 3}})
            refused = await _command(client, '/student-profiles', 'access_guardian', 'lift', 'student', stale,
                                     {'link_id': 'guardian', 'reason': 'Synthetic lift'}, 'r014-draft')
            assert refused.status_code == 409, refused.text
            reopened = await client.post('/recovery-drafts/open', json=ctx)
            assert reopened.status_code == 200, reopened.text
            assert reopened.json()['draft_id'] == opened.json()['draft_id']
            assert reopened.json()['revision'] == opened.json()['revision'] + 1
            assert 'raw private' not in str(await db.private_input_recovery.find_one({}))
    run_db(check)


def _ended(field, value):
    return lambda db, uid: db.users.update_one({'id': uid}, {'$set': {field: value}})


# name, action, subject, user, data, grantee, how the account ends, rows that must stay inactive
GRANTEE_ENDS = [
    ('invoice_authority_trainer_deleted', 'access_barn', 'invoice', 'barn', MANAGER, {'trainer_user_id': 'trainer'},
     'trainer', _ended('account_status', 'deleted'), 'barn_privilege_grants'),
    ('invoice_authority_trainer_pending_role', 'access_barn', 'invoice', 'barn', MANAGER, {'trainer_user_id': 'trainer'},
     'trainer', _ended('role_status', 'pending_review'), 'barn_privilege_grants'),
    ('delegation_trainer_disabled', 'access_delegation', 'grant', 'barn', MANAGER,
     {'to_user_id': 'trainer', 'capabilities': ['training:write'], 'starts_at': '2026-10-14T00:00:00Z',
      'ends_at': '2026-10-20T00:00:00Z', 'reason': 'Synthetic coverage'},
     'trainer', _ended('disabled', True), 'delegations'),
    ('lease_rider_disabled', 'access_lease', 'create', 'horse', OWNER, {'user_id': 'rider'},
     'rider', _ended('account_status', 'disabled'), 'horse_access_grants'),
    ('ledger_vet_deleted', 'access_ledger', 'create', 'horse', OWNER, {'category': 'provider', 'user_id': 'vet', 'redactions': [], 'purpose': 'Synthetic share purpose'},
     'vet', _ended('account_status', 'deleted'), 'horse_access_grants'),
]


@pytest.mark.requires_mongo
@pytest.mark.parametrize('case,name,action,subject,user,data,grantee,end,collection', GRANTEE_ENDS, ids=[c[0] for c in GRANTEE_ENDS])
def test_grantee_that_ended_after_the_editor_opened_is_refused_at_commit(_require_mongo, case, name, action, subject, user, data, grantee, end, collection):
    async def check(db):
        await access_seed(db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db, dict(user))), base_url='http://test') as client:
            stale = await _version(client, '', name, subject)
            await end(db, grantee)
            # The grantee's account is outside the editor's source version, so
            # nothing upstream notices; the handler's own read must refuse.
            assert await _version(client, '', name, subject) == stale
            refused = await _command(client, '', name, action, subject, stale, data, 'r014-ended-' + case)
            assert refused.status_code == 409, refused.text
            assert 'not active' in refused.text, refused.text
            assert await db[collection].count_documents({'status': {'$in': ['active', 'pending', 'editor_pending']}}) == 0
            horse = await db.horses.find_one({'id': 'horse'}, {'_id': 0})
            assert grantee not in (horse.get('lessee_user_ids') or []) + (horse.get('ledger_viewer_user_ids') or [])
            assert await db.notifications.count_documents({'user_id': grantee}) == 0
            claim = await db.registered_editor_command_receipts.find_one({})
            assert claim is None or claim.get('state') != 'completed', claim
            # Positive control: the same decision for a current grantee goes through.
            await db.users.update_one({'id': grantee}, {'$set': {'account_status': 'active'},
                                                       '$unset': {'disabled': '', 'role_status': ''}})
            accepted = await _command(client, '', name, action, subject, await _version(client, '', name, subject),
                                      data, 'r014-current-' + case)
            assert accepted.status_code == 200, accepted.text
            assert accepted.json()['state'] == 'completed', accepted.text
    run_db(check)


# Legacy routes share the handlers, so the same commit-time read applies.
LEGACY = [
    ('lease', OWNER, '/horses/horse/leasee-grants', {'user_id': 'rider'}, 'rider'),
    ('lease_by_email', OWNER, '/horses/horse/leasee-grants', {'email': 'rider@example.test'}, 'rider'),
    ('ledger', OWNER, '/horses/horse/ledger-access', {'category': 'provider', 'user_id': 'vet', 'redactions': [], 'purpose': 'Synthetic share purpose'}, 'vet'),
    ('invoice_authority', MANAGER, '/barn-grants/invoice-authority', {'trainer_user_id': 'trainer'}, 'trainer'),
    ('lesson_cover', {'id': 'trainer', 'barn_id': 'barn', 'role': 'trainer'}, '/barn-grants/lesson-cover',
     {'trainer_user_id': 'trainer2'}, 'trainer2'),
]


@pytest.mark.requires_mongo
@pytest.mark.parametrize('case,user,path,body,grantee', LEGACY, ids=[c[0] for c in LEGACY])
def test_legacy_routes_refuse_an_ended_grantee(_require_mongo, case, user, path, body, grantee):
    async def check(db):
        await access_seed(db)
        await db.users.insert_one({'id': 'trainer2', 'barn_id': 'barn', 'role': 'trainer', 'full_name': 'Synthetic trainer2',
                                   'email': 'trainer2@example.test', 'account_status': 'active'})
        await db.users.update_one({'id': grantee}, {'$set': {'account_status': 'deleted'}})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db, dict(user))), base_url='http://test') as client:
            refused = await client.post(path, json=await _with_review(client, path, body))
            assert refused.status_code == 409, refused.text
            assert 'not active' in refused.text, refused.text
            assert await db.horse_access_grants.count_documents({}) == 0
            assert await db.barn_privilege_grants.count_documents({}) == 0
            await db.users.update_one({'id': grantee}, {'$set': {'account_status': 'active'}})
            assert (await client.post(path, json=await _with_review(client, path, body))).status_code in {200, 201}
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize('status', [{'role_status': 'pending_review'}, {'role_status': 'rejected'}, {'status': 'suspended'},
                                    {'account_status': 'deleted'}], ids=['pending_review', 'rejected', 'legacy_suspended', 'deleted'])
def test_draft_preparation_grant_needs_a_current_grantee(_require_mongo, status):
    """Draft preparation is staff authority too; it does not use _trainer_in_barn."""
    async def check(db):
        await access_seed(db)
        for uid in ('manager', 'trainer'):
            await db.users.update_one({'id': uid}, {'$set': {'minor_status': 'adult'}})
        await db.users.update_one({'id': 'trainer'}, {'$set': status})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db, dict(MANAGER))), base_url='http://test') as client:
            refused = await client.post('/barn-grants/invoice-draft-preparation', json={'trainer_user_id': 'trainer'})
            if 'role_status' in status:
                # The account itself is fine for billing; only the new current-principal read refuses.
                assert refused.status_code == 409 and 'not active' in refused.text, refused.text
            else:
                assert refused.status_code in {403, 404, 409}, refused.text
            assert await db.barn_privilege_grants.count_documents({}) == 0
            await db.users.update_one({'id': 'trainer'}, {'$set': {'account_status': 'active', 'status': 'active'},
                                                         '$unset': {'role_status': ''}})
            granted = await client.post('/barn-grants/invoice-draft-preparation', json={'trainer_user_id': 'trainer'})
            assert granted.status_code == 201, granted.text
    run_db(check)


@pytest.mark.requires_mongo
def test_staff_grant_names_a_legacy_status_suspension(_require_mongo):
    async def check(db):
        await access_seed(db)
        await db.users.update_one({'id': 'trainer'}, {'$set': {'status': 'suspended'}})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db, dict(MANAGER))), base_url='http://test') as client:
            refused = await client.post('/barn-grants/invoice-authority', json={'trainer_user_id': 'trainer'})
            assert refused.status_code == 409, refused.text
            assert 'suspended' in refused.text
    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize('path,body,grantee,field', [
    ('/horses/horse/leasee-grants', {'user_id': 'rider'}, 'rider', 'lessee_user_ids'),
    ('/horses/horse/ledger-access', {'category': 'provider', 'user_id': 'vet', 'redactions': [], 'purpose': 'Synthetic share purpose'}, 'vet', 'ledger_viewer_user_ids'),
], ids=['lease', 'ledger'])
def test_suspension_does_not_stop_an_owner_horse_grant(_require_mongo, path, body, grantee, field):
    """Founder decision, 25 Oct 2026: owner horse grants follow the horse and
    the people relying on it; a billing-hold suspension does not lock them out."""
    async def check(db):
        await access_seed(db)
        await db.users.update_one({'id': grantee}, {'$set': {'account_status': 'suspended'}})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db, dict(OWNER))), base_url='http://test') as client:
            granted = await client.post(path, json=await _with_review(client, path, body))
            assert granted.status_code == 200, granted.text
        assert grantee in (await db.horses.find_one({'id': 'horse'})).get(field, [])
    run_db(check)


@pytest.mark.requires_mongo
def test_staff_grant_still_names_a_suspension(_require_mongo):
    async def check(db):
        await access_seed(db)
        await db.users.update_one({'id': 'trainer'}, {'$set': {'account_status': 'suspended'}})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db, dict(MANAGER))), base_url='http://test') as client:
            refused = await client.post('/barn-grants/invoice-authority', json={'trainer_user_id': 'trainer'})
            assert refused.status_code == 409, refused.text
            assert 'suspended' in refused.text
    run_db(check)
