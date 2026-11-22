"""Normal enrollment outputs through ordinary billing, against isolated Mongo.

No message/payment providers: sign-up mail is a test double, and these cases
only save a local invoice draft. The test runner blocks external networking.
"""

from _signup_fixtures import presented_versions
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4
from unittest.mock import AsyncMock
from concurrent.futures import ThreadPoolExecutor
import json

import pytest
from fastapi import HTTPException

from core.auth import create_token
from core.billing_age import COLLECTION, POLICY_ID
from routes.invites import hash_token

pytestmark = pytest.mark.requires_mongo
PASSWORD = 'Synthetic-enrollment-only-2026'


@pytest.fixture(autouse=True)
def no_providers(monkeypatch):
    monkeypatch.setattr('mailer.send', AsyncMock(return_value={'status': 'test_only'}))
    monkeypatch.setattr('routes.auth._send_verification_email', AsyncMock())
    monkeypatch.setenv('EMAIL_VERIFICATION_ENFORCE', 'false')


def headers(user, barn=None):
    result = {'Authorization': 'Bearer ' + create_token(user['id'], user['role'], user.get('barn_id'))}
    if barn:
        result['X-Active-Barn'] = barn
    return result


def manager(db):
    row = {'id': 'age-manager', 'full_name': 'Synthetic manager', 'email': 'age-manager@example.com',
           'barn_id': 'age-barn', 'role': 'barn_manager', 'minor_status': 'adult', 'email_verified': True}
    db.users.insert_one(dict(row))
    db.barns.insert_one({'id': 'age-barn', 'name': 'Synthetic age barn'})
    return row


