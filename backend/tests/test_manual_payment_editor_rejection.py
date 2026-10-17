"""Only an exact, acknowledged no-effect race may release a new editor claim."""
import asyncio
from copy import deepcopy

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.results import UpdateResult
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


def test_concurrent_distinct_requests_save_one_allocation_and_exact_loser_rejection(monkeypatch):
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
        assert [r.status_code for r in replies] == [200, 200]
        assert sorted(r.json()['state'] for r in replies) == ['completed', 'rejected']
        winner, loser = (first, second) if replies[0].json()['state'] == 'completed' else (second, first)
        saved = await db.invoices.find_one({'id': 'invoice'}, {'_id': 0})
        assert len(saved['financial_ledger']['entries']) == 1
        assert journal.position(saved)['remaining_service_cents'] == 59500
        assert (await db[COLLECTION].find_one({'request_id': winner['request_id']}))['state'] == 'completed'
        rejected = await db[COLLECTION].find_one({'request_id': loser['request_id']})
        assert rejected['state'] == 'rejected'
        assert rejected['no_effect_proof']['matched_count'] == 0
        assert rejected['no_effect_proof']['request_id'] == loser['request_id']
        assert rejected['no_effect_proof']['actor_id'] == actors['facility']['id']
        assert rejected['no_effect_proof']['invoice_id'] == 'invoice'
        assert rejected['no_effect_proof']['barn_id'] == 'barn'
        for _ in range(2):
            for reply in [await c.get(ENDPOINT + '/' + loser['request_id']), await c.post(ENDPOINT, json=loser)]:
                assert reply.json()['state'] == 'rejected'
                assert reply.json()['request_id'] == loser['request_id']
                assert reply.json()['rejection_code'] == 'invoice_claim_not_acquired'
                assert reply.json()['requires_source_review'] is True
                assert 'no_effect_proof' not in reply.json()
            assert (await c.post(ENDPOINT, json=winner)).json()['state'] == 'completed'
        mismatch = deepcopy(loser); mismatch['data']['payload']['amount_cents'] += 1
        assert (await c.post(ENDPOINT, json=mismatch)).json()['detail']['code'] == 'editor_command_mismatch'
        holder['actor'] = actors['payer']
        assert (await c.get(ENDPOINT + '/' + loser['request_id'])).status_code == 404
        holder['actor'] = {**actors['facility'], 'role': 'groom'}
        revoked = await c.get(ENDPOINT + '/' + loser['request_id'])
        assert revoked.status_code == 409
        assert revoked.json()['detail'] == {'code': 'finance_editor_context_invalid', 'message': 'Your current role changed; reopen this editor.'}
        holder['actor'] = actors['facility']
        stale = deepcopy(loser); stale['request_id'] = 'new-command-with-stale-review'
        assert (await c.post(ENDPOINT, json=stale)).json()['detail']['code'] == 'editor_command_rejected'
        assert await db[COLLECTION].count_documents({'request_id': stale['request_id']}) == 0
        assert await db.invoices.find_one({'id': 'invoice'}, {'_id': 0}) == saved
        assert await db.invoice_financial_commands.count_documents({}) == 1
    asyncio.run(scenario(run, monkeypatch))


def is_invoice_claim(collection, update):
    return collection.name == 'invoices' and (update.get('$set', {}).get('financial_command') or {}).get('kind') == 'allocation'


@pytest.mark.parametrize('write_completed', [False, True])
def test_rejection_acknowledgement_loss_requires_exact_saved_receipt(monkeypatch, write_completed):
    async def run(c, db, actors, holder):
        await db.invoices.insert_one(invoice(total=695)); holder['actor'] = actors['facility']
        request = await command(c, 'rejected-receipt-loss', amount_cents=10000)
        original = AsyncIOMotorCollection.update_one
        async def interrupted(collection, query, update, *args, **kwargs):
            if is_invoice_claim(collection, update):
                return UpdateResult({'n': 0, 'nModified': 0, 'ok': 1}, True)
            if collection.name == COLLECTION and update.get('$set', {}).get('state') == 'rejected':
                if write_completed:
                    await original(collection, query, update, *args, **kwargs)
                raise RuntimeError('Lost rejection acknowledgement')
            return await original(collection, query, update, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, 'update_one', interrupted)
        with pytest.raises(RuntimeError, match='Lost rejection acknowledgement'):
            await c.post(ENDPOINT, json=request)
        monkeypatch.setattr(AsyncIOMotorCollection, 'update_one', original)
        expected = 'rejected' if write_completed else 'pending'
        before = await db[COLLECTION].find_one({'request_id': request['request_id']})
        for _ in range(2):
            assert (await c.get(ENDPOINT + '/' + request['request_id'])).json()['state'] == expected
            assert (await c.post(ENDPOINT, json=request)).json()['state'] == expected
        assert await db[COLLECTION].find_one({'request_id': request['request_id']}) == before
        assert 'financial_ledger' not in await db.invoices.find_one({'id': 'invoice'})
        assert await db.invoice_financial_commands.count_documents({}) == 0
    asyncio.run(scenario(run, monkeypatch))


