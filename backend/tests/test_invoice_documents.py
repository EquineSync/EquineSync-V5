"""Real billing routes + PDF renderer; fake persistence/auth, no external effects."""
import asyncio
from copy import deepcopy
import os
import re
import time
import unicodedata
from unittest.mock import AsyncMock
from concurrent.futures import ThreadPoolExecutor
import threading

from fastapi import HTTPException
import pymupdf
import pytest

from core import invoice_documents as documents
from test_barn_invoice_payments import _admin, _owner, _FakeDB, _billing_client, _invoice_body
import routes.billing as billing


def pdf_text(response):
    assert response.status_code == 200, response.text
    assert response.content.startswith(b'%PDF-')
    with pymupdf.open(stream=response.content, filetype='pdf') as pdf:
        return unicodedata.normalize('NFKC', '\n'.join(page.get_text() for page in pdf))


@pytest.fixture
def setup(monkeypatch):
    db = _FakeDB()
    db.users.rows.extend([_admin(minor_status='adult', full_name='Facility Manager'),
                          _owner(full_name='Élodie 李', email='private-email@example.invalid')])
    db.barns.rows.append({'id': 'barn-1', 'name': 'Cedar & Willow', 'timezone': 'America/Chicago', 'profile_in_barns': True})
    monkeypatch.setattr(billing.audit, 'record', AsyncMock())
    notify = AsyncMock(return_value={'emails': 0, 'inbox': False})
    monkeypatch.setattr(billing, 'notify_owner_barn_invoice', notify)
    client, _ = _billing_client(_admin(minor_status='adult'), db)
    return db, client, notify


def create(client, **extra):
    response = client.post('/api/invoices', json=_invoice_body(status='draft', issue_date='2026-10-31', due_date='2026-11-01',
        service_from='2026-10-01', service_through='2026-10-31', **extra))
    assert response.status_code == 200, response.text
    return response.json()


def issue(client, row, request_id='first-issue'):
    response = client.post(f"/api/invoices/{row['id']}/send", json={'request_id': request_id})
    assert response.status_code == 200, response.text
    return response.json()


def test_draft_pdf_is_saved_calendar_money_and_no_financial_or_view_effect(setup):
    db, client, notify = setup
    row = create(client, items=[{'description': '<img src="file:///secret"> Board', 'quantity': 1.25, 'unit_amount': 20}])
    before = deepcopy(db.invoices.rows)
    response = client.get(f"/api/invoices/{row['id']}/document?download=true")
    text = pdf_text(response)
    for expected in ('DRAFT', 'NOT ISSUED', '2026-10-31', '2026-11-01', '2026-10-01', 'America/Chicago', 'Cedar & Willow', 'Élodie', '李', '25.00', '1.25'):
        assert expected in text, (expected, text)
    assert '<imgsrc="file:///secret">' in re.sub(r'\s', '', text)
    assert 'private-email' not in text and row['id'] not in text and 'owner-1' not in text
    assert 'attachment;' in response.headers['content-disposition']
    assert response.headers['cache-control'] == 'private, no-store'
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert db.invoices.rows == before and not db[documents.COLLECTION].rows
    assert not db.invoice_send_attempts.rows and not db.notifications.rows
    notify.assert_not_awaited()


def test_first_issue_freezes_content_names_and_zone_resend_and_export_never_replace(setup):
    db, client, _ = setup
    draft = create(client)
    issued = issue(client, draft)
    reference = issued[documents.REFERENCE]
    assert len(db[documents.COLLECTION].rows) == 1
    snapshot = deepcopy(db[documents.COLLECTION].rows)
    assert 'names' not in issued and 'Élodie' not in str(issued)
    db.users.rows[1]['full_name'] = 'Changed private name'
    db.barns.rows[0].update(name='Changed facility', timezone='Asia/Tokyo')
    # Later financial accounting does not rewrite the original invoice total.
    db.invoices.rows[0].update(status='paid', paid_at='2026-11-02T00:00:00Z', recorded_payment_cents=1000)
    response = client.get(f"/api/invoices/{draft['id']}/document")
    text = pdf_text(response)
    assert all(value in text for value in ('ISSUED INVOICE', 'Élodie', 'Cedar & Willow', 'America/Chicago'))
    assert 'Changed' not in text and 'Asia/Tokyo' not in text
    db.invoices.rows[0]['status'] = 'open'
    replay = client.post(f"/api/invoices/{draft['id']}/send", json={'request_id': 'first-issue',
        'aging_basis_version': snapshot[0]['aging_basis']['basis_version']})
    assert replay.status_code == 200 and replay.json() == issued
    assert issue(client, draft, 'deliberate-resend')[documents.REFERENCE] == reference
    assert db[documents.COLLECTION].rows == snapshot
    assert db.invoices.rows[0].get('viewed_at') is None


