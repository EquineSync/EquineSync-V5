import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock
import pytest
from fastapi import HTTPException
from core import financial_journal as journal, financial_disclosure as disclosure
from core.billing_projection import project_invoice
from tests.test_trainer_billing_authority import scenario


def invoice(**extra):
    return {'id': 'invoice', 'barn_id': 'barn', 'owner_id': 'payer', 'status': 'open', 'currency': 'USD',
            'total': 100, 'due_date': '2099-01-01', 'created_by_role': 'barn_owner', **extra}


def entry(key, kind, amount, related=None):
    return {'id': key, 'kind': kind, 'amount_cents': amount, 'currency': 'USD', 'evidence_reference': key, 'related_entry_id': related}


def with_entries(*entries):
    row = invoice()
    row['financial_ledger'] = journal.initialize(row)
    row['financial_ledger']['entries'] = list(entries)
    return row


def test_exact_partial_allocation_preserves_issued_total_and_quotes_remaining():
    row = with_entries(entry('paid', 'external_payment', 3000), entry('credit', 'credit', 2000))
    result = project_invoice(row)
    assert row['total'] == 100 and result['issued_amount_cents'] == 10000
    assert result['remaining_service_amount_cents'] == 5000
    assert result['quote']['proceeds_cents'] == 5000 and result['collectable']


@pytest.mark.parametrize('entries', [
    [entry('p', 'external_payment', 10001)],
    [entry('p', 'external_payment', 5000), entry('p', 'credit', 1)],
    [entry('r', 'external_refund', 100, 'absent')],
    [entry('p', 'external_payment', 5000), entry('r', 'external_refund', 3000, 'p'), entry('r2', 'payment_returned', 3000, 'p')],
    [entry('f', 'waive_returned_fee', 1)],
])
def test_invalid_or_duplicate_ledger_never_quotes_a_payment(entries):
    projected = project_invoice(with_entries(*entries))
    assert projected['collection_hold'] and not projected['collectable']


def test_refunds_do_not_recreate_debt_and_returns_require_exact_original_allocation():
    row = with_entries(entry('p', 'external_payment', 10000), entry('r', 'external_refund', 2000, 'p'))
    result = project_invoice(row)
    assert result['remaining_service_amount_cents'] == 0 and result['recorded_refund_cents'] == 2000
    returned = with_entries(entry('p', 'external_payment', 10000), entry('r', 'payment_returned', 3000, 'p'))
    assert project_invoice(returned)['remaining_service_amount_cents'] == 3000


def test_legacy_partial_or_processor_evidence_requires_review_before_new_journal():
    for extra in [{'amount_paid': 1}, {'stripe_payment_intent_id': 'pi_old'}, {'settlement_status': 'returned'}]:
        with pytest.raises(HTTPException): journal.initialize(invoice(**extra))


def body(**extra):
    return {'request_id': 'allocation-one', 'kind': 'external_payment', 'amount_cents': 3000,
            'reason': 'Reviewed bank receipt', 'evidence_reference': 'external-bank-receipt-1',
            'related_entry_id': None, 'confirmed': True,
            **({'payment_method': 'check', 'received_date': '2026-10-12'} if extra.get('kind', 'external_payment') == 'external_payment' else {}), **extra}


def test_standalone_allocation_serializes_and_receipt_does_not_replay(monkeypatch):
    async def run(c, db, actors, holder):
        row = invoice()
        await db.invoices.insert_one(deepcopy(row))
        authority = AsyncMock()
        results = await asyncio.gather(*[journal.record(db, actors['facility'], row, body(), authorize=authority) for _ in range(3)], return_exceptions=True)
        assert sum(isinstance(r, dict) for r in results) == 1
        saved = await db.invoices.find_one({'id': 'invoice'}, {'_id': 0})
        assert len(saved['financial_ledger']['entries']) == 1
        replay = await journal.record(db, actors['facility'], saved, body(), authorize=authority)
        assert replay['state'] == 'completed'
        assert await journal.receipt(db, actors['facility'], saved, 'allocation-one') == replay
        with pytest.raises(HTTPException): await journal.record(db, actors['facility'], saved, body(amount_cents=4000), authorize=authority)
        assert project_invoice(saved)['remaining_service_amount_cents'] == 7000
    asyncio.run(scenario(run, monkeypatch))


def test_history_grant_is_exact_record_readonly_and_survives_membership_but_not_revocation(monkeypatch):
    async def run(c, db, actors, holder):
        row = invoice(payer_assignment_id='ended', payer_assignment_version=1)
        await db.invoices.insert_one(deepcopy(row))
        terms = {'request_id': 'history-one', 'recipient_id': 'payer', 'source_reference': 'Reviewed former-payer record request',
                 'reason': 'Provide the named historic bill', 'effective_through': None, 'confirmed': True}
        grant = await disclosure.grant(db, actors['facility'], 'invoice', terms)
        await db.users.update_one({'id': 'payer'}, {'$set': {'barn_id': 'elsewhere'}})
        rows = await disclosure.historical_invoices(db, actors['payer'])
        assert len(rows) == 1 and rows[0]['historical_read_only'] and not rows[0]['payment_authority']
        assert await disclosure.historical_invoices(db, actors['guardian']) == []
        await db.invoices.update_one({'id': 'invoice'}, {'$set': {'owner_id': 'guardian'}})
        assert await disclosure.historical_invoices(db, actors['payer']) == []
        await db.invoices.update_one({'id': 'invoice'}, {'$set': {'owner_id': 'payer'}})
        await disclosure.revoke(db, actors['facility'], grant['id'], revision=1, reason='Requested closure')
        assert await disclosure.historical_invoices(db, actors['payer']) == []
    asyncio.run(scenario(run, monkeypatch))


