"""Real local Mongo responsibility isolation and effect-boundary regression.

Only a loopback Mongo is allowed. Email and payment providers are test doubles.
"""
import asyncio
import os
from datetime import date
from uuid import uuid4
from urllib.parse import urlparse
from unittest.mock import AsyncMock

import httpx
from tests.invoice_aging_client import ReviewedInvoiceAsyncClient
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient
from core.helpers import clean, new_id
from routes.billing import build_router
from routes.recurring_charges import build_router as recurring_router


async def scenario(callback, monkeypatch):
    url = os.environ.get('PAYER_TEST_MONGO_URL')
    if not url:
        pytest.skip('Set PAYER_TEST_MONGO_URL to an isolated loopback Mongo to run these cases')
    parsed = urlparse(url)
    if (parsed.scheme != 'mongodb' or parsed.hostname not in {'127.0.0.1', 'localhost'}
            or parsed.username is not None or parsed.password is not None or ',' in parsed.netloc):
        raise RuntimeError('Payer tests require isolated loopback Mongo')
    mongo = AsyncIOMotorClient(url, serverSelectionTimeoutMS=1500)
    db = mongo['equinesync_payer_integrity_' + uuid4().hex]
    actors = {name: {'id': name, 'barn_id': 'barn', 'role': role, 'minor_status': 'adult'} for name, role in [
        ('issuer', 'admin'), ('payer', 'rider'), ('other', 'parent'), ('mixed', 'barn_manager'), ('trainer', 'trainer')]}
    await db.users.insert_many(list(actors.values()))
    await db.barns.insert_one({'id': 'barn', 'name': 'Test barn', 'stripe_connect_status': 'active', 'stripe_connect_account_id': 'acct_test'})
    await db.horses.insert_one({'id': 'horse', 'name': 'Test horse', 'barn_id': 'barn', 'owner_id': 'other'})
    actor = {'value': actors['issuer']}
    async def current():
        return dict(actor['value'])
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current, list_collection=None, clean=clean, new_id=new_id), prefix='/api')
    app.include_router(recurring_router(db=db, get_current_user=current, clean=clean, new_id=new_id), prefix='/api')
    monkeypatch.setattr('routes.billing.audit.record', AsyncMock())
    monkeypatch.setattr('routes.recurring_charges.audit.record', AsyncMock())
    monkeypatch.setattr('routes.billing.mailer_send', AsyncMock(side_effect=AssertionError('No email provider calls allowed')))
    monkeypatch.setattr('routes.billing.stripe_client', lambda *_: (_ for _ in ()).throw(AssertionError('No payment provider calls allowed')))
    try:
        async with ReviewedInvoiceAsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            await callback(client, db, actors, actor)
    finally:
        await mongo.drop_database(db.name)
        mongo.close()


def terms(**changes):
    return {'payer_user_id': 'payer', 'horse_id': 'horse', 'source_reference': 'Agreement-123', 'source_version': '1',
            'reviewed_terms': 'Adult payer accepts the listed horse boarding services at the agreed monthly rate.',
            'effective_from': '2020-01-01', 'effective_through': '2099-12-31', 'issuer_review_confirmed': True, **changes}


def invoice(assignment, **changes):
    return {'owner_id': assignment['payer_user_id'], 'horse_id': assignment.get('horse_id'),
            'rider_id': assignment.get('rider_id'), 'student_profile_id': assignment.get('student_profile_id'),
            'billing_agreement_id': assignment['source_reference'], 'payer_assignment_id': assignment['id'],
            'payer_assignment_version': assignment['version'], 'items': [{'description': 'Care service', 'quantity': 2, 'unit_amount': 25}],
            'due_date': '2099-01-01', 'status': 'open', **changes}


async def accept(c, actors, actor, **change):
    actor['value'] = actors['issuer']
    response = await c.post('/api/billing/responsibilities', json=terms(**change))
    assert response.status_code == 200, response.text
    row = response.json()
    actor['value'] = actors[row['payer_user_id']]
    response = await c.post(f"/api/billing/responsibilities/{row['id']}/accept", json={'version': 1, 'accept_responsibility': True})
    assert response.status_code == 200, response.text
    return response.json()