def test_direct_issued_creation_freezes_before_insert_and_exact_create_replay(setup):
    db, client, _ = setup
    body = _invoice_body(status='open', request_id='direct-issued-document', issue_date='2026-10-31', due_date='2026-11-01')
    first = client.post('/api/invoices', json=body)
    assert first.status_code == 200, first.text
    ref = first.json()[documents.REFERENCE]
    assert len(db[documents.COLLECTION].rows) == 1
    snapshot = db[documents.COLLECTION].rows[0]
    assert ref['sha256'] == snapshot['sha256']
    assert snapshot['issued_at'] and snapshot['body']['due_date'] == '2026-11-01'
    again = client.post('/api/invoices', json=body)
    assert again.status_code == 200 and again.json() == first.json()
    assert len(db.invoices.rows) == len(db[documents.COLLECTION].rows) == 1


@pytest.mark.parametrize('failure', ['ack_lost', 'changed_money', 'changed_due', 'changed_number'])
def test_interrupted_or_racing_issue_cannot_publish_or_expose_unlinked_copy(setup, monkeypatch, failure):
    db, client, notify = setup
    row = create(client)
    store = db[documents.COLLECTION].insert_one
    async def intercept(value):
        await store(value)
        if failure == 'ack_lost': raise RuntimeError('synthetic write acknowledgment lost')
        key, value = {'changed_money': ('total', 12), 'changed_due': ('due_date', '2027-01-01'), 'changed_number': ('invoice_number', 'INV-9999')}[failure]
        db.invoices.rows[0][key] = value
    monkeypatch.setattr(db[documents.COLLECTION], 'insert_one', intercept)
    url = f"/api/invoices/{row['id']}/send"
    if failure == 'ack_lost':
        with pytest.raises(RuntimeError, match='acknowledgment lost'):
            client.post(url, json={'request_id': 'one-issue'})
    else:
        assert client.post(url, json={'request_id': 'one-issue'}).status_code == 409
    assert db.invoices.rows[0]['status'] == 'draft' and documents.REFERENCE not in db.invoices.rows[0]
    assert len(db[documents.COLLECTION].rows) == 1
    assert client.post(url, json={'request_id': 'one-issue'}).status_code == 409
    assert len(db[documents.COLLECTION].rows) == 1
    assert 'DRAFT' in pdf_text(client.get(f"/api/invoices/{row['id']}/document"))
    orphan = db[documents.COLLECTION].rows[0]['_id']
    assert client.get(f'/api/invoices/{orphan}/document').status_code == 404
    notify.assert_not_awaited()


@pytest.mark.parametrize('change', ['role', 'disabled', 'minor', 'foreign_barn', 'foreign_payer', 'draft'])
def test_current_actor_and_invoice_authority_checked_before_private_snapshot_lookup(setup, monkeypatch, change):
    db, client, _ = setup
    row = create(client)
    issue(client, row)
    payer = _owner()
    if change == 'role': db.users.rows[1]['role'] = 'groom'
    if change == 'disabled': db.users.rows[1]['disabled'] = True
    if change == 'minor': db.users.rows[1]['minor_status'] = 'minor_13_to_17'
    if change == 'foreign_barn': db.invoices.rows[0]['barn_id'] = 'other'
    if change == 'foreign_payer': db.invoices.rows[0]['owner_id'] = 'other'
    if change == 'draft': db.invoices.rows[0]['status'] = 'draft'
    find = AsyncMock(side_effect=AssertionError('private document must not be read'))
    monkeypatch.setattr(db[documents.COLLECTION], 'find_one', find)
    response = _billing_client(payer, db)[0].get(f"/api/invoices/{row['id']}/document")
    assert response.status_code in {403, 404}, response.text
    find.assert_not_awaited()


