"""Local Mongo evidence for explicit historical association; no provider calls."""
import asyncio
from copy import deepcopy
import pytest
from unittest.mock import Mock
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorCollection
from core import trainer_legacy_binding as legacy, trainer_billing_authority as tba
from core import invoice_financial_commands as money
from core import trainer_invoice_payments as payments
from tests.test_trainer_billing_authority import scenario, accepted


async def fixture(c,db,actors,holder,**changes):
    binding=await accepted(c,actors,holder)
    await db.users.update_one({'id':'trainer'},{'$set':{'stripe_connect_account_id':'acct_trainer'}})
    invoice={'id':'legacy-invoice','barn_id':'barn','created_by_user_id':'trainer','created_by_role':'trainer',
        'issuer_kind':'trainer','issuer_payee_user_id':'trainer','issuer_connect_account_id':'acct_trainer',
        'owner_id':'payer','beneficiary':{'kind':'rider','id':'rider'},'service_from':'2026-10-01','service_through':'2026-10-31',
        'total':300,'currency':'USD','status':'open','items':[{'description':'Monthly lessons','amount':300}],**changes}
    await db.invoices.insert_one(deepcopy(invoice))
    original=await db.invoices.find_one({'id':invoice['id']})
    body={'request_id':'legacy-binding-001','program_id':binding['program_id'],'agreement_id':binding['agreement_id'],
        'agreement_version':binding['version'],'service_from':'2026-10-01','service_through':'2026-10-31',
        'original_source_hash':legacy.source_hash(original),'source_reference':'Original signed invoice 123',
        'reason':'Reviewed original services against accepted contract','confirmed':True}
    return binding,original,body


async def command(c,binding,body):
    source=await c.get('/api/editor-sources/trainer_legacy_binding',params={'subject_id':binding['program_id']})
    assert source.status_code==200,source.text
    return {'request_id':body['request_id'],'base_version':source.json()['source_version'],
        'context':{'subject_id':binding['program_id'],'record_id':None,'source_version':'everyday-editor:v1'},
        'data':{'target_id':'legacy-invoice','payload':body}}


def test_exact_original_binding_preserves_money_and_immutable_source(monkeypatch):
    async def run(c,db,actors,holder):
        binding,old,body=await fixture(c,db,actors,holder)
        review=await c.get('/api/billing/trainer-legacy/legacy-invoice')
        assert review.status_code==200 and review.headers['cache-control']=='no-store'
        assert review.json()['money_movement'] is False and 'issuer_connect_account_id' not in review.json()['invoice']
        envelope=await command(c,binding,body)
        first=await c.post('/api/editor-commands/trainer_legacy_binding/legacy_bind',json=envelope)
        assert first.status_code==200 and first.json()['state']=='completed',first.text
        row=await db.invoices.find_one({'id':old['id']})
        assert row['legacy_program_binding']['original']==old
        assert row['trainer_program_id']==binding['program_id'] and row['issuer_kind']=='trainer_program'
        for key in ['total','currency','status','items','owner_id','issuer_payee_user_id','issuer_connect_account_id','service_from','service_through']:
            assert row[key]==old[key]
        assert row['financial_revision']==1 and 'financial_ledger' not in row
        assert row['accepted_pricing_disclosure']==tba.pricing_disclosure(30000,'USD')
        assert await db.notifications.count_documents({})==await db[money.COLLECTION].count_documents({})==0
        assert (await c.post('/api/editor-commands/trainer_legacy_binding/legacy_bind',json=envelope)).json()['state']=='completed'
        assert row==await db.invoices.find_one({'id':old['id']})
        # Mapping invalidates a stale money quote without recording any payment.
        with pytest.raises(HTTPException):await money.claim(db,old,actor_id='trainer',kind='allocation')
        listed=await c.get('/api/billing/trainer-invoices')
        assert listed.status_code==200 and 'editor_proofs' not in listed.text
        assert 'original' not in listed.json()[0].get('legacy_program_binding',{})
        holder['actor']=actors['payer']
        assert (await c.get('/api/billing/trainer-legacy/legacy-invoice')).status_code==403
        listed=await c.get('/api/billing/trainer-invoices')
        assert listed.status_code==200 and 'legacy_program_binding' not in listed.text and 'editor_proofs' not in listed.text
    asyncio.run(scenario(run,monkeypatch))


