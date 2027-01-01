"""Loopback replica-set tests; no providers, production records or messages."""
import asyncio
import os
from copy import deepcopy
from datetime import date, timedelta
from urllib.parse import urlparse
from uuid import uuid4
from unittest.mock import AsyncMock
import httpx
import pytest
from fastapi import FastAPI, HTTPException
from motor.motor_asyncio import AsyncIOMotorClient
from core import trainer_billing_authority as tba
from core.helpers import clean, new_id
from routes.billing import build_router
from routes.recurring_charges import build_router as recurring_router


def test_trainer_proposal_draft_accepts_raw_partial_period_fields():
    from core.input_recovery import validate_payload

    for raw_count in ("", "0", "8"):
        validate_payload("trainer_billing_binding", {
            "form": {"proration_method": "custom", "custom_count": raw_count},
            "pendingCreate": None,
        })


@pytest.mark.parametrize("rate", ["", "1", "2"])
def test_trainer_proposal_draft_keeps_the_group_lesson_rate(rate):
    """FF-14-R002: the form's group rate is a draft field, so a proposal that chose one can be saved before it is sent."""
    from core.input_recovery import validate_payload

    try:
        validate_payload("trainer_billing_binding", {"form": {"group_lesson_quarters": rate}, "pendingCreate": None})
    except HTTPException as refused:
        pytest.fail(f"A draft whose group lesson rate is {rate!r} was refused ({refused.status_code}): "
                    "group_lesson_quarters must stay a draft field of the trainer's billing form.")


def terms(**changes):
    return {'request_id': 'binding-request-001', 'program_id': None, 'program_name': 'North trainer program', 'agreement_id': None,
        'payer_user_id': 'payer', 'beneficiary': {'kind': 'rider', 'id': 'rider'}, 'source_reference': 'signed-source-2026',
        'source_version': '1', 'reviewed_terms': 'Reviewed monthly agreement provides two private lessons each week for the named rider.',
        'price_cents': 30000, 'currency': 'USD', 'cadence': 'monthly', 'allowance_count': 2, 'allowance_unit': 'private lessons',
        'allowance_period': 'weekly', 'effective_from': '2020-01-01', 'effective_through': None, 'issuer_review_confirmed': True, **changes}


async def scenario(callback, monkeypatch, *, review_aging=True):
    url = os.getenv('TRAINER_BINDING_TEST_MONGO_URL') or os.getenv('PAYER_TEST_MONGO_URL') or os.getenv('INPUT_RECOVERY_TEST_MONGO_URL')
    if not url:
        pytest.skip('Set TRAINER_BINDING_TEST_MONGO_URL to an isolated loopback replica set')
    parsed = urlparse(url)
    if parsed.scheme != 'mongodb' or parsed.hostname not in {'127.0.0.1', 'localhost'} or parsed.username or parsed.password or ',' in parsed.netloc:
        raise RuntimeError('Only isolated loopback Mongo is permitted')
    client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=1500)
    db = client['es_trainer_binding_' + uuid4().hex]
    actors = {name: {'id': name, 'role': role, 'barn_id': 'barn', 'minor_status': 'adult', 'full_name': name} for name, role in [
        ('trainer', 'trainer'), ('othertrainer', 'trainer'), ('payer', 'rider'), ('guardian', 'parent'), ('facility', 'barn_owner'), ('groom', 'groom')]}
    await db.users.insert_many(list(actors.values()))
    await db.barns.insert_one({'id': 'barn', 'name': 'Host facility'})
    await db.riders.insert_one({'id': 'rider', 'barn_id': 'barn', 'full_name': 'Adult rider without horse', 'minor_status': 'adult', 'account_user_id': 'payer'})
    holder = {'actor': actors['trainer']}
    async def current(): return dict(holder['actor'])
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current, list_collection=None, clean=clean, new_id=new_id), prefix='/api')
    from routes.barn_invoice_payments import build_router as webhook_router
    app.include_router(webhook_router(db=db), prefix='/api')
    app.include_router(recurring_router(db=db, get_current_user=current, clean=clean, new_id=new_id), prefix='/api')
    monkeypatch.setattr('routes.billing.audit.record', AsyncMock())
    monkeypatch.setattr('routes.billing.mailer_send', AsyncMock(side_effect=AssertionError('No message provider')))
    monkeypatch.setattr('routes.billing.stripe_client', lambda *_: (_ for _ in ()).throw(AssertionError('No payment provider')))
    try:
        from tests.invoice_aging_client import ReviewedInvoiceAsyncClient
        client_type = ReviewedInvoiceAsyncClient if review_aging else httpx.AsyncClient
        async with client_type(transport=httpx.ASGITransport(app=app), base_url='http://test') as c:
            await callback(c, db, actors, holder)
    finally:
        await client.drop_database(db.name)
        client.close()