def test_nonowning_rider_explicit_acceptance_read_scope_and_revocation(monkeypatch):
    async def check(c, db, actors, actor):
        pending = (await c.post('/api/billing/responsibilities', json=terms())).json()
        assert (await c.post('/api/invoices', json=invoice(pending))).status_code == 409
        actor['value'] = actors['other']
        assert (await c.post(f"/api/billing/responsibilities/{pending['id']}/accept", json={'version': 1, 'accept_responsibility': True})).status_code == 404
        actor['value'] = actors['payer']
        assert (await c.get('/api/billing/my-responsibilities')).json()[0]['id'] == pending['id']
        assert (await c.get('/api/billing/my-invoices')).status_code == 403
        assert (await c.post(f"/api/billing/responsibilities/{pending['id']}/accept", json={'version': 1, 'accept_responsibility': True})).status_code == 200
        actor['value'] = actors['issuer']
        made = await c.post('/api/invoices', json=invoice(pending, request_id='invoice-command-rider-001'))
        assert made.status_code == 200, made.text
        inv = made.json()
        replay = await c.post('/api/invoices', json=invoice(pending, request_id='invoice-command-rider-001'))
        assert replay.json()['id'] == inv['id']
        assert await db.invoices.count_documents({}) == 1
        actor['value'] = actors['payer']
        assert [r['id'] for r in (await c.get('/api/billing/my-invoices')).json()] == [inv['id']]
        assert (await c.get('/api/invoices')).status_code == 403  # no issuer list access
        summary = (await c.get('/api/billing/my-summary')).json()
        assert summary['groups'][0]['amount_due_cents'] == 5250
        assert (await c.post(f"/api/invoices/{inv['id']}/checkout", json={'payer_assignment_version': 2})).status_code == 409
        actor['value'] = actors['issuer']
        assert (await c.post(f"/api/billing/responsibilities/{pending['id']}/revoke", json={'version': 1, 'reason': 'Service ended'})).status_code == 200
        assert (await c.post('/api/invoices', json=invoice(pending))).status_code == 409
        assert (await c.post(f"/api/invoices/{inv['id']}/send", json={'request_id': 'send-stale-001'})).status_code == 409
        actor['value'] = actors['payer']
        assert (await c.get(f"/api/invoices/{inv['id']}/fee-preview")).status_code == 404
        assert (await c.post(f"/api/invoices/{inv['id']}/checkout", json={'payer_assignment_version': 1})).status_code == 404
        assert await db.notifications.count_documents({}) == 0
        stored = await db.invoices.find_one({'id': inv['id']})
        assert stored['owner_id'] == 'payer' and stored['status'] == 'open'
    asyncio.run(scenario(check, monkeypatch))


def test_mixed_staff_my_bills_never_returns_other_clients(monkeypatch):
    async def check(c, db, actors, actor):
        assigned = await accept(c, actors, actor, payer_user_id='mixed')
        actor['value'] = actors['issuer']
        made = await c.post('/api/invoices', json=invoice(assigned))
        assert made.status_code == 200, made.text
        await db.invoices.insert_one({'id': 'other-invoice', 'barn_id': 'barn', 'owner_id': 'other', 'status': 'open', 'total': 999, 'due_date': '2099-01-01'})
        actor['value'] = actors['mixed']
        assert len((await c.get('/api/invoices')).json()) == 2
        assert [i['id'] for i in (await c.get('/api/billing/my-invoices')).json()] == [made.json()['id']]
        caps = (await c.get('/api/billing/capabilities')).json()
        assert caps['my_bills'] and caps['manage_invoices']
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize('status', ['minor_13_to_17', 'under_13', 'unknown', None])
def test_no_explicit_adult_means_no_new_assignment(monkeypatch, status):
    async def check(c, db, actors, actor):
        await db.users.update_one({'id': 'payer'}, {'$set': {'minor_status': status}})
        assert (await c.post('/api/billing/responsibilities', json=terms())).status_code == 409
        assert await db.billing_responsibilities.count_documents({}) == 0
    asyncio.run(scenario(check, monkeypatch))


