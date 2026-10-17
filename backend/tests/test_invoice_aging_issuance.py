"""First issuance freezes reviewed facility terms; replays never rewrite them."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

from tests.test_trainer_billing_authority import scenario
from tests.test_financial_allocation_and_disclosure import invoice


async def setup(db, actors, holder, monkeypatch):
    holder['actor'] = actors['facility']
    await db.users.update_one({'id': 'payer'}, {'$set': {'role': 'horse_owner'}})
    await db.barns.update_one({'id': 'barn'}, {'$set': {'timezone': 'America/Chicago', 'profile_in_barns': True}})
    monkeypatch.setattr('routes.billing.notify_owner_barn_invoice', AsyncMock(return_value={'state': 'not_requested'}))


def test_new_facility_send_requires_current_review_and_snapshot_survives_resend(monkeypatch):
    async def run(c, db, actors, holder):
        await setup(db, actors, holder, monkeypatch)
        await db.invoices.insert_one(invoice(status='draft', issue_date='2026-10-16'))
        preview = await c.get('/api/billing/aging-basis')
        assert preview.status_code == 200, preview.text
        basis = preview.json(); assert basis['issuer_timezone'] == 'America/Chicago'
        request = {'request_id': 'issue-with-aging', 'aging_basis_version': basis['basis_version']}
        await db.barns.update_one({'id': 'barn'}, {'$set': {'timezone': 'America/Los_Angeles'}})
        stale = await c.post('/api/invoices/invoice/send', json=request)
        assert stale.status_code == 409 and stale.json()['detail']['code'] == 'invoice_aging_basis_changed'
        assert await db.invoice_send_attempts.count_documents({}) == 0
        assert (await db.invoices.find_one({'id': 'invoice'}))['status'] == 'draft'
        basis = (await c.get('/api/billing/aging-basis')).json()
        request['aging_basis_version'] = basis['basis_version']
        sent = await c.post('/api/invoices/invoice/send', json=request)
        assert sent.status_code == 200, sent.text
        saved = await db.invoices.find_one({'id': 'invoice'})
        snapshot = deepcopy(saved['aging_basis'])
        assert snapshot['issuer_timezone'] == 'America/Los_Angeles'
        assert snapshot['confirmed_by_user_id'] == 'facility'
        await db.barns.update_one({'id': 'barn'}, {'$set': {'timezone': 'Asia/Tokyo'}})
        replay = await c.post('/api/invoices/invoice/send', json=request)
        assert replay.status_code == 200 and replay.json() == sent.json()
        changed = await c.post('/api/invoices/invoice/send', json={**request, 'aging_basis_version': '0' * 64})
        assert changed.status_code == 409
        assert (await db.invoices.find_one({'id': 'invoice'}))['aging_basis'] == snapshot
        resend = await c.post('/api/invoices/invoice/send', json={'request_id': 'deliberate-resend'})
        assert resend.status_code == 200, resend.text
        assert (await db.invoices.find_one({'id': 'invoice'}))['aging_basis'] == snapshot
        listed = (await c.get('/api/invoices')).json()[0]
        assert listed['aging_projection']['basis'] == 'issuance_snapshot'
        assert listed['aging_projection']['issuer_timezone'] == 'America/Los_Angeles'
    asyncio.run(scenario(run, monkeypatch, review_aging=False))


def test_missing_preview_cannot_create_an_issued_invoice_or_claim(monkeypatch):
    async def run(c, db, actors, holder):
        await setup(db, actors, holder, monkeypatch)
        body = {'request_id': 'direct-create-issue', 'owner_id': 'payer', 'items': [{'description': 'Board', 'quantity': 1, 'unit_amount': 25}], 'status': 'open', 'due_date': '2026-11-01'}
        refused = await c.post('/api/invoices', json=body)
        assert refused.status_code == 409 and refused.json()['detail']['code'] == 'invoice_aging_basis_changed'
        assert await db.invoices.count_documents({}) == await db.invoice_create_receipts.count_documents({}) == 0
        body['aging_basis_version'] = (await c.get('/api/billing/aging-basis')).json()['basis_version']
        result = await c.post('/api/invoices', json=body)
        assert result.status_code == 200, result.text
        frozen = result.json()['aging_basis']
        await db.barns.update_one({'id': 'barn'}, {'$set': {'timezone': 'UTC'}})
        assert (await c.post('/api/invoices', json=body)).json()['aging_basis'] == frozen
        assert await db.invoices.count_documents({}) == 1
    asyncio.run(scenario(run, monkeypatch, review_aging=False))


def test_legacy_read_and_unknown_timezone_do_not_write_or_change_financial_authority(monkeypatch):
    async def run(c, db, actors, holder):
        await setup(db, actors, holder, monkeypatch)
        await db.invoices.insert_one(invoice())
        before = await db.invoices.find_one({'id': 'invoice'})
        listed = (await c.get('/api/invoices')).json()[0]
        assert listed['aging_projection']['basis'] == 'legacy_current_facility_setting'
        await db.barns.update_one({'id': 'barn'}, {'$unset': {'timezone': ''}})
        unknown = (await c.get('/api/invoices')).json()[0]
        assert unknown['aging_projection']['state'] == 'unavailable'
        assert unknown['financial_projection'] == listed['financial_projection']
        assert await db.invoices.find_one({'id': 'invoice'}) == before
        holder['actor'] = actors['payer']
        assert (await c.get('/api/billing/aging-basis')).status_code == 403
    asyncio.run(scenario(run, monkeypatch, review_aging=False))


def test_materializer_freezes_configured_basis_without_claiming_human_review(monkeypatch):
    async def run(c, db, actors, holder):
        await setup(db, actors, holder, monkeypatch)
        monkeypatch.setattr('routes.recurring_charges.notify_owner_barn_invoice', AsyncMock(return_value={'state': 'not_requested'}))
        created = await c.post('/api/recurring-charges', json={
            'owner_id': 'payer', 'description': 'Monthly board', 'start_date': '2026-01-01',
            'day_of_month': 1, 'due_days': 14, 'cadence': 'monthly',
            'items': [{'description': 'Board', 'quantity': 1, 'unit_amount': 25}]})
        assert created.status_code == 200, created.text
        result = await c.post('/api/admin/recurring-charges/run', json={'period': '2026-11'})
        assert result.status_code == 200, result.text
        saved = await db.invoices.find_one({'source': 'recurring'})
        assert saved, result.text
        frozen = deepcopy(saved['aging_basis'])
        assert frozen['issuer_timezone'] == 'America/Chicago'
        assert frozen['issuance_mode'] == 'materializer_configured_setting'
        assert 'confirmed_by_user_id' not in frozen
        await db.barns.update_one({'id': 'barn'}, {'$set': {'timezone': 'Asia/Tokyo'}})
        await c.post('/api/admin/recurring-charges/run', json={'period': '2026-11'})
        assert await db.invoices.count_documents({}) == 1
        assert (await db.invoices.find_one({'id': saved['id']}))['aging_basis'] == frozen
    asyncio.run(scenario(run, monkeypatch, review_aging=False))


def test_explicit_unknown_basis_still_issues_without_new_payment_hold(monkeypatch):
    async def run(c, db, actors, holder):
        await setup(db, actors, holder, monkeypatch)
        await db.barns.update_one({'id': 'barn'}, {'$unset': {'timezone': ''}})
        await db.invoices.insert_one(invoice(status='draft'))
        preview = await c.get('/api/billing/aging-basis')
        assert preview.headers['cache-control'] == 'no-store, private'
        basis = preview.json()
        assert basis['status'] == 'unavailable' and basis['issuer_timezone'] is None
        sent = await c.post('/api/invoices/invoice/send', json={'request_id': 'explicit-unknown', 'aging_basis_version': basis['basis_version']})
        assert sent.status_code == 200, sent.text
        row = (await c.get('/api/invoices')).json()[0]
        assert row['status'] == 'open' and row['aging_basis']['status'] == 'unavailable'
        assert row['aging_projection']['state'] == 'unavailable'
        assert row['financial_projection']['collection_hold'] is None
    asyncio.run(scenario(run, monkeypatch, review_aging=False))
