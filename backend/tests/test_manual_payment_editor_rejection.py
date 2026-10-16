"""Known duplicates reject before a command claim; uncertain races stay held."""
import asyncio
from copy import deepcopy

import pytest
from core import financial_journal as journal
from core.editor_commands import COLLECTION
from tests.test_financial_allocation_and_disclosure import body, invoice
from tests.test_trainer_billing_authority import scenario

ENDPOINT = '/api/editor-commands/financial_reconciliation/adjust'


async def command(c, request_id, **changes):
    source = await c.get('/api/editor-sources/financial_reconciliation', params={'subject_id': 'invoice', 'record_id': 'invoice'})
    assert source.status_code == 200
    return {'request_id': request_id, 'base_version': source.json()['source_version'],
            'context': {'subject_id': 'invoice', 'record_id': 'invoice', 'source_version': 'everyday-editor:v1'},
            'data': {'target_id': 'invoice', 'payload': body(**changes)}}


@pytest.mark.parametrize('existing_kind', ['external_payment', 'processor_payment'])
def test_known_payment_reference_rejects_without_claim_then_corrected_payment_succeeds(monkeypatch, existing_kind):
    async def run(c, db, actors, holder):
        await db.invoices.insert_one(invoice(total=695)); holder['actor'] = actors['facility']
        first = await command(c, 'first-payment-001', amount_cents=10000)
        assert (await c.post(ENDPOINT, json=first)).json()['state'] == 'completed'
        if existing_kind == 'processor_payment':
            # This fixture exercises the same uniqueness rule against processor evidence.
            await db.invoices.update_one({'id': 'invoice'}, {'$set': {'financial_ledger.entries.0.kind': existing_kind}})
        before = await db.invoices.find_one({'id': 'invoice'}, {'_id': 0})
        duplicate = await command(c, 'duplicate-payment-002', amount_cents=10000)
        for _ in range(2):
            response = await c.post(ENDPOINT, json=duplicate)
            assert response.status_code == 409
            assert response.json()['detail']['code'] == 'editor_command_rejected'
            assert response.json()['detail']['message'] == 'Payment evidence must identify one unique payment.'
        assert await db[COLLECTION].count_documents({'request_id': duplicate['request_id']}) == 0
        assert await db.invoices.find_one({'id': 'invoice'}, {'_id': 0}) == before
        assert await db.invoice_financial_commands.count_documents({}) == 1
        # Completed same-operation replay precedes all new-effect validation.
        assert (await c.post(ENDPOINT, json=first)).json()['state'] == 'completed'
        corrected = await command(c, 'corrected-payment-003', amount_cents=5000, evidence_reference='different-check-002')
        assert (await c.post(ENDPOINT, json=corrected)).json()['state'] == 'completed'
        assert (await c.post(ENDPOINT, json=corrected)).json()['state'] == 'completed'
        changed = deepcopy(corrected); changed['data']['payload']['amount_cents'] = 6000
        assert (await c.post(ENDPOINT, json=changed)).json()['detail']['code'] == 'editor_command_mismatch'
        saved = await db.invoices.find_one({'id': 'invoice'}, {'_id': 0})
        assert len(saved['financial_ledger']['entries']) == 2
        assert journal.position(saved)['remaining_service_cents'] == 54500
    asyncio.run(scenario(run, monkeypatch))


def test_concurrent_distinct_requests_same_evidence_cannot_double_allocate_or_clear_uncertainty(monkeypatch):
    async def run(c, db, actors, holder):
        await db.invoices.insert_one(invoice(total=695)); holder['actor'] = actors['facility']
        first = await command(c, 'race-payment-one', amount_cents=10000)
        second = deepcopy(first); second['request_id'] = 'race-payment-two'
        original = journal.commands.claim
        both_at_claim = asyncio.Event(); arrived = 0
        async def synchronized_claim(*args, **kwargs):
            nonlocal arrived
            arrived += 1
            if arrived == 2: both_at_claim.set()
            await asyncio.wait_for(both_at_claim.wait(), timeout=5)
            return await original(*args, **kwargs)
        monkeypatch.setattr(journal.commands, 'claim', synchronized_claim)
        replies = await asyncio.gather(c.post(ENDPOINT, json=first), c.post(ENDPOINT, json=second))
        assert sorted(r.status_code for r in replies) == [200, 409]
        winner, loser = (first, second) if replies[0].status_code == 200 else (second, first)
        saved = await db.invoices.find_one({'id': 'invoice'}, {'_id': 0})
        assert len(saved['financial_ledger']['entries']) == 1
        assert journal.position(saved)['remaining_service_cents'] == 59500
        assert (await db[COLLECTION].find_one({'request_id': winner['request_id']}))['state'] == 'completed'
        assert (await db[COLLECTION].find_one({'request_id': loser['request_id']}))['state'] == 'pending'
        for _ in range(2):
            assert (await c.get(ENDPOINT + '/' + loser['request_id'])).json()['state'] == 'pending'
            assert (await c.post(ENDPOINT, json=loser)).json()['state'] == 'pending'
            assert (await c.post(ENDPOINT, json=winner)).json()['state'] == 'completed'
        assert await db.invoices.find_one({'id': 'invoice'}, {'_id': 0}) == saved
        assert await db.invoice_financial_commands.count_documents({}) == 1
    asyncio.run(scenario(run, monkeypatch))
