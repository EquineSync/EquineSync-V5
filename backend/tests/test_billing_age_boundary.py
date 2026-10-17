"""Offline age-boundary regressions; fake storage/auth are not acceptance proof."""
import asyncio
from functools import wraps
from copy import deepcopy
from datetime import date
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from core import ai_invoice_drafts as bridge, billing_access, billing_age, billing_responsibility
from routes.ai_invoice_drafts import build_router
from test_ai_invoice_draft_bridge import DB


def run_async(function):
    @wraps(function)
    def invoke(*args, **kwargs):
        return asyncio.run(function(*args, **kwargs))
    return invoke


@pytest.fixture(autouse=True)
def fixed_calendar(monkeypatch):
    monkeypatch.setattr('core.minor_safety._today_utc', lambda: date(2026, 10, 17))


@pytest.mark.parametrize('status', ['minor', 'malformed', 'unknown', 'under_13', 'minor_13_to_17', ' ADULT? ', False, 0, [], {}])
def test_explicit_nonadult_or_malformed_status_blocks_every_financial_role(status):
    for role in billing_access.STAFF_ROLES | billing_access.PAYER_ROLES:
        with pytest.raises(HTTPException) as denied:
            billing_access.billing_access({'role': role, 'minor_status': status, 'birthdate': '1985-01-01'})
        assert denied.value.status_code == 403


@pytest.mark.parametrize('born', ['2011-10-01', '2008-10-18', '2030-01-01', 'not-a-date', '1985-02-30', '19850101', '1985-W01-1', '1985-01-01junk', '1985-01-01T12:00:00Z', False, 0, [], {}])
def test_provided_minor_future_or_invalid_dob_overrides_adult_label(born):
    assert billing_access.is_minor_account({'minor_status': 'adult', 'birthdate': born})


@pytest.mark.parametrize('user', [{}, {'minor_status': None}, {'minor_status': ''}, {'minor_status': '  ', 'birthdate': ' '}, {'minor_status': 'adult'}, {'minor_status': ' ADULT ', 'birthdate': ' 1985-01-01 '}, {'birthdate': '2008-10-17'}])
def test_governed_legacy_absence_and_current_adult_calendar_are_preserved(user):
    assert billing_access.billing_access({'role': 'barn_manager', **user}) == 'staff'
    assert billing_access.billing_access({'role': 'horse_owner', **user}) == 'payer'


def test_utc_eighteenth_birthday_and_leap_calendar(monkeypatch):
    assert not billing_access.is_minor_account({'birthdate': '2008-10-17'})
    assert billing_access.is_minor_account({'birthdate': '2008-10-18'})
    monkeypatch.setattr('core.minor_safety._today_utc', lambda: date(2026, 2, 28))
    assert billing_access.is_minor_account({'birthdate': '2008-02-29'})
    monkeypatch.setattr('core.minor_safety._today_utc', lambda: date(2026, 3, 1))
    assert not billing_access.is_minor_account({'birthdate': '2008-02-29'})
    assert billing_access.is_minor_account({'birthdate': '2007-02-29'})


@pytest.fixture
def actor_store(monkeypatch):
    db = DB()
    user = {'id': 'manager', 'barn_id': 'barn', 'role': 'barn_manager', 'minor_status': 'adult', 'birthdate': '1985-01-01'}
    db.users.rows = [deepcopy(user)]
    async def fresh(store, supplied):
        return await store.users.find_one({'id': supplied['id']})
    monkeypatch.setattr('core.ai_workflows.current_actor', fresh)
    monkeypatch.setenv('AI_BILLING_DRAFTS_ENABLED', 'true')
    return db, user


@run_async
@pytest.mark.parametrize('changes', [
    {'minor_status': 'minor', 'birthdate': '2011-10-01'},
    {'minor_status': 'adult', 'birthdate': '2011-10-01'},
    {'minor_status': 'adult', 'birthdate': 'invalid'},
    {'minor_status': 'minor_13_to_17'}, {'minor_status': 'under_13'},
    {'minor_status': 'unknown'}, {'minor_status': 'unexpected'},
])
async def test_ai_capability_and_context_deny_before_financial_reads(actor_store, changes):
    db, user = actor_store
    db.users.rows[0].update(changes)
    app = FastAPI()
    generation, invoice = AsyncMock(side_effect=AssertionError('No model call')), AsyncMock(side_effect=AssertionError('No invoice'))
    app.include_router(build_router(db=db, get_current_user=lambda: user, create_job=generation, create_invoice=invoice), prefix='/api')
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://offline') as client:
        caps = await client.get('/api/billing/ai-invoice-drafts/capabilities')
        assert caps.status_code == 200 and caps.json()['available'] is False
        assert caps.json()['manual_path'] is None
        response = await client.post('/api/billing/ai-invoice-drafts/context', json={'owner_id': 'payer', 'service_from': '2026-10-01', 'service_through': '2026-10-31'})
        assert response.status_code == 403
    assert set(db.collections) <= {'users', 'student_profiles', 'riders', 'account_memberships', 'billing_age_confirmations'}
    generation.assert_not_called(); invoice.assert_not_called()


