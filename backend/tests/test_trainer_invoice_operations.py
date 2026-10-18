import asyncio
from copy import deepcopy
from datetime import date
from unittest.mock import AsyncMock
from fastapi import HTTPException
import pytest
from core import trainer_invoice_operations as ops, trainer_billing_authority as tba
from core.billing_projection import project_invoice
from tests.test_trainer_billing_authority import scenario, accepted


def invoice_body(binding, **extra):
    return {'request_id':'trainer-invoice-0001','program_id':binding['program_id'],'agreement_id':binding['agreement_id'],'agreement_version':1,
            'service_from':'2026-10-01','service_through':'2026-10-31','due_date':'2026-10-15','confirmed':True,**extra}


def test_issue_exact_term_once_and_never_routes_trainer_invoice_to_barn(monkeypatch):
    async def run(c,db,actors,holder):
        binding=await accepted(c,actors,holder)
        await db.users.update_one({'id':'trainer'},{'$set':{'stripe_connect_account_id':'acct_trainer'}})
        await db.barns.update_one({'id':'barn'},{'$set':{'stripe_connect_account_id':'acct_facility'}})
        notice=AsyncMock(return_value={'inbox':True,'email':{'status':'disabled'}})
        monkeypatch.setattr('routes.billing.notify_owner_billing',notice)
        first=await c.post('/api/billing/trainer-invoices',json=invoice_body(binding))
        assert first.status_code==200,first.text
        repeated=await c.post('/api/billing/trainer-invoices',json=invoice_body(binding,request_id='different-request'))
        assert repeated.status_code==200 and repeated.json()['id']==first.json()['id']
        assert await db.invoices.count_documents({})==1 and notice.await_count==1
        assert 'USD 321.00' in notice.call_args.kwargs['summary']
        assert 'due 2026-10-15' in notice.call_args.kwargs['summary']
        assert 'including the platform service fee' in notice.call_args.kwargs['summary']
        row=await db.invoices.find_one({'id':first.json()['id']})
        assert row['total']==300 and row['owner_id']=='payer' and row['beneficiary']=={'kind':'rider','id':'rider'}
        assert row['issuer_connect_account_id']=='acct_trainer' and row['issuer_payee_user_id']=='trainer'
        assert project_invoice(row)['collectable'] and project_invoice(row)['quote']['surface'] == 'trainer_agreement_invoices'
        assert project_invoice(row)['quote']['buyer_price_cents'] == 32100
        assert (await c.post('/api/invoices/'+row['id']+'/pay')).status_code==409
        holder['actor']=actors['payer']
        assert len((await c.get('/api/billing/trainer-invoices')).json())==1
        holder['actor']=actors['guardian']
        assert (await c.get('/api/billing/trainer-invoices')).json()==[]
    asyncio.run(scenario(run,monkeypatch))


def test_authority_revoke_is_serialized_with_invoice_commit(monkeypatch):
    async def run(c,db,actors,holder):
        binding=await accepted(c,actors,holder)
        await db[tba.PROGRAMS].update_one({'id':binding['program_id']},{'$set':{'authority_command':{'id':'held','action':'issue_invoice'}}})
        result=await c.post('/api/billing/trainer-invoices',json=invoice_body(binding))
        assert result.status_code==409 and await db.invoices.count_documents({})==0
        result=await c.post(f"/api/billing/trainer-bindings/agreements/{binding['agreement_id']}/revoke",json={'revision':2,'reason':'End accepted term','confirmed':True})
        assert result.status_code==409
        await db[tba.PROGRAMS].update_one({'id':binding['program_id']},{'$set':{'authority_command':None}})
        result=await c.post(f"/api/billing/trainer-bindings/agreements/{binding['agreement_id']}/revoke",json={'revision':2,'reason':'End accepted term','confirmed':True})
        assert result.status_code==200
        assert (await c.post('/api/billing/trainer-invoices',json=invoice_body(binding))).status_code==409
    asyncio.run(scenario(run,monkeypatch))


@pytest.mark.parametrize('pending', [False, True])
def test_personal_summary_keeps_trainer_projection_after_private_fields_are_removed(monkeypatch, pending):
    async def run(c, db, actors, holder):
        binding = await accepted(c, actors, holder)
        monkeypatch.setattr('routes.billing.notify_owner_billing', AsyncMock(return_value={'inbox': True, 'email': {'status': 'disabled'}}))
        issued = await c.post('/api/billing/trainer-invoices', json=invoice_body(binding))
        assert issued.status_code == 200, issued.text
        if pending:
            await db.invoices.update_one({'id': issued.json()['id']}, {'$set': {'financial_command': {'id': 'synthetic-pending', 'kind': 'checkout'}}})
        holder['actor'] = actors['payer']
        listed = (await c.get('/api/billing/trainer-invoices')).json()
        assert len(listed) == 1 and 'financial_ledger' not in listed[0]
        projection = listed[0]['financial_projection']
        summary = await c.get('/api/billing/my-summary')
        assert summary.status_code == 200, summary.text
        body = summary.json()
        assert 'financial_ledger' not in summary.text and 'accepted_source_hash' not in summary.text
        if pending:
            assert projection['state'] == 'pending_confirmation'
            assert body['groups'] == [] and len(body['reconciliation']) == 1
            assert body['reconciliation'][0]['state'] == projection['state']
            assert body['reconciliation'][0]['reason'] == projection['collection_hold']
        else:
            assert projection['state'] == 'payable' and body['status'] == 'ready'
            assert len(body['groups']) == 1 and body['groups'][0]['invoice_count'] == 1
            assert body['groups'][0]['amount_due_cents'] == projection['quote']['buyer_price_cents'] == 32100
            assert body['groups'][0]['issuer_kind'] == 'trainer_program'
        holder['actor'] = actors['guardian']
        foreign = await c.get('/api/billing/my-summary')
        assert foreign.status_code == 200 and not foreign.json()['has_invoices']
    asyncio.run(scenario(run, monkeypatch))


