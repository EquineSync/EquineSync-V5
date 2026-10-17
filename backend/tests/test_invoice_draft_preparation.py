"""BA-P11 draft-only grant: real scoped routes/Mongo, synthetic auth, no providers."""
import asyncio
import json
import os
from uuid import uuid4
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection
from core.helpers import clean, new_id
from core import billing_responsibility as br
from routes.billing import build_router as billing_router
from routes.barn_grants import build_router as grants_router
from routes.input_recovery import build_router as recovery_router
from tests.test_input_recovery import encrypted


async def scenario(test, monkeypatch):
    url = os.environ['PAYER_TEST_MONGO_URL']
    # Only the configured CI service and isolated local audit replica are permitted.
    assert url in {
        'mongodb://localhost:27017',
        'mongodb://127.0.0.1:28017/?replicaSet=esPayerFix',
    }, 'Draft preparation tests require an explicitly allowed loopback MongoDB'
    client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=1500)
    db = client['es_draft_preparation_' + uuid4().hex]
    actors = {n: {'id': n, 'role': role, 'barn_id': 'barn', 'minor_status': 'adult', 'full_name': n}
              for n, role in [('manager', 'barn_manager'), ('second', 'barn_owner'), ('staff', 'groom'),
                              ('otherstaff', 'working_student'), ('payer', 'horse_owner'), ('rider', 'rider')]}
    await db.users.insert_many(list(actors.values()))
    await db.barns.insert_one({'id': 'barn', 'name': 'Synthetic facility', 'timezone': 'America/New_York'})
    await db.horses.insert_one({'id': 'horse', 'name': 'Synthetic Horse', 'barn_id': 'barn', 'owner_id': 'payer'})
    holder = {'actor': actors['manager']}
    async def current(): return dict(holder['actor'])
    app = FastAPI()
    app.include_router(billing_router(db=db, get_current_user=current, list_collection=None, clean=clean, new_id=new_id), prefix='/api')
    app.include_router(grants_router(db=db, get_current_user=current), prefix='/api')
    app.include_router(recovery_router(db=db, get_current_user=current), prefix='/api')
    monkeypatch.setattr('routes.billing.audit.record', AsyncMock())
    monkeypatch.setattr('routes.billing.mailer_send', AsyncMock(side_effect=AssertionError('No mail provider')))
    monkeypatch.setattr('routes.billing.stripe_client', lambda *_: (_ for _ in ()).throw(AssertionError('No payment provider')))
    from core.input_recovery import b64
    monkeypatch.setenv('INPUT_RECOVERY_ENABLED', 'true')
    monkeypatch.setenv('INPUT_RECOVERY_ACTIVE_KEY_ID', 'synthetic')
    monkeypatch.setenv('INPUT_RECOVERY_KEYRING_JSON', json.dumps({'synthetic': b64(bytes(range(32)))}))
    monkeypatch.setenv('INPUT_RECOVERY_RETENTION_POLICY_ID', 'test-only-not-production-authority')
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as c:
            await test(c, db, actors, holder)
    finally:
        await client.drop_database(db.name)
        client.close()


def payload(**changes):
    return {'request_id': 'draft-request-0001', 'status': 'draft', 'owner_id': 'payer', 'horse_id': 'horse',
            'issue_date': '2026-10-17', 'due_date': '2026-11-02',
            'items': [{'description': 'Synthetic board', 'quantity': 1, 'unit_amount': 25}], **changes}


async def grant(c, actors, holder, target='staff'):
    holder['actor'] = actors['manager']
    result = await c.post('/api/barn-grants/invoice-draft-preparation', json={'trainer_user_id': target})
    assert result.status_code == 201, result.text
    holder['actor'] = actors[target]
    return result.json()