def test_trainer_cannot_invent_facility_assignment_or_new_issuer(monkeypatch):
    async def check(c, db, actors, actor):
        actor['value'] = actors['trainer']
        assert (await c.post('/api/billing/responsibilities', json=terms())).status_code == 403
    asyncio.run(scenario(check, monkeypatch))


def test_payer_picker_excludes_unverified_and_minor_legacy_accounts(monkeypatch):
    async def check(c, db, actors, actor):
        from core.billing_responsibility import payer_choices
        await db.users.insert_many([
            {'id': 'unknown-owner', 'barn_id': 'barn', 'role': 'horse_owner'},
            {'id': 'unknown-parent', 'barn_id': 'barn', 'role': 'parent', 'minor_status': 'unknown'},
            {'id': 'minor-owner', 'barn_id': 'barn', 'role': 'horse_owner', 'minor_status': 'minor'},
            {'id': 'adult-owner', 'barn_id': 'barn', 'role': 'horse_owner', 'minor_status': 'adult'},
        ])
        rows = await payer_choices(db, actors['issuer'])
        assert {row['id'] for row in rows} == {'other', 'adult-owner'}
        assignment = await accept(c, actors, actor)
        rows = await payer_choices(db, actors['issuer'])
        assert [row['payer_assignment_id'] for row in rows if row.get('payer_assignment_id')] == [assignment['id']]
    asyncio.run(scenario(check, monkeypatch))


def test_subject_move_and_expired_membership_hold_before_effects(monkeypatch):
    async def check(c, db, actors, actor):
        assigned = await accept(c, actors, actor)
        actor['value'] = actors['issuer']
        await db.horses.update_one({'id': 'horse'}, {'$set': {'barn_id': 'other-barn'}})
        assert (await c.post('/api/invoices', json=invoice(assigned))).status_code == 409
        assert await db.invoices.count_documents({}) == 0
    asyncio.run(scenario(check, monkeypatch))


def test_second_facility_membership_is_resolved_and_revoked_currently(monkeypatch):
    async def check(c, db, actors, actor):
        await db.users.update_one({'id': 'payer'}, {'$set': {'barn_id': 'home-barn'}})
        await db.account_memberships.insert_one({'id': 'membership', 'user_id': 'payer', 'barn_id': 'barn', 'account_type': 'facility', 'membership_status': 'active', 'role': 'rider', 'source': 'invitation'})
        candidates = (await c.get('/api/billing/responsibility-candidates')).json()
        assert 'payer' in [r['id'] for r in candidates]
        assigned = await accept(c, actors, actor)
        actor['value'] = actors['issuer']
        made = await c.post('/api/invoices', json=invoice(assigned))
        assert made.status_code == 200, made.text
        await db.account_memberships.update_one({'id': 'membership'}, {'$set': {'membership_status': 'revoked'}})
        assert (await c.post('/api/invoices', json=invoice(assigned))).status_code == 409
    asyncio.run(scenario(check, monkeypatch))


def test_recurring_retains_assignment_and_holds_stale_version(monkeypatch):
    async def check(c, db, actors, actor):
        assigned = await accept(c, actors, actor)
        actor['value'] = actors['issuer']
        body = {**invoice(assigned), 'description': 'Monthly services', 'start_date': date.today().isoformat(), 'day_of_month': min(date.today().day, 28)}  # the route allows 1-28; on the 29th-31st today's day is refused
        created = await c.post('/api/recurring-charges', json=body)
        assert created.status_code == 200, created.text
        assert created.json()['payer_assignment_id'] == assigned['id']
        await c.post(f"/api/billing/responsibilities/{assigned['id']}/revoke", json={'version': 1, 'reason': 'No longer responsible'})
        run = await c.post('/api/admin/recurring-charges/run', json={'period': date.today().strftime('%Y-%m')})
        assert run.status_code == 200, run.text
        assert run.json()['generated_count'] == 0 and run.json()['held_count'] == 1
        assert await db.invoices.count_documents({}) == 0
    asyncio.run(scenario(check, monkeypatch))


