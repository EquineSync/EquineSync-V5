"""Mounted owning routes, real authority/projection, inert storage and effect traps."""
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI
from core import trainer_invoice_payments as payments, trainer_billing_authority as tba
from core import invoice_financial_commands as commands, financial_journal
from routes.trainer_invoice_operations import build_router

CLAIM = '11111111-1111-4111-8111-111111111111'
OTHER = '22222222-2222-4222-8222-222222222222'
URL = '/api/billing/trainer-invoices/invoice'
EXPECTED = {'id': CLAIM, 'financial_revision': 1}


def matches(row, query):
    for key, value in query.items():
        if key == '$or':
            if not any(matches(row, sub) for sub in value): return False
        elif isinstance(value, dict) and '$in' in value:
            if row.get(key) not in value['$in']: return False
        elif row.get(key) != value:
            return False
    return True


class Cursor:
    def __init__(self, rows): self.rows = deepcopy(rows)
    async def to_list(self, length=None): return self.rows


class Collection:
    def __init__(self, db, name): self.db, self.name = db, name
    async def find_one(self, query, projection=None):
        self.db.reads.append((self.name, deepcopy(query)))
        if self.db.on_read: self.db.on_read(self.name, query)
        return deepcopy(next((r for r in self.db.rows.get(self.name, []) if matches(r, query)), None))
    def find(self, query, projection=None):
        return Cursor([r for r in self.db.rows.get(self.name, []) if matches(r, query)])
    def __getattr__(self, name):
        raise AssertionError('Unexpected storage effect: ' + self.name + '.' + name)


class Store:
    def __init__(self, rows): self.rows, self.reads, self.on_read = rows, [], None
    def __getitem__(self, name): return Collection(self, name)
    def __getattr__(self, name): return self[name]


def fixture():
    payer = {'id': 'payer', 'role': 'horse_owner', 'barn_id': 'barn', 'minor_status': 'adult'}
    trainer = {**payer, 'id': 'trainer', 'role': 'trainer',
               'stripe_connect_account_id': 'acct_trainer', 'stripe_connect_status': 'active'}
    pricing = tba.pricing_disclosure(10000, 'USD')
    beneficiary = {'kind': 'horse', 'id': 'horse'}
    version = {'version': 1, 'status': 'accepted', 'effective_from': '2020-01-01',
        'payer_user_id': 'payer', 'beneficiary': beneficiary, 'source_hash': 'accepted-source',
        'accepted_source_hash': 'accepted-source', 'accepted_by': 'payer', 'price_cents': 10000,
        'currency': 'USD', 'pricing_disclosure': pricing, 'accepted_pricing_disclosure_hash': pricing['hash']}
    invoice = {'id': 'invoice', 'barn_id': 'barn', 'issuer_kind': 'trainer_program',
        'owner_id': 'payer', 'status': 'open', 'total': 100, 'currency': 'USD', 'due_date': '2099-01-01',
        'trainer_program_id': 'program', 'trainer_agreement_id': 'agreement', 'trainer_agreement_version': 1,
        'issuer_payee_user_id': 'trainer', 'issuer_connect_account_id': 'acct_trainer',
        'beneficiary': beneficiary, 'agreement_source_hash': 'accepted-source',
        'accepted_pricing_disclosure': pricing, 'financial_revision': 1,
        'financial_command': {'id': CLAIM, 'kind': 'checkout', 'state': 'provider_pending'},
        'financial_ledger': {'version': financial_journal.VERSION, 'currency': 'USD', 'issued_cents': 10000, 'entries': []}}
    return Store({'invoices': [invoice], 'users': [payer, trainer], 'barns': [{'id': 'barn'}],
        'horses': [{'id': 'horse', 'barn_id': 'barn'}],
        tba.PROGRAMS: [{'id': 'program', 'barn_id': 'barn', 'trainer_user_id': 'trainer', 'status': 'active', 'name': 'Lessons'}],
        tba.AGREEMENTS: [{'id': 'agreement', 'barn_id': 'barn', 'program_id': 'program', 'status': 'active', 'versions': [version]}]}), deepcopy(payer)


