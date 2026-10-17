"""Actual billing routes and local Mongo; no message/payment provider calls."""
import asyncio
import os
from datetime import date, timedelta
from urllib.parse import urlparse
from uuid import uuid4
from unittest.mock import AsyncMock
import httpx
from tests.invoice_aging_client import ReviewedInvoiceAsyncClient
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient
from core.helpers import clean, new_id
from routes.billing import build_router


async def scenario(monkeypatch, run):
    url = os.getenv('INPUT_RECOVERY_TEST_MONGO_URL', '')
    if not url:
        pytest.skip('An explicit isolated loopback Mongo URL is required')
    parsed = urlparse(url)
    assert parsed.scheme == 'mongodb' and parsed.hostname in {'127.0.0.1', 'localhost'} and not parsed.username and not parsed.password
    client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=1500)
    db = client['es_adult_invoice_subject_' + uuid4().hex]
    actors = {name: {'id': name, 'role': role, 'barn_id': 'barn', 'minor_status': 'adult', 'full_name': name}
              for name, role in [('issuer', 'barn_manager'), ('guardian', 'parent'), ('participant', 'rider')]}
    await db.users.insert_many(list(actors.values()))
    await db.barns.insert_one({'id': 'barn', 'name': 'Synthetic barn'})
    await db.student_profiles.insert_many([
        {'id': 'adult', 'barn_id': 'barn', 'minor_status': 'adult', 'birthdate': '1998-06-01'},
        {'id': 'child', 'barn_id': 'barn', 'minor_status': 'minor_13_to_17', 'birthdate': '2012-06-01'},
        {'id': 'unknown', 'barn_id': 'barn', 'minor_status': 'unknown'},
    ])
    await db.riders.insert_many([
        {'id': 'rider_adult', 'barn_id': 'barn', 'student_profile_id': 'adult'},
        {'id': 'rider_child', 'barn_id': 'barn', 'student_profile_id': 'child'},
        {'id': 'rider_unknown', 'barn_id': 'barn', 'student_profile_id': 'unknown'},
    ])
    await db.horses.insert_one({'id': 'horse_adult', 'barn_id': 'barn', 'owner_id': 'guardian', 'rider_id': 'rider_adult'})
    await db.guardian_links.insert_one({'id': 'guardian_child', 'barn_id': 'barn', 'student_profile_id': 'child',
        'guardian_user_id': 'guardian', 'status': 'active', 'consent_status': 'granted', 'version': 1,
        'authority_scopes': ['BILLING_PAYMENT'], 'restricted_scopes': []})
    holder = {'user': actors['issuer']}
    async def current(): return dict(holder['user'])
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current, list_collection=None, clean=clean, new_id=new_id), prefix='/api')
    audit = AsyncMock()
    monkeypatch.setattr('routes.billing.audit.record', audit)
    monkeypatch.setattr('routes.billing.mailer_send', AsyncMock(side_effect=AssertionError('No mail transport')))
    monkeypatch.setattr('routes.billing.stripe_client', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('No payment transport')))
    try:
        async with ReviewedInvoiceAsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://local.test') as c:
            await run(c, db, holder, actors, audit)
    finally:
        await client.drop_database(db.name)
        client.close()


def invoice(**fields):
    return {'request_id': 'synthetic-create-' + uuid4().hex, 'owner_id': 'guardian',
            'items': [{'description': 'Synthetic adult service', 'quantity': 1, 'unit_amount': 30}],
            'status': 'draft', 'issue_date': date.today().isoformat(),
            'due_date': (date.today() + timedelta(days=10)).isoformat(), **fields}


@pytest.mark.parametrize('subject', [{'student_profile_id': 'adult'}, {'rider_id': 'rider_adult'}, {'horse_id': 'horse_adult'}])
def test_verified_adult_beneficiary_does_not_inherit_payers_other_child(monkeypatch, subject):
    async def run(c, db, holder, actors, audit):
        before = await db.guardian_links.find_one({'id': 'guardian_child'})
        result = await c.post('/api/invoices', json=invoice(**subject))
        assert result.status_code == 200, result.text
        assert result.json()['total'] == 30
        assert await db.invoices.count_documents({}) == 1
        assert await db.guardian_workflow_consents.count_documents({}) == 0
        assert await db.guardian_links.find_one({'id': 'guardian_child'}) == before
        assert await db.notifications.count_documents({}) == 0
        assert not any(call.kwargs.get('action') == 'invoice.guardian_minor_payment_blocked' for call in audit.await_args_list)
    asyncio.run(scenario(monkeypatch, run))


@pytest.mark.parametrize('subject,alter', [
    ({}, None),
    ({'student_profile_id': 'child'}, None),
    ({'rider_id': 'rider_child'}, None),
    ({'rider_id': 'rider_unknown'}, None),
    ({'student_profile_id': 'missing'}, None),
    ({'rider_id': 'missing'}, None),
    ({'student_profile_id': 'adult', 'rider_id': 'rider_child'}, None),
    ({'student_profile_id': 'adult', 'rider_id': 'missing'}, None),
    ({'student_profile_id': 'adult'}, ('student_profiles', 'adult', {'barn_id': 'foreign'})),
    ({'rider_id': 'rider_adult'}, ('riders', 'rider_adult', {'status': 'archived'})),
    ({'student_profile_id': 'adult'}, ('student_profiles', 'adult', {'status': 'archived'})),
    ({'horse_id': 'horse_adult'}, ('horses', 'horse_adult', {'rider_id': None})),
])
def test_minor_ambiguous_legacy_or_unverified_subject_keeps_guard(monkeypatch, subject, alter):
    async def run(c, db, holder, actors, audit):
        if alter:
            collection, key, fields = alter
            await db[collection].update_one({'id': key}, {'$set': fields})
        result = await c.post('/api/invoices', json=invoice(**subject))
        assert result.status_code == 403, result.text
        assert await db.invoices.count_documents({}) == 0
        assert await db.guardian_workflow_consents.count_documents({}) == 0
        assert await db.notifications.count_documents({}) == 0
        assert any(call.kwargs.get('action') == 'invoice.guardian_minor_payment_blocked' for call in audit.await_args_list)
    asyncio.run(scenario(monkeypatch, run))