async def create(c, **changes):
    result = await c.post('/api/billing/trainer-bindings', json=terms(**changes))
    assert result.status_code == 200, result.text
    return result.json()


async def accepted(c, actors, holder, **changes):
    row = await create(c, **changes)
    holder['actor'] = actors[changes.get('payer_user_id', 'payer')]
    result = await c.post(f"/api/billing/trainer-bindings/agreements/{row['agreement_id']}/respond", json={'version': row['version'], 'accept': True, 'confirmed': True})
    assert result.status_code == 200, result.text
    holder['actor'] = actors['trainer']
    return row


def record(row, **changes):
    return {'trainer_program_id': row['program_id'], 'trainer_agreement_id': row['agreement_id'], 'trainer_agreement_version': row['version'],
        'owner_id': 'payer', 'beneficiary': {'kind': 'rider', 'id': 'rider'}, **changes}


def test_no_horse_rider_exact_acceptance_and_receipt_without_effects(monkeypatch):
    async def run(c, db, actors, holder):
        row = await create(c)
        with pytest.raises(HTTPException):
            await tba.resolve_binding(db, actors['trainer'], record(row), action='issue_invoice', service_from=date.today().isoformat())
        holder['actor'] = actors['payer']
        url = f"/api/billing/trainer-bindings/agreements/{row['agreement_id']}/respond"
        assert (await c.post(url, json={'version': 1, 'accept': True, 'confirmed': False})).status_code == 422
        assert (await c.post(url, json={'version': 1, 'accept': True, 'confirmed': True})).status_code == 200
        resolved = await tba.resolve_binding(db, actors['trainer'], record(row), action='draft_invoice', service_from=date.today().isoformat())
        assert resolved['version']['price_cents'] == 30000 and not resolved['effect_ready']
        holder['actor'] = actors['trainer']
        before = await db[tba.AGREEMENTS].find_one({'id': row['agreement_id']})
        receipt = await c.get('/api/billing/trainer-bindings/receipts/binding-request-001')
        assert receipt.json()['agreement_id'] == row['agreement_id'] and receipt.headers['cache-control'] == 'no-store'
        assert before == await db[tba.AGREEMENTS].find_one({'id': row['agreement_id']})
        assert await db.invoices.count_documents({}) == await db.notifications.count_documents({}) == 0
    asyncio.run(scenario(run, monkeypatch))


def test_exact_current_parties_discover_agreements_without_invoice_or_payment_rights(monkeypatch):
    async def run(c, db, actors, holder):
        caps = await tba.br.capabilities(db, actors['trainer'])
        assert caps['trainer_agreements'] and not caps['my_bills']
        assert not (await tba.br.capabilities(db, actors['payer']))['trainer_agreements']
        row = await create(c)
        caps = await tba.br.capabilities(db, actors['payer'])
        assert caps['trainer_agreements'] and not caps['my_bills'] and not caps['manage_invoices']
        assert not (await tba.br.capabilities(db, actors['facility']))['trainer_agreements']
        holder['actor'] = actors['payer']
        assert (await c.post(f"/api/billing/trainer-bindings/agreements/{row['agreement_id']}/respond", json={'version': 1, 'accept': True, 'confirmed': True})).status_code == 200
        assert (await tba.br.capabilities(db, actors['payer']))['trainer_agreements']
        await db[tba.PROGRAMS].update_one({'id': row['program_id']}, {'$set': {'status': 'revoked'}})
        assert not (await tba.br.capabilities(db, actors['payer']))['trainer_agreements']
        await db.users.update_one({'id': 'trainer'}, {'$set': {'role': 'rider'}})
        assert not (await tba.br.capabilities(db, actors['trainer']))['trainer_agreements']
    asyncio.run(scenario(run, monkeypatch))


def test_concurrent_duplicate_request_single_binding_and_payload_conflict(monkeypatch):
    async def run(c, db, actors, holder):
        results = await asyncio.gather(*[c.post('/api/billing/trainer-bindings', json=terms()) for _ in range(5)])
        assert any(r.status_code == 200 for r in results)
        assert all(r.status_code in {200, 409} for r in results), [r.text for r in results]
        assert await db[tba.PROGRAMS].count_documents({}) == await db[tba.AGREEMENTS].count_documents({}) == await db[tba.RECEIPTS].count_documents({}) == 1
        assert (await c.post('/api/billing/trainer-bindings', json=terms(price_cents=50000))).status_code == 409
        assert (await c.get('/api/billing/trainer-bindings/receipts/binding-request-001')).json()['state'] == 'complete'
    asyncio.run(scenario(run, monkeypatch))


