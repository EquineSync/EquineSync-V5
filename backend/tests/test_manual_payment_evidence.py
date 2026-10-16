"""Real loopback routes/ledger; manual records never invoke a payment provider."""
import asyncio
import hashlib
import json
from datetime import datetime
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from core import financial_journal as journal
from tests.test_financial_allocation_and_disclosure import invoice, body
from tests.test_trainer_billing_authority import scenario


def test_manual_payment_metadata_replay_and_changed_evidence(monkeypatch):
    async def run(c, db, actors, holder):
        row = invoice(total=695)
        await db.invoices.insert_one(deepcopy(row))
        holder['actor'] = actors['facility']
        command = body(amount_cents=10000)
        url = '/api/invoices/invoice/financial-adjustments'
        assert (await c.post(url, json=command)).status_code == 200
        saved = await db.invoices.find_one({'id': 'invoice'}, {'_id': 0})
        entry = saved['financial_ledger']['entries'][0]
        assert (entry['payment_method'], entry['received_date'], entry['recorded_by']) == ('check', '2026-10-12', 'facility')
        assert datetime.fromisoformat(entry['recorded_at']).tzinfo is not None and entry['recorded_at'] != entry['received_date']
        assert entry['payment_basis'] == 'issuer_reviewed_external_evidence'
        assert journal.position(saved)['remaining_service_cents'] == 59500
        assert not saved.get('settlement_status') and not saved.get('stripe_payment_intent_id')
        assert (await c.post(url, json=command)).status_code == 200
        for changed in [{'payment_method': 'cash'}, {'received_date': '2026-10-11'}]:
            assert (await c.post(url, json={**command, **changed})).status_code == 409
        duplicate = await c.post(url, json={**command, 'request_id': 'different-request-id'})
        assert duplicate.status_code == 409
        assert len((await db.invoices.find_one({'id': 'invoice'}))['financial_ledger']['entries']) == 1
        read = await c.get('/api/invoices/invoice/financial-ledger')
        assert read.status_code == 200 and read.json()['entries'][0]['received_date'] == '2026-10-12'
        holder['actor'] = actors['payer']
        assert (await c.get('/api/invoices/invoice/financial-ledger')).status_code == 403
        assert (await c.post(url, json={**command, 'request_id': 'unrelated-request'})).status_code == 403
    asyncio.run(scenario(run, monkeypatch))


@pytest.mark.parametrize('changes', [
    {'payment_method': None, 'received_date': None}, {'payment_method': None},
    {'received_date': None}, {'payment_method': 'provider_confirmed'},
    {'received_date': '2026-02-30'}, {'received_date': '2026-1-2'},
    {'evidence_level': 'settled'},
])
def test_invalid_or_unreviewed_metadata_has_no_allocation(monkeypatch, changes):
    async def run(c, db, actors, holder):
        await db.invoices.insert_one(invoice())
        holder['actor'] = actors['facility']
        result = await c.post('/api/invoices/invoice/financial-adjustments', json=body(**changes))
        assert result.status_code == 422, result.text
        saved = await db.invoices.find_one({'id': 'invoice'})
        assert not saved.get('financial_ledger') and not saved.get('financial_command') and saved['status'] == 'open'
        assert await db.invoice_financial_commands.count_documents({}) == 0
    asyncio.run(scenario(run, monkeypatch))


def test_metadata_free_completed_receipt_keeps_prechange_hash(monkeypatch):
    async def run(c, db, actors, holder):
        command = body()
        del command['payment_method']; del command['received_date']
        row = invoice()
        ledger = journal.initialize(row)
        # This is the deployed pre-change v1 receipt representation, intentionally lacking new fields.
        key = hashlib.sha256(b'barn:invoice:facility:allocation-one').hexdigest()
        fingerprint = hashlib.sha256(json.dumps({'kind': 'external_payment', 'amount_cents': 3000, 'reason': 'Reviewed bank receipt', 'evidence_reference': 'external-bank-receipt-1', 'related_entry_id': None, 'credit_note_id': None}, sort_keys=True).encode()).hexdigest()
        ledger['entries'] = [{'id': key, 'request_id': command['request_id'], 'kind': 'external_payment', 'amount_cents': 3000, 'currency': 'USD', 'reason': command['reason'], 'evidence_reference': command['evidence_reference'], 'related_entry_id': None, 'payload_hash': fingerprint, 'recorded_by': 'facility', 'recorded_at': '2026-10-01T12:00:00+00:00', 'payment_basis': 'issuer_reviewed_external_evidence'}]
        row['financial_ledger'] = ledger
        await db.invoices.insert_one(deepcopy(row)); holder['actor'] = actors['facility']
        assert (await c.post('/api/invoices/invoice/financial-adjustments', json=command)).status_code == 200
        saved = await db.invoices.find_one({'id': 'invoice'}, {'_id': 0})
        assert saved == row  # No invented method/date or replacement fingerprint.
        assert (await c.post('/api/invoices/invoice/financial-adjustments', json=body())).status_code == 409
        assert journal.position(saved)['remaining_service_cents'] == 7000
    asyncio.run(scenario(run, monkeypatch))


