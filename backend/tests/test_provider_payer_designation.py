"""FF-27-R010 provider invoice payer designation on a real loopback Mongo.

The horse owner pays by default. A designated adult (or the barn, when it
agrees) pays one provider's invoices for that horse; the owner keeps a view
without checkout. Any designation that stops holding hands the invoice back to
the owner. Provider invoices are inserted as the provider routes will stamp
them; no payment or email provider is involved.
"""
import asyncio
import os
from unittest.mock import AsyncMock
from urllib.parse import urlparse
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import provider_payer_designation as ppd
from routes.billing_responsibilities import build_router

ON = 'credentials,payer_designation'
BASE = '/api/billing/provider-payer-designations'


async def scenario(callback, monkeypatch, features=ON):
    url = os.environ.get('PAYER_TEST_MONGO_URL')
    if not url:
        pytest.skip('Set PAYER_TEST_MONGO_URL to an isolated loopback Mongo to run these cases')
    parsed = urlparse(url)
    if (parsed.scheme != 'mongodb' or parsed.hostname not in {'127.0.0.1', 'localhost'}
            or parsed.username is not None or parsed.password is not None or ',' in parsed.netloc):
        raise RuntimeError('Payer tests require isolated loopback Mongo')
    monkeypatch.delenv('FINANCE_FEATURES', raising=False)  # C98 off unless a case turns it on (_co_owners)
    if features is None:
        monkeypatch.delenv('PROVIDER_FEATURES', raising=False)
    else:
        monkeypatch.setenv('PROVIDER_FEATURES', features)
    mongo = AsyncIOMotorClient(url, serverSelectionTimeoutMS=1500)
    db = mongo['equinesync_provider_payer_' + uuid4().hex]
    actors = {name: {'id': name, 'barn_id': 'barn', 'role': role, 'minor_status': 'adult', 'full_name': name.title()}
              for name, role in [('owner', 'horse_owner'), ('payer', 'rider'), ('other', 'parent'),
                                 ('manager', 'barn_manager'), ('trainer', 'trainer')]}
    actors['vet'] = {'id': 'vet', 'barn_id': 'vetbarn', 'role': 'veterinarian', 'minor_status': 'adult', 'full_name': 'Vet'}
    await db.users.insert_many([dict(a) for a in actors.values()])
    await db.barns.insert_many([{'id': 'barn', 'name': 'Test barn'}, {'id': 'vetbarn', 'name': 'Vet practice'}])
    await db.horses.insert_one({'id': 'horse', 'name': 'Test horse', 'barn_id': 'barn', 'owner_id': 'owner'})
    actor = {'value': actors['owner']}

    async def current():
        return dict(actor['value'])
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current), prefix='/api')
    monkeypatch.setattr('routes.billing.audit.record', AsyncMock(), raising=False)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            await callback(client, db, actors, actor)
    finally:
        await mongo.drop_database(db.name)
        mongo.close()


def terms(**changes):
    return {'request_id': 'designate-' + uuid4().hex[:12], 'horse_id': 'horse', 'provider_user_id': 'vet',
            'payer_kind': 'user', 'payer_user_id': 'payer', 'effective_from': '2020-01-01', **changes}


async def designate(c, actors, actor, *, accept_as='payer', **changes):
    actor['value'] = actors['owner']
    made = await c.post(BASE, json=terms(**changes))
    assert made.status_code == 200, made.text
    row = made.json()
    if accept_as:
        actor['value'] = actors[accept_as]
        accepted = await c.post(f"{BASE}/{row['id']}/accept", json={'version': 1, 'accept_responsibility': True})
        assert accepted.status_code == 200, accepted.text
        row = accepted.json()
    return row


async def issue(db, actors, invoice_id='pinv_1'):
    """What the provider route stamps at issue (Providers' side)."""
    horse = await db.horses.find_one({'id': 'horse'}, {'_id': 0})
    payer = await ppd.provider_payer(db, actors['vet'], horse=horse, provider_user_id='vet')
    doc = {'id': invoice_id, 'barn_id': 'barn', 'provider_user_id': 'vet', 'horse_id': 'horse', 'owner_id': horse['owner_id'],
           'total': 120.0, 'status': 'open', 'created_at': '2026-10-27T00:00:00+00:00',
           **{k: payer[k] for k in ppd.STAMP_FIELDS}}
    await db.provider_invoices.insert_one(dict(doc))
    return payer, doc