async def request(db, actor, monkeypatch, *, body=None, path='/checkout', method='POST', trap_lock=True):
    provider = Mock(side_effect=AssertionError('No provider call'))
    guard = AsyncMock(side_effect=AssertionError('No payment guard/effect'))
    lock = Mock(side_effect=AssertionError('No program lock'))
    monkeypatch.setattr(payments, 'stripe_live_session_enabled', lambda _: True)
    monkeypatch.setattr(payments, 'stripe_client', provider)
    if trap_lock: monkeypatch.setattr(payments, 'authority_lock', lock)
    async def current(): return deepcopy(actor)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current, payment_guard=guard), prefix='/api')
    before = deepcopy(db.rows)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        result = await client.request(method, URL + path, json=body) if method == 'POST' else await client.get(URL + path)
    assert db.rows == before
    provider.assert_not_called(); guard.assert_not_called()
    if trap_lock: lock.assert_not_called()
    return result


@pytest.mark.parametrize('state', ['processing', 'provider_pending'])
def test_authorized_preview_exposes_only_observation_tuple(monkeypatch, state):
    db, actor = fixture(); db.rows['invoices'][0]['financial_command']['state'] = state
    result = asyncio.run(request(db, actor, monkeypatch, path='/payment-preview', method='GET'))
    assert result.status_code == 200
    assert result.json()['pending_claim'] == EXPECTED
    assert 'financial_command' not in result.text and 'acct_trainer' not in result.text
    assert result.json()['financial_projection']['collection_hold'] == commands.BUSY


@pytest.mark.parametrize('state, words', [
    ({'payout_eligibility': {'admin_hold': {'active': True}, 'stripe_status': 'eligible'}},
     "This trainer can't take new payments while EquineSync reviews the account."),
    ({'stripe_connect_status': 'pending'}, 'This trainer has not completed payment onboarding yet.')])
def test_a_trainer_who_cannot_take_payments_is_called_a_trainer_in_the_preview_and_at_checkout(monkeypatch, state, words):
    db, actor = fixture()
    db.rows['invoices'][0].pop('financial_command')
    ready = asyncio.run(request(db, actor, monkeypatch, path='/payment-preview', method='GET'))
    assert ready.json()['collection_hold'] is None and ready.json()['collectable'] is True, ready.text
    next(u for u in db.rows['users'] if u['id'] == 'trainer').update(state)
    preview = asyncio.run(request(db, actor, monkeypatch, path='/payment-preview', method='GET'))
    assert preview.status_code == 200 and preview.json()['collection_hold'] == words, preview.text
    assert preview.json()['collectable'] is False
    refused = asyncio.run(request(db, actor, monkeypatch, body={'expected_pending_claim': EXPECTED}))
    assert (refused.status_code, refused.json()) == (409, {'detail': words})


def test_guarded_pending_uses_existing_projection_denial_and_is_repeatable_without_effects(monkeypatch):
    db, actor = fixture()
    for _ in range(2):
        result = asyncio.run(request(db, actor, monkeypatch, body={'expected_pending_claim': EXPECTED}))
        assert result.status_code == 409
        assert result.json() == {'detail': payments.project_invoice(db.rows['invoices'][0])['collection_hold']}


@pytest.mark.parametrize('change', ['missing', 'replaced', 'revision', 'expired', 'settled', 'paid', 'returned', 'other_kind', 'invalid_ledger'])
def test_changed_observation_never_starts_another_payment(monkeypatch, change):
    db, actor = fixture(); row = db.rows['invoices'][0]
    if change == 'missing': row['financial_command'] = None
    elif change == 'replaced': row['financial_command']['id'] = OTHER
    elif change == 'revision': row['financial_revision'] = 2
    elif change in {'expired', 'settled'}: row['financial_command']['state'] = change
    elif change == 'paid': row['status'] = 'paid'
    elif change == 'returned': row['settlement_status'] = 'returned'
    elif change == 'other_kind': row['financial_command']['kind'] = 'refund'
    else: row['financial_ledger']['issued_cents'] = 9999
    result = asyncio.run(request(db, actor, monkeypatch, body={'expected_pending_claim': EXPECTED}))
    assert result.status_code == 409
    assert result.json()['detail']['code'] == 'payment_observation_changed'
    preview = asyncio.run(request(db, actor, monkeypatch, path='/payment-preview', method='GET'))
    if change in {'revision', 'replaced'}:
        assert preview.json()['pending_claim'] != EXPECTED
    else:
        assert preview.json()['pending_claim'] is None