@pytest.mark.parametrize('failure_kind', ['generic_409', 'wrong_proof', 'unacknowledged', 'transport_after_claim', 'receipt_insert_failure'])
def test_unproven_failure_and_historical_pending_never_become_rejected(monkeypatch, failure_kind):
    async def run(c, db, actors, holder):
        await db.invoices.insert_one(invoice(total=695)); holder['actor'] = actors['facility']
        request = await command(c, 'unproven-pending-001', amount_cents=10000)
        original_claim = journal.commands.claim
        original_update = AsyncIOMotorCollection.update_one
        original_insert = AsyncIOMotorCollection.insert_one
        async def failure(*args, **kwargs):
            if failure_kind == 'wrong_proof':
                raise journal.commands.InvoiceClaimNotAcquired({'invoice_id': 'invoice', 'barn_id': 'barn',
                    'actor_id': 'different-actor', 'kind': 'allocation', 'request_id': request['request_id'],
                    'matched_count': 0, 'claim_id': 'synthetic-proof'})
            raise HTTPException(409, 'An unknown domain rejection must remain held')
        async def interrupted(collection, query, update, *args, **kwargs):
            if is_invoice_claim(collection, update):
                if failure_kind == 'unacknowledged': return UpdateResult(None, False)
                await original_update(collection, query, update, *args, **kwargs)
                raise RuntimeError('Claim acknowledgement lost after write')
            return await original_update(collection, query, update, *args, **kwargs)
        async def interrupted_insert(collection, document, *args, **kwargs):
            if collection.name == 'invoice_financial_commands':
                raise RuntimeError('Inner receipt unavailable after acquired claim')
            return await original_insert(collection, document, *args, **kwargs)
        if failure_kind in {'generic_409', 'wrong_proof'}:
            monkeypatch.setattr(journal.commands, 'claim', failure)
            assert (await c.post(ENDPOINT, json=request)).status_code == 409
        elif failure_kind == 'receipt_insert_failure':
            monkeypatch.setattr(AsyncIOMotorCollection, 'insert_one', interrupted_insert)
            with pytest.raises(RuntimeError, match='Inner receipt unavailable'):
                await c.post(ENDPOINT, json=request)
        else:
            monkeypatch.setattr(AsyncIOMotorCollection, 'update_one', interrupted)
            with pytest.raises(Exception): await c.post(ENDPOINT, json=request)
        monkeypatch.setattr(journal.commands, 'claim', original_claim)
        monkeypatch.setattr(AsyncIOMotorCollection, 'update_one', original_update)
        monkeypatch.setattr(AsyncIOMotorCollection, 'insert_one', original_insert)
        before = await db[COLLECTION].find_one({'request_id': request['request_id']})
        assert before['state'] == 'pending' and 'no_effect_proof' not in before
        for _ in range(2):
            assert (await c.get(ENDPOINT + '/' + request['request_id'])).json()['state'] == 'pending'
            assert (await c.post(ENDPOINT, json=request)).json()['state'] == 'pending'
        assert await db[COLLECTION].find_one({'request_id': request['request_id']}) == before
        saved = await db.invoices.find_one({'id': 'invoice'})
        assert 'financial_ledger' not in saved
        assert bool(saved.get('financial_command')) == (failure_kind in {'transport_after_claim', 'receipt_insert_failure'})
    asyncio.run(scenario(run, monkeypatch))


def test_credit_adjustment_zero_match_does_not_use_manual_payment_rejection_protocol(monkeypatch):
    async def run(c, db, actors, holder):
        await db.invoices.insert_one(invoice(total=695)); holder['actor'] = actors['facility']
        request = await command(c, 'credit-race-held', kind='credit', amount_cents=10000, payment_method=None, received_date=None)
        original = AsyncIOMotorCollection.update_one
        async def no_match(collection, query, update, *args, **kwargs):
            if is_invoice_claim(collection, update): return UpdateResult({'n': 0, 'nModified': 0, 'ok': 1}, True)
            return await original(collection, query, update, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, 'update_one', no_match)
        assert (await c.post(ENDPOINT, json=request)).status_code == 409
        row = await db[COLLECTION].find_one({'request_id': request['request_id']})
        assert row['state'] == 'pending' and 'no_effect_proof' not in row
    asyncio.run(scenario(run, monkeypatch))