async def access(db, actors, who, invoice):
    return await ppd.provider_invoice_access(db, dict(actors[who]), invoice)


def test_switch_off_routes_404_and_owner_stays_the_payer(monkeypatch):
    async def check(c, db, actors, actor):
        assert (await c.post(BASE, json=terms())).status_code == 404
        assert (await c.get(BASE)).status_code == 404
        payer, inv = await issue(db, actors)
        assert payer['basis'] == 'default_owner' and payer['payer_id'] == 'owner'
        mine = (await c.get('/api/billing/my-provider-invoices')).json()
        assert [r['id'] for r in mine] == ['pinv_1'] and 'payer_access' not in mine[0]
        assert (await access(db, actors, 'owner', inv))['can_pay'] is True
    asyncio.run(scenario(check, monkeypatch, features=None))


def test_designated_adult_pays_owner_keeps_view_without_checkout(monkeypatch):
    async def check(c, db, actors, actor):
        row = await designate(c, actors, actor, accept_as=None)
        payer, _ = await issue(db, actors, 'pinv_before')
        assert payer['basis'] == 'default_owner'  # pending grants nothing
        actor['value'] = actors['other']
        assert (await c.post(f"{BASE}/{row['id']}/accept", json={'version': 1, 'accept_responsibility': True})).status_code == 404
        actor['value'] = actors['payer']
        assert (await c.post(f"{BASE}/{row['id']}/accept", json={'version': 1, 'accept_responsibility': True})).status_code == 200
        payer, inv = await issue(db, actors)
        assert payer['basis'] == 'designated' and payer['payer_id'] == 'payer' and payer['payer_designation_version'] == 1

        got = await access(db, actors, 'payer', inv)
        assert got['access'] == 'payer' and got['can_pay'] and got['basis'] == 'designated'
        owner = await access(db, actors, 'owner', inv)
        assert owner['access'] == 'owner_view' and owner['can_pay'] is False and owner['payer_name'] == 'Payer'
        assert await access(db, actors, 'other', inv) is None
        assert await access(db, actors, 'manager', inv) is None

        await ppd.require_provider_invoice_payer(db, dict(actors['payer']), inv, expected_basis_ref=got['basis_ref'])
        with pytest.raises(HTTPException) as denied:
            await ppd.require_provider_invoice_payer(db, dict(actors['owner']), inv)
        assert denied.value.status_code == 403
        with pytest.raises(HTTPException) as stale:
            await ppd.require_provider_invoice_payer(db, dict(actors['payer']), inv, expected_basis_ref='default_owner')
        assert stale.value.status_code == 409

        actor['value'] = actors['payer']
        mine = (await c.get('/api/billing/my-provider-invoices')).json()
        assert [r['id'] for r in mine] == ['pinv_1'] and mine[0]['payer_access']['access'] == 'payer'
        assert (await c.get('/api/billing/capabilities')).json()['my_bills'] is True
        actor['value'] = actors['owner']
        assert {r['id']: r['payer_access']['access'] for r in (await c.get('/api/billing/my-provider-invoices')).json()} == {
            'pinv_1': 'owner_view', 'pinv_before': 'payer'}
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize('lapse', ['owner_revokes', 'payer_withdraws', 'payer_now_minor', 'payer_left_barn',
                                   'horse_sold', 'expired', 'switch_off'])
