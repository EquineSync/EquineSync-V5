"""Invoice evidence reads use the existing issuer authority, with real Mongo joins.

Authentication is a synthetic test dependency. Tenant, adult, role and program
checks are the actual application helpers; no provider or payment route runs.
"""
import asyncio
import copy
import os
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import financial_evidence
from routes.financial_reconciliation import build_router


@pytest.fixture(scope='session')
def app_client():
    # These cases mount their own router and database below. The suite's shared
    # server startup would use a different database and unrelated background jobs.
    # Override only that fixture; all issuer/age/program helpers stay real.
    yield None


async def scenario(check):
    url = os.environ['PAYER_TEST_MONGO_URL']
    assert url in {'mongodb://localhost:27017', 'mongodb://127.0.0.1:28017/?replicaSet=esPayerFix'}
    mongo = AsyncIOMotorClient(url, serverSelectionTimeoutMS=1500)
    db = mongo['es_invoice_evidence_access_' + uuid4().hex]
    actors = {name: {'id': name, 'role': role, 'barn_id': 'barn', 'minor_status': 'adult',
                     'account_status': 'active', 'role_status': 'active'} for name, role in (
        ('manager', 'barn_manager'), ('staff', 'groom'), ('payer', 'horse_owner'),
        ('trainer', 'trainer'), ('other_trainer', 'trainer'), ('minor', 'barn_manager'))}
    actors['minor']['minor_status'] = 'minor_13_to_17'
    actors['foreign'] = {**actors['manager'], 'id': 'foreign', 'barn_id': 'other-barn'}
    await db.users.insert_many(copy.deepcopy(list(actors.values())))
    await db.barns.insert_many([{'id': 'barn', 'status': 'active'}, {'id': 'other-barn', 'status': 'active'}])
    invoice = {'id': 'invoice', 'barn_id': 'barn', 'owner_id': 'payer', 'currency': 'USD',
               'status': 'open', 'total': 25, 'created_by_user_id': 'manager',
               'financial_ledger': {'entries': []}}
    await db.invoices.insert_one(copy.deepcopy(invoice))
    holder = {'actor': actors['manager']}

    async def current_user():
        return copy.deepcopy(holder['actor'])

    async def forbidden_payment(**kwargs):
        raise AssertionError('An evidence read cannot invoke a payment guard/effect')

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current_user, payment_guard=forbidden_payment), prefix='/api')
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            await check(client, db, actors, holder)
    finally:
        await mongo.drop_database(db.name)
        mongo.close()


def test_evidence_read_joins_only_invoice_records_and_minimizes_fields():
    async def run(client, db, actors, holder):
        proof = {'version': financial_evidence.VERSION, 'action': 'external_payment',
                 'operation_id': 'operation', 'invoice_id': 'invoice', 'state': 'completed',
                 'actor': {'id': 'historical-actor', 'role': 'trainer', 'email': 'NEVER_EXPOSE'},
                 'authority': {'barn_id': 'barn', 'owner_id': 'payer', 'secret': 'NEVER_EXPOSE'},
                 'source': {'record_version': 'record-v1', 'reviewed_base_version': 'base-v1'},
                 'links': {'request_id': 'request', 'checkout_session_id': 'cs_bound', 'body': 'NEVER_EXPOSE'},
                 'times': {'source_at': '2026-10-01', 'recorded_at': '2026-10-02'},
                 'amount_cents': 100, 'currency': 'USD', 'payload': 'NEVER_EXPOSE'}
        await db.invoices.update_one({'id': 'invoice'}, {'$set': {'financial_ledger.entries': [
            {'id': 'entry', 'kind': 'external_payment', 'amount_cents': 100,
             'reason': 'NEVER_EXPOSE', 'evidence_reference': 'NEVER_EXPOSE', 'evidence': proof}]}})
        await db.invoice_financial_commands.insert_many([
            {'id': 'bound', 'invoice_id': 'invoice', 'barn_id': 'barn', 'session_id': 'cs_bound',
             'state': 'completed', 'evidence': proof, 'request_body': 'NEVER_EXPOSE'},
            {'id': 'foreign-command', 'invoice_id': 'invoice', 'barn_id': 'other-barn'},
            {'id': 'other-command', 'invoice_id': 'other-invoice', 'barn_id': 'barn'}])
        await db.registered_editor_command_receipts.insert_many([
            {'request_id': 'editor-bound', 'adapter': 'financial_reconciliation', 'barn_id': 'barn',
             'context': {'record_id': 'invoice', 'source_version': 'source-v1', 'notes': 'NEVER_EXPOSE'},
             'execution_actor': {'id': 'historical-actor', 'role': 'trainer', 'password': 'NEVER_EXPOSE'},
             'base_version': 'base-v1', 'request_body': 'NEVER_EXPOSE'},
            {'request_id': 'editor-other-record', 'adapter': 'financial_reconciliation',
             'barn_id': 'barn', 'context': {'record_id': 'other-invoice'}},
            {'request_id': 'editor-other-adapter', 'adapter': 'payroll',
             'barn_id': 'barn', 'context': {'record_id': 'invoice'}}])
        await db.barn_invoice_billing_events.insert_many([
            {'id': 'event-bound', 'object_id': 'cs_bound', 'resource_id': 'invoice',
             'first_delivery': {'event_id': 'event-bound', 'authenticity': 'signature_verified',
                                'source_created': 1790812800, 'raw_sha256': 'a' * 64,
                                'signature': 'NEVER_EXPOSE'}, 'raw_payload': 'NEVER_EXPOSE'},
            {'id': 'event-unbound-session', 'object_id': 'cs_other', 'resource_id': 'invoice'},
            {'id': 'event-other-invoice', 'object_id': 'cs_bound', 'resource_id': 'other-invoice'}])
        await db.audit_log.insert_many([
            {'id': 'audit-bound', 'barn_id': 'barn', 'resource_type': 'invoice', 'resource_id': 'invoice',
             'actor_role': 'trainer', 'metadata': {'request_id': 'request', 'secret': 'NEVER_EXPOSE'}},
            {'id': 'audit-foreign', 'barn_id': 'other-barn', 'resource_type': 'invoice', 'resource_id': 'invoice'}])
        response = await client.get('/api/invoices/invoice/financial-evidence')
        assert response.status_code == 200, response.text
        assert response.headers['cache-control'] == 'private, no-store'
        result = response.json()
        assert [row['id'] for row in result['commands']] == ['bound']
        assert [row['request_id'] for row in result['registered_commands']] == ['editor-bound']
        assert [row['id'] for row in result['provider_events']] == ['event-bound']
        assert [row['id'] for row in result['audit_events']] == ['audit-bound']
        assert result['allocations'][0]['evidence']['actor'] == {'id': 'historical-actor', 'role': 'trainer'}
        assert result['registered_commands'][0]['actor']['role'] == 'trainer'
        assert result['provider_events'][0]['first_delivery']['raw_sha256'] == 'a' * 64
        assert 'NEVER_EXPOSE' not in response.text
        assert not result['limited']
        assert await db.notifications.count_documents({}) == 0
        assert await db.invoice_send_attempts.count_documents({}) == 0
    asyncio.run(scenario(run))