@pytest.mark.parametrize('change,code', [('wrong_payer', 404), ('foreign', 404), ('revoked', 409),
    ('source', 409), ('beneficiary', 409), ('account', 409), ('minor', 403), ('role', 409)])
def test_current_authority_is_rechecked_before_observation(monkeypatch, change, code):
    db, actor = fixture()
    if change == 'wrong_payer': db.rows['invoices'][0]['owner_id'] = 'other'
    elif change == 'foreign': db.rows['invoices'][0]['barn_id'] = 'other'
    elif change == 'revoked': db.rows[tba.AGREEMENTS][0]['status'] = 'revoked'
    elif change == 'source': db.rows[tba.AGREEMENTS][0]['versions'][0]['accepted_source_hash'] = 'changed'
    elif change == 'beneficiary': db.rows['horses'][0]['status'] = 'inactive'
    elif change == 'account': db.rows['invoices'][0]['issuer_connect_account_id'] = 'acct_changed'
    elif change == 'minor': actor['minor_status'] = 'minor'
    else: db.rows['users'][0]['role'] = 'groom'
    result = asyncio.run(request(db, actor, monkeypatch, body={'expected_pending_claim': EXPECTED}))
    assert result.status_code == code, result.text
    assert CLAIM not in result.text


@pytest.mark.parametrize('value', [None, {}, {'id': 'not-a-uuid', 'financial_revision': 1},
    {'id': CLAIM, 'financial_revision': True}, {'id': CLAIM, 'financial_revision': '1'},
    {'id': CLAIM, 'financial_revision': 0}, {'id': CLAIM, 'financial_revision': 1, 'retry': True}])
def test_malformed_guard_is_not_silently_treated_as_ordinary_checkout(monkeypatch, value):
    db, actor = fixture()
    result = asyncio.run(request(db, actor, monkeypatch, body={'expected_pending_claim': value}))
    assert result.status_code == 422


def test_expiry_after_route_read_is_reobserved_without_permissive_fallthrough(monkeypatch):
    db, actor = fixture(); reads = 0
    def expiry(name, query):
        nonlocal reads
        if name == 'invoices':
            reads += 1
            if reads == 2: db.rows['invoices'][0]['financial_command'] = None
    db.on_read = expiry
    # The controlled concurrent change is the only write; all product writes are trapped.
    async def run():
        provider = Mock(side_effect=AssertionError('No provider'))
        monkeypatch.setattr(payments, 'stripe_live_session_enabled', lambda _: True)
        monkeypatch.setattr(payments, 'stripe_client', provider)
        monkeypatch.setattr(payments, 'authority_lock', Mock(side_effect=AssertionError('No lock')))
        app = FastAPI()
        async def current(): return actor
        app.include_router(build_router(db=db, get_current_user=current, payment_guard=AsyncMock()), prefix='/api')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            result = await client.post(URL + '/checkout', json={'expected_pending_claim': EXPECTED})
        assert result.status_code == 409 and result.json()['detail']['code'] == 'payment_observation_changed'
        assert reads >= 2
        provider.assert_not_called()
    asyncio.run(run())


def test_omitted_guard_keeps_ordinary_pending_projection_denial(monkeypatch):
    db, actor = fixture(); entered = []
    @asynccontextmanager
    async def lock(*args, **kwargs):
        entered.append(kwargs['action']); yield 'existing-program-lock'
    monkeypatch.setattr(payments, 'authority_lock', lock)
    result = asyncio.run(request(db, actor, monkeypatch, body={'payment_rail': 'card'}, trap_lock=False))
    assert result.status_code == 409 and result.json() == {'detail': commands.BUSY}
    assert entered == []  # Current financial holds now deny before the program lock.


@pytest.mark.parametrize('claim', ['malformed', {'id': 'bad', 'kind': 'checkout', 'state': 'provider_pending'}])
def test_legacy_invalid_claim_does_not_become_preview_metadata(monkeypatch, claim):
    db, actor = fixture(); db.rows['invoices'][0]['financial_command'] = claim
    result = asyncio.run(request(db, actor, monkeypatch, path='/payment-preview', method='GET'))
    assert result.status_code == 200 and result.json()['pending_claim'] is None
    assert result.json()['collectable'] is False