def test_a_designation_that_stops_holding_hands_the_invoice_back(monkeypatch, lapse):
    async def check(c, db, actors, actor):
        row = await designate(c, actors, actor)
        _, inv = await issue(db, actors)
        before = (await access(db, actors, 'payer', inv))['basis_ref']
        if lapse in {'owner_revokes', 'payer_withdraws'}:
            actor['value'] = actors['owner' if lapse == 'owner_revokes' else 'payer']
            assert (await c.post(f"{BASE}/{row['id']}/revoke", json={'version': 1, 'reason': 'Arrangement ended'})).status_code == 200
        elif lapse == 'payer_now_minor':
            await db.users.update_one({'id': 'payer'}, {'$set': {'minor_status': 'minor_13_to_17'}})
            actors['payer']['minor_status'] = 'minor_13_to_17'
        elif lapse == 'payer_left_barn':
            await db.users.update_one({'id': 'payer'}, {'$set': {'barn_id': 'elsewhere'}})
        elif lapse == 'horse_sold':
            await db.horses.update_one({'id': 'horse'}, {'$set': {'owner_id': 'other'}})
        elif lapse == 'expired':
            await db[ppd.COLLECTION].update_one({'id': row['id']}, {'$set': {'effective_through': '2021-01-01'}})
        else:
            monkeypatch.setenv('PROVIDER_FEATURES', 'credentials')
        assert await access(db, actors, 'payer', inv) is None
        owner = await access(db, actors, 'owner', inv)
        assert owner['access'] == 'payer' and owner['can_pay'] and owner['basis'] == 'default_owner'
        with pytest.raises(HTTPException) as gone:
            await ppd.require_provider_invoice_payer(db, dict(actors['payer']), inv, expected_basis_ref=before)
        assert gone.value.status_code == 404
        if lapse != 'switch_off':
            payer, _ = await issue(db, actors, 'pinv_next')
            assert payer['basis'] == 'default_owner'
    asyncio.run(scenario(check, monkeypatch))


def test_a_sale_ends_the_previous_owners_designation_for_good(monkeypatch):
    async def check(c, db, actors, actor):
        old = await designate(c, actors, actor)
        await db.horses.update_one({'id': 'horse'}, {'$set': {'owner_id': 'other'}})
        actor['value'] = actors['other']
        made = await c.post(BASE, json=terms(payer_user_id='payer'))
        assert made.status_code == 200, made.text  # the new owner is not blocked
        stale = await db[ppd.COLLECTION].find_one({'id': old['id']})
        assert stale['status'] == 'lapsed' and 'open_key' not in stale
        actor['value'] = actors['other']
        assert (await c.post(f"{BASE}/{made.json()['id']}/revoke", json={'version': 1, 'reason': 'Sale reversed'})).status_code == 200
        await db.horses.update_one({'id': 'horse'}, {'$set': {'owner_id': 'owner'}})
        payer, _ = await issue(db, actors)
        assert payer['basis'] == 'default_owner'  # no silent revival after the sale is undone
    asyncio.run(scenario(check, monkeypatch))


def test_barn_pays_only_after_a_manager_agrees(monkeypatch):
    async def check(c, db, actors, actor):
        row = await designate(c, actors, actor, accept_as=None, payer_kind='facility', payer_user_id=None)
        assert row['payer_id'] == 'barn' and row['payer_name'] == 'Test barn'
        for who in ('payer', 'trainer'):
            actor['value'] = actors[who]
            assert (await c.post(f"{BASE}/{row['id']}/accept", json={'version': 1, 'accept_responsibility': True})).status_code == 404
        payer, _ = await issue(db, actors, 'pinv_unagreed')
        assert payer['basis'] == 'default_owner'
        actor['value'] = actors['manager']
        assert (await c.post(f"{BASE}/{row['id']}/accept", json={'version': 1, 'accept_responsibility': True})).status_code == 200
        payer, inv = await issue(db, actors)
        assert payer['payer_kind'] == 'facility' and payer['payer_id'] == 'barn'
        assert (await access(db, actors, 'manager', inv))['can_pay']
        assert await access(db, actors, 'trainer', inv) is None
        assert (await access(db, actors, 'owner', inv))['access'] == 'owner_view'
        actor['value'] = actors['manager']
        assert [r['id'] for r in (await c.get('/api/billing/my-provider-invoices')).json()] == ['pinv_1']
        await db.barns.update_one({'id': 'barn'}, {'$set': {'status': 'disabled'}})
        assert (await access(db, actors, 'owner', inv))['basis'] == 'default_owner'
    asyncio.run(scenario(check, monkeypatch))


