import asyncio
from pathlib import Path
import re
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from unittest.mock import AsyncMock, Mock
import pytest
from core import trainer_invoice_payments as payments, trainer_billing_authority as tba
from tests.test_trainer_billing_authority import scenario, accepted
from tests.test_trainer_invoice_operations import invoice_body


async def setup(c,db,actors,holder,monkeypatch):
    binding=await accepted(c,actors,holder)
    await db.users.update_one({'id':'trainer'},{'$set':{'stripe_connect_account_id':'acct_trainer','stripe_connect_status':'active'}})
    await db.barns.update_one({'id':'barn'},{'$set':{'stripe_connect_account_id':'acct_barn'}})
    monkeypatch.setattr('routes.billing.notify_owner_billing',AsyncMock(return_value={'inbox':True,'email':{'status':'disabled'}}))
    result=await c.post('/api/billing/trainer-invoices',json=invoice_body(binding));assert result.status_code==200,result.text
    holder['actor']=actors['payer']
    return binding,result.json()['id']


@pytest.mark.parametrize('rail', ['card', 'bank_transfer'])
@pytest.mark.parametrize('app_base', ['https://billing.example.invalid', 'https://billing.example.invalid/', None])
def test_checkout_returns_to_registered_my_bills_route_without_marking_paid(monkeypatch, rail, app_base):
    if app_base is None:
        monkeypatch.delenv('APP_BASE_URL', raising=False)
    else:
        monkeypatch.setenv('APP_BASE_URL', app_base)
    frontend = Path(__file__).resolve().parents[2] / 'frontend' / 'src' / 'App.js'
    my_bills_routes = re.findall(r'<Route\s+path=["\']([^"\']+)["\']\s+element=\{<MyBills\s*/>\}', frontend.read_text())
    assert my_bills_routes, 'The authenticated frontend must register the MyBills page'

    async def run(c, db, actors, holder):
        _, invoice_id = await setup(c, db, actors, holder, monkeypatch)
        create = Mock(return_value={'id': 'cs_return_contract', 'url': 'https://checkout.stripe.com/test'})
        monkeypatch.setattr(payments, 'stripe_client', lambda *_: SimpleNamespace(v1=SimpleNamespace(checkout=SimpleNamespace(sessions=SimpleNamespace(create=create)))))
        response = await c.post(f'/api/billing/trainer-invoices/{invoice_id}/checkout', json={'payment_rail': rail})
        assert response.status_code == 200, response.text
        params = create.call_args.kwargs['params']
        expected_origin = urlsplit(app_base or 'http://localhost:3000')
        for key in ['success_url', 'cancel_url']:
            target = urlsplit(params[key])
            assert (target.scheme, target.netloc) == (expected_origin.scheme, expected_origin.netloc)
            assert target.path in my_bills_routes, f'{key} must land on the registered MyBills page'
            assert not target.fragment
        assert parse_qs(urlsplit(params['success_url']).query) == {'payment': ['checking']}
        assert not urlsplit(params['cancel_url']).query
        assert create.call_count == 1 and response.json()['payment_status'] == 'pending'
        invoice = await db.invoices.find_one({'id': invoice_id})
        assert invoice['status'] == 'open' and invoice['settlement_status'] == 'awaiting_authorization'
        assert invoice['financial_ledger']['entries'] == []
    asyncio.run(scenario(run, monkeypatch))


def test_separate_trainer_invoice_pays_exact_trainer_and_never_creates_package_credits(monkeypatch):
    async def run(c,db,actors,holder):
        binding,invoice_id=await setup(c,db,actors,holder,monkeypatch)
        create=Mock(return_value={'id':'cs_agreement','url':'https://checkout.stripe.com/test'})
        monkeypatch.setattr(payments,'stripe_client',lambda *_:SimpleNamespace(v1=SimpleNamespace(checkout=SimpleNamespace(sessions=SimpleNamespace(create=create)))))
        preview=await c.get(f'/api/billing/trainer-invoices/{invoice_id}/payment-preview')
        assert preview.status_code==200,preview.text
        assert preview.json()['financial_projection']['quote']['buyer_price_cents']==32100
        response=await c.post(f'/api/billing/trainer-invoices/{invoice_id}/checkout',json={'payment_rail':'card'})
        assert response.status_code==200,response.text
        params=create.call_args.kwargs['params'];assert params['payment_intent_data']['transfer_data']['destination']=='acct_trainer'
        assert params['line_items'][0]['price_data']['unit_amount']==32100 and params['payment_intent_data']['application_fee_amount']==2100
        assert (await c.post(f'/api/billing/trainer-invoices/{invoice_id}/checkout',json={'payment_rail':'card'})).status_code==409 and create.call_count==1
        event={'id':'evt_agreement','type':'checkout.session.completed','data':{'object':{'id':'cs_agreement','payment_intent':'pi_agreement','payment_status':'paid','amount_total':32100,'currency':'usd','metadata':params['metadata']}}}
        assert (await payments.handle_event(db,event))['ok']
        assert (await payments.handle_event(db,event))['duplicate']
        invoice=await db.invoices.find_one({'id':invoice_id});assert invoice['status']=='paid' and not invoice['financial_command']
        assert invoice['financial_ledger']['entries'][0]['amount_cents']==30000
        assert await db.trainer_package_purchases.count_documents({})==0
    asyncio.run(scenario(run,monkeypatch))