def test_assigned_payer_can_export_without_view_stamp_and_staff_role_is_current(setup):
    db, client, _ = setup
    row = create(client); issue(client, row)
    before = deepcopy(db.invoices.rows)
    assert 'ISSUED INVOICE' in pdf_text(_billing_client(_owner(), db)[0].get(f"/api/invoices/{row['id']}/document"))
    assert db.invoices.rows == before
    db.users.rows[0]['role'] = 'groom'
    assert client.get(f"/api/invoices/{row['id']}/document").status_code == 403


def test_current_issuer_may_read_a_draft_even_when_also_named_as_payer(setup):
    db, client, _ = setup
    row = create(client)
    db.invoices.rows[0]['owner_id'] = 'admin-1'
    assert 'DRAFT' in pdf_text(client.get(f"/api/invoices/{row['id']}/document"))
    db.users.rows[0]['role'] = 'horse_owner'
    assert client.get(f"/api/invoices/{row['id']}/document").status_code == 403


def test_recorded_provenance_is_frozen_privately_without_catalogue_repricing(setup):
    db, client, _ = setup
    row = create(client)
    original = db.invoices.rows[0]
    original['items'][0]['catalog_item_id'] = 'private-catalog-reference'
    original.update(source='recurring', recurring_charge_id='private-recurring-reference', period_key='2026-10',
                    guardian_guard_policy_version='recorded-policy-v1', guardian_guard_state_token='private-token')
    issue(client, row)
    snapshot = db[documents.COLLECTION].rows[0]
    assert snapshot['recorded_provenance'] == {
        'source': 'recurring', 'recurring_charge_id': 'private-recurring-reference', 'period_key': '2026-10',
        'guardian_guard_policy_version': 'recorded-policy-v1', 'line_catalog_items': ['private-catalog-reference']}
    assert 'private-token' not in str(snapshot)
    text = pdf_text(client.get(f"/api/invoices/{row['id']}/document"))
    assert 'private-catalog-reference' not in text and 'private-recurring-reference' not in text


def test_legacy_has_no_invented_original_party_or_first_issue_and_no_backfill(setup):
    db, client, _ = setup
    row = create(client)
    db.invoices.rows[0].update(status='open', sent_at='2026-11-05T00:00:00Z')
    before = deepcopy(db.invoices.rows)
    text = pdf_text(client.get(f"/api/invoices/{row['id']}/document"))
    assert 'LEGACY INVOICE COPY' in text and 'original issued copy is unavailable' in text
    assert 'Élodie' not in text and 'Cedar & Willow' not in text and '2026-11-05' not in text
    assert '2026-11-01' in text and 'Original name unavailable' in text
    assert db.invoices.rows == before and not db[documents.COLLECTION].rows


def test_pdf_uses_readable_labels_and_omits_internal_format_and_hash(setup):
    db, client, _ = setup
    row = create(client); issue(client, row)
    saved = deepcopy(db[documents.COLLECTION].rows)
    reference = deepcopy(db.invoices.rows[0][documents.REFERENCE])
    text = pdf_text(client.get(f"/api/invoices/{row['id']}/document"))
    assert all(label in text for label in ('Invoice lines', 'Line amount:', 'Subtotal', 'Discount', 'Tax rate (%)', 'Original invoice total'))
    assert all(internal not in text for internal in (documents.VERSION, reference['sha256'], 'Document format:', 'SHA-256', 'Saved subtotal', 'Saved amount'))
    assert db[documents.COLLECTION].rows == saved and db.invoices.rows[0][documents.REFERENCE] == reference
    # Missing original identities remain explicit, without implementation jargon.
    db.invoices.rows[0].pop(documents.REFERENCE)
    legacy = pdf_text(client.get(f"/api/invoices/{row['id']}/document"))
    assert 'Original party names and first issue time cannot be verified.' in ' '.join(legacy.split())
    assert 'backfill' not in legacy.lower() and documents.VERSION not in legacy