def test_disclosure_never_exposes_drafts_or_grants_minor_financial_access(monkeypatch):
    async def run(c, db, actors, holder):
        await db.invoices.insert_one(invoice(status='draft'))
        terms = {'request_id': 'history-one', 'recipient_id': 'payer', 'source_reference': 'Reviewed record request',
                 'reason': 'Provide the named bill', 'confirmed': True}
        with pytest.raises(HTTPException): await disclosure.grant(db, actors['facility'], 'invoice', terms)
        await db.invoices.update_one({'id': 'invoice'}, {'$set': {'status': 'open'}})
        await db.users.update_one({'id': 'payer'}, {'$set': {'minor_status': 'minor_13_to_17'}})
        with pytest.raises(HTTPException): await disclosure.grant(db, actors['facility'], 'invoice', terms)
    asyncio.run(scenario(run, monkeypatch))


def test_reviewed_legacy_partial_ledger_requires_exact_evidence(monkeypatch):
    async def run(c, db, actors, holder):
        row = invoice(amount_paid=30, amount_remaining=70)
        await db.invoices.insert_one(deepcopy(row))
        review = {'request_id': 'legacy-ledger-1', 'reason': 'Reviewed original bank statement and invoice', 'evidence_reference': 'statement-2026-10', 'confirmed': True,
            'entries': [{'id': 'p1', 'kind': 'external_payment', 'amount_cents': 3000, 'evidence_reference': 'bank-transfer-1', 'related_entry_id': None}]}
        wrong = {**review, 'entries': [{**review['entries'][0], 'amount_cents': 4000}]}
        with pytest.raises(HTTPException): await journal.reconcile_legacy(db, actors['facility'], row, wrong, authorize=AsyncMock())
        assert not (await db.invoices.find_one({'id': row['id']})).get('financial_command')
        await journal.reconcile_legacy(db, actors['facility'], row, review, authorize=AsyncMock())
        saved = await db.invoices.find_one({'id': row['id']}, {'_id': 0})
        assert saved['total'] == 100 and saved['amount_paid'] == 30
        assert saved['financial_ledger']['reconciliation']['original']['amount_paid'] == 30
        assert project_invoice(saved)['remaining_service_amount_cents'] == 7000
        holder['actor'] = actors['facility']
        v = (await c.get('/api/editor-sources/financial_reconciliation', params={'subject_id': 'invoice', 'record_id': 'invoice'})).json()['source_version']
        response = await c.post('/api/editor-commands/financial_reconciliation/reconcile_legacy', json={'request_id': 'new-legacy-command', 'base_version': v, 'context': {'subject_id':'invoice','record_id':'invoice','source_version':'everyday-editor:v1'}, 'data': {'target_id': 'invoice','payload': review}})
        assert response.status_code == 409
    asyncio.run(scenario(run, monkeypatch))


def test_credit_note_allocation_is_exact_once_and_modified_note_holds_collection(monkeypatch):
    async def run(c, db, actors, holder):
        from core.billing_projection import enrich_invoices
        row = invoice()
        await db.invoices.insert_one(deepcopy(row))
        await db.invoices.insert_one(invoice(id='credit', status='credit', total=-20, credit_for_invoice_id='invoice'))
        assert not (await enrich_invoices(db, [row]))[0]['financial_projection']['collectable']
        await journal.record(db, actors['facility'], row, body(kind='credit', amount_cents=2000, credit_note_id='credit'), authorize=AsyncMock())
        saved = await db.invoices.find_one({'id': 'invoice'}, {'_id': 0})
        projection = (await enrich_invoices(db, [saved]))[0]['financial_projection']
        assert projection['collectable'] and projection['remaining_service_amount_cents'] == 8000
        with pytest.raises(HTTPException): await journal.record(db, actors['facility'], saved, body(request_id='second-credit', kind='credit', amount_cents=2000, credit_note_id='credit'), authorize=AsyncMock())
        await db.invoices.update_one({'id':'credit'}, {'$set':{'total':-30}})
        assert not (await enrich_invoices(db, [saved]))[0]['financial_projection']['collectable']
    asyncio.run(scenario(run, monkeypatch))


def test_unknown_processor_attempt_cannot_be_manually_reconciled_as_settled(monkeypatch):
    async def run(c, db, actors, holder):
        row = invoice(stripe_checkout_session_id='cs_unknown', settlement_status='processing')
        await db.invoices.insert_one(deepcopy(row))
        with pytest.raises(HTTPException): await journal.reconcile_legacy(db, actors['facility'], row, {'request_id':'legacy-unknown','confirmed':True,'reason':'Reviewed statement','evidence_reference':'statement','entries':[]}, authorize=AsyncMock())
        assert not (await db.invoices.find_one({'id':'invoice'})).get('financial_ledger')
    asyncio.run(scenario(run, monkeypatch))