@pytest.mark.parametrize('changes',[{'issuer_payee_user_id':None},{'issuer_connect_account_id':None},{'issuer_connect_account_id':'acct_other'},
    {'owner_id':'guardian'},{'beneficiary':None},{'rider_id':'other'},{'currency':'EUR'},{'total':299},{'total':None},{'total':'NaN'},
    {'service_from':None},{'status':'draft'},{'payment_pending':True},{'trainer_agreement_id':'partial'}])
def test_missing_or_conflicting_original_evidence_is_held(monkeypatch,changes):
    async def run(c,db,actors,holder):
        binding,old,body=await fixture(c,db,actors,holder,**changes)
        result=await c.post('/api/billing/trainer-legacy/legacy-invoice/bind',json=body)
        assert result.status_code in {404,409},result.text
        assert old==await db.invoices.find_one({'id':old['id']})
        assert not (await db[tba.PROGRAMS].find_one({'id':binding['program_id']})).get('authority_command')
    asyncio.run(scenario(run,monkeypatch))


def test_current_owner_confirmation_and_original_hash_required(monkeypatch):
    async def run(c,db,actors,holder):
        _,old,body=await fixture(c,db,actors,holder)
        assert (await c.post('/api/billing/trainer-legacy/legacy-invoice/bind',json={**body,'confirmed':False})).status_code==422
        assert (await c.post('/api/billing/trainer-legacy/legacy-invoice/bind',json={**body,'original_source_hash':'a'*64})).status_code==409
        holder['actor']=actors['othertrainer']
        assert (await c.get('/api/billing/trainer-legacy/legacy-invoice')).status_code==404
        assert (await c.post('/api/billing/trainer-legacy/legacy-invoice/bind',json=body)).status_code==404
        assert old==await db.invoices.find_one({'id':old['id']})
    asyncio.run(scenario(run,monkeypatch))


def test_old_acceptance_without_explicit_fee_price_is_not_silently_upgraded(monkeypatch):
    async def run(c,db,actors,holder):
        binding,old,body=await fixture(c,db,actors,holder)
        await db[tba.AGREEMENTS].update_one({'id':binding['agreement_id']},{'$unset':{'versions.0.pricing_disclosure':'','versions.0.accepted_pricing_disclosure_hash':''}})
        response=await c.post('/api/billing/trainer-legacy/legacy-invoice/bind',json=body)
        assert response.status_code==409 and 'price review' in response.json()['detail']
        assert old==await db.invoices.find_one({'id':old['id']})
    asyncio.run(scenario(run,monkeypatch))