def test_trainer_summary_duplicate_identity_remains_held(monkeypatch):
    async def run(c, db, actors, holder):
        binding = await accepted(c, actors, holder)
        monkeypatch.setattr('routes.billing.notify_owner_billing', AsyncMock(return_value={'inbox': True, 'email': {'status': 'disabled'}}))
        issued = await c.post('/api/billing/trainer-invoices', json=invoice_body(binding))
        assert issued.status_code == 200, issued.text
        row = await db.invoices.find_one({'id': issued.json()['id']})
        await db.invoices.insert_one({**row, '_id': 'legacy-duplicate-row'})
        holder['actor'] = actors['payer']
        listed = await c.get('/api/billing/trainer-invoices')
        assert listed.status_code == 200 and len(listed.json()) == 2
        assert all(r['financial_projection']['collection_hold'] == 'Duplicate invoice identity needs issuer reconciliation.' for r in listed.json())
        response = await c.get('/api/billing/my-summary')
        assert response.status_code == 200
        assert response.json()['groups'] == [] and response.json()['status'] == 'review_required'
        assert len(response.json()['reconciliation']) == 2
        assert 'financial_ledger' not in listed.text + response.text
    asyncio.run(scenario(run, monkeypatch))


def test_combined_summary_holds_duplicate_identity_across_invoice_families(monkeypatch):
    async def run(c, db, actors, holder):
        binding = await accepted(c, actors, holder)
        monkeypatch.setattr('routes.billing.notify_owner_billing', AsyncMock(return_value={'inbox': True, 'email': {'status': 'disabled'}}))
        issued = await c.post('/api/billing/trainer-invoices', json=invoice_body(binding))
        assert issued.status_code == 200, issued.text
        row = await db.invoices.find_one({'id': issued.json()['id']})
        facility = {k: v for k, v in row.items() if k not in {'trainer_program_id', 'trainer_agreement_id', 'trainer_agreement_version'}}
        facility.update(_id='legacy-facility-collision', issuer_kind='facility', issuer_id='barn')
        await db.invoices.insert_one(facility)
        actors['payer']['role'] = 'horse_owner'
        await db.users.update_one({'id': 'payer'}, {'$set': {'role': 'horse_owner'}})
        holder['actor'] = actors['payer']
        response = await c.get('/api/billing/my-summary')
        assert response.status_code == 200, response.text
        assert response.json()['groups'] == [] and response.json()['status'] == 'review_required'
        assert len(response.json()['reconciliation']) == 2
        assert all(r['reason'] == 'Duplicate invoice identity needs issuer reconciliation.' for r in response.json()['reconciliation'])
    asyncio.run(scenario(run, monkeypatch))


@pytest.mark.parametrize('allocation', ['unallocated', 'exact', 'changed_source'])
def test_trainer_summary_retains_hidden_linked_credit_safety(monkeypatch, allocation):
    async def run(c, db, actors, holder):
        from core.financial_journal import credit_note_identity
        binding = await accepted(c, actors, holder)
        monkeypatch.setattr('routes.billing.notify_owner_billing', AsyncMock(return_value={'inbox': True, 'email': {'status': 'disabled'}}))
        issued = await c.post('/api/billing/trainer-invoices', json=invoice_body(binding))
        assert issued.status_code == 200, issued.text
        key = issued.json()['id']
        # This legacy credit is not itself disclosed to the rider payer by
        # the facility invoice authority. It still affects safe collection.
        note = {'id': 'legacy-private-credit', 'barn_id': 'barn', 'owner_id': 'payer',
                'currency': 'USD', 'total': -10, 'status': 'credit', 'credit_for_invoice_id': key}
        await db.invoices.insert_one(dict(note))
        if allocation != 'unallocated':
            row = await db.invoices.find_one({'id': key})
            ledger = deepcopy(row['financial_ledger'])
            ledger['entries'].append({'id': 'reviewed-credit', 'kind': 'credit', 'currency': 'USD',
                'amount_cents': 1000, 'credit_note_id': note['id'], 'credit_note_identity': credit_note_identity(note)})
            await db.invoices.update_one({'id': key}, {'$set': {'financial_ledger': ledger}})
        if allocation == 'changed_source':
            await db.invoices.update_one({'id': note['id']}, {'$set': {'total': -20}})
        before = await db.invoices.find({}).sort('_id', 1).to_list(length=None)
        holder['actor'] = actors['payer']
        listed = await c.get('/api/billing/trainer-invoices')
        assert listed.status_code == 200 and len(listed.json()) == 1
        projection = listed.json()[0]['financial_projection']
        summary = await c.get('/api/billing/my-summary')
        assert summary.status_code == 200, summary.text
        for private in ['financial_ledger', note['id'], 'credit_note_identity', 'accepted_source_hash']:
            assert private not in listed.text + summary.text
        if allocation == 'exact':
            assert projection['state'] == 'payable' and projection['remaining_service_amount_cents'] == 29000
            assert summary.json()['status'] == 'ready' and len(summary.json()['groups']) == 1
            assert summary.json()['groups'][0]['amount_due_cents'] == projection['quote']['buyer_price_cents']
        else:
            assert projection['collection_hold'] == 'An account credit needs issuer allocation before another payment.'
            assert summary.json()['status'] == 'review_required' and summary.json()['groups'] == []
            assert summary.json()['reconciliation'][0]['reason'] == projection['collection_hold']
        assert before == await db.invoices.find({}).sort('_id', 1).to_list(length=None)
    asyncio.run(scenario(run, monkeypatch))