def test_creation_guards_and_facility_paths_cannot_touch_it(monkeypatch):
    async def check(c, db, actors, actor):
        actor['value'] = actors['other']
        assert (await c.post(BASE, json=terms())).status_code == 404  # not the horse owner
        actor['value'] = actors['owner']
        assert (await c.post(BASE, json=terms(provider_user_id='trainer'))).status_code == 404  # not a provider
        assert (await c.post(BASE, json=terms(payer_user_id='owner'))).status_code == 409
        assert (await c.post(BASE, json=terms(payer_kind='facility'))).status_code == 422
        await db.users.update_one({'id': 'other'}, {'$set': {'minor_status': 'minor_13_to_17'}})
        assert (await c.post(BASE, json=terms(payer_user_id='other'))).status_code == 409  # QR-004: no minor payer
        actor['value'] = {**actors['owner'], 'minor_status': 'minor_13_to_17'}
        assert (await c.post(BASE, json=terms())).status_code == 403

        actor['value'] = actors['owner']
        body = terms()
        first = await c.post(BASE, json=body)
        assert first.status_code == 200
        assert (await c.post(BASE, json=body)).json()['id'] == first.json()['id']  # replay
        assert (await c.post(BASE, json={**body, 'effective_from': '2021-01-01'})).status_code == 409
        assert (await c.post(BASE, json=terms())).status_code == 409  # one open per horse + provider
        assert await db[ppd.COLLECTION].count_documents({}) == 1

        row = first.json()
        actor['value'] = actors['manager']
        assert (await c.post(f"{BASE}/{row['id']}/revoke", json={'version': 1, 'reason': 'Staff override'})).status_code == 404
        assert (await c.get(BASE)).json() == []
        assert (await c.get('/api/billing/responsibilities')).json() == []
        actor['value'] = actors['owner']
        assert (await c.post(f"{BASE}/{row['id']}/revoke", json={'version': 1, 'reason': 'Changed my mind'})).status_code == 200
        assert (await c.post(BASE, json=terms())).status_code == 200  # open slot released
        listed = (await c.get(BASE)).json()
        assert [r['status'] for r in listed] == ['pending', 'revoked'] and 'open_key' not in listed[0]
    asyncio.run(scenario(check, monkeypatch))


async def _co_owners(db, monkeypatch, *, on=True):
    """C98: a second owner named on the horse, a person on an owner record the horse names, and a minor co-owner
    ("kid") whose verified guardian holds RELATIONSHIP_ADMINISTRATION (C104)."""
    if on:
        monkeypatch.setenv('FINANCE_FEATURES', 'co_owner_payers')
    else:
        monkeypatch.delenv('FINANCE_FEATURES', raising=False)
    people = {'coowner': 'horse_owner', 'recowner': 'horse_owner', 'guardian': 'parent'}
    await db.users.insert_many([{'id': i, 'barn_id': 'barn', 'role': r, 'minor_status': 'adult', 'full_name': i.title()}
                                for i, r in people.items()])
    await db.users.insert_one({'id': 'kid', 'barn_id': 'barn', 'role': 'rider', 'minor_status': 'minor_13_to_17',
                               'student_profile_id': 'sp-kid', 'full_name': 'Kid'})
    await db.student_profiles.insert_one({'id': 'sp-kid', 'barn_id': 'barn', 'minor_status': 'minor_13_to_17', 'linked_user_id': 'kid'})
    await db.guardian_links.insert_one({'id': 'gl-kid', 'student_profile_id': 'sp-kid', 'guardian_user_id': 'guardian',
                                        'barn_id': 'barn', 'status': 'active', 'authority_scopes': ['RELATIONSHIP_ADMINISTRATION']})
    await db.owners.insert_one({'id': 'owner-record', 'barn_id': 'barn', 'user_ids': ['recowner']})
    await db.horses.update_one({'id': 'horse'}, {'$set': {'secondary_owner_ids': ['coowner', 'owner-record', 'kid']}})
    return {i: {'id': i, 'barn_id': 'barn', 'role': r, 'minor_status': 'adult', 'full_name': i.title()} for i, r in people.items()}