@pytest.mark.parametrize('status',['open','paid'])
def test_association_remains_nonpayable_without_explicit_original_allocation(monkeypatch,status):
    async def run(c,db,actors,holder):
        binding,old,body=await fixture(c,db,actors,holder,status=status)
        resolve=tba.resolve_binding
        async def while_locked(*args,**kwargs):
            held=await db[tba.PROGRAMS].find_one({'id':binding['program_id']})
            assert held['authority_command']['action']=='legacy_bind'
            revoke=await c.post('/api/billing/trainer-bindings/agreements/'+binding['agreement_id']+'/revoke',json={'revision':2,'reason':'Concurrent terms change','confirmed':True})
            assert revoke.status_code==409
            return await resolve(*args,**kwargs)
        monkeypatch.setattr(tba,'resolve_binding',while_locked)
        assert (await c.post('/api/billing/trainer-legacy/legacy-invoice/bind',json=body)).status_code==200
        saved=await db.invoices.find_one({'id':old['id']})
        holder['actor']=actors['payer']
        # Exercise the actual checkout beyond live/readiness gates using only
        # local injected readiness. Any provider factory call fails the case.
        forbidden=Mock(side_effect=AssertionError('No provider for unreconciled invoice'))
        monkeypatch.setattr(payments,'stripe_live_session_enabled',lambda *_:True)
        monkeypatch.setattr(payments.kyc,'checkout_block_reason',lambda *_:None)
        monkeypatch.setattr(payments,'stripe_client',forbidden)
        preview=await c.get('/api/billing/trainer-invoices/legacy-invoice/payment-preview')
        assert preview.status_code==200 and preview.json()['collectable'] is False,preview.text
        assert 'allocation record reconciled' in preview.json()['collection_hold']
        result=await c.post('/api/billing/trainer-invoices/legacy-invoice/checkout',json={'payment_rail':'card'})
        assert result.status_code==409 and 'allocation record reconciled' in result.text
        assert (await c.post('/api/invoices/legacy-invoice/pay')).status_code==409
        assert (await c.post('/api/invoices/legacy-invoice/checkout',json={'payment_rail':'card'})).status_code==409
        assert saved==await db.invoices.find_one({'id':old['id']})
        assert forbidden.call_count==0 and await db[money.COLLECTION].count_documents({})==0
    asyncio.run(scenario(run,monkeypatch))


def test_new_original_field_between_read_and_write_blocks_actual_cas(monkeypatch):
    async def run(c,db,actors,holder):
        _,old,body=await fixture(c,db,actors,holder)
        update=AsyncIOMotorCollection.update_one
        async def injected(collection,query,values,*args,**kwargs):
            if collection.name=='invoices' and 'legacy_program_binding' in values.get('$set',{}):
                await update(collection,{'id':old['id']},{'$set':{'external_source_note':'Concurrent financial review'}})
            return await update(collection,query,values,*args,**kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection,'update_one',injected)
        result=await c.post('/api/billing/trainer-legacy/legacy-invoice/bind',json=body)
        assert result.status_code==409,result.text
        current=await db.invoices.find_one({'id':old['id']})
        assert current=={**old,'external_source_note':'Concurrent financial review'}
    asyncio.run(scenario(run,monkeypatch))


def test_canonical_binding_recovers_failed_lock_cleanup_without_replaying(monkeypatch):
    async def run(c,db,actors,holder):
        binding,old,body=await fixture(c,db,actors,holder)
        envelope=await command(c,binding,body)
        update=AsyncIOMotorCollection.update_one
        failed=False
        async def injected(collection,query,values,*args,**kwargs):
            nonlocal failed
            if collection.name==tba.PROGRAMS and values.get('$set')=={'authority_command':None} and not failed:
                failed=True;raise RuntimeError('Lost program lock cleanup')
            return await update(collection,query,values,*args,**kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection,'update_one',injected)
        with pytest.raises(RuntimeError):await c.post('/api/editor-commands/trainer_legacy_binding/legacy_bind',json=envelope)
        saved=await db.invoices.find_one({'id':old['id']})
        assert saved['legacy_program_binding']['request_id']==body['request_id']
        assert (await db[tba.PROGRAMS].find_one({'id':binding['program_id']}))['authority_command']
        receipt=await c.get('/api/editor-commands/trainer_legacy_binding/legacy_bind/'+body['request_id'])
        assert receipt.status_code==200 and receipt.json()['state']=='completed',receipt.text
        assert not (await db[tba.PROGRAMS].find_one({'id':binding['program_id']}))['authority_command']
        assert saved==await db.invoices.find_one({'id':old['id']})
        assert await db.notifications.count_documents({})==0
    asyncio.run(scenario(run,monkeypatch))