def test_another_trainer_or_facility_cannot_use_or_view_program(monkeypatch):
    async def run(c, db, actors, holder):
        row = await accepted(c, actors, holder)
        for name in ['othertrainer', 'facility', 'groom']:
            with pytest.raises(HTTPException):
                await tba.resolve_binding(db, actors[name], record(row), action='issue_invoice', service_from=date.today().isoformat())
            holder['actor'] = actors[name]
            workspace = await c.get('/api/billing/trainer-bindings')
            assert workspace.json()['agreements'] == []
        holder['actor'] = actors['othertrainer']
        assert (await c.post('/api/billing/trainer-bindings', json=terms(request_id='another-program-request', program_id=row['program_id']))).status_code == 404
    asyncio.run(scenario(run, monkeypatch))


def test_current_membership_and_exact_subject_and_payer_rechecked(monkeypatch):
    async def run(c, db, actors, holder):
        row = await accepted(c, actors, holder)
        for change in [{'owner_id': 'guardian'}, {'beneficiary': {'kind': 'horse', 'id': 'rider'}}, {'trainer_agreement_version': 2}]:
            with pytest.raises(HTTPException):
                await tba.resolve_binding(db, actors['trainer'], record(row, **change), action='issue_invoice', service_from=date.today().isoformat())
        await db.users.update_one({'id': 'trainer'}, {'$set': {'role': 'rider'}})
        with pytest.raises(HTTPException):
            await tba.resolve_binding(db, actors['trainer'], record(row), action='issue_invoice', service_from=date.today().isoformat())
    asyncio.run(scenario(run, monkeypatch))


def test_guardian_acceptance_requires_current_verified_link(monkeypatch):
    async def run(c, db, actors, holder):
        await db.student_profiles.insert_one({'id': 'child', 'barn_id': 'barn', 'minor_status': 'minor_13_to_17'})
        await db.riders.insert_one({'id': 'child-rider', 'barn_id': 'barn', 'student_profile_id': 'child', 'minor_status': 'minor_13_to_17'})
        changes = {'payer_user_id': 'guardian', 'beneficiary': {'kind': 'rider', 'id': 'child-rider'}}
        assert (await c.post('/api/billing/trainer-bindings', json=terms(**changes))).status_code == 409
        await db.guardian_links.insert_one({'id': 'guardian-link', 'barn_id': 'barn', 'student_profile_id': 'child', 'guardian_user_id': 'guardian', 'status': 'active'})
        row = await accepted(c, actors, holder, **changes)
        assert (await tba.br.capabilities(db, actors['guardian']))['trainer_agreements']
        resolved = await tba.resolve_binding(db, actors['trainer'], record(row, owner_id='guardian', beneficiary=changes['beneficiary']), action='read_issuer', service_from=date.today().isoformat())
        assert not resolved['effect_ready']
        await db.guardian_links.update_one({'id': 'guardian-link'}, {'$set': {'status': 'revoked'}})
        assert not (await tba.br.capabilities(db, actors['guardian']))['trainer_agreements']
        with pytest.raises(HTTPException):
            await tba.resolve_binding(db, actors['trainer'], record(row, owner_id='guardian', beneficiary=changes['beneficiary']), action='issue_invoice', service_from=date.today().isoformat())
    asyncio.run(scenario(run, monkeypatch))


def test_pending_amendment_keeps_current_and_accepted_boundary_only_affects_selected_period(monkeypatch):
    async def run(c, db, actors, holder):
        old = await accepted(c, actors, holder)
        future = (date.today() + timedelta(days=30)).isoformat()
        new = await create(c, request_id='amendment-request-001', program_id=old['program_id'], agreement_id=old['agreement_id'], source_version='2', effective_from=future, price_cents=40000)
        assert new['version'] == 2
        assert (await tba.resolve_binding(db, actors['trainer'], record(old), action='issue_invoice', service_from=future))['version']['version'] == 1
        holder['actor'] = actors['payer']
        assert (await c.post(f"/api/billing/trainer-bindings/agreements/{old['agreement_id']}/respond", json={'version': 2, 'accept': True, 'confirmed': True})).status_code == 200
        assert (await tba.resolve_binding(db, actors['trainer'], record(old), action='issue_invoice', service_from=date.today().isoformat()))['version']['version'] == 1
        with pytest.raises(HTTPException):
            await tba.resolve_binding(db, actors['trainer'], record(old), action='issue_invoice', service_from=future)
        with pytest.raises(HTTPException):
            await tba.resolve_binding(db, actors['trainer'], record(old), action='issue_invoice', service_from=date.today().isoformat(), service_through=future)
        assert (await tba.resolve_binding(db, actors['trainer'], record(new), action='issue_invoice', service_from=future))['version']['price_cents'] == 40000
    asyncio.run(scenario(run, monkeypatch))


def test_expired_new_amendment_does_not_resurrect_older_unbounded_terms():
    old = {'version': 1, 'status': 'accepted', 'effective_from': '2020-01-01', 'effective_through': None}
    new = {'version': 2, 'status': 'accepted', 'effective_from': '2026-01-01', 'effective_through': '2026-03-01'}
    assert tba.version_at({'versions': [old, new]}, '2026-04-01') is None