def test_any_co_owner_designates_for_the_horse_owner_and_it_holds(monkeypatch):
    async def check(c, db, actors, actor):
        actors.update(await _co_owners(db, monkeypatch))
        actor['value'] = actors['coowner']
        made = await c.post(BASE, json=terms())
        assert made.status_code == 200, made.text
        row = made.json()
        assert row['owner_id'] == 'owner' and row['created_by'] == 'coowner'  # the horse owner's, made by the co-owner
        actor['value'] = actors['payer']
        assert (await c.post(f"{BASE}/{row['id']}/accept", json={'version': 1, 'accept_responsibility': True})).status_code == 200
        payer, inv = await issue(db, actors)
        assert payer['payer_kind'] == 'user' and payer['payer_id'] == 'payer'  # it holds: not lapsed as another owner's
        assert (await access(db, actors, 'owner', inv))['access'] == 'owner_view'
        for who in ('owner', 'coowner', 'recowner', 'guardian'):  # every owner sees it, whoever made it
            actor['value'] = actors[who]
            assert [r['id'] for r in (await c.get(BASE)).json()] == [row['id']], who
        for who in ('other', 'manager'):
            actor['value'] = actors[who]
            assert (await c.get(BASE)).json() == [], who
        actor['value'] = actors['recowner']  # another owner ends it; the history names who
        assert (await c.post(f"{BASE}/{row['id']}/revoke", json={'version': 1, 'reason': 'We agreed to stop'})).status_code == 200
        ended = await db[ppd.COLLECTION].find_one({'id': row['id']})
        assert ended['status'] == 'revoked' and ended['revoked_by'] == 'recowner' and ended['created_by'] == 'coowner'
        actor['value'] = actors['recowner']
        assert (await c.post(BASE, json=terms())).status_code == 200  # someone on an owner record designates too
    asyncio.run(scenario(check, monkeypatch))


def test_switch_off_only_the_horse_owner_decides(monkeypatch):
    async def check(c, db, actors, actor):
        actors.update(await _co_owners(db, monkeypatch, on=False))
        for who in ('coowner', 'recowner'):
            actor['value'] = actors[who]
            assert (await c.post(BASE, json=terms())).status_code == 404, who
        row = await designate(c, actors, actor, accept_as=None)
        for who in ('coowner', 'recowner'):
            actor['value'] = actors[who]
            assert (await c.get(BASE)).json() == [], who
            assert (await c.post(f"{BASE}/{row['id']}/revoke", json={'version': 1, 'reason': 'Not mine to end'})).status_code == 404
    asyncio.run(scenario(check, monkeypatch))


def test_a_minor_co_owners_guardian_decides_until_removed(monkeypatch):
    async def check(c, db, actors, actor):
        actors.update(await _co_owners(db, monkeypatch))
        actor['value'] = actors['guardian']  # C104: a minor owner's guardian acts for them
        made = await c.post(BASE, json=terms())
        assert made.status_code == 200, made.text
        assert made.json()['owner_id'] == 'owner' and made.json()['created_by'] == 'guardian'
        await db.horses.update_one({'id': 'horse'}, {'$set': {'removed_custodian_user_ids': ['guardian']}})
        assert (await c.get(BASE)).json() == []  # FD-27: someone the owner removed decides nothing
        assert (await c.post(f"{BASE}/{made.json()['id']}/revoke", json={'version': 1, 'reason': 'Removed but trying'})).status_code == 404
        actor['value'] = {'id': 'kid', 'barn_id': 'barn', 'role': 'rider', 'minor_status': 'minor_13_to_17'}
        assert (await c.post(BASE, json=terms())).status_code == 403  # the minor owner never designates
        actor['value'] = actors['coowner']
        assert (await c.post(f"{BASE}/{made.json()['id']}/revoke", json={'version': 1, 'reason': 'Guardian removed'})).status_code == 200
        await db.guardian_links.update_one({'id': 'gl-kid'}, {'$set': {'authority_scopes': ['COMMUNICATION']}})
        await db.horses.update_one({'id': 'horse'}, {'$unset': {'removed_custodian_user_ids': ''}})
        actor['value'] = actors['guardian']  # a link narrowed to messages is respected
        assert (await c.post(BASE, json=terms())).status_code == 404
    asyncio.run(scenario(check, monkeypatch))


def test_co_owner_payer_check_and_previous_owner(monkeypatch):
    async def check(c, db, actors, actor):
        actors.update(await _co_owners(db, monkeypatch))
        actor['value'] = actors['coowner']
        refused = await c.post(BASE, json=terms(payer_user_id='owner'))  # the horse owner already pays by default
        assert refused.status_code == 409 and "horse's owner" in refused.json()['detail']
        assert (await c.post(BASE, json=terms(payer_user_id='coowner'))).status_code == 200  # a co-owner may pay
        row = (await c.get(BASE)).json()[0]
        # A sale: the buyer's co-owners don't see, or end, the previous owner's designation.
        await db.horses.update_one({'id': 'horse'}, {'$set': {'owner_id': 'other'}})
        actor['value'] = actors['recowner']
        assert (await c.get(BASE)).json() == []
        assert (await c.post(f"{BASE}/{row['id']}/revoke", json={'version': 1, 'reason': 'Not ours any more'})).status_code == 404
        actor['value'] = actors['owner']  # the previous owner still ends their own
        assert (await c.post(f"{BASE}/{row['id']}/revoke", json={'version': 1, 'reason': 'Sold the horse'})).status_code == 200
    asyncio.run(scenario(check, monkeypatch))