def test_authority_revoked_during_fresh_invoice_read_is_not_reported_as_matching_pending(monkeypatch):
    db, actor = fixture()
    def revoke(name, query):
        if name == 'invoices' and len([r for r in db.reads if r[0] == 'invoices']) == 2:
            db.rows[tba.AGREEMENTS][0]['status'] = 'revoked'
    db.on_read = revoke
    async def run():
        monkeypatch.setattr(payments, 'stripe_live_session_enabled', lambda _: True)
        provider = Mock(side_effect=AssertionError('No provider'))
        monkeypatch.setattr(payments, 'stripe_client', provider)
        monkeypatch.setattr(payments, 'authority_lock', Mock(side_effect=AssertionError('No lock')))
        app = FastAPI()
        async def current(): return actor
        app.include_router(build_router(db=db, get_current_user=current, payment_guard=AsyncMock()), prefix='/api')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            result = await client.post(URL + '/checkout', json={'expected_pending_claim': EXPECTED})
        assert result.status_code == 409
        assert result.json()['detail'] == 'Current billing responsibility must be reviewed before payment'
        provider.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize('rail', ['card', 'bank_transfer'])
def test_omitted_guard_keeps_successful_old_client_provider_contract(monkeypatch, rail):
    db, actor = fixture(); row = db.rows['invoices'][0]; row['financial_command'] = None
    entered = []
    @asynccontextmanager
    async def lock(*args, **kwargs):
        entered.append(kwargs['action']); yield 'program-command'
    claim = {'id': CLAIM, 'kind': 'checkout', 'state': 'processing'}
    claim_call = AsyncMock(return_value=claim)
    finish = AsyncMock()
    writes = []
    async def update(self, query, value):
        assert self.name == 'invoices'
        writes.append((query, value)); return SimpleNamespace(matched_count=1)
    monkeypatch.setattr(Collection, 'update_one', update, raising=False)
    monkeypatch.setattr(payments, 'authority_lock', lock)
    monkeypatch.setattr(payments.commands, 'claim', claim_call)
    monkeypatch.setattr(payments.commands, 'finish', finish)
    monkeypatch.setattr(payments, 'stripe_live_session_enabled', lambda _: True)
    create = Mock(return_value={'id': 'cs_existing_path', 'url': 'https://checkout.example.invalid'})
    client = Mock(return_value=SimpleNamespace(v1=SimpleNamespace(checkout=SimpleNamespace(sessions=SimpleNamespace(create=create)))))
    monkeypatch.setattr(payments, 'stripe_client', client)
    guard = AsyncMock()
    async def run():
        async def current(): return actor
        app = FastAPI(); app.include_router(build_router(db=db, get_current_user=current, payment_guard=guard), prefix='/api')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as http:
            result = await http.post(URL + '/checkout', json={'payment_rail': rail})
        assert result.status_code == 200 and result.json()['payment_status'] == 'pending'
    asyncio.run(run())
    assert entered == ['payer_checkout'] and create.call_count == 1 and len(writes) == 1
    guard.assert_awaited_once(); claim_call.assert_awaited_once()
    assert claim_call.call_args.kwargs['kind'] == 'checkout'
    assert create.call_args.kwargs['options']['idempotency_key'] == 'trainer-agreement-checkout:' + CLAIM
    params = create.call_args.kwargs['params']
    amount = payments.psf.charge_for_rail(payments.project_invoice(row)['quote'], rail)
    assert params['line_items'][0]['price_data']['unit_amount'] == amount['amount_cents']
    assert params['payment_intent_data']['transfer_data']['destination'] == 'acct_trainer'
    assert params['payment_intent_data']['application_fee_amount'] == amount['application_fee_cents']
    assert params['metadata']['financial_command_id'] == CLAIM
    assert writes[0][1]['$set']['settlement_status'] == 'awaiting_authorization'
    finish.assert_awaited_once_with(db, row, claim, state='provider_pending', session_id='cs_existing_path', release=False)