def test_review_create_replay_and_terms_conflict_are_nonduplicating(monkeypatch):
    async def check(c, db, actors, actor):
        body = terms(request_id='responsibility-create-123')
        results = await asyncio.gather(c.post('/api/billing/responsibilities', json=body), c.post('/api/billing/responsibilities', json=body))
        assert all(r.status_code == 200 for r in results)
        assert len({r.json()['id'] for r in results}) == 1
        changed = await c.post('/api/billing/responsibilities', json={**body, 'source_version': '2'})
        assert changed.status_code == 409
        assert await db.billing_responsibilities.count_documents({}) == 1
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize('payer_id', ['missing-account', 'cross-barn-account'])
def test_raw_id_cannot_bypass_recipient_authority(monkeypatch, payer_id):
    async def check(c, db, actors, actor):
        await db.users.insert_one({'id': 'cross-barn-account', 'barn_id': 'elsewhere', 'minor_status': 'adult', 'role': 'horse_owner'})
        body = {'owner_id': payer_id, 'items': [{'description': 'Care', 'amount': 30}], 'due_date': '2099-01-01'}
        assert (await c.post('/api/invoices', json=body)).status_code == 409
        assert await db.invoices.count_documents({}) == 0
        assert await db.counters.count_documents({}) == 0
    asyncio.run(scenario(check, monkeypatch))


def test_only_designated_guardian_sees_the_assigned_bill(monkeypatch):
    async def check(c, db, actors, actor):
        # Both adults may be guardians; that relationship alone is not the
        # responsibility for a particular bill.
        assigned = await accept(c, actors, actor, payer_user_id='other')
        actor['value'] = actors['issuer']
        made = await c.post('/api/invoices', json=invoice(assigned))
        assert made.status_code == 200, made.text
        actors['payer']['role'] = 'parent'
        actor['value'] = actors['payer']
        assert (await c.get('/api/billing/my-invoices')).json() == []
        assert (await c.get(f"/api/invoices/{made.json()['id']}/fee-preview")).status_code == 404
        assert (await c.post(f"/api/invoices/{made.json()['id']}/checkout", json={'payer_assignment_version': 1})).status_code == 404
    asyncio.run(scenario(check, monkeypatch))


def test_explicit_current_payer_reaches_fake_checkout_but_revoked_cannot(monkeypatch):
    async def check(c, db, actors, actor):
        from test_barn_invoice_payments import _FakeStripeClient
        calls = []
        monkeypatch.setattr('routes.billing.stripe_client', lambda *_: _FakeStripeClient(calls))
        monkeypatch.setenv('STRIPE_API_KEY', 'sk_test_local_fake')
        assigned = await accept(c, actors, actor)
        actor['value'] = actors['issuer']
        made = await c.post('/api/invoices', json=invoice(assigned))
        assert made.status_code == 200, made.text
        actor['value'] = actors['payer']
        paid = await c.post(f"/api/invoices/{made.json()['id']}/checkout", json={'payer_assignment_version': 1, 'payment_rail': 'card'})
        assert paid.status_code == 200, paid.text
        assert len(calls) == 1
        await db.billing_responsibilities.update_one({'id': assigned['id']}, {'$set': {'status': 'revoked'}, '$inc': {'version': 1}})
        denied = await c.post(f"/api/invoices/{made.json()['id']}/checkout", json={'payer_assignment_version': 1})
        assert denied.status_code == 404
        assert len(calls) == 1
    asyncio.run(scenario(check, monkeypatch))