def invite(client, db, role, email):
    token = uuid4().hex
    db.invites.insert_one({'id': uuid4().hex, 'token_hash': hash_token(token), 'email': email,
        'full_name': 'Synthetic client', 'role': role, 'barn_id': 'age-barn', 'status': 'pending',
        'invited_by_id': 'age-manager', 'invited_by': 'Synthetic manager',
        'expires_at': (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()})
    result = client.post('/api/invites/accept', json={**presented_versions(), "accept_terms": True, "accept_privacy": True, 'token': token, 'password': PASSWORD, 'full_name': 'Synthetic client'})
    assert result.status_code == 200, result.text
    return db.users.find_one({'id': result.json()['user']['id']}, {'_id': 0})


def confirmation(**overrides):
    return {'request_id': uuid4().hex, 'birthdate': '1980-04-12', 'confirm_accuracy': True,
            'policy_id': POLICY_ID, **overrides}


def draft(owner_id):
    return {'owner_id': owner_id, 'status': 'draft', 'due_date': '2099-01-01',
            'items': [{'description': 'Synthetic service', 'quantity': 1, 'unit_amount': 20}]}


@pytest.mark.parametrize('role,profile_type', [('horse_owner', 'horse_owner'), ('parent', 'parent_guardian_of_rider')])
@pytest.mark.parametrize('enrollment', ['signup_then_invite', 'new_invite'])
def test_real_enrollment_confirmation_and_payer_discovery(client, isolated_app_database, role, profile_type, enrollment):
    db = isolated_app_database
    operator = manager(db)
    email = f'age-{uuid4().hex}@example.com'
    if enrollment == 'signup_then_invite':
        profile = {'horse_name': 'Synthetic horse', 'horse_relationship': 'owner'} if role == 'horse_owner' else {
            'facility_name': 'Synthetic barn', 'facility_point_of_contact': 'Manager',
            'facility_or_trainer_phone': '555-0100', 'facility_city': 'Lexington', 'facility_state': 'KY'}
        signup = client.post('/api/auth/signup', json={**presented_versions(), 'email': email, 'password': PASSWORD,
            'full_name': 'Synthetic client', 'phone': '555-0101', 'country': 'US', 'state': 'KY',
            'accept_terms': True, 'accept_privacy': True, 'profile_type': profile_type, 'profile': profile})
        assert signup.status_code == 200, signup.text
        assert db.users.find_one({'email': email})['minor_status'] is None
    owner = invite(client, db, role, email)
    assert owner.get('minor_status') is None
    h = headers(owner)
    state = client.get('/api/billing/age-eligibility', headers=h)
    assert state.status_code == 200 and state.json()['status'] == 'confirmation_required', state.text
    assert state.headers['cache-control'] == 'no-store, private'
    assert not any(r['id'] == owner['id'] for r in client.get('/api/invoices/payers', headers=headers(operator)).json())
    assert client.post('/api/invoices', headers=headers(operator), json=draft(owner['id'])).status_code == 409
    body = confirmation()
    saved = client.post('/api/billing/age-confirmation', headers=h, json=body)
    assert saved.status_code == 200, saved.text
    assert saved.headers['cache-control'] == 'no-store, private'
    assert saved.json()['eligibility']['evidence_method'] == 'self_declared'
    assert client.post('/api/billing/age-confirmation', headers=h, json=body).json() == saved.json()
    assert client.get('/api/billing/age-confirmation/receipts/' + body['request_id'], headers=h).json() == saved.json()
    rows = client.get('/api/invoices/payers', headers=headers(operator)).json()
    assert any(r['id'] == owner['id'] for r in rows)
    created = client.post('/api/invoices', headers=headers(operator), json=draft(owner['id']))
    assert created.status_code == 200, created.text
    assert created.json()['status'] == 'draft'
    assert db[COLLECTION].count_documents({}) == 1
    evidence = db[COLLECTION].find_one({}, {'_id': 0})
    assert evidence['event_type'] == 'billing.age_eligibility.self_confirmed'
    assert evidence['authority_scope'] == 'ordinary_billing_age_only'
    assert body['birthdate'] not in json.dumps(evidence)
    assert not any('birth' in k or 'hash' in k for k in evidence)
    assert db.users.find_one({'id': owner['id']}).get('minor_status') is None
    assert body['birthdate'] not in client.get('/api/auth/me', headers=h).text
    assert body['birthdate'] not in json.dumps(rows)
    # The declaration supplies age eligibility, never a historical-record grant.
    history = client.get('/api/billing/my-history', headers=h)
    assert history.status_code == 200 and history.json() == [], history.text
    assert client.get('/api/billing/trainer-invoices', headers=h).status_code == 200


def seed_owner(db, **extra):
    row = {'id': 'age-owner', 'email': 'age-owner@example.com', 'full_name': 'Synthetic owner',
           'role': 'horse_owner', 'barn_id': 'age-barn', 'email_verified': True, **extra}
    db.users.insert_one(dict(row))
    return row


@pytest.mark.parametrize('status', ['unknown', 'under_13', 'minor_13_to_17', 'minor'])
def test_known_minor_or_explicit_unknown_cannot_self_override(client, isolated_app_database, status):
    db = isolated_app_database; manager(db)
    owner = seed_owner(db, minor_status=status)
    result = client.post('/api/billing/age-confirmation', headers=headers(owner), json=confirmation())
    assert result.status_code in {403, 409}, result.text
    assert db[COLLECTION].count_documents({}) == 0


@pytest.mark.parametrize('value', ['not-a-date', '2026-99-99', '2999-01-01', '2015-01-01', ''])
def test_invalid_future_and_minor_dates_make_no_evidence(client, isolated_app_database, value):
    db = isolated_app_database; manager(db); owner = seed_owner(db)
    result = client.post('/api/billing/age-confirmation', headers=headers(owner), json=confirmation(birthdate=value))
    assert result.status_code == 422, result.text
    if value:
        assert value not in result.text
    assert db[COLLECTION].count_documents({}) == 0


def test_eighteenth_birthday_boundary_and_explicit_confirmation(client, isolated_app_database):
    db = isolated_app_database; manager(db); owner = seed_owner(db)
    today = datetime.now(timezone.utc).date()
    try:
        eighteenth = today.replace(year=today.year - 18)
    except ValueError:
        eighteenth = date(today.year - 18, 2, 28)
    h = headers(owner)
    assert client.post('/api/billing/age-confirmation', headers=h, json=confirmation(birthdate=(eighteenth + timedelta(days=1)).isoformat())).status_code == 422
    assert client.post('/api/billing/age-confirmation', headers=h, json=confirmation(confirm_accuracy=False)).status_code == 422
    assert client.post('/api/billing/age-confirmation', headers=h, json=confirmation(birthdate=eighteenth.isoformat())).status_code == 200


def test_parent_minor_child_is_not_parent_age_evidence(client, isolated_app_database):
    db = isolated_app_database; manager(db); owner = seed_owner(db, role='parent', protected_participant=True)
    db.student_profiles.insert_one({'id': 'child', 'barn_id': 'age-barn', 'guardian_user_id': owner['id'], 'minor_status': 'under_13'})
    db.guardian_links.insert_one({'student_id': 'child', 'guardian_user_id': owner['id'], 'status': 'active'})
    result = client.post('/api/billing/age-confirmation', headers=headers(owner), json=confirmation())
    assert result.status_code == 200, result.text
    assert db.guardian_links.find_one({'student_id': 'child'})['status'] == 'active'


def test_existing_or_later_contradictory_identity_evidence_blocks(client, isolated_app_database):
    db = isolated_app_database; operator = manager(db); owner = seed_owner(db, birthdate='1981-01-01')
    h = headers(owner)
    assert client.post('/api/billing/age-confirmation', headers=h, json=confirmation()).status_code == 409
    body = confirmation(birthdate='1981-01-01')
    assert client.post('/api/billing/age-confirmation', headers=h, json=body).status_code == 200
    db.student_profiles.insert_one({'id': 'self-linked', 'user_id': owner['id'], 'barn_id': 'other', 'minor_status': 'minor_13_to_17'})
    assert client.get('/api/billing/age-eligibility', headers=h).json()['status'] == 'review_required'
    assert not any(r['id'] == owner['id'] for r in client.get('/api/invoices/payers', headers=headers(operator)).json())
    assert client.post('/api/invoices', headers=headers(operator), json=draft(owner['id'])).status_code == 409
    receipt = client.get('/api/billing/age-confirmation/receipts/' + body['request_id'], headers=h)
    assert receipt.json()['state'] == 'completed' and not receipt.json()['eligibility']['eligible']


def test_context_actor_revocation_and_disabled_accounts(client, isolated_app_database):
    db = isolated_app_database; manager(db); owner = seed_owner(db)
    body = confirmation(); h = headers(owner)
    assert client.post('/api/billing/age-confirmation', headers=h, json={**body, 'actor_id': 'someone-else'}).status_code == 422
    assert client.post('/api/billing/age-confirmation', headers=headers(owner, 'unrelated'), json=body).status_code == 403
    assert client.post('/api/billing/age-confirmation', headers=h, json=body).status_code == 200
    db.account_memberships.insert_one({'id': 'second-membership', 'user_id': owner['id'], 'account_type': 'facility', 'account_id': 'second-barn', 'barn_id': 'second-barn', 'role': 'horse_owner', 'membership_status': 'active'})
    other_h = headers(owner, 'second-barn')
    assert client.get('/api/billing/age-eligibility', headers=other_h).json()['status'] == 'confirmation_required'
    assert client.get('/api/billing/age-confirmation/receipts/' + body['request_id'], headers=other_h).status_code == 404
    other_body = confirmation()
    assert client.post('/api/billing/age-confirmation', headers=other_h, json=other_body).status_code == 200
    db.account_memberships.update_one({'id': 'second-membership'}, {'$set': {'membership_status': 'revoked'}})
    assert client.get('/api/billing/age-confirmation/receipts/' + other_body['request_id'], headers=other_h).status_code == 403
    db.users.update_one({'id': owner['id']}, {'$set': {'account_status': 'disabled'}})
    # FF-04-R009: a disabled account's token ends at the session, like a suspended one.
    assert client.post('/api/billing/age-confirmation', headers=h, json=body).status_code == 401


@pytest.mark.parametrize('age', [float('nan'), float('inf'), float('-inf'), -1, 'bad-age', 121, 17])
def test_unreliable_or_minor_self_rider_age_blocks_declaration(client, isolated_app_database, age):
    db = isolated_app_database; manager(db); owner = seed_owner(db)
    db.riders.insert_one({'id': 'age-evidence', 'user_id': owner['id'], 'age': age})
    result = client.post('/api/billing/age-confirmation', headers=headers(owner), json=confirmation())
    assert result.status_code == 409, result.text
    assert db[COLLECTION].count_documents({}) == 0


@pytest.mark.parametrize('same_request', [True, False])
def test_concurrent_confirmations_create_one_durable_evidence(client, isolated_app_database, same_request):
    db = isolated_app_database; manager(db); owner = seed_owner(db)
    common = confirmation()
    bodies = [common if same_request else confirmation() for _ in range(4)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda body: client.post('/api/billing/age-confirmation', headers=headers(owner), json=body), bodies))
    assert all(r.status_code in {200, 409} for r in responses), [r.text for r in responses]
    assert sum(r.status_code == 200 for r in responses) == (4 if same_request else 1)
    assert db[COLLECTION].count_documents({}) == 1
    saved = db[COLLECTION].find_one({})
    exact = client.get('/api/billing/age-confirmation/receipts/' + saved['request_id'], headers=headers(owner))
    assert exact.status_code == 200 and exact.json()['state'] == 'completed'
    assert exact.headers['cache-control'] == 'no-store, private'