@run_async
@pytest.mark.parametrize('collection,linked', [
    ('student_profiles', {'user_id': 'manager', 'minor_status': 'minor_13_to_17'}),
    ('student_profiles', {'user_id': 'manager', 'minor_status': 'adult', 'birthdate': '2011-10-01'}),
    ('student_profiles', {'user_id': 'manager', 'minor_status': 'adult', 'birthdate': '1985-02-30'}),
    ('student_profiles', {'user_id': 'manager', 'birthdate': ' '}),
    ('riders', {'rider_user_id': 'manager', 'birthdate': ' ', 'age': 15}),
    ('riders', {'rider_user_id': 'manager', 'age': 15}),
    ('riders', {'student_user_id': 'manager', 'minor_status': 'unknown'}),
])
async def test_linked_self_identity_conflicts_hide_ai_and_management_capabilities(actor_store, collection, linked):
    db, user = actor_store
    db[collection].rows = [{'id': 'identity', 'barn_id': 'other', **linked}]
    with pytest.raises(HTTPException) as denied:
        await bridge.current_actor(db, user)
    assert denied.value.status_code == 403
    result = await billing_responsibility.capabilities(db, user)
    assert not any(result.values())
    assert set(db.collections) <= {'users', 'student_profiles', 'riders', 'account_memberships', 'billing_age_confirmations'}


@run_async
async def test_guardian_children_and_paying_account_links_are_not_self_identity(actor_store):
    db, user = actor_store
    db.student_profiles.rows = [{'id': 'child', 'guardian_user_id': 'manager', 'minor_status': 'under_13'}]
    db.riders.rows = [{'id': 'paid-child', 'account_user_id': 'manager', 'minor_status': 'under_13'}]
    assert (await bridge.current_actor(db, user))['id'] == 'manager'


@run_async
async def test_ai_requires_current_eligible_adult_even_when_shared_legacy_absence_allows(actor_store):
    db, user = actor_store
    db.users.rows[0].pop('minor_status'); db.users.rows[0].pop('birthdate')
    assert not billing_access.is_minor_account(db.users.rows[0])
    with pytest.raises(HTTPException) as denied:
        await bridge.current_actor(db, user)
    assert denied.value.status_code == 403


@run_async
async def test_age_conflict_revocation_holds_existing_private_command_receipt(actor_store):
    db, user = actor_store
    row = {'_id': 'command', 'id': 'command', 'state': 'completed', 'barn_id': 'barn', 'actor_id': 'manager'}
    db[bridge.COMMANDS].rows = [deepcopy(row)]
    db.student_profiles.rows = [{'id': 'identity', 'user_id': 'manager', 'birthdate': '2011-10-01'}]
    service = bridge.Bridge(db, AsyncMock(), AsyncMock())
    with pytest.raises(HTTPException) as denied:
        await service.command(user, 'proposal', 'command')
    assert denied.value.status_code == 403
    assert db[bridge.COMMANDS].rows == [row]


@run_async
async def test_management_capabilities_preserve_absent_age_legacy_without_conflict(actor_store, monkeypatch):
    db, user = actor_store
    user.pop('minor_status'); user.pop('birthdate'); db.users.rows = [deepcopy(user)]
    monkeypatch.setattr('core.financial_disclosure.historical_invoices', AsyncMock(return_value=[]))
    monkeypatch.setattr('core.trainer_billing_authority.can_discover_workspace', AsyncMock(return_value=False))
    monkeypatch.setattr('core.billing_draft_preparation.available', AsyncMock(return_value=False))
    result = await billing_responsibility.capabilities(db, user)
    assert result['manage_invoices'] and result['manage_responsibilities']
    assert not result['review_responsibility']


@run_async
@pytest.mark.parametrize('changes', [
    {'minor_status': 'minor', 'birthdate': '2011-10-01'},
    {'minor_status': 'adult', 'birthdate': '2011-10-01'},
    {'minor_status': 'adult', 'birthdate': 'invalid'},
    {'minor_status': 'minor_13_to_17'}, {'minor_status': 'under_13'},
    {'minor_status': False},
])
async def test_ordinary_billing_lists_and_payer_choices_refuse_age_conflict_before_reads(actor_store, changes):
    from routes.billing import build_router as billing_router
    db, user = actor_store
    user.update(changes)
    app = FastAPI()
    app.include_router(billing_router(db=db, get_current_user=lambda: user,
        list_collection=None, clean=lambda row: row, new_id=lambda: 'unused'), prefix='/api')
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://offline') as client:
        for path in ('/api/invoices', '/api/invoices/payers', '/api/billing/connect/status'):
            response = await client.get(path)
            assert response.status_code == 403 and response.json() == {'detail': billing_access.REFUSAL}
    assert set(db.collections) == {'users'}


@run_async
@pytest.mark.parametrize('role', ['horse_owner', 'parent'])
async def test_self_declared_payer_eligibility_still_requires_its_exact_evidence(actor_store, role):
    db, user = actor_store
    user.update(role=role)
    user.pop('minor_status'); user.pop('birthdate'); db.users.rows = [deepcopy(user)]
    lookup = AsyncMock(return_value=None)
    db[billing_age.COLLECTION].find_one = lookup
    assert not await billing_age.eligible(db, user)
    query = lookup.await_args.args[0]
    assert query['actor_id'] == 'manager' and query['barn_id'] == 'barn'
    assert query['policy_id'] == billing_age.POLICY_ID and query['status'] == 'active'
    assert query['method'] == 'self_declared' and query['accuracy_attested'] is True
    lookup.return_value = {'_id': billing_age.evidence_key('manager', 'barn')}
    assert await billing_age.eligible(db, user)
    db.student_profiles.rows = [{'id': 'self', 'user_id': 'manager', 'birthdate': '2011-10-01'}]
    assert not await billing_age.eligible(db, user)