def test_related_provider_and_package_views_never_leak_staff_records(monkeypatch):
    async def check(c, db, actors, actor):
        actor['value'] = actors['mixed']
        await db.provider_invoices.insert_many([
            {'id': 'own-provider', 'barn_id': 'barn', 'owner_id': 'mixed', 'status': 'open', 'total': 75},
            {'id': 'other-provider', 'barn_id': 'barn', 'owner_id': 'other', 'status': 'open', 'total': 999},
            {'id': 'private-draft', 'barn_id': 'barn', 'owner_id': 'mixed', 'status': 'draft', 'total': 999}])
        await db.trainer_package_purchases.insert_many([
            {'id': 'own-package', 'barn_id': 'barn', 'purchased_by_user_id': 'mixed', 'package_name': 'Lessons', 'status': 'pending', 'amount_cents': 5000},
            {'id': 'other-package', 'barn_id': 'barn', 'purchased_by_user_id': 'other', 'status': 'active'}])
        assert (await c.get('/api/billing/capabilities')).json()['my_bills']
        assert [r['id'] for r in (await c.get('/api/billing/my-provider-invoices')).json()] == ['own-provider']
        assert [r['id'] for r in (await c.get('/api/billing/my-package-purchases')).json()] == ['own-package']
        actor['value'] = {**actors['mixed'], 'minor_status': 'minor_13_to_17'}
        assert (await c.get('/api/billing/my-provider-invoices')).status_code == 403
        assert (await c.get('/api/billing/my-package-purchases')).status_code == 403
    asyncio.run(scenario(check, monkeypatch))


def test_unallocated_credit_blocks_duplicate_full_amount_collection(monkeypatch):
    async def check(c, db, actors, actor):
        assigned = await accept(c, actors, actor)
        actor['value'] = actors['issuer']
        made = await c.post('/api/invoices', json=invoice(assigned))
        await db.invoices.insert_one({'id': 'credit', 'barn_id': 'barn', 'owner_id': 'payer', 'status': 'credit', 'credit_for_invoice_id': made.json()['id'], 'total': -10})
        actor['value'] = actors['payer']
        preview = (await c.get(f"/api/invoices/{made.json()['id']}/fee-preview")).json()
        assert preview['collectable'] is False and 'credit' in preview['collection_hold']
        assert (await c.post(f"/api/invoices/{made.json()['id']}/checkout", json={'payer_assignment_version': 1})).status_code == 409
    asyncio.run(scenario(check, monkeypatch))


def test_quick_item_create_is_atomic_replayable_and_scoped(monkeypatch):
    async def check(c, db, actors, actor):
        body = {'request_id': 'quick-item-command-123', 'description': 'Blanketing', 'unit_amount': 15}
        results = await asyncio.gather(c.post('/api/invoices/quick-items', json=body), c.post('/api/invoices/quick-items', json=body))
        assert all(r.status_code == 200 for r in results)
        item_ids = {r.json()['id'] for r in results}
        assert len(item_ids) == 1
        assert await db.invoice_quick_items.count_documents({}) == 1
        assert (await c.post('/api/invoices/quick-items', json={**body, 'unit_amount': 16})).status_code == 409
        receipt = await c.get('/api/invoices/quick-items/create-receipts/quick-item-command-123')
        assert receipt.json()['state'] == 'complete'
        assert receipt.json()['item']['id'] in item_ids
        actor['value'] = actors['mixed']
        assert (await c.get('/api/invoices/quick-items/create-receipts/quick-item-command-123')).status_code == 404
        actor['value'] = actors['payer']
        assert (await c.post('/api/invoices/quick-items', json=body)).status_code == 403
    asyncio.run(scenario(check, monkeypatch))


def test_quick_item_receipt_recovers_insert_when_auxiliary_audit_fails(monkeypatch):
    async def check(c, db, actors, actor):
        async def fail(**_):
            raise RuntimeError('Synthetic auxiliary audit outage')
        monkeypatch.setattr('routes.billing.audit.record', fail)
        body = {'request_id': 'quick-item-audit-loss-123', 'description': 'One-off care', 'unit_amount': 35}
        with pytest.raises(RuntimeError, match='Synthetic auxiliary audit outage'):
            await c.post('/api/invoices/quick-items', json=body)
        receipt = await c.get('/api/invoices/quick-items/create-receipts/quick-item-audit-loss-123')
        assert receipt.status_code == 200 and receipt.json()['state'] == 'complete'
        again = await c.post('/api/invoices/quick-items', json=body)
        assert again.status_code == 200
        assert again.json()['id'] == receipt.json()['item']['id']
        assert await db.invoice_quick_items.count_documents({}) == 1
    asyncio.run(scenario(check, monkeypatch))
