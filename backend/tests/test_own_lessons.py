"""Actual ASGI + isolated loopback Mongo reads; no providers or shared fixtures."""
import asyncio
from copy import deepcopy
from datetime import date
import os
from urllib.parse import urlparse
from uuid import uuid4

import httpx
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient
import pytest
from core import own_lessons
from routes.own_lessons import build_router


async def scenario(check):
    url = os.getenv('OWN_LESSONS_TEST_MONGO_URL')
    if not url:
        pytest.skip('Set OWN_LESSONS_TEST_MONGO_URL to isolated loopback Mongo')
    parsed = urlparse(url)
    if parsed.scheme != 'mongodb' or parsed.hostname not in {'127.0.0.1', 'localhost'} or parsed.username or parsed.password or ',' in parsed.netloc:
        raise RuntimeError('Only loopback Mongo is permitted')
    mongo = AsyncIOMotorClient(url, serverSelectionTimeoutMS=1500)
    db = mongo['es_own_lessons_' + uuid4().hex]
    actors = {name: {'id': name, 'barn_id': 'a', 'role': role, 'minor_status': age, 'full_name': name} for name, role, age in [
        ('minor', 'rider', 'minor_13_to_17'), ('rider', 'rider', 'adult'), ('guardian', 'parent', 'adult'),
        ('other', 'parent', 'adult'), ('payer', 'horse_owner', 'adult'), ('trainer', 'trainer', 'adult'), ('manager', 'barn_manager', 'adult')]}
    actors['foreign'] = {'id': 'foreign', 'barn_id': 'b', 'role': 'rider', 'minor_status': 'adult'}
    await db.users.insert_many(deepcopy(list(actors.values())))
    await db.barns.insert_many([{'id': 'a'}, {'id': 'b'}])
    await db.student_profiles.insert_many([{'id': 's-' + name, 'barn_id': 'a', 'minor_status': actors[name]['minor_status'], 'linked_user_id': name} for name in ['minor', 'rider']])
    await db.riders.insert_many([{'id': 'r-' + name, 'barn_id': 'a', 'full_name': name, 'student_profile_id': 's-' + name, 'minor_status': actors[name]['minor_status']} for name in ['minor', 'rider']])
    await db.guardian_links.insert_one({'id': 'link', 'barn_id': 'a', 'guardian_user_id': 'guardian', 'student_profile_id': 's-minor', 'status': 'active', 'consent_status': 'granted', 'authority_scopes': ['LESSON_PARTICIPATION']})
    for name in ['minor', 'rider']:
        await db.lessons.insert_one({'id': 'l-' + name, 'barn_id': 'a', 'rider_id': 'r-' + name, 'start_time': '2026-11-02T17:00:00-06:00', 'duration_min': 45, 'trainer_name': 'Trainer', 'completed': False,
            'notes': 'SECRET-INTERNAL', 'completion_notes': 'SECRET-NOTES', 'price_cents': 10000, 'owner_id': 'SECRET-PAYER', 'stripe_id': 'SECRET-PROVIDER'})
        await db.trainer_package_purchases.insert_one({'id': 'p-' + name, 'barn_id': 'a', 'rider_id': 'r-' + name, 'trainer_user_id': 'trainer', 'package_name': 'Ten lessons', 'status': 'active', 'lesson_credits_total': 10, 'lesson_credits_remaining': 7,
            'purchased_by_user_id': 'SECRET-PAYER', 'amount_cents': 99999, 'stripe_payment_intent_id': 'SECRET-PROVIDER'})
    await db.trainer_billing_programs.insert_one({'id': 'program', 'barn_id': 'a', 'trainer_user_id': 'trainer', 'status': 'active', 'name': 'Weekly program'})
    await db.trainer_billing_agreements.insert_one({'id': 'agreement', 'barn_id': 'a', 'program_id': 'program', 'trainer_user_id': 'trainer', 'status': 'active', 'versions': [
        {'version': 1, 'status': 'accepted', 'effective_from': '2020-01-01', 'effective_through': None, 'beneficiary': {'id': 'r-rider', 'kind': 'rider'},
         'payer_user_id': 'payer', 'accepted_by': 'payer', 'source_hash': 'verified-source', 'accepted_source_hash': 'verified-source', 'allowance_count': 2, 'allowance_unit': 'private lessons', 'allowance_period': 'weekly',
         'reviewed_terms': 'SECRET-TERMS', 'price_cents': 99999, 'pricing_disclosure': {'total': 111111}, 'source_reference': 'SECRET-SOURCE'}]})
    holder = {'actor': actors['rider']}
    async def current(): return deepcopy(holder['actor'])
    app = FastAPI(); app.include_router(build_router(db=db, get_current_user=current), prefix='/api')
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://isolated') as client:
            await check(client, db, actors, holder)
    finally:
        await mongo.drop_database(db.name); mongo.close()