def test_co_owners_share_one_open_slot_and_replay_their_own(monkeypatch):
    async def check(c, db, actors, actor):
        actors.update(await _co_owners(db, monkeypatch))
        actor['value'] = actors['coowner']
        body = terms()
        first = await c.post(BASE, json=body)
        assert first.status_code == 200, first.text
        assert (await c.post(BASE, json=body)).json()['id'] == first.json()['id']  # a co-owner's replay returns the row
        actor['value'] = actors['recowner']
        clash = await c.post(BASE, json=body)  # same request id from another owner: not a replay of the first
        assert clash.status_code == 409 and 'revoke it first' in clash.json()['detail']
        assert await db[ppd.COLLECTION].count_documents({}) == 1
        actor['value'] = actors['manager']  # staff are not owners, switch on or off
        assert (await c.post(BASE, json=terms())).status_code == 404
        assert (await c.post(f"{BASE}/{first.json()['id']}/revoke", json={'version': 1, 'reason': 'Staff override'})).status_code == 404
    asyncio.run(scenario(check, monkeypatch))


def test_a_horse_without_an_owner_id_has_no_designations(monkeypatch):
    async def check(c, db, actors, actor):
        actors.update(await _co_owners(db, monkeypatch))
        await db.horses.update_one({'id': 'horse'}, {'$unset': {'owner_id': ''}, '$set': {'primary_owner_id': 'owner'}})
        for who in ('owner', 'coowner'):  # no owner_id to hold a designation for: refused, not a server error
            actor['value'] = actors[who]
            assert (await c.post(BASE, json=terms())).status_code == 404, who
    asyncio.run(scenario(check, monkeypatch))


async def _mine(c, actor, who_user):
    actor['value'] = who_user
    got = await c.get('/api/billing/my-provider-invoices')
    assert got.status_code == 200, got.text
    return [r['id'] for r in got.json()]


def test_everyone_who_chooses_the_payer_reads_the_invoice_without_checkout(monkeypatch):
    async def check(c, db, actors, actor):
        actors.update(await _co_owners(db, monkeypatch))
        payer, inv = await issue(db, actors, 'pinv_default')  # no designation yet: the horse owner pays
        assert payer['basis'] == 'default_owner'
        for who in ('coowner', 'recowner', 'guardian'):
            seen = await access(db, actors, who, inv)
            assert seen['access'] == 'owner_view' and seen['can_pay'] is False, who
            assert await _mine(c, actor, actors[who]) == ['pinv_default'], who
        row = await designate(c, actors, actor)
        _, designated = await issue(db, actors, 'pinv_designated')
        for who in ('owner', 'coowner', 'recowner', 'guardian'):  # the designee pays; every owner keeps the view
            assert (await access(db, actors, who, designated))['access'] == 'owner_view', who
        assert (await access(db, actors, 'payer', designated))['can_pay'] is True
        for who in ('other', 'manager', 'trainer'):
            assert await access(db, actors, who, designated) is None, who
            assert await _mine(c, actor, actors[who]) == [], who
        assert row['owner_id'] == 'owner'
        await db.horses.update_one({'id': 'horse'}, {'$set': {'removed_custodian_user_ids': ['guardian']}})
        assert await access(db, actors, 'guardian', designated) is None  # FD-27: removed, so no view
        assert await _mine(c, actor, actors['guardian']) == []
    asyncio.run(scenario(check, monkeypatch))


def test_switch_off_only_the_invoice_owner_views(monkeypatch):
    async def check(c, db, actors, actor):
        actors.update(await _co_owners(db, monkeypatch, on=False))
        _, inv = await issue(db, actors)
        assert (await access(db, actors, 'owner', inv))['can_pay'] is True
        for who in ('coowner', 'recowner', 'guardian'):
            assert await access(db, actors, who, inv) is None, who
            assert await _mine(c, actor, actors[who]) == [], who
    asyncio.run(scenario(check, monkeypatch))


