"""Owning Checkout routes: linked evidence before locks or provider effects."""
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI
from core import trainer_invoice_payments as payments
from core.financial_journal import credit_note_identity
from routes.trainer_invoice_operations import build_router
from test_trainer_checkout_observation import Collection, URL, CLAIM, EXPECTED, fixture, request


def evidence(db, kind):
    row = db.rows['invoices'][0]
    if kind in {'duplicate', 'duplicate_other_owner'}:
        other = deepcopy(row)
        if kind == 'duplicate_other_owner':
            other.update(issuer_kind='facility', owner_id='private-other-owner')
        db.rows['invoices'].append(other)
        return
    note = {'id': 'private-credit', 'barn_id': 'barn', 'owner_id': 'payer',
            'currency': 'USD', 'total': -10, 'status': 'credit',
            'credit_for_invoice_id': row['id']}
    db.rows['invoices'].append(note)
    if kind in {'exact', 'changed_credit'}:
        row['financial_ledger']['entries'].append({'id': 'reviewed-credit', 'kind': 'credit',
            'currency': 'USD', 'amount_cents': 1000, 'credit_note_id': note['id'],
            'credit_note_identity': credit_note_identity(note)})
    if kind == 'changed_credit': note['total'] = -20


@pytest.mark.parametrize('kind', ['duplicate', 'duplicate_other_owner', 'unallocated', 'changed_credit'])
@pytest.mark.parametrize('preview', [True, False])
def test_linked_integrity_holds_before_any_checkout_effect(monkeypatch, kind, preview):
    db, actor = fixture(); db.rows['invoices'][0]['financial_command'] = None
    evidence(db, kind)
    result = asyncio.run(request(db, actor, monkeypatch,
        path='/payment-preview' if preview else '/checkout', method='GET' if preview else 'POST',
        body=None if preview else {'payment_rail': 'card'}))
    reason = ('Duplicate invoice identity needs issuer reconciliation.' if kind.startswith('duplicate')
              else 'An account credit needs issuer allocation before another payment.')
    if preview:
        assert result.status_code == 200 and result.json()['collectable'] is False
        assert result.json()['collection_hold'] == reason and result.json()['pending_claim'] is None
    else:
        assert result.status_code == 409 and result.json()['detail'] == reason
    for private in ['private-credit', 'private-other-owner', 'credit_note_identity', 'financial_ledger']:
        assert private not in result.text


@pytest.mark.parametrize('kind', ['duplicate', 'unallocated', 'changed_credit'])
def test_guarded_pending_does_not_claim_matching_observation_after_integrity_change(monkeypatch, kind):
    db, actor = fixture(); evidence(db, kind)
    result = asyncio.run(request(db, actor, monkeypatch, body={'expected_pending_claim': EXPECTED}))
    assert result.status_code == 409 and result.json()['detail']['code'] == 'payment_observation_changed'


def test_current_payer_denial_precedes_related_evidence_query(monkeypatch):
    db, actor = fixture(); actor = deepcopy(db.rows['users'][1])
    original = Collection.find
    def trap(self, query, projection=None):
        if self.name == 'invoices': raise AssertionError('No identity or credit scan before authority')
        return original(self, query, projection)
    monkeypatch.setattr(Collection, 'find', trap)
    result = asyncio.run(request(db, actor, monkeypatch, path='/payment-preview', method='GET'))
    assert result.status_code == 404


def test_authority_revocation_during_credit_query_is_rechecked(monkeypatch):
    db, actor = fixture(); original = Collection.find
    def revoke(self, query, projection=None):
        if self.name == 'invoices' and 'credit_for_invoice_id' in query:
            db.rows[payments.tba.AGREEMENTS][0]['status'] = 'revoked'
        return original(self, query, projection)
    monkeypatch.setattr(Collection, 'find', revoke)
    async def run():
        async def current(): return actor
        app = FastAPI(); app.include_router(build_router(db=db, get_current_user=current, payment_guard=AsyncMock()), prefix='/api')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            result = await client.get(URL+'/payment-preview')
        assert result.status_code == 409 and result.json()['detail'] == 'Current billing responsibility must be reviewed before payment'
    asyncio.run(run())