@pytest.mark.parametrize('actor,expected', [('rider', 'r-rider'), ('minor', 'r-minor'), ('guardian', 'r-minor')])
def test_current_participant_and_guardian_get_only_safe_own_records(actor, expected):
    async def run(c, db, actors, holder):
        holder['actor'] = actors[actor]
        result = await c.get('/api/my-lessons')
        assert result.status_code == 200 and result.headers['cache-control'] == 'no-store'
        assert 'Authorization' in result.headers['vary']
        data = result.json()
        assert data['riders'] == [{'id': expected, 'name': actor if actor != 'guardian' else 'minor'}]
        assert {r['rider_id'] for r in data['lessons']} == {expected}
        assert {r['rider_id'] for r in data['allowances']} == {expected}
        assert not any(s in result.text for s in ['SECRET', 'price', 'payer', 'purchased_by', 'stripe', 'pricing_disclosure', 'invoice'])
        package = next(r for r in data['allowances'] if r['kind'] == 'package_credits')
        assert package['remaining'] == 7 and package['total'] == 10
        if actor == 'rider':
            contract = next(r for r in data['allowances'] if r['kind'] == 'contract_allowance')
            assert contract['count'] == 2 and 'remaining' not in contract
        assert (await c.post('/api/my-lessons', json={})).status_code == 405
        assert await db.invoices.count_documents({}) == 0
    asyncio.run(scenario(run))


def test_a_guardian_who_did_not_buy_the_package_reads_how_many_credits_were_removed_and_never_why(monkeypatch):
    monkeypatch.setenv('TRAINING_FEATURES', 'lessons,packages')

    async def run(c, db, actors, holder):
        await db.trainer_package_purchases.update_one({'id': 'p-minor'}, {'$set': {'removed_credits': 3, 'credit_corrections': [
            {'id': 'c1', 'kind': 'removed', 'credits': 3, 'reason': 'SECRET-REASON', 'by_user_id': 'trainer', 'request_id': 'SECRET-REQUEST',
             'at': '2026-10-01T12:00:00+00:00', 'remaining_before': 10, 'remaining_after': 7}]}})
        holder['actor'] = actors['guardian']
        result = await c.get('/api/my-lessons')
        assert result.status_code == 200, result.text
        packages = [r for r in result.json()['allowances'] if r['kind'] == 'package_credits']
        assert [(r['id'], r['total'], r['remaining'], r.get('removed_credits')) for r in packages] == [('package:p-minor', 10, 7, 3)]
        assert packages[0]['source']['can_open'] is False
        assert 'SECRET' not in result.text and 'credit_corrections' not in result.text
    asyncio.run(scenario(run))


@pytest.mark.parametrize('actor', ['other', 'foreign', 'payer'])
def test_unrelated_account_or_barn_or_payer_alone_has_no_operational_record(actor):
    async def run(c, db, actors, holder):
        holder['actor'] = actors[actor]
        response = await c.get('/api/my-lessons')
        assert response.status_code == 200
        assert response.json() == {'riders': [], 'lessons': [], 'allowances': [], 'barn_timezone': 'America/New_York', 'lesson_requests_available': False, 'practice_available': False}
    asyncio.run(scenario(run))


@pytest.mark.parametrize('change', [
    {'status': 'revoked'}, {'disputed': True}, {'suspended': True}, {'expires_at': '2020-01-01T00:00:00Z'},
    {'authority_scopes': []}, {'restricted_scopes': ['LESSON_PARTICIPATION']}, {'restricted_workflows': ['lesson_ready']},
    {'consent_status': 'pending'}, {'barn_id': 'b'},
])
def test_guardian_relationship_fails_closed_without_hiding_childs_own_access(change):
    async def run(c, db, actors, holder):
        await db.guardian_links.update_one({'id': 'link'}, {'$set': change})
        holder['actor'] = actors['guardian']
        assert (await c.get('/api/my-lessons')).json() == {'riders': [], 'lessons': [], 'allowances': [], 'barn_timezone': 'America/New_York', 'lesson_requests_available': False, 'practice_available': False}
        holder['actor'] = actors['minor']
        assert (await c.get('/api/my-lessons')).json()['riders'][0]['id'] == 'r-minor'
    asyncio.run(scenario(run))