def test_lost_response_recovers_exact_receipt_without_resubmission(client, isolated_app_database, monkeypatch):
    from core import billing_age
    db = isolated_app_database; manager(db); owner = seed_owner(db)
    body = confirmation(); original = billing_age.receipt
    monkeypatch.setattr(billing_age, 'receipt', AsyncMock(side_effect=HTTPException(503, 'Synthetic response loss')))
    assert client.post('/api/billing/age-confirmation', headers=headers(owner), json=body).status_code == 503
    assert db[COLLECTION].count_documents({}) == 1
    monkeypatch.setattr(billing_age, 'receipt', original)
    result = client.get('/api/billing/age-confirmation/receipts/' + body['request_id'], headers=headers(owner))
    assert result.status_code == 200 and result.json()['eligibility']['eligible']
    assert db[COLLECTION].count_documents({}) == 1
    assert client.get('/api/billing/age-confirmation/receipts/not-the-request', headers=headers(owner)).status_code == 404


@pytest.mark.parametrize('already_recorded', [False, True])
def test_revocation_after_recorded_confirmation_is_unknown_not_no_write(client, isolated_app_database, monkeypatch, already_recorded):
    from core import billing_age
    db = isolated_app_database; manager(db); owner = seed_owner(db)
    body = confirmation(); original = billing_age.receipt
    h = headers(owner)
    if already_recorded:
        assert client.post('/api/billing/age-confirmation', headers=h, json=body).status_code == 200
    async def revoked_before_receipt(database, actor, request_id):
        await database.users.update_one({'id': owner['id']}, {'$set': {'account_status': 'disabled'}})
        return await original(database, actor, request_id)
    monkeypatch.setattr(billing_age, 'receipt', revoked_before_receipt)
    result = client.post('/api/billing/age-confirmation', headers=h, json=body)
    assert result.status_code == 503, result.text
    assert db[COLLECTION].count_documents({}) == 1
    monkeypatch.setattr(billing_age, 'receipt', original)
    # Revoked access remains denied. Only restored authority can read the
    # original completed receipt, without another confirmation submission.
    # FF-04-R009: the disabled account is refused at the session (401).
    assert client.get('/api/billing/age-confirmation/receipts/' + body['request_id'], headers=h).status_code == 401
    db.users.update_one({'id': owner['id']}, {'$set': {'account_status': 'active'}})
    recovered = client.get('/api/billing/age-confirmation/receipts/' + body['request_id'], headers=h)
    assert recovered.status_code == 200 and recovered.json()['state'] == 'completed'
    assert db[COLLECTION].count_documents({}) == 1