def test_wrong_payer_changed_payee_and_live_gate_have_no_provider_call(monkeypatch):
    async def run(c,db,actors,holder):
        binding,invoice_id=await setup(c,db,actors,holder,monkeypatch)
        forbidden=Mock(side_effect=AssertionError('No provider effect'))
        monkeypatch.setattr(payments,'stripe_client',forbidden)
        holder['actor']=actors['guardian']
        assert (await c.post(f'/api/billing/trainer-invoices/{invoice_id}/checkout',json={'payment_rail':'card'})).status_code==404
        holder['actor']=actors['payer']
        await db.users.update_one({'id':'trainer'},{'$set':{'stripe_connect_account_id':'acct_changed'}})
        assert (await c.post(f'/api/billing/trainer-invoices/{invoice_id}/checkout',json={'payment_rail':'card'})).status_code==409
        monkeypatch.setenv('STRIPE_API_KEY','sk_live_test_gate');monkeypatch.delenv('STRIPE_LIVE_TRAINER_AGREEMENT_INVOICES_ENABLED',raising=False)
        assert (await c.post(f'/api/billing/trainer-invoices/{invoice_id}/checkout',json={'payment_rail':'card'})).status_code==503
        assert forbidden.call_count==0
    asyncio.run(scenario(run,monkeypatch))


def test_bank_return_keeps_service_debt_separate_and_rejects_wrong_callback(monkeypatch):
    async def run(c,db,actors,holder):
        binding,invoice_id=await setup(c,db,actors,holder,monkeypatch)
        create=Mock(return_value={'id':'cs_bank_agreement','url':'https://checkout.stripe.com/test'})
        monkeypatch.setattr(payments,'stripe_client',lambda *_:SimpleNamespace(v1=SimpleNamespace(checkout=SimpleNamespace(sessions=SimpleNamespace(create=create)))))
        response=await c.post(f'/api/billing/trainer-invoices/{invoice_id}/checkout',json={'payment_rail':'bank_transfer'})
        assert response.status_code==200,response.text
        params=create.call_args.kwargs['params'];gross=params['line_items'][0]['price_data']['unit_amount']
        assert gross<32100 and params['payment_intent_data']['transfer_data']['destination']=='acct_trainer'
        obj={'id':'cs_bank_agreement','payment_status':'unpaid','payment_intent':'pi_bank','amount_total':gross,'currency':'usd','metadata':params['metadata']}
        bad={'id':'evt_wrong_amount','type':'checkout.session.async_payment_succeeded','data':{'object':{**obj,'payment_status':'paid','amount_total':gross+1}}}
        await payments.handle_event(db,bad)
        assert (await db.invoices.find_one({'id':invoice_id}))['status']=='open'
        await payments.handle_event(db,{'id':'evt_pending','type':'checkout.session.completed','data':{'object':obj}})
        assert (await db.invoices.find_one({'id':invoice_id}))['settlement_status']=='processing'
        event={'id':'evt_return','type':'checkout.session.async_payment_failed','data':{'object':obj}}
        await payments.handle_event(db,event);await payments.handle_event(db,event)
        row=await db.invoices.find_one({'id':invoice_id});balance=payments.position(row)
        assert balance['remaining_service_cents']==30000 and balance['returned_fee_due_cents']==2500
        assert len(row['financial_ledger']['entries'])==1 and not row['financial_command']
        assert not payments.project_invoice(row)['collectable']
    asyncio.run(scenario(run,monkeypatch))


def test_revoked_guardian_link_blocks_trainer_invoice_before_provider(monkeypatch):
    async def run(c,db,actors,holder):
        await db.student_profiles.insert_one({'id':'child','barn_id':'barn','minor_status':'minor_13_to_17'})
        await db.riders.insert_one({'id':'child-rider','barn_id':'barn','student_profile_id':'child','minor_status':'minor_13_to_17'})
        await db.guardian_links.insert_one({'id':'guardian-link','barn_id':'barn','student_profile_id':'child','guardian_user_id':'guardian','status':'active'})
        binding=await accepted(c,actors,holder,payer_user_id='guardian',beneficiary={'kind':'rider','id':'child-rider'})
        await db.users.update_one({'id':'trainer'},{'$set':{'stripe_connect_account_id':'acct_trainer','stripe_connect_status':'active'}})
        monkeypatch.setattr('routes.billing.notify_owner_billing',AsyncMock(return_value={'inbox':True,'email':{'status':'disabled'}}))
        result=await c.post('/api/billing/trainer-invoices',json=invoice_body(binding));assert result.status_code==200,result.text
        holder['actor']=actors['guardian'];invoice_id=result.json()['id']
        assert (await c.get(f'/api/billing/trainer-invoices/{invoice_id}/payment-preview')).status_code==200
        await db.guardian_links.update_one({'id':'guardian-link'},{'$set':{'status':'revoked'}})
        forbidden=Mock(side_effect=AssertionError('No provider effect'));monkeypatch.setattr(payments,'stripe_client',forbidden)
        assert (await c.post(f'/api/billing/trainer-invoices/{invoice_id}/checkout',json={'payment_rail':'card'})).status_code==409
        assert forbidden.call_count==0
    asyncio.run(scenario(run,monkeypatch))