def test_accepted_adult_assignment_create_and_external_recording_keep_exact_payer(monkeypatch):
    async def run(c, db, holder, actors, audit):
        terms = {'request_id': 'synthetic-responsibility-001', 'payer_user_id': 'guardian', 'rider_id': 'rider_adult',
                 'source_reference': 'synthetic-adult-lesson', 'source_version': 'v1',
                 'reviewed_terms': 'Synthetic fixture: guardian is the named adult payer for the adult participant service.',
                 'effective_from': date.today().isoformat(), 'issuer_review_confirmed': True}
        response = await c.post('/api/billing/responsibilities', json=terms)
        assert response.status_code == 200, response.text
        responsibility = response.json()
        holder['user'] = actors['guardian']
        accepted = await c.post('/api/billing/responsibilities/' + responsibility['id'] + '/accept', json={'version': 1, 'accept_responsibility': True})
        assert accepted.status_code == 200, accepted.text
        holder['user'] = actors['issuer']
        created = await c.post('/api/invoices', json=invoice(rider_id='rider_adult', payer_assignment_id=responsibility['id'], payer_assignment_version=1, billing_agreement_id=terms['source_reference'], status='open'))
        assert created.status_code == 200, created.text
        inv = created.json()
        adjusted = await c.post('/api/invoices/' + inv['id'] + '/financial-adjustments', json={
            'request_id': 'synthetic-external-receipt-001', 'kind': 'external_payment', 'payment_method': 'check', 'received_date': '2026-10-12', 'amount_cents': 3000,
            'reason': 'Synthetic external receipt only', 'evidence_reference': 'SYNTHETIC ADULT PAYMENT 30', 'confirmed': True})
        assert adjusted.status_code == 200, adjusted.text
        row = await db.invoices.find_one({'id': inv['id']})
        assert row['status'] == 'paid' and row['total'] == 30 and row['owner_id'] == 'guardian'
        assert len(row['financial_ledger']['entries']) == 1
        assert await db.guardian_workflow_consents.count_documents({}) == 0
        holder['user'] = actors['participant']
        denied = await c.get('/api/invoices/' + inv['id'] + '/fee-preview')
        assert denied.status_code in {403, 404}
        holder['user'] = actors['guardian']
        mine = await c.get('/api/billing/my-invoices')
        assert mine.status_code == 200 and [r['id'] for r in mine.json()] == [inv['id']]
    asyncio.run(scenario(monkeypatch, run))


def test_current_scoped_minor_consent_allows_and_revocation_blocks_new_create(monkeypatch):
    async def run(c, db, holder, actors, audit):
        await db.guardian_workflow_consents.insert_one({'id': 'child_payment_consent', 'barn_id': 'barn',
            'student_profile_id': 'child', 'guardian_user_id': 'guardian', 'workflow': 'payment',
            'scope_reference': 'billing_agreement:synthetic-child', 'policy_version': 'billing-payment-v1',
            'status': 'granted', 'version': 1})
        body = invoice(student_profile_id='child', billing_agreement_id='synthetic-child')
        allowed = await c.post('/api/invoices', json=body)
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()['guardian_guard_state_token']
        await db.guardian_workflow_consents.update_one({'id': 'child_payment_consent'}, {'$set': {'status': 'revoked', 'version': 2}})
        denied = await c.post('/api/invoices', json={**body, 'request_id': 'new-after-consent-revocation'})
        assert denied.status_code == 403, denied.text
        assert await db.invoices.count_documents({}) == 1
    asyncio.run(scenario(monkeypatch, run))


def test_changed_adult_beneficiary_rechecked_before_external_recording(monkeypatch):
    async def run(c, db, holder, actors, audit):
        created = await c.post('/api/invoices', json=invoice(student_profile_id='adult', status='open'))
        assert created.status_code == 200, created.text
        inv = created.json()
        await db.student_profiles.update_one({'id': 'adult'}, {'$set': {'birthdate': '2012-06-01', 'minor_status': 'minor_13_to_17'}})
        blocked = await c.post('/api/invoices/' + inv['id'] + '/financial-adjustments', json={
            'request_id': 'receipt-after-age-correction', 'kind': 'external_payment', 'payment_method': 'check', 'received_date': '2026-10-12', 'amount_cents': 3000,
            'reason': 'Synthetic receipt must be blocked', 'evidence_reference': 'NO EXTERNAL EFFECT', 'confirmed': True})
        assert blocked.status_code == 403, blocked.text
        row = await db.invoices.find_one({'id': inv['id']})
        assert row['status'] == 'open' and not (row.get('financial_ledger') or {}).get('entries')
        assert await db.guardian_workflow_consents.count_documents({}) == 0
    asyncio.run(scenario(monkeypatch, run))
