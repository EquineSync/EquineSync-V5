"""Actual Send route, isolated Mongo and captured mail adapter; no providers."""
import asyncio
from unittest.mock import AsyncMock

import pytest
from test_billing_explicit_adult_subject import scenario, invoice


@pytest.mark.parametrize('amount,paid,expected', [
    (10, 0, '$12.00 due 2026-11-01 (regular price including $2.00 platform service fee).'),
    (100, 0, '$105.00 due 2026-11-01 (regular price including $5.00 platform service fee).'),
    (695, 100, '$624.75 due 2026-11-01 (regular price including $29.75 platform service fee).'),
])
def test_sent_notice_matches_current_fee_inclusive_quote_and_receipt_replay(monkeypatch, amount, paid, expected):
    async def run(c, db, holder, actors, audit):
        mail = AsyncMock(return_value={'status': 'dev_logged', 'dev': True})
        monkeypatch.setattr('routes.billing.mailer_send', mail)
        monkeypatch.setattr('routes.billing.resolve_delivery_recipients', AsyncMock(return_value={
            'deliveries': [{'user_id': 'guardian', 'address': 'synthetic@example.invalid'}], 'held': []}))
        made = await c.post('/api/invoices', json=invoice(student_profile_id='adult', due_date='2026-11-01',
            status='open' if paid else 'draft', items=[{'description': 'Synthetic service', 'quantity': 1, 'unit_amount': amount}]))
        assert made.status_code == 200, made.text
        row = made.json()
        if paid:
            result = await c.post('/api/invoices/'+row['id']+'/financial-adjustments', json={
                'request_id': 'synthetic-paid-before-first-notice', 'kind': 'external_payment', 'payment_method': 'check', 'received_date': '2026-10-12', 'amount_cents': paid*100,
                'reason': 'Synthetic receipt only', 'evidence_reference': 'SYNTHETIC NOTICE PARTIAL', 'confirmed': True})
            assert result.status_code == 200, result.text
        path = '/api/invoices/'+row['id']+'/send'
        command = {'request_id': 'single-notice-command'}
        response = await c.post(path, json=command)
        assert response.status_code == 200, response.text
        note = await db.notifications.find_one({'event_id': row['id']})
        assert note['summary'].startswith(expected)
        assert 'Open My bills to review current payment options.' in note['summary']
        assert mail.await_args.kwargs['variables']['summary'] == note['summary']
        assert response.json()['delivery']['email']['status'] == 'disabled'
        assert response.json()['delivery']['emails'] == 0
        replay = await c.post(path, json=command)
        assert replay.json() == response.json()
        assert await db.notifications.count_documents({'event_id': row['id']}) == 1 and mail.await_count == 1
        current = await db.invoices.find_one({'id': row['id']})
        assert current['total'] == amount  # issued service amount remains unchanged
    asyncio.run(scenario(monkeypatch, run))


@pytest.mark.parametrize('kind', ['linked_credit', 'legacy_partial', 'zero_balance'])
def test_notice_does_not_invent_amount_due_for_held_or_zero_projection(monkeypatch, kind):
    async def run(c, db, holder, actors, audit):
        monkeypatch.setattr('routes.billing.resolve_delivery_recipients', AsyncMock(return_value={'deliveries': [], 'held': []}))
        made = await c.post('/api/invoices', json=invoice(student_profile_id='adult', due_date='2026-11-01',
            items=[{'description': 'Synthetic service', 'quantity': 1, 'unit_amount': 0 if kind=='zero_balance' else 10}]))
        assert made.status_code == 200, made.text
        row = made.json()
        if kind == 'linked_credit':
            await db.invoices.insert_one({'id': 'synthetic-credit', 'barn_id': 'barn', 'status': 'credit',
                'credit_for_invoice_id': row['id'], 'total': -1, 'owner_id': 'guardian'})
        elif kind == 'legacy_partial':
            await db.invoices.update_one({'id': row['id']}, {'$set': {'amount_paid': 5}})
        result = await c.post('/api/invoices/'+row['id']+'/send', json={'request_id': 'held-notice'})
        assert result.status_code == 200, result.text
        note = await db.notifications.find_one({'event_id': row['id']})
        assert '$' not in note['summary']
        assert ('No remaining service balance.' if kind=='zero_balance' else 'Payment amount requires issuer review.') in note['summary']
        assert 'pay.' not in note['summary']
    asyncio.run(scenario(monkeypatch, run))