def test_legacy_primary_adult_context_is_preserved(client, isolated_app_database):
    db = isolated_app_database
    owner = seed_owner(db, barn_id=None, minor_status='adult')
    result = client.get('/api/billing/age-eligibility', headers=headers(owner))
    assert result.status_code == 200 and result.json()['evidence_method'] == 'established_adult', result.text
    assert db.users.find_one({'id': owner['id']})['barn_id'] is None


def test_trainer_invoice_discovery_hint_uses_current_payer_eligibility(client, isolated_app_database):
    db = isolated_app_database
    actor = manager(db)
    db.users.update_one({'id': actor['id']}, {'$unset': {'minor_status': ''}})
    h = headers(actor)
    before = client.get('/api/billing/capabilities', headers=h)
    assert before.status_code == 200
    assert before.json()['manage_invoices'] is True
    assert before.json().get('trainer_invoices') is False
    # The hint does not replace or relax the independent endpoint check.
    assert client.get('/api/billing/trainer-invoices', headers=h).status_code == 409
    db.users.update_one({'id': actor['id']}, {'$set': {'minor_status': 'adult'}})
    after = client.get('/api/billing/capabilities', headers=h)
    assert after.status_code == 200 and after.json()['trainer_invoices'] is True
    assert client.get('/api/billing/trainer-invoices', headers=h).json() == []
    # A current identity-linked minor record overrides the prior adult label.
    db.student_profiles.insert_one({'id': 'manager-self', 'user_id': actor['id'],
        'barn_id': actor['barn_id'], 'minor_status': 'minor_13_to_17'})
    assert client.get('/api/billing/capabilities', headers=h).json()['trainer_invoices'] is False
    assert client.get('/api/billing/trainer-invoices', headers=h).status_code == 409