def test_checkout_rechecks_linked_evidence_after_program_lock(monkeypatch):
    db, actor = fixture(); db.rows['invoices'][0]['financial_command'] = None
    @asynccontextmanager
    async def lock(*args, **kwargs):
        evidence(db, 'unallocated'); yield 'program-command'
    monkeypatch.setattr(payments, 'authority_lock', lock)
    monkeypatch.setattr(payments, 'stripe_live_session_enabled', lambda _: True)
    provider = Mock(side_effect=AssertionError('No provider')); claim = AsyncMock(side_effect=AssertionError('No claim'))
    guard = AsyncMock(side_effect=AssertionError('No payment guard'))
    monkeypatch.setattr(payments, 'stripe_client', provider); monkeypatch.setattr(payments.commands, 'claim', claim)
    async def run():
        async def current(): return actor
        app=FastAPI(); app.include_router(build_router(db=db,get_current_user=current,payment_guard=guard),prefix='/api')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            result=await client.post(URL+'/checkout',json={'payment_rail':'card'})
        assert result.status_code==409 and result.json()['detail']=='An account credit needs issuer allocation before another payment.'
    asyncio.run(run()); provider.assert_not_called(); claim.assert_not_awaited(); guard.assert_not_awaited()


def test_fresh_invoice_cannot_switch_program_under_previous_program_lock(monkeypatch):
    db,actor=fixture();db.rows['invoices'][0]['financial_command']=None
    @asynccontextmanager
    async def lock(*args,**kwargs):
        assert args[2]=='program'
        db.rows[payments.tba.PROGRAMS].append({**db.rows[payments.tba.PROGRAMS][0],'id':'different-program'})
        db.rows[payments.tba.AGREEMENTS][0]['program_id']='different-program'
        db.rows['invoices'][0]['trainer_program_id']='different-program'
        yield 'old-program-command'
    monkeypatch.setattr(payments,'authority_lock',lock)
    monkeypatch.setattr(payments,'stripe_live_session_enabled',lambda _:True)
    provider=Mock(side_effect=AssertionError('No provider'));claim=AsyncMock(side_effect=AssertionError('No claim'));guard=AsyncMock(side_effect=AssertionError('No payment guard'))
    monkeypatch.setattr(payments,'stripe_client',provider);monkeypatch.setattr(payments.commands,'claim',claim)
    async def run():
        async def current():return actor
        app=FastAPI();app.include_router(build_router(db=db,get_current_user=current,payment_guard=guard),prefix='/api')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            result=await client.post(URL+'/checkout',json={'payment_rail':'card'})
        assert result.status_code==409 and result.json()['detail']=='The invoice program changed; refresh this bill before payment'
    asyncio.run(run());provider.assert_not_called();claim.assert_not_awaited();guard.assert_not_awaited()


@pytest.mark.parametrize('rail', ['card', 'bank_transfer'])
def test_exact_allocated_credit_quotes_and_collects_only_remaining_service(monkeypatch, rail):
    db, actor = fixture(); row=db.rows['invoices'][0];row['financial_command']=None;evidence(db,'exact')
    preview=asyncio.run(request(db,actor,monkeypatch,path='/payment-preview',method='GET'))
    assert preview.status_code==200 and preview.json()['collectable'] is True
    assert preview.json()['financial_projection']['remaining_service_amount_cents']==9000
    @asynccontextmanager
    async def lock(*args,**kwargs):yield 'program-command'
    claim={'id':CLAIM,'kind':'checkout','state':'processing'};claim_call=AsyncMock(return_value=claim);finish=AsyncMock()
    async def update(self,query,value):return SimpleNamespace(matched_count=1)
    monkeypatch.setattr(Collection,'update_one',update,raising=False)
    monkeypatch.setattr(payments,'authority_lock',lock);monkeypatch.setattr(payments.commands,'claim',claim_call);monkeypatch.setattr(payments.commands,'finish',finish)
    create=Mock(return_value={'id':'cs_exact_credit','url':'https://checkout.example.invalid'})
    monkeypatch.setattr(payments,'stripe_client',Mock(return_value=SimpleNamespace(v1=SimpleNamespace(checkout=SimpleNamespace(sessions=SimpleNamespace(create=create))))))
    guard=AsyncMock()
    async def run():
        async def current():return actor
        app=FastAPI();app.include_router(build_router(db=db,get_current_user=current,payment_guard=guard),prefix='/api')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            result=await client.post(URL+'/checkout',json={'payment_rail':rail})
        assert result.status_code==200
    asyncio.run(run())
    assert claim_call.call_args.kwargs['details']['proceeds_cents']==9000
    expected=payments.psf.charge_for_rail(preview.json()['financial_projection']['quote'],rail)
    assert create.call_args.kwargs['params']['line_items'][0]['price_data']['unit_amount']==expected['amount_cents']
    assert create.call_args.kwargs['params']['payment_intent_data']['application_fee_amount']==expected['application_fee_cents']
    assert create.call_args.kwargs['options']['idempotency_key']=='trainer-agreement-checkout:'+CLAIM
    guard.assert_awaited_once();claim_call.assert_awaited_once();create.assert_called_once();finish.assert_awaited_once()