def test_current_grant_saves_only_draft_with_minimum_choices_and_own_receipt(monkeypatch):
    async def run(c, db, actors, holder):
        holder['actor'] = actors['staff']
        assert (await c.post('/api/invoices', json=payload())).status_code == 403
        assert not (await br.capabilities(db, actors['staff'])).get('draft_invoices')
        await grant(c, actors, holder)
        cap = await br.capabilities(db, actors['staff'])
        assert cap['draft_invoices'] and not cap['manage_invoices']
        choices = await c.get('/api/billing/drafts/options')
        assert choices.status_code == 200, choices.text
        assert choices.headers['cache-control'] == 'no-store, private'
        assert choices.json()['horses'] == [{'id': 'horse', 'name': 'Synthetic Horse', 'owner_id': 'payer'}]
        assert choices.json()['payers'] == [{'id': 'payer', 'full_name': 'payer', 'role': 'horse_owner'}]
        made = await c.post('/api/invoices', json=payload())
        assert made.status_code == 200, made.text
        row = made.json(); assert row['status'] == 'draft' and row['total'] == 25
        assert (await c.post('/api/invoices', json=payload())).json() == row
        receipt = await c.get('/api/invoices/create-receipts/draft-request-0001')
        assert receipt.json()['state'] == 'complete' and receipt.json()['invoice'] == row
        assert receipt.headers['cache-control'] == 'no-store, private'
        own = await c.get('/api/billing/drafts')
        assert len(own.json()) == 1 and own.json()[0]['owner_name'] == 'payer'
        assert not {'financial_ledger', 'last_delivery', 'attachments', 'barn_id'} & row.keys()
        assert await db.invoices.count_documents({}) == await db.invoice_create_receipts.count_documents({}) == 1
        assert await db.notifications.count_documents({}) == await db.invoice_send_attempts.count_documents({}) == 0
    asyncio.run(scenario(run, monkeypatch))


@pytest.mark.parametrize('route,body', [
    ('/api/invoices', payload(status='open')), ('/api/invoices', payload(status='paid')), ('/api/invoices', payload(status='overdue')),
    ('/api/invoices/quick-items', {'description': 'Not permitted', 'unit_amount': 10}),
    ('/api/barn-grants/invoice-authority', {'trainer_user_id': 'otherstaff'}),
    ('/api/barn-grants/invoice-draft-preparation', {'trainer_user_id': 'otherstaff'}),
])
def test_draft_grant_does_not_grant_other_finance_actions(monkeypatch, route, body):
    async def run(c, db, actors, holder):
        await grant(c, actors, holder)
        result = await c.post(route, json=body)
        assert result.status_code == 403, result.text
        assert await db.invoices.count_documents({}) == await db.invoice_create_receipts.count_documents({}) == 0
        assert await db.barn_privilege_grants.count_documents({}) == 1
    asyncio.run(scenario(run, monkeypatch))


def test_send_financial_read_and_attachments_remain_denied(monkeypatch):
    async def run(c, db, actors, holder):
        await grant(c, actors, holder)
        row = (await c.post('/api/invoices', json=payload())).json()
        for path in ['/api/invoices', '/api/invoices/payers', '/api/invoices/quick-items', '/api/billing/aging-basis']:
            assert (await c.get(path)).status_code == 403
        for suffix, body in [('send', {'request_id': 'denied-send'}), ('pay', {}), ('void', {'reason': 'Denied'})]:
            response = await c.post(f"/api/invoices/{row['id']}/{suffix}", json=body)
            assert response.status_code == 403, response.text
        attach = payload(request_id='attachment-request', attachment_refs=[{'private_draft_id': 'draft', 'private_attachment_id': 'file'}])
        assert (await c.post('/api/invoices', json=attach)).status_code == 403
        assert (await db.invoices.find_one({'id': row['id']}))['status'] == 'draft'
        assert await db.notifications.count_documents({}) == await db.invoice_send_attempts.count_documents({}) == 0
    asyncio.run(scenario(run, monkeypatch))