def frozen(day):
    """``date`` with today() fixed, so a test can propose on one day and answer on the next (and never crosses a
    real midnight between the two steps)."""
    class Frozen(date):
        @classmethod
        def today(cls):
            return day
    return Frozen


def respond_url(row):
    return f"/api/billing/trainer-bindings/agreements/{row['agreement_id']}/respond"


async def amendment_proposed_on(c, monkeypatch, old, day, **changes):
    """The trainer proposes version 2 on ``day``, starting that day (creation allows today or later)."""
    monkeypatch.setattr(tba, 'date', frozen(day))
    return await create(c, request_id='amendment-' + day.isoformat(), program_id=old['program_id'], agreement_id=old['agreement_id'],
        source_version='2', effective_from=day.isoformat(), price_cents=40000, **changes)


def test_late_acceptance_of_an_amendment_is_refused_and_writes_nothing(monkeypatch):
    # LQ3 (lead, 22 Nov 2026; QR-103: a pending proposal never takes effect late or extends an expired agreement).
    async def run(c, db, actors, holder):
        today = date.today()
        old = await accepted(c, actors, holder)
        new = await amendment_proposed_on(c, monkeypatch, old, today - timedelta(days=1))
        assert new['version'] == 2
        monkeypatch.setattr(tba, 'date', frozen(today))   # the payer answers the next day
        before = await db[tba.AGREEMENTS].find_one({'id': old['agreement_id']}, {'_id': 0})
        holder['actor'] = actors['payer']
        result = await c.post(respond_url(old), json={'version': 2, 'accept': True, 'confirmed': True})
        assert result.status_code == 409, result.text
        assert "start date has passed" in result.json()['detail'] and 'Decline it' in result.json()['detail']
        assert await db[tba.AGREEMENTS].find_one({'id': old['agreement_id']}, {'_id': 0}) == before
        assert (await tba.resolve_binding(db, actors['trainer'], record(old), action='issue_invoice',
            service_from=today.isoformat()))['version']['version'] == 1
    asyncio.run(scenario(run, monkeypatch))


def test_an_amendment_starting_today_is_accepted_today(monkeypatch):
    async def run(c, db, actors, holder):
        today = date.today()
        old = await accepted(c, actors, holder)
        await amendment_proposed_on(c, monkeypatch, old, today)
        holder['actor'] = actors['payer']
        result = await c.post(respond_url(old), json={'version': 2, 'accept': True, 'confirmed': True})
        assert result.status_code == 200, result.text
        row = await db[tba.AGREEMENTS].find_one({'id': old['agreement_id']}, {'_id': 0})
        assert [v['status'] for v in row['versions']] == ['accepted', 'accepted']
    asyncio.run(scenario(run, monkeypatch))


def test_answering_an_amendment_already_accepted_stays_a_no_op_after_its_start(monkeypatch):
    # The late-acceptance check runs only on a pending version: repeating an earlier, timely acceptance changes nothing.
    async def run(c, db, actors, holder):
        today = date.today()
        old = await accepted(c, actors, holder)
        await amendment_proposed_on(c, monkeypatch, old, today)
        holder['actor'] = actors['payer']
        assert (await c.post(respond_url(old), json={'version': 2, 'accept': True, 'confirmed': True})).status_code == 200
        before = await db[tba.AGREEMENTS].find_one({'id': old['agreement_id']}, {'_id': 0})
        monkeypatch.setattr(tba, 'date', frozen(today + timedelta(days=1)))
        again = await c.post(respond_url(old), json={'version': 2, 'accept': True, 'confirmed': True})
        assert again.status_code == 200 and again.json()['status'] == 'accepted', again.text
        assert await db[tba.AGREEMENTS].find_one({'id': old['agreement_id']}, {'_id': 0}) == before
    asyncio.run(scenario(run, monkeypatch))


def test_a_late_amendment_can_still_be_declined_so_the_trainer_can_propose_again(monkeypatch):
    async def run(c, db, actors, holder):
        today = date.today()
        old = await accepted(c, actors, holder)
        await amendment_proposed_on(c, monkeypatch, old, today - timedelta(days=1))
        monkeypatch.setattr(tba, 'date', frozen(today))
        holder['actor'] = actors['payer']
        result = await c.post(respond_url(old), json={'version': 2, 'accept': False, 'confirmed': True})
        assert result.status_code == 200 and result.json()['status'] == 'declined', result.text
        holder['actor'] = actors['trainer']
        again = await amendment_proposed_on(c, monkeypatch, old, today)
        assert again['version'] == 3
    asyncio.run(scenario(run, monkeypatch))