def test_an_invoice_stays_with_the_owner_it_was_issued_to(monkeypatch):
    async def check(c, db, actors, actor):
        actors.update(await _co_owners(db, monkeypatch))
        _, old = await issue(db, actors, 'pinv_before_sale')
        await db.horses.update_one({'id': 'horse'}, {'$set': {'owner_id': 'other'}})  # coowner still named on it
        assert await access(db, actors, 'coowner', old) is None  # never a previous owner's invoice
        assert (await access(db, actors, 'owner', old))['can_pay'] is True  # still the previous owner's own
        _, new = await issue(db, actors, 'pinv_after_sale')
        assert new['owner_id'] == 'other'
        assert (await access(db, actors, 'coowner', new))['access'] == 'owner_view'
        assert await _mine(c, actor, actors['coowner']) == ['pinv_after_sale']
    asyncio.run(scenario(check, monkeypatch))


def test_owner_record_in_another_barn_counts_and_an_account_link_does_not(monkeypatch):
    async def check(c, db, actors, actor):
        actors.update(await _co_owners(db, monkeypatch))
        await db.owners.update_one({'id': 'owner-record'}, {'$set': {'barn_id': 'elsewhere', 'account_user_id': 'trainer'}})
        _, inv = await issue(db, actors)
        assert (await access(db, actors, 'recowner', inv))['access'] == 'owner_view'  # a record made in another barn
        assert await _mine(c, actor, actors['recowner']) == ['pinv_1']
        assert await access(db, actors, 'trainer', inv) is None  # a paying-account link is not an owner (C27)
        assert await _mine(c, actor, actors['trainer']) == []
        actor['value'] = actors['recowner']
        assert (await c.post(BASE, json=terms())).status_code == 200  # and designates from that record
        assert [r['horse_id'] for r in (await c.get(BASE)).json()] == ['horse']
    asyncio.run(scenario(check, monkeypatch))


def test_other_owner_record_links_and_a_guardian_through_a_minors_record(monkeypatch):
    async def check(c, db, actors, actor):
        actors.update(await _co_owners(db, monkeypatch))
        # The record linked by linked_user_id and named as the primary owner; the minor owns through their own record.
        await db.owners.update_one({'id': 'owner-record'}, {'$unset': {'user_ids': ''}, '$set': {'linked_user_id': 'recowner'}})
        await db.owners.insert_one({'id': 'kid-record', 'barn_id': 'barn', 'user_ids': ['kid']})
        await db.horses.update_one({'id': 'horse'}, {'$set': {'primary_owner_id': 'owner-record',
                                                              'secondary_owner_ids': ['coowner', 'kid-record']}})
        _, inv = await issue(db, actors)
        for who in ('recowner', 'guardian'):
            assert (await access(db, actors, who, inv))['access'] == 'owner_view', who
            assert await _mine(c, actor, actors[who]) == ['pinv_1'], who
            actor['value'] = actors[who]
            assert [r['horse_id'] for r in (await c.get(BASE)).json()] == [], who  # nothing designated yet
        actor['value'] = actors['guardian']
        made = await c.post(BASE, json=terms())
        assert made.status_code == 200, made.text
        actor['value'] = actors['recowner']
        assert [r['id'] for r in (await c.get(BASE)).json()] == [made.json()['id']]
    asyncio.run(scenario(check, monkeypatch))


def test_a_list_decides_each_horse_once_and_never_the_owners_own(monkeypatch):
    async def check(c, db, actors, actor):
        actors.update(await _co_owners(db, monkeypatch))
        for n in range(3):
            await issue(db, actors, f'pinv_{n}')
        real, calls = ppd.decides_for_horse, []

        async def counted(db_, user, horse):
            calls.append((user['id'], horse['id']))
            return await real(db_, user, horse)
        monkeypatch.setattr(ppd, 'decides_for_horse', counted)
        assert sorted(await _mine(c, actor, actors['coowner'])) == ['pinv_0', 'pinv_1', 'pinv_2']
        assert calls == [('coowner', 'horse')]  # once for the horse, not once per invoice
        calls.clear()
        assert sorted(await _mine(c, actor, actors['owner'])) == ['pinv_0', 'pinv_1', 'pinv_2']
        assert calls == []  # the owner reads by owner_id; their own horse isn't decided again
    asyncio.run(scenario(check, monkeypatch))