@pytest.mark.parametrize('change', ['body', 'binding', 'missing', 'reference'])
def test_corrupt_or_mismatched_snapshot_holds_instead_of_falling_back(setup, change):
    db, client, _ = setup
    row = create(client); issue(client, row)
    if change == 'body': db[documents.COLLECTION].rows[0]['body']['total'] = 999
    if change == 'binding': db.invoices.rows[0]['owner_id'] = 'other'
    if change == 'missing': db[documents.COLLECTION].rows.clear()
    if change == 'reference': db.invoices.rows[0][documents.REFERENCE] = None
    assert client.get(f"/api/invoices/{row['id']}/document").status_code == 409


@pytest.mark.parametrize('zone', ['UTC', 'America/Los_Angeles', 'Asia/Tokyo'])
def test_document_calendar_days_are_not_process_timezone_instants(setup, monkeypatch, zone):
    _, client, _ = setup
    old = os.environ.get('TZ')
    try:
        monkeypatch.setenv('TZ', zone); time.tzset()
        row = create(client)
        text = pdf_text(client.get(f"/api/invoices/{row['id']}/document"))
        assert '2026-10-31' in text and '2026-11-01' in text
    finally:
        if old is None: os.environ.pop('TZ', None)
        else: os.environ['TZ'] = old
        time.tzset()


def test_pdf_paginates_without_dropping_last_line_and_preserves_unicode(setup):
    _, client, _ = setup
    row = create(client, items=[{'description': f'Line {n}: Élodie 李 — saved service', 'quantity': 1, 'unit_amount': 1} for n in range(100)])
    response = client.get(f"/api/invoices/{row['id']}/document")
    text = pdf_text(response)
    with pymupdf.open(stream=response.content, filetype='pdf') as pdf:
        assert len(pdf) > 1
    assert 'Line 0:' in text and 'Line 99:' in text and '100.00' in text


def test_unknown_values_are_not_zero_or_inferred_service_periods():
    assert documents.decimal(None, money=True) == 'Not recorded'
    assert documents.decimal(True, money=True) == 'Needs review'
    assert documents.decimal('1.001', money=True) == 'Needs review'
    assert documents.decimal('0', money=True) == '0.00'
    assert documents.period({'period_key': '2026-10'}) == 'Not recorded'
    assert documents.period({'service_from': '2026-10-31', 'service_through': False}) == 'Needs review'
    assert documents.calendar('2026-11-01T00:00:00Z') == 'Needs review'


def test_snapshot_insert_only_replay_and_unlinked_access_gate(setup):
    db, client, _ = setup
    row = create(client); issue(client, row)
    invoice = deepcopy(db.invoices.rows[0]); invoice.pop(documents.REFERENCE)
    snap = db[documents.COLLECTION].rows[0]
    async def run():
        ref = await documents.freeze(db, invoice, actor_id=snap['actor_id'], command_id=snap['command_id'])
        assert len(db[documents.COLLECTION].rows) == 1
        assert ref == db.invoices.rows[0][documents.REFERENCE]
        with pytest.raises(HTTPException):
            await documents.freeze(db, db.invoices.rows[0], actor_id='admin-1', command_id='replacement')
    asyncio.run(run())


def test_only_currently_granted_author_can_export_own_unsent_draft(setup):
    db, client, _ = setup
    row = create(client)
    delegate = {'id': 'delegate', 'barn_id': 'barn-1', 'role': 'groom', 'minor_status': 'adult'}
    db.users.rows.append(delegate)
    db.invoices.rows[0]['created_by_user_id'] = 'delegate'
    db.barn_privilege_grants.rows.append({'id': 'grant', 'barn_id': 'barn-1', 'kind': 'invoice_draft_preparation',
                                        'grantee_user_id': 'delegate', 'status': 'active'})
    user_client = _billing_client(delegate, db)[0]
    url = f"/api/invoices/{row['id']}/document"
    assert 'DRAFT' in pdf_text(user_client.get(url))
    db.invoices.rows[0]['created_by_user_id'] = 'other'
    assert user_client.get(url).status_code == 404
    db.invoices.rows[0]['created_by_user_id'] = 'delegate'
    db.barn_privilege_grants.rows[0]['status'] = 'revoked'
    assert user_client.get(url).status_code == 403
    db.barn_privilege_grants.rows[0]['status'] = 'active'
    issue(client, row)
    assert user_client.get(url).status_code == 404