def test_regrant_preserves_history_and_never_revives_stale_version(monkeypatch):
    async def run(c,db,actors,holder):
        binding=await accepted(c,actors,holder)
        url=f"/api/billing/trainer-bindings/programs/{binding['program_id']}/grants"
        body={'grantee_user_id':'groom','actions':['read_issuer','issue_invoice'],'effective_from':'2020-01-01','effective_through':None,'source_reference':'Reviewed scoped staff authority','confirmed':True}
        grant=(await c.post(url,json=body)).json()
        assert (await c.post('/api/billing/trainer-bindings/grants/'+grant['id']+'/revoke',json={'revision':1,'reason':'End prior duties','confirmed':True})).status_code==200
        assert (await c.post(url,json={**body,'expected_revision':1})).status_code==409
        fresh=await c.post(url,json={**body,'expected_revision':2})
        assert fresh.status_code==200 and fresh.json()['version']==3
        stored=await db[tba.GRANTS].find_one({'id':grant['id']})
        assert stored['history'][0]['status']=='revoked'
        holder['actor']=actors['groom']
        assert (await c.get('/api/billing/trainer-bindings')).json()['can_operate']
        assert (await c.get(url)).status_code==404
    asyncio.run(scenario(run,monkeypatch))


def test_explicit_schedule_materializes_once_and_rechecks_amendment_and_disable(monkeypatch):
    async def run(c,db,actors,holder):
        binding=await accepted(c,actors,holder)
        monkeypatch.setattr('routes.billing.notify_owner_billing',AsyncMock(return_value={'inbox':True,'email':{'status':'disabled'}}))
        body={'request_id':'schedule-0001','program_id':binding['program_id'],'agreement_id':binding['agreement_id'],'agreement_version':1,'starts_on':'2026-10-01','due_day':15,'enabled':False,'expected_revision':None,'confirmed':True}
        result=await c.post('/api/billing/trainer-invoice-schedules',json=body)
        assert result.status_code==200,result.text
        assert (await ops.run_scheduled(db,today=date(2026,10,14)))['created']==0
        result=await c.post('/api/billing/trainer-invoice-schedules',json={**body,'expected_revision':1,'enabled':True})
        assert result.status_code==200,result.text
        monkeypatch.delenv('ENABLE_TRAINER_INVOICE_AUTOMATION',raising=False)
        assert (await ops.run_scheduled(db,today=date(2026,10,14)))['disabled']
        assert await db.invoices.count_documents({})==0
        monkeypatch.setenv('ENABLE_TRAINER_INVOICE_AUTOMATION','true')
        assert (await ops.run_scheduled(db,today=date(2026,10,14)))['created']==1
        assert (await ops.run_scheduled(db,today=date(2026,10,15)))['skipped']==1
        await db[tba.AGREEMENTS].update_one({'id':binding['agreement_id']},{'$set':{'status':'revoked'}})
        assert (await ops.run_scheduled(db,today=date(2026,11,1)))['held']==1
        assert await db.invoices.count_documents({})==1
    asyncio.run(scenario(run,monkeypatch))


@pytest.mark.parametrize('change',[{'service_from':'2026-10-02'},{'service_through':'2026-11-01'},{'agreement_version':99},{'confirmed':False}])
def test_invalid_period_or_unreviewed_version_has_no_effect(monkeypatch,change):
    async def run(c,db,actors,holder):
        binding=await accepted(c,actors,holder)
        response=await c.post('/api/billing/trainer-invoices',json=invoice_body(binding,**change))
        assert response.status_code in {404,409,422}
        assert await db.invoices.count_documents({})==0
    asyncio.run(scenario(run,monkeypatch))