def test_private_age_draft_roundtrip_and_reauthorization(client, isolated_app_database, monkeypatch):
    from core import input_recovery as recovery
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from tests.test_input_recovery import encrypted
    monkeypatch.setenv('INPUT_RECOVERY_ENABLED', 'true')
    monkeypatch.setenv('INPUT_RECOVERY_ACTIVE_KEY_ID', 'test-v1')
    monkeypatch.setenv('INPUT_RECOVERY_KEYRING_JSON', json.dumps({'test-v1': recovery.b64(bytes(range(32)))}))
    monkeypatch.setenv('INPUT_RECOVERY_RETENTION_POLICY_ID', 'test-only-not-production-authority')
    db = isolated_app_database; manager(db); owner = seed_owner(db)
    h = headers(owner)
    context = {'adapter': 'billing_age_confirmation', 'subject_id': owner['id'], 'record_id': None, 'source_version': POLICY_ID}
    opened = client.post('/api/recovery-drafts/open', headers=h, json=context)
    assert opened.status_code == 200, opened.text
    key = opened.json()
    payload = {'form': {'birthdate': '1980-04-12', 'confirm_accuracy': False, 'policy_id': POLICY_ID},
               'pendingConfirmation': {'request_id': 'synthetic-request-0001', 'state': 'checking'}}
    saved = client.put('/api/recovery-drafts/' + key['draft_id'], headers=h, json=encrypted(key, payload))
    assert saved.status_code == 200, saved.text
    reopened = client.post('/api/recovery-drafts/open', headers=h, json=context).json()
    snap = reopened['snapshot']
    plain = AESGCM(recovery.unb64(reopened['key_b64'])).decrypt(recovery.unb64(snap['nonce_b64']), recovery.unb64(snap['ciphertext_b64']), recovery.canonical({**reopened['binding'], 'revision': 1}))
    assert json.loads(plain) == payload
    stored = db[recovery.COLLECTION].find_one({'draft_id': key['draft_id']})
    assert stored['lifecycle']['unresolved_command'] is True
    assert client.delete('/api/recovery-drafts/' + key['draft_id'], headers=h, params={'expected_revision': 1}).status_code == 409
    from core.recovery_disposition import classify
    assert classify(stored, [], now=datetime.now(timezone.utc)) == 'unresolved_command'
    assert payload['form']['birthdate'] not in json.dumps(stored, default=str)
    assert db[COLLECTION].count_documents({}) == 0
    for bad in [{**context, 'subject_id': 'other'}, {**context, 'source_version': 'unapproved-policy'}]:
        assert client.post('/api/recovery-drafts/open', headers=h, json=bad).status_code == 403
    second = seed_owner(db, id='other-owner', email='other@example.com')
    assert client.get('/api/recovery-drafts/' + key['draft_id'], headers=headers(second)).status_code in {403, 404}
    db.account_memberships.insert_one({'id': 'another-scope', 'user_id': owner['id'], 'account_type': 'facility', 'barn_id': 'another-barn', 'role': 'horse_owner', 'membership_status': 'active'})
    assert client.get('/api/recovery-drafts/' + key['draft_id'], headers=headers(owner, 'another-barn')).status_code in {403, 404}
    db.users.update_one({'id': owner['id']}, {'$set': {'minor_status': 'unknown'}})
    refused = client.get('/api/recovery-drafts/' + key['draft_id'], headers=h)
    assert refused.status_code in {403, 404} and 'key_b64' not in refused.text