def test_link_revoked_during_pending_read_cannot_release_former_child_data(monkeypatch):
    original = own_lessons._trainer_current
    async def run(c, db, actors, holder):
        async def delayed(db, user, trainer):
            await db.guardian_links.update_one({'id': 'link'}, {'$set': {'status': 'revoked'}})
            return await original(db, user, trainer)
        monkeypatch.setattr(own_lessons, '_trainer_current', delayed)
        holder['actor'] = actors['guardian']
        assert (await c.get('/api/my-lessons')).json() == {'riders': [], 'lessons': [], 'allowances': [], 'barn_timezone': 'America/New_York', 'lesson_requests_available': False, 'practice_available': False}
    asyncio.run(scenario(run))


@pytest.mark.parametrize('change', [{'status': 'revoked'}, {'versions.0.status': 'pending'}, {'versions.0.accepted_source_hash': 'different'}, {'versions.0.accepted_by': 'other'}, {'versions.0.effective_through': '2020-12-31'}, {'versions.0.beneficiary.id': 'r-minor'}])
def test_contract_terms_are_not_shown_without_exact_current_accepted_beneficiary(change):
    async def run(c, db, actors, holder):
        await db.trainer_billing_agreements.update_one({'id': 'agreement'}, {'$set': change})
        data = (await c.get('/api/my-lessons')).json()
        assert not any(r['kind'] == 'contract_allowance' for r in data['allowances'])
        assert data['lessons']
    asyncio.run(scenario(run))


@pytest.mark.parametrize('change', [{'lesson_credits_remaining': -1}, {'lesson_credits_remaining': 11}, {'lesson_credits_remaining': '7'}, {'financial_effect': {'state': 'pending'}}, {'status': 'pending'}, {'status': 'refunded'}, {'settlement_status': 'processing'}, {'settlement_status': 'awaiting_authorization'}, {'settlement_status': 'returned'}, {'refunded_credits': 4}])
def test_held_or_invalid_package_balance_is_not_claimed_as_remaining(change):
    async def run(c, db, actors, holder):
        await db.trainer_package_purchases.update_one({'id': 'p-rider'}, {'$set': change})
        data = (await c.get('/api/my-lessons')).json()
        assert not any(r['kind'] == 'package_credits' for r in data['allowances'])
        assert data['lessons']
    asyncio.run(scenario(run))


@pytest.mark.parametrize('actor', ['manager', 'trainer'])
def test_staff_route_does_not_gain_a_family_wide_read(actor):
    async def run(c, db, actors, holder):
        holder['actor'] = actors[actor]
        assert (await c.get('/api/my-lessons')).status_code == 403
    asyncio.run(scenario(run))


def test_contract_revoked_during_party_review_is_not_released(monkeypatch):
    original = own_lessons.subject
    async def run(c, db, actors, holder):
        async def changed(db, user, payer, kind, subject_id):
            result = await original(db, user, payer, kind, subject_id)
            await db.trainer_billing_agreements.update_one({'id': 'agreement'}, {'$set': {'status': 'revoked'}})
            return result
        monkeypatch.setattr(own_lessons, 'subject', changed)
        data = (await c.get('/api/my-lessons')).json()
        assert not any(r['kind'] == 'contract_allowance' for r in data['allowances'])
        assert data['lessons']
    asyncio.run(scenario(run))


def test_disabled_current_payer_holds_contract_projection_without_removing_lessons():
    async def run(c, db, actors, holder):
        await db.users.update_one({'id': 'payer'}, {'$set': {'disabled': True}})
        data = (await c.get('/api/my-lessons')).json()
        assert not any(r['kind'] == 'contract_allowance' for r in data['allowances'])
        assert data['lessons']
    asyncio.run(scenario(run))


def test_concurrent_refund_hold_does_not_release_previous_credit_balance(monkeypatch):
    original = own_lessons._trainer_current
    async def run(c, db, actors, holder):
        async def changed(db, user, trainer):
            await db.trainer_package_purchases.update_one({'id': 'p-rider'}, {'$set': {'financial_effect': {'state': 'pending'}, 'lesson_credits_remaining': 0}})
            return await original(db, user, trainer)
        monkeypatch.setattr(own_lessons, '_trainer_current', changed)
        data = (await c.get('/api/my-lessons')).json()
        assert not any(r['kind'] == 'package_credits' for r in data['allowances'])
        assert data['lessons']
    asyncio.run(scenario(run))