def test_bodyless_pay_refuses_new_effect_and_draft_review_cannot_allocate(monkeypatch):
    async def run(c, db, actors, holder):
        await db.invoices.insert_one(invoice()); holder['actor'] = actors['facility']
        result = await c.post('/api/invoices/invoice/pay')
        assert result.status_code == 409 and 'payment review' in result.json()['detail']
        saved = await db.invoices.find_one({'id': 'invoice'})
        assert saved['status'] == 'open' and not saved.get('paid_at') and not saved.get('financial_command')
        await db.invoices.update_one({'id': 'invoice'}, {'$set': {'status': 'draft'}})
        assert (await c.post('/api/invoices/invoice/financial-adjustments', json=body())).status_code == 409
        assert not (await db.invoices.find_one({'id': 'invoice'})).get('financial_ledger')
    asyncio.run(scenario(run, monkeypatch))


def test_private_recovery_accepts_unfinished_input_but_not_confirmation():
    from fastapi import HTTPException
    from core.recovery_finance import validate_payload
    payload = {'form': {'kind': 'external_payment', 'payment_method': 'check', 'received_date': '2026-', 'amount_cents': '10.'}, 'baseVersion': 'retained-source'}
    before = deepcopy(payload)
    validate_payload('financial_reconciliation', payload)
    assert payload == before  # Recovery preserves incomplete input without treating it as a payment.
    with pytest.raises(HTTPException):
        validate_payload('financial_reconciliation', {**payload, 'form': {**payload['form'], 'confirmed': True}})


def test_registered_editor_command_recovers_post_effect_receipt_failure_without_repeating_payment(monkeypatch):
    async def run(c, db, actors, holder):
        from core.editor_commands import COLLECTION
        await db.invoices.insert_one(invoice(total=695)); holder['actor'] = actors['facility']
        source = await c.get('/api/editor-sources/financial_reconciliation', params={'subject_id': 'invoice', 'record_id': 'invoice'})
        assert source.status_code == 200
        command = {'request_id': 'ui-manual-payment-001', 'base_version': source.json()['source_version'],
                   'context': {'subject_id': 'invoice', 'record_id': 'invoice', 'source_version': 'everyday-editor:v1'},
                   'data': {'target_id': 'invoice', 'payload': body(amount_cents=10000)}}
        original_finish = journal.commands.finish
        fail_once = True
        async def interrupted_finish(*args, **kwargs):
            nonlocal fail_once
            if fail_once:
                fail_once = False
                raise RuntimeError('Synthetic receipt failure after durable allocation')
            return await original_finish(*args, **kwargs)
        monkeypatch.setattr(journal.commands, 'finish', interrupted_finish)
        endpoint = '/api/editor-commands/financial_reconciliation/adjust'
        with pytest.raises(RuntimeError, match='Synthetic receipt failure'):
            await c.post(endpoint, json=command)
        after = await db.invoices.find_one({'id': 'invoice'}, {'_id': 0})
        assert len(after['financial_ledger']['entries']) == 1 and after['financial_command']
        assert (await db[COLLECTION].find_one({'request_id': command['request_id']}))['state'] == 'pending'
        receipt = await c.get(endpoint + '/' + command['request_id'])
        assert receipt.status_code == 200 and receipt.json()['state'] == 'completed'
        replay = await c.post(endpoint, json=command)
        assert replay.status_code == 200 and replay.json()['state'] == 'completed'
        changed = deepcopy(command); changed['data']['payload']['received_date'] = '2026-10-11'
        assert (await c.post(endpoint, json=changed)).status_code == 409
        saved = await db.invoices.find_one({'id': 'invoice'}, {'_id': 0})
        assert not saved.get('financial_command') and len(saved['financial_ledger']['entries']) == 1
        entry = saved['financial_ledger']['entries'][0]
        assert entry['payment_method'] == 'check' and entry['received_date'] == '2026-10-12'
        assert journal.position(saved)['remaining_service_cents'] == 59500
    asyncio.run(scenario(run, monkeypatch))


@pytest.mark.parametrize('changes', [{'payment_method': None, 'received_date': None}, {'received_date': '2026-02-30'}])
def test_editor_preflight_rejects_missing_or_invalid_payment_evidence_before_claim(monkeypatch, changes):
    async def run(c, db, actors, holder):
        from core.editor_commands import COLLECTION
        await db.invoices.insert_one(invoice()); holder['actor'] = actors['facility']
        source = (await c.get('/api/editor-sources/financial_reconciliation', params={'subject_id': 'invoice', 'record_id': 'invoice'})).json()
        command = {'request_id': 'invalid-ui-evidence', 'base_version': source['source_version'],
                   'context': {'subject_id': 'invoice', 'record_id': 'invoice', 'source_version': 'everyday-editor:v1'},
                   'data': {'target_id': 'invoice', 'payload': body(**changes)}}
        result = await c.post('/api/editor-commands/financial_reconciliation/adjust', json=command)
        assert result.status_code == 422 and result.json()['detail']['code'] == 'editor_command_rejected'
        assert await db[COLLECTION].count_documents({}) == 0
        assert not (await db.invoices.find_one({'id': 'invoice'})).get('financial_ledger')
    asyncio.run(scenario(run, monkeypatch))