def test_a_first_version_may_still_record_an_agreement_already_under_way(monkeypatch):
    # Creation allows a past start only for a first version (an arrangement already under way); acceptance keeps that.
    async def run(c, db, actors, holder):
        monkeypatch.setattr(tba, 'date', frozen(date.today()))
        row = await create(c, effective_from='2020-01-01')
        holder['actor'] = actors['payer']
        result = await c.post(respond_url(row), json={'version': 1, 'accept': True, 'confirmed': True})
        assert result.status_code == 200 and result.json()['status'] == 'accepted', result.text
    asyncio.run(scenario(run, monkeypatch))


def test_separate_action_grants_never_become_facility_permissions(monkeypatch):
    async def run(c, db, actors, holder):
        row = await accepted(c, actors, holder)
        response = await c.post(f"/api/billing/trainer-bindings/programs/{row['program_id']}/grants", json={'grantee_user_id': 'groom', 'actions': ['read_issuer'], 'effective_from': '2020-01-01', 'effective_through': None, 'source_reference': 'Trainer delegated read only', 'confirmed': True})
        assert response.status_code == 200, response.text
        grant = response.json()
        assert (await tba.resolve_binding(db, actors['groom'], record(row), action='read_issuer', service_from=date.today().isoformat()))['agreement_id'] == row['agreement_id']
        with pytest.raises(HTTPException):
            await tba.resolve_binding(db, actors['groom'], record(row), action='issue_invoice', service_from=date.today().isoformat())
        from core.barn_grants import has_invoice_authority
        assert not await has_invoice_authority(db, actors['groom'])
        await c.post(f"/api/billing/trainer-bindings/grants/{grant['id']}/revoke", json={'revision': 1, 'reason': 'Cover ended', 'confirmed': True})
        with pytest.raises(HTTPException):
            await tba.require_action(db, actors['groom'], row['program_id'], 'read_issuer')
    asyncio.run(scenario(run, monkeypatch))


def test_bound_records_cannot_use_facility_reads_writers_or_connect(monkeypatch):
    async def run(c, db, actors, holder):
        row = await accepted(c, actors, holder)
        invoice = {'id': 'bound-invoice', 'barn_id': 'barn', 'owner_id': 'payer', 'status': 'open', 'total': 300, 'due_date': '2099-01-01', **record(row)}
        await db.invoices.insert_one(deepcopy(invoice))
        holder['actor'] = actors['facility']
        assert (await c.get('/api/invoices')).json() == []
        for path, body in [('send', {'request_id': 'blocked-send-001'}), ('pay', {}), ('void', {'reason': 'test'}), ('checkout', {})]:
            assert (await c.post(f'/api/invoices/bound-invoice/{path}', json=body)).status_code == (404 if path == 'checkout' else 409)
        assert (await c.get('/api/invoices/bound-invoice/fee-preview')).status_code == 409
        assert (await c.post('/api/invoices', json={**record(row), 'items': [{'description': 'Training', 'quantity': 1, 'unit_amount': 300}]})).status_code == 409
        assert (await c.post('/api/recurring-charges', json={**record(row), 'description': 'Training'})).status_code == 409
        holder['actor'] = actors['payer']
        assert (await c.post('/api/invoices/bound-invoice/checkout', json={})).status_code == 409
        from core.billing_responsibility import personal_invoices
        assert await personal_invoices(db, actors['payer']) == []
        after = await db.invoices.find_one({'id': 'bound-invoice'}, {'_id': 0})
        assert after == invoice and await db.notifications.count_documents({}) == 0
    asyncio.run(scenario(run, monkeypatch))


def test_legacy_created_by_is_review_only_no_content_or_automatic_binding(monkeypatch):
    async def run(c, db, actors, holder):
        await db.invoices.insert_many([{'id': f'legacy-{i}', 'barn_id': 'barn', 'created_by_user_id': 'trainer', 'owner_id': 'secret-client', 'notes': 'private', 'total': 999} for i in range(3)])
        first = (await c.get('/api/billing/trainer-bindings/legacy-review?limit=2')).json()
        assert len(first['items']) == 2 and first['next_after']
        assert not first['automatic_mapping'] and 'secret-client' not in str(first) and 'private' not in str(first)
        second = (await c.get('/api/billing/trainer-bindings/legacy-review', params={'after': first['next_after'], 'limit': 2})).json()
        assert len(second['items']) == 1
        assert await db[tba.AGREEMENTS].count_documents({}) == 0
        assert (await db.invoices.find_one({'id': 'legacy-0'})).get('trainer_program_id') is None
    asyncio.run(scenario(run, monkeypatch))