def test_recurring_first_insert_freezes_copy_and_second_run_never_replaces(setup, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from core.helpers import clean, new_id
    import routes.recurring_charges as recurring
    db, client, _ = setup
    monkeypatch.setattr(recurring, 'notify_owner_barn_invoice', AsyncMock(return_value={'emails': 0}))
    actor = _admin(minor_status='adult')
    async def auth(): return actor
    app = FastAPI()
    app.include_router(recurring.build_router(db=db, get_current_user=auth, clean=clean, new_id=new_id), prefix='/api')
    runner = TestClient(app)
    db.recurring_charges.rows.append({'id': 'recurring-one', 'barn_id': 'barn-1', 'owner_id': 'owner-1',
        'active': True, 'cadence': 'monthly', 'start_date': '2026-10-01', 'day_of_month': 1, 'due_days': 14,
        'items': [{'description': 'Board', 'quantity': 1, 'unit_amount': 25, 'amount': 25,
                   'service_from': '2026-11-01', 'service_through': '2026-11-30'}]})
    result = runner.post('/api/admin/recurring-charges/run', json={'period': '2026-11'})
    assert result.status_code == 200, result.text
    assert result.json()['generated_count'] == 1, result.text
    invoice = db.invoices.rows[0]
    ref = deepcopy(invoice[documents.REFERENCE]); snapshot = deepcopy(db[documents.COLLECTION].rows)
    assert snapshot[0]['aging_basis']['issuance_mode'] == 'materializer_configured_setting'
    text = pdf_text(client.get(f"/api/invoices/{invoice['id']}/document"))
    assert '2026-11-30' in text and '2026-11-15' in text and 'ISSUED INVOICE' in text
    db.barns.rows[0]['name'] = 'Later facility name'
    again = runner.post('/api/admin/recurring-charges/run', json={'period': '2026-11'})
    assert again.status_code == 200 and again.json()['generated_count'] == 0
    assert len(db.invoices.rows) == 1 and db.invoices.rows[0][documents.REFERENCE] == ref
    assert db[documents.COLLECTION].rows == snapshot


def test_concurrent_first_issue_publishes_only_the_winning_copy(setup, monkeypatch):
    db, client, notify = setup
    row = create(client)
    arrived, release = threading.Event(), threading.Event()
    original = db[documents.COLLECTION].insert_one
    first = True
    async def pause_first(value):
        nonlocal first
        await original(value)
        if first:
            first = False
            arrived.set()
            assert await asyncio.to_thread(release.wait, 5), 'test barrier not released'
    monkeypatch.setattr(db[documents.COLLECTION], 'insert_one', pause_first)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, f"/api/invoices/{row['id']}/send", json={'request_id': 'paused-first'})
        try:
            assert arrived.wait(5)
            winner = issue(client, row, 'winning-second')
        finally:
            release.set()
        assert pending.result(timeout=5).status_code == 409
    assert len(db.invoices.rows) == 1 and len(db[documents.COLLECTION].rows) == 2
    assert db.invoices.rows[0][documents.REFERENCE] == winner[documents.REFERENCE]
    assert notify.await_count == 1
    assert 'ISSUED INVOICE' in pdf_text(client.get(f"/api/invoices/{row['id']}/document"))


def test_revoked_responsibility_cannot_read_snapshot_even_with_current_payer_role(setup, monkeypatch):
    db, client, _ = setup
    row = create(client); issue(client, row)
    db.invoices.rows[0].update(payer_assignment_id='ended-assignment', payer_assignment_version=1)
    from core import billing_responsibility as br
    db[br.COLLECTION].rows.append({'id': 'ended-assignment', 'barn_id': 'barn-1', 'status': 'revoked',
        'payer_user_id': 'owner-1', 'version': 1, 'accepted_version': 1})
    find = AsyncMock(side_effect=AssertionError('revoked assignment must not read a private document'))
    monkeypatch.setattr(db[documents.COLLECTION], 'find_one', find)
    response = _billing_client(_owner(), db)[0].get(f"/api/invoices/{row['id']}/document")
    assert response.status_code == 404
    find.assert_not_awaited()