@pytest.mark.parametrize('change', ['revoked', 'minor', 'disabled', 'role', 'barn', 'facility_disabled'])
def test_current_authority_change_blocks_replay_read_and_recovery(monkeypatch, change):
    async def run(c, db, actors, holder):
        g = await grant(c, actors, holder)
        assert (await c.post('/api/invoices', json=payload())).status_code == 200
        opened = await c.post('/api/recovery-drafts/open', json={'adapter': 'invoice_composer'})
        assert opened.status_code == 200, opened.text
        private = opened.json(); body = encrypted(private, {'form': {'notes': 'Private raw input'}, 'open': True, 'lines': [], 'pendingCreate': None})
        assert (await c.put('/api/recovery-drafts/'+private['draft_id'], json=body)).status_code == 200
        if change == 'revoked':
            holder['actor'] = actors['manager']
            assert (await c.post('/api/barn-grants/'+g['id']+'/revoke')).status_code == 200
            holder['actor'] = actors['staff']
        elif change == 'facility_disabled': await db.barns.update_one({'id': 'barn'}, {'$set': {'status': 'disabled'}})
        else: await db.users.update_one({'id': 'staff'}, {'$set': {'minor': {'minor_status': 'minor_13_to_17'}, 'disabled': {'disabled': True}, 'role': {'role': 'rider'}, 'barn': {'barn_id': 'foreign'}}[change]})
        # Synthetic dependency deliberately retains the stale prior identity.
        for path in ['/api/invoices/create-receipts/draft-request-0001', '/api/billing/drafts/options', '/api/billing/drafts', '/api/recovery-drafts/'+private['draft_id']]:
            assert (await c.get(path)).status_code == 403, path
        assert (await c.post('/api/invoices', json=payload())).status_code == 403
        assert await db.invoices.count_documents({}) == 1
    asyncio.run(scenario(run, monkeypatch))


def test_private_composer_only_and_no_attachment_custody(monkeypatch):
    async def run(c, db, actors, holder):
        await grant(c, actors, holder)
        opened = (await c.post('/api/recovery-drafts/open', json={'adapter': 'invoice_composer'})).json()
        assert (await c.get('/api/recovery-drafts/'+opened['draft_id']+'/attachments')).status_code == 403
        for adapter in ['invoice_send_attempts', 'invoice_quick_catalog', 'invoice_send_date']:
            result = await c.post('/api/recovery-drafts/open', json={'adapter': adapter})
            assert result.status_code in {403, 422}, result.text
        assert await db.private_recovery_attachments.count_documents({}) == 0
        assert (await c.post('/api/recovery-drafts/open', json={'adapter': 'invoice_composer', 'record_id': 'foreign'})).status_code == 403
    asyncio.run(scenario(run, monkeypatch))


def test_other_authors_foreign_barn_and_issued_receipts_are_not_released(monkeypatch):
    async def run(c, db, actors, holder):
        await grant(c, actors, holder); made = (await c.post('/api/invoices', json=payload())).json()
        await grant(c, actors, holder, 'otherstaff')
        assert (await c.get('/api/billing/drafts')).json() == []
        assert (await c.get('/api/invoices/create-receipts/draft-request-0001')).status_code == 404
        holder['actor'] = {**actors['staff'], 'barn_id': 'foreign'}
        assert (await c.get('/api/billing/drafts')).status_code == 403
        holder['actor'] = actors['staff']
        await db.invoices.update_one({'id': made['id']}, {'$set': {'status': 'open', 'financial_ledger': [{'sensitive': True}]}})
        assert (await c.get('/api/billing/drafts')).json() == []
        assert (await c.get('/api/invoices/create-receipts/draft-request-0001')).status_code == 404
        assert (await c.post('/api/invoices', json=payload())).status_code == 404
        assert await db.invoices.count_documents({}) == 1
    asyncio.run(scenario(run, monkeypatch))


def test_concurrent_same_request_one_draft_and_changed_body_held(monkeypatch):
    async def run(c, db, actors, holder):
        await grant(c, actors, holder)
        responses = await asyncio.gather(*[c.post('/api/invoices', json=payload()) for _ in range(5)])
        assert all(r.status_code in {200, 409} for r in responses), [r.text for r in responses]
        assert any(r.status_code == 200 for r in responses)
        assert await db.invoices.count_documents({}) == await db.invoice_create_receipts.count_documents({}) == 1
        changed = await c.post('/api/invoices', json=payload(notes='Changed'))
        assert changed.status_code == 409
        assert (await c.get('/api/invoices/create-receipts/draft-request-0001')).json()['state'] == 'complete'
    asyncio.run(scenario(run, monkeypatch))