@pytest.mark.parametrize('status', ['minor_13_to_17', 'under_13', 'unknown'])
def test_minor_never_reads_or_creates_binding(monkeypatch, status):
    async def run(c, db, actors, holder):
        await db.users.update_one({'id': 'trainer'}, {'$set': {'minor_status': status}})
        holder['actor'] = {**actors['trainer'], 'minor_status': status}
        assert (await c.get('/api/billing/trainer-bindings')).status_code == 403
        assert (await c.post('/api/billing/trainer-bindings', json=terms())).status_code == 403
    asyncio.run(scenario(run, monkeypatch))


def test_lost_final_receipt_update_recovers_authoritative_version_without_second_effect(monkeypatch):
    async def run(c, db, actors, holder):
        cls = type(db[tba.RECEIPTS])
        original = cls.update_one
        async def fail_receipt(self, query, update, *args, **kwargs):
            if self.name == tba.RECEIPTS and update.get('$set', {}).get('state') == 'complete':
                raise RuntimeError('Injected lost receipt update')
            return await original(self, query, update, *args, **kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(cls, 'update_one', fail_receipt)
            made = await c.post('/api/billing/trainer-bindings', json=terms())
            assert made.status_code == 409
        first = (await c.get('/api/billing/trainer-bindings/receipts/binding-request-001')).json()
        assert first['state'] == 'complete'
        assert (await c.post('/api/billing/trainer-bindings', json=terms())).json()['agreement_id'] == first['agreement_id']
        assert await db[tba.AGREEMENTS].count_documents({}) == 1
        assert (await db[tba.RECEIPTS].find_one({}))['state'] == 'processing'  # receipt read has zero writes
    asyncio.run(scenario(run, monkeypatch))


def test_uncertain_preproposal_failure_keeps_inactive_program_and_never_replays(monkeypatch):
    async def run(c, db, actors, holder):
        cls = type(db[tba.AGREEMENTS])
        original = cls.insert_one
        async def fail_agreement(self, *args, **kwargs):
            if self.name == tba.AGREEMENTS:
                raise RuntimeError('Injected write uncertainty')
            return await original(self, *args, **kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(cls, 'insert_one', fail_agreement)
            assert (await c.post('/api/billing/trainer-bindings', json=terms())).status_code == 409
        replay = await c.post('/api/billing/trainer-bindings', json=terms())
        assert replay.json()['state'] == 'processing'
        assert await db[tba.AGREEMENTS].count_documents({}) == 0
        assert await db[tba.PROGRAMS].count_documents({'status': 'pending_binding'}) == 1
        assert (await c.get('/api/billing/trainer-bindings')).json()['programs'] == []
    asyncio.run(scenario(run, monkeypatch))


def test_guardian_revocation_hides_terms_from_workspace_and_forged_grantor_is_denied(monkeypatch):
    async def run(c, db, actors, holder):
        row = await accepted(c, actors, holder)
        grant = (await c.post(f"/api/billing/trainer-bindings/programs/{row['program_id']}/grants", json={'grantee_user_id': 'groom', 'actions': ['read_issuer'], 'effective_from': '2020-01-01', 'source_reference': 'read-only-delegation', 'confirmed': True})).json()
        await db[tba.GRANTS].update_one({'id': grant['id']}, {'$set': {'grantor_user_id': 'facility'}})
        with pytest.raises(HTTPException):
            await tba.require_action(db, actors['groom'], row['program_id'], 'read_issuer')
        await db.riders.update_one({'id': 'rider'}, {'$set': {'status': 'archived'}})
        holder['actor'] = actors['payer']
        assert (await c.get('/api/billing/trainer-bindings')).json()['agreements'] == []
        assert (await c.post('/api/invoices', content='invalid json', headers={'content-type': 'application/json'})).status_code == 422
    asyncio.run(scenario(run, monkeypatch))


@pytest.mark.parametrize('event_type,payment_status', [('checkout.session.completed', 'paid'), ('checkout.session.completed', 'unpaid'), ('checkout.session.async_payment_failed', 'unpaid'), ('checkout.session.expired', 'unpaid')])
def test_facility_webhook_holds_program_bound_invoice_without_mutation(monkeypatch, event_type, payment_status):
    monkeypatch.delenv('STRIPE_BARN_INVOICE_WEBHOOK_SECRET', raising=False)
    monkeypatch.delenv('STRIPE_BARN_INVOICE_CONNECT_WEBHOOK_SECRET', raising=False)
    monkeypatch.setenv('ENVIRONMENT', 'test')
    async def run(c, db, actors, holder):
        invoice = {'id': 'bound-webhook', 'barn_id': 'barn', 'owner_id': 'payer', 'status': 'open', 'total': 100,
            'trainer_program_id': 'program', 'stripe_checkout_session_id': 'cs_test'}
        await db.invoices.insert_one(deepcopy(invoice))
        event = {'id': 'evt_' + uuid4().hex, 'type': event_type, 'data': {'object': {'id': 'cs_test', 'payment_status': payment_status,
            'status': 'expired', 'metadata': {'equinesync_invoice_id': 'bound-webhook'}}}}
        response = await c.post('/api/webhook/stripe-barn-invoices', json=event)
        assert response.status_code == 200, response.text
        assert await db.invoices.find_one({'id': invoice['id']}, {'_id': 0}) == invoice
        assert await db.notifications.count_documents({}) == 0
    asyncio.run(scenario(run, monkeypatch))


async def named_rider_fixture(db):
    for child in ('ada', 'bea'):
        await db.student_profiles.insert_one({'id': child, 'barn_id': 'barn', 'minor_status': 'minor_13_to_17'})
        await db.riders.insert_one({'id': child, 'full_name': child.title(), 'barn_id': 'barn',
                                    'student_profile_id': child, 'minor_status': 'minor_13_to_17'})
        await db.guardian_links.insert_one({'id': 'link-' + child, 'student_profile_id': child, 'barn_id': 'barn',
                                            'guardian_user_id': 'guardian', 'status': 'active'})


def named_terms(mode, **changes):
    return terms(payer_user_id='guardian', beneficiary={'kind': 'named_riders', 'rider_ids': ['ada', 'bea'],
                                                         'allowance_mode': mode}, **changes)


@pytest.mark.parametrize('mode', ['shared', 'per_rider'])
def test_named_riders_payer_reviews_and_accepts_exact_version(monkeypatch, mode):
    monkeypatch.setenv('TRAINING_FEATURES', 'contract_parties')
    async def run(c, db, actors, holder):
        await named_rider_fixture(db)
        url = '/api/billing/trainer-bindings'
        body = named_terms(mode)
        proposal = await c.post(url, json=body)
        assert proposal.status_code == 200, proposal.text
        receipt = proposal.json()
        assert (await c.post(url, json=body)).json() == receipt
        recovery = await c.get(f"{url}/receipts/{body['request_id']}?operation=named_rider_proposal")
        assert recovery.json() == receipt
        opposite = 'per_rider' if mode == 'shared' else 'shared'
        assert (await c.post(url, json=named_terms(opposite))).status_code == 409
        identity = receipt['agreement_id']
        view = f'{url}/agreements/{identity}/versions/1'
        answer = f'{url}/agreements/{identity}/respond'
        holder['actor'] = actors['guardian']
        locators = (await c.get(url + '?include_named_riders=true')).json()['named_rider_versions']
        assert locators == [{'agreement_id': identity, 'version': 1}]
        fresh = await c.get(view)
        assert fresh.status_code == 200 and 'no-store' in fresh.headers['cache-control']
        pending = fresh.json()
        assert pending['beneficiary'] == body['beneficiary']
        assert pending['rider_names'] == ['Ada', 'Bea']
        assert (pending['allowance_count'], pending['allowance_period'], pending['version']) == (2, 'weekly', 1)
        reviewed = {'version': 1, 'accept': True, 'confirmed': True, 'source_hash': pending['source_hash']}
        assert (await c.post(answer, json={**reviewed, 'source_hash': '0' * 64})).status_code == 409
        assert (await c.post(answer, json={**reviewed, 'version': 2})).status_code == 404
        for actor in ('facility', 'othertrainer', 'payer'):
            holder['actor'] = actors[actor]
            assert (await c.get(view)).status_code == 404
            assert (await c.post(answer, json=reviewed)).status_code == 404
        holder['actor'] = actors['guardian']
        for _ in range(2):
            assert (await c.post(answer, json=reviewed)).status_code == 200
        accepted_view = (await c.get(view)).json()
        assert accepted_view['accepted_by'] == 'guardian'
        assert accepted_view['accepted_source_hash'] == pending['source_hash']
        assert accepted_view['beneficiary'] == body['beneficiary']
        holder['actor'] = actors['trainer']
        assert (await c.get(view)).json() == accepted_view
        amended = named_terms(opposite, request_id='named-amendment-002', program_id=receipt['program_id'],
            agreement_id=identity, effective_from=(date.today() + timedelta(days=7)).isoformat())
        assert (await c.post(url, json=amended)).json()['version'] == 2
        assert (await c.get(view)).json() == accepted_view
        holder['actor'] = actors['guardian']
        second = (await c.get(view[:-1] + '2')).json()
        assert second['source_hash'] != pending['source_hash']
        assert (await c.post(answer, json={**reviewed, 'version': 2})).status_code == 409
        assert (await c.post(answer, json={**reviewed, 'version': 2, 'source_hash': second['source_hash']})).status_code == 200
        assert (await c.get(view)).json() == accepted_view
        assert await db.lesson_allowance_uses.count_documents({}) == await db.invoices.count_documents({}) == 0
    asyncio.run(scenario(run, monkeypatch))


def test_named_riders_require_both_current_links_and_preserve_scalar_inputs(monkeypatch):
    monkeypatch.setenv('TRAINING_FEATURES', 'contract_parties')
    async def run(c, db, actors, holder):
        await named_rider_fixture(db)
        url = '/api/billing/trainer-bindings'
        body = named_terms('shared')
        invalid = deepcopy(body)
        invalid['beneficiary']['rider_ids'] = ['ada', 'ada']
        assert (await c.post(url, json=invalid)).status_code == 422
        await db.riders.update_one({'id': 'bea'}, {'$set': {'barn_id': 'elsewhere'}})
        assert (await c.post(url, json=body)).status_code == 409
        await db.riders.update_one({'id': 'bea'}, {'$set': {'barn_id': 'barn'}})
        proposal = await c.post(url, json=body)
        assert proposal.status_code == 200, proposal.text
        identity = proposal.json()['agreement_id']
        holder['actor'] = actors['guardian']
        view = f'{url}/agreements/{identity}/versions/1'
        version = (await c.get(view)).json()
        reviewed = {'version': 1, 'accept': True, 'confirmed': True, 'source_hash': version['source_hash']}
        await db.guardian_links.update_one({'id': 'link-bea'}, {'$set': {'status': 'revoked'}})
        assert (await c.get(url + '?include_named_riders=true')).json()['named_rider_versions'] == []
        for response in [await c.get(view), await c.post(f'{url}/agreements/{identity}/respond', json=reviewed)]:
            assert response.status_code in (403, 404, 409)
            assert 'Bea' not in response.text and version['source_hash'] not in response.text
        await db.guardian_links.update_one({'id': 'link-bea'}, {'$set': {'status': 'active'}})
        assert (await c.get(view)).json()['status'] == 'pending'
        holder['actor'] = actors['trainer']
        legacy = await accepted(c, actors, holder, request_id='legacy-request-002')
        scalar = (await db[tba.AGREEMENTS].find_one({'id': legacy['agreement_id']}))['versions'][0]
        assert scalar['beneficiary'] == {'kind': 'rider', 'id': 'rider'}
        assert 'allowance_mode' not in scalar and scalar['accepted_source_hash'] == scalar['source_hash']
    asyncio.run(scenario(run, monkeypatch))


def test_named_agreement_switch_refuses_without_writes_and_keeps_scalar_working(monkeypatch):
    async def run(c, db, actors, holder):
        await named_rider_fixture(db)
        base = '/api/billing/trainer-bindings'
        body = named_terms('shared')

        async def snapshot():
            return {name: await db[name].find({}).sort('_id', 1).to_list(length=None)
                    for name in await db.list_collection_names()}

        monkeypatch.delenv('TRAINING_FEATURES', raising=False)
        before = await snapshot()
        assert (await c.post(base, json=body)).status_code == 404
        assert await snapshot() == before

        monkeypatch.setenv('TRAINING_FEATURES', 'contract_parties')
        proposal = await c.post(base, json=body)
        assert proposal.status_code == 200, proposal.text
        identity = proposal.json()['agreement_id']
        version_path = f'{base}/agreements/{identity}/versions/1'
        holder['actor'] = actors['guardian']
        reviewed = (await c.get(version_path)).json()
        answer = {'version': 1, 'accept': True, 'confirmed': True, 'source_hash': reviewed['source_hash']}

        # An unrelated enabled switch must not expose a saved named agreement.
        monkeypatch.setenv('TRAINING_FEATURES', 'agreement_changes')
        pending = await snapshot()
        holder['actor'] = actors['trainer']
        refused = [
            await c.post(base, json=body),
            await c.get(f"{base}/receipts/{body['request_id']}?operation=named_rider_proposal"),
        ]
        holder['actor'] = actors['guardian']
        refused.extend([
            await c.get(base + '?include_named_riders=true'),
            await c.get(version_path),
            await c.post(f'{base}/agreements/{identity}/respond', json=answer),
        ])
        for response in refused:
            assert response.status_code == 404, response.text
            assert response.json() == {'detail': 'Not found'}
        assert await snapshot() == pending

        holder['actor'] = actors['trainer']
        legacy = await accepted(c, actors, holder, request_id='off-scalar-compat-001')
        assert (await c.get(f"{base}/receipts/off-scalar-compat-001")).json()['agreement_id'] == legacy['agreement_id']
        holder['actor'] = actors['payer']
        workspace = (await c.get(base)).json()
        assert 'named_rider_versions' not in workspace
        saved = next(row for row in workspace['agreements'] if row['id'] == legacy['agreement_id'])
        assert saved['versions'][0]['status'] == 'accepted'
        assert saved['versions'][0]['beneficiary'] == {'kind': 'rider', 'id': 'rider'}

        monkeypatch.setenv('TRAINING_FEATURES', 'contract_parties')
        holder['actor'] = actors['guardian']
        assert (await c.get(version_path)).json() == reviewed
    asyncio.run(scenario(run, monkeypatch))