@pytest.mark.parametrize('actor,expected', [('payer', 403), ('staff', 403), ('foreign', 404), ('minor', 403)])
def test_unavailable_reader_never_enters_evidence_projection(monkeypatch, actor, expected):
    async def forbidden_projection(*args):
        raise AssertionError('Unauthorized evidence projection')
    monkeypatch.setattr(financial_evidence, 'project', forbidden_projection)

    async def run(client, db, actors, holder):
        holder['actor'] = actors[actor]
        response = await client.get('/api/invoices/invoice/financial-evidence')
        assert response.status_code == expected, response.text
        assert 'allocations' not in response.json()
    asyncio.run(scenario(run))


def test_trainer_read_is_program_scoped_and_not_inherited_from_barn_management():
    async def run(client, db, actors, holder):
        await db.trainer_billing_programs.insert_one({'id': 'program', 'barn_id': 'barn',
            'trainer_user_id': 'trainer', 'status': 'active', 'version': 1})
        await db.invoices.update_one({'id': 'invoice'}, {'$set': {
            'issuer_kind': 'trainer_program', 'trainer_program_id': 'program'}})
        for actor, expected in [('trainer', 200), ('other_trainer', 404), ('manager', 404)]:
            holder['actor'] = actors[actor]
            response = await client.get('/api/invoices/invoice/financial-evidence')
            assert response.status_code == expected, response.text
        await db.trainer_billing_action_grants.insert_one({'id': 'grant', 'barn_id': 'barn',
            'program_id': 'program', 'grantee_user_id': 'manager', 'status': 'active',
            'actions': ['read_issuer'], 'effective_from': '2020-01-01', 'effective_through': None,
            'program_version': 1, 'grantor_user_id': 'trainer', 'source_reviewed_by': 'trainer',
            'source_reviewed_at': '2026-10-01', 'source_reference': 'Synthetic delegation'})
        assert (await client.get('/api/invoices/invoice/financial-evidence')).status_code == 200
    asyncio.run(scenario(run))


@pytest.mark.parametrize('change,expected', [('role', 409), ('facility', 403), ('invoice', 409)])
def test_read_rechecks_current_authority_and_record_after_joins(monkeypatch, change, expected):
    actual_project = financial_evidence.project

    async def run(client, db, actors, holder):
        async def changed_during_join(store, invoice):
            result = await actual_project(store, invoice)
            if change == 'role':
                await store.users.update_one({'id': 'manager'}, {'$set': {'role': 'groom'}})
            elif change == 'facility':
                await store.barns.update_one({'id': 'barn'}, {'$set': {'status': 'disabled'}})
            else:
                await store.invoices.update_one({'id': 'invoice'}, {'$set': {'owner_id': 'different-payer'}})
            return result
        monkeypatch.setattr(financial_evidence, 'project', changed_during_join)
        response = await client.get('/api/invoices/invoice/financial-evidence')
        assert response.status_code == expected, response.text
        assert 'allocations' not in response.json()
    asyncio.run(scenario(run))