def test_current_payer_and_horse_rechecked_before_insert(monkeypatch):
    async def run(c, db, actors, holder):
        await grant(c, actors, holder)
        import routes.billing as billing
        original = billing.next_invoice_number
        async def change(db_arg, barn):
            value = await original(db_arg, barn)
            await db.horses.update_one({'id': 'horse'}, {'$set': {'owner_id': 'rider'}})
            return value
        monkeypatch.setattr(billing, 'next_invoice_number', change)
        result = await c.post('/api/invoices', json=payload())
        assert result.status_code == 409, result.text
        assert await db.invoices.count_documents({}) == 0
        assert (await c.get('/api/invoices/create-receipts/draft-request-0001')).json()['state'] == 'pending'
    asyncio.run(scenario(run, monkeypatch))


def test_registered_management_grant_has_safe_exact_receipt_and_private_form(monkeypatch):
    async def run(c, db, actors, holder):
        source = await c.get('/api/editor-sources/care_editor_access_barn', params={'subject_id': 'barn'})
        assert source.status_code == 200, source.text
        body = {'request_id': 'grant-draft-command', 'context': {'subject_id': 'barn', 'record_id': None, 'source_version': 'everyday-editor:v1'},
                'base_version': source.json()['source_version'], 'data': {'trainer_user_id': 'staff'}}
        path = '/api/editor-commands/care_editor_access_barn/draft'
        created = await c.post(path, json=body)
        assert created.status_code == 200, created.text
        assert created.json()['state'] == 'completed'
        assert (await c.post(path, json=body)).json() == created.json()
        assert (await c.get(path+'/grant-draft-command')).json() == created.json()
        assert await db.barn_privilege_grants.count_documents({'kind': 'invoice_draft_preparation'}) == 1
        assert await db.barn_privilege_grants.count_documents({'kind': 'invoice_authority'}) == 0
        ctx = {'adapter': 'care_editor_access_barn', 'subject_id': 'barn', 'record_id': None, 'source_version': 'everyday-editor:v1'}
        opened = (await c.post('/api/recovery-drafts/open', json=ctx)).json()
        body = encrypted(opened, {'form': {'draftStaff': 'staff'}, 'baseVersion': 'private-only', 'pendingCreate': None})
        saved = await c.put('/api/recovery-drafts/'+opened['draft_id'], json=body)
        assert saved.status_code == 200, saved.text
    asyncio.run(scenario(run, monkeypatch))


def test_designated_adult_payer_draft_current_binding_not_issuer_authority(monkeypatch):
    async def run(c, db, actors, holder):
        assignment = {'id': 'assignment', 'barn_id': 'barn', 'status': 'active', 'version': 1, 'accepted_version': 1,
            'payer_user_id': 'rider', 'issuer_kind': 'facility', 'issuer_id': 'barn', 'actions': ['read_assigned', 'pay_assigned'],
            'horse_id': 'horse', 'source_reference': 'reviewed-terms', 'reviewed_terms': 'Synthetic reviewed care responsibility',
            'effective_from': '2020-01-01', 'effective_through': None}
        await db.billing_responsibilities.insert_one(assignment)
        await grant(c, actors, holder)
        choices = (await c.get('/api/billing/drafts/options')).json()['payers']
        assert any(p.get('payer_assignment_id') == 'assignment' and p['id'] == 'rider' for p in choices)
        assert all('reviewed_terms' not in p and 'email' not in p for p in choices)
        await db.horses.update_one({'id': 'horse'}, {'$set': {'status': 'archived'}})
        assert not any(p.get('payer_assignment_id') for p in (await c.get('/api/billing/drafts/options')).json()['payers'])
        await db.horses.update_one({'id': 'horse'}, {'$unset': {'status': ''}})
        body = payload(owner_id='rider', payer_assignment_id='assignment', payer_assignment_version=1, billing_agreement_id='reviewed-terms')
        made = await c.post('/api/invoices', json=body)
        assert made.status_code == 200, made.text
        assert (await c.post('/api/invoices/'+made.json()['id']+'/send', json={'request_id': 'no-issue'})).status_code == 403
        await db.billing_responsibilities.update_one({'id': 'assignment'}, {'$set': {'status': 'revoked'}})
        assert (await c.post('/api/invoices', json=body)).status_code == 409
        assert (await c.get('/api/invoices/create-receipts/draft-request-0001')).status_code == 409
        assert (await c.get('/api/billing/drafts')).json() == []
    asyncio.run(scenario(run, monkeypatch))