def test_self_declared_history_uses_grant_scope_after_membership_ends(monkeypatch):
    import asyncio
    from core import billing_age, billing_responsibility as br, financial_disclosure as disclosure
    from tests.test_trainer_billing_authority import scenario
    from tests.test_financial_allocation_and_disclosure import invoice
    async def run(c, db, actors, holder):
        # This person's primary role differs from the owner role in this barn.
        await db.users.update_one({'id': 'payer'}, {'$set': {'barn_id': 'home', 'role': 'trainer', 'minor_status': None}})
        await db.account_memberships.insert_one({'id': 'owner-membership', 'user_id': 'payer', 'account_type': 'facility', 'barn_id': 'barn', 'role': 'horse_owner', 'membership_status': 'active'})
        active = {**actors['payer'], 'role': 'horse_owner', 'minor_status': None}
        await billing_age.confirm(db, active, confirmation())
        assert await billing_age.eligible(db, active)
        assert (await br.capabilities(db, active))['my_bills']
        assert await disclosure.historical_invoices(db, active) == []
        await db.invoices.insert_one(invoice())
        terms = {'request_id': 'age-history-one', 'recipient_id': 'payer', 'source_reference': 'Reviewed exact bill', 'reason': 'Provide only named historical bill', 'confirmed': True}
        grant = await disclosure.grant(db, actors['facility'], 'invoice', terms)
        await db.account_memberships.update_one({'id': 'owner-membership'}, {'$set': {'membership_status': 'revoked'}})
        home = {'id': 'payer', 'barn_id': 'home', 'role': 'trainer', 'minor_status': None}
        assert not await billing_age.eligible(db, active)
        assert not await billing_age.eligible(db, home)
        rows = await disclosure.historical_invoices(db, home)
        assert len(rows) == 1 and rows[0]['historical_read_only'] and not rows[0]['payment_authority']
        caps = await br.capabilities(db, home)
        assert caps['historical_bills'] and not caps['review_responsibility']
        await db.invoices.update_one({'id': 'invoice'}, {'$set': {'owner_id': 'guardian'}})
        assert await disclosure.historical_invoices(db, home) == []
        await db.invoices.update_one({'id': 'invoice'}, {'$set': {'owner_id': 'payer'}})
        await disclosure.revoke(db, actors['facility'], grant['id'], revision=1, reason='Requested closure')
        with pytest.raises(HTTPException):
            await disclosure.historical_invoices(db, home)
        assert not (await br.capabilities(db, home))['historical_bills']
        assert await db.invoices.count_documents({}) == 1
    asyncio.run(scenario(run, monkeypatch))