def test_historical_rows_do_not_invent_actor_or_source_versions():
    async def run(client, db, actors, holder):
        await db.invoices.update_one({'id': 'invoice'}, {'$set': {'financial_ledger.entries': [
            {'id': 'historical-entry', 'kind': 'credit', 'amount_cents': 100}]}})
        response = await client.get('/api/invoices/invoice/financial-evidence')
        assert response.status_code == 200, response.text
        old = response.json()['allocations'][0]['evidence']
        assert old == {'available': False, 'missing': ['historical_authority_and_source_context_not_recorded']}
        assert 'manager' not in response.text
    asyncio.run(scenario(run))


def test_pending_evidence_read_preserves_all_persisted_state(monkeypatch):
    from core import invoice_financial_commands

    async def forbidden_recovery(*args, **kwargs):
        raise AssertionError('Evidence inspection must not reconcile a pending command')
    monkeypatch.setattr(invoice_financial_commands, 'finish', forbidden_recovery)

    async def run(client, db, actors, holder):
        await db.invoices.update_one({'id': 'invoice'}, {'$set': {
            'financial_command': {'id': 'pending-command', 'kind': 'checkout'}}})
        await db.invoice_financial_commands.insert_one({'id': 'pending-command',
            'invoice_id': 'invoice', 'barn_id': 'barn', 'state': 'pending',
            'kind': 'checkout', 'session_id': 'cs_pending'})
        await db.registered_editor_command_receipts.insert_one({'request_id': 'pending-editor',
            'adapter': 'financial_reconciliation', 'barn_id': 'barn', 'state': 'pending',
            'context': {'record_id': 'invoice'}})
        await db.invoice_send_attempts.insert_one({'request_id': 'pending-send',
            'invoice_id': 'invoice', 'barn_id': 'barn', 'status': 'processing'})

        async def persisted_state():
            return {name: await db[name].find({}).sort('_id', 1).to_list(length=100)
                    for name in sorted(await db.list_collection_names())}

        before = await persisted_state()
        response = await client.get('/api/invoices/invoice/financial-evidence')
        assert response.status_code == 200, response.text
        assert response.json()['commands'][0]['state'] == 'pending'
        assert response.json()['registered_commands'][0]['state'] == 'pending'
        assert response.json()['sends'][0]['status'] == 'processing'
        assert await persisted_state() == before
    asyncio.run(scenario(run))


def test_an_action_withdrawn_before_it_arrived_is_not_invoice_evidence():
    """Nothing reached the invoice, and the closed receipt's invoice id is only what the page sent."""
    async def run(client, db, actors, holder):
        await db.registered_editor_command_receipts.insert_many([
            {'request_id': name, 'adapter': 'financial_reconciliation', 'barn_id': 'barn', 'state': state,
             'context': {'record_id': 'invoice'}}
            for name, state in (('kept', 'completed'), ('never-sent', 'withdrawn'))])
        response = await client.get('/api/invoices/invoice/financial-evidence')
        assert response.status_code == 200, response.text
        assert [row['request_id'] for row in response.json()['registered_commands']] == ['kept']
    asyncio.run(scenario(run))


@pytest.mark.parametrize('change,expected', [('revocation', 404), ('program_version', 409)])
def test_delegated_read_rechecks_grant_after_projection(monkeypatch, change, expected):
    actual_project = financial_evidence.project

    async def run(client, db, actors, holder):
        await db.trainer_billing_programs.insert_one({'id': 'program', 'barn_id': 'barn',
            'trainer_user_id': 'trainer', 'status': 'active', 'version': 1})
        await db.invoices.update_one({'id': 'invoice'}, {'$set': {
            'issuer_kind': 'trainer_program', 'trainer_program_id': 'program'}})
        await db.trainer_billing_action_grants.insert_one({'id': 'grant', 'barn_id': 'barn',
            'program_id': 'program', 'grantee_user_id': 'manager', 'status': 'active',
            'actions': ['read_issuer'], 'effective_from': '2020-01-01', 'effective_through': None,
            'program_version': 1, 'grantor_user_id': 'trainer', 'source_reviewed_by': 'trainer',
            'source_reviewed_at': '2026-10-01', 'source_reference': 'Synthetic delegation'})

        async def changed_during_join(store, invoice):
            result = await actual_project(store, invoice)
            if change == 'revocation':
                await store.trainer_billing_action_grants.update_one({'id': 'grant'},
                    {'$set': {'status': 'revoked'}})
            else:
                await store.trainer_billing_programs.update_one({'id': 'program'},
                    {'$set': {'version': 2}})
            return result
        monkeypatch.setattr(financial_evidence, 'project', changed_during_join)
        response = await client.get('/api/invoices/invoice/financial-evidence')
        assert response.status_code == expected, response.text
        assert 'allocations' not in response.json()
    asyncio.run(scenario(run))