def test_grant_revoked_between_receipt_claim_and_draft_insertion_stays_pending(monkeypatch):
    async def run(c, db, actors, holder):
        g = await grant(c, actors, holder)
        original = AsyncIOMotorCollection.insert_one
        async def revoke(self, doc, *args, **kwargs):
            result = await original(self, doc, *args, **kwargs)
            if self.full_name == db.invoice_create_receipts.full_name:
                await db.barn_privilege_grants.update_one({'id': g['id']}, {'$set': {'status': 'revoked'}})
            return result
        monkeypatch.setattr(AsyncIOMotorCollection, 'insert_one', revoke)
        result = await c.post('/api/invoices', json=payload())
        assert result.status_code == 403, result.text
        assert await db.invoices.count_documents({}) == 0
        assert (await db.invoice_create_receipts.find_one({}))['state'] == 'pending'
        assert (await c.get('/api/invoices/create-receipts/draft-request-0001')).status_code == 403
    asyncio.run(scenario(run, monkeypatch))


def test_normal_issuer_can_review_and_send_delegate_draft_without_grant_transfer(monkeypatch):
    async def run(c, db, actors, holder):
        await grant(c, actors, holder)
        row = (await c.post('/api/invoices', json=payload())).json()
        holder['actor'] = actors['manager']
        calls = []
        async def recipients(*a, **k): return {'deliveries': [{'user_id': 'payer', 'address': 'synthetic@example.invalid'}], 'held': []}
        async def send(*a, **k): calls.append('local-synthetic'); return {'status': 'sent', 'id': 'synthetic-mail-1', 'dev': False}
        monkeypatch.setattr('routes.billing.resolve_delivery_recipients', recipients)
        monkeypatch.setattr('routes.billing.mailer_send', send)
        basis = (await c.get('/api/billing/aging-basis')).json()['basis_version']
        sent = await c.post('/api/invoices/'+row['id']+'/send', json={'request_id': 'issuer-send', 'aging_basis_version': basis, 'issue_date': '2026-10-17', 'due_date': '2026-11-02'})
        assert sent.status_code == 200, sent.text
        assert (await db.invoices.find_one({'id': row['id']}))['status'] == 'open'
        assert calls == ['local-synthetic'] and await db.notifications.count_documents({}) == 1
        holder['actor'] = actors['staff']
        assert (await c.get('/api/billing/drafts')).json() == []
        assert (await c.post('/api/invoices/'+row['id']+'/send', json={'request_id': 'issuer-send'})).status_code == 403
    asyncio.run(scenario(run, monkeypatch))


def test_only_current_management_grants_to_current_adult_scoped_staff(monkeypatch):
    async def run(c, db, actors, holder):
        await db.users.update_one({'id': 'staff'}, {'$set': {'minor_status': 'minor_13_to_17'}})
        assert (await c.post('/api/barn-grants/invoice-draft-preparation', json={'trainer_user_id': 'staff'})).status_code == 403
        await db.users.update_one({'id': 'staff'}, {'$set': {'minor_status': 'adult', 'barn_id': 'foreign'}})
        assert (await c.post('/api/barn-grants/invoice-draft-preparation', json={'trainer_user_id': 'staff'})).status_code == 403
        await db.users.update_one({'id': 'staff'}, {'$set': {'barn_id': 'barn'}})
        await db.users.update_one({'id': 'manager'}, {'$set': {'role': 'groom'}})
        assert (await c.post('/api/barn-grants/invoice-draft-preparation', json={'trainer_user_id': 'staff'})).status_code == 403
        assert await db.barn_privilege_grants.count_documents({}) == 0
    asyncio.run(scenario(run, monkeypatch))
