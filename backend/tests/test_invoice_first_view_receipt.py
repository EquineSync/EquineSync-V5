"""First view is an exact stored receipt, including competing requests."""
import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from tests.test_financial_allocation_and_disclosure import invoice
from tests.test_trainer_billing_authority import scenario
from routes import billing

URL = '/api/invoices/invoice/viewed'


@pytest.mark.parametrize('initial', [{}, {'viewed_at': None}, {'viewed_at': ''}])
def test_first_view_response_matches_stored_timestamp_and_repeat_preserves_it(monkeypatch, initial):
    async def run(c, db, actors, holder):
        await db.invoices.insert_one(invoice(**initial)); holder['actor'] = {**actors['payer'], 'role': 'horse_owner'}
        first = datetime(2026, 10, 16, 18, tzinfo=timezone.utc)
        with patch.object(billing, '_now_utc', side_effect=[first, first + timedelta(microseconds=1), first + timedelta(hours=1)]) as clock:
            response = await c.post(URL)
            assert response.status_code == 200, response.text
            saved = await db.invoices.find_one({'id': 'invoice'})
            assert response.json()['viewed_at'] == saved['viewed_at'] == first.isoformat()
            assert clock.call_count == 1
            again = await c.post(URL)
            assert again.status_code == 200 and again.json() == response.json()
            assert clock.call_count == 1
        assert saved['status'] == 'open' and not saved.get('paid_at')
    asyncio.run(scenario(run, monkeypatch))


def test_concurrent_first_views_return_the_stored_winner(monkeypatch):
    async def run(c, db, actors, holder):
        await db.invoices.insert_one(invoice()); holder['actor'] = {**actors['payer'], 'role': 'horse_owner'}
        original = billing.br.require_personal
        reached = 0; both_loaded = asyncio.Event()
        async def sync_authority(*args, **kwargs):
            nonlocal reached
            await original(*args, **kwargs)
            reached += 1
            if reached == 2: both_loaded.set()
            if reached <= 2: await asyncio.wait_for(both_loaded.wait(), 5)
        monkeypatch.setattr(billing.br, 'require_personal', sync_authority)
        stamp = datetime(2026, 10, 16, 18, tzinfo=timezone.utc)
        with patch.object(billing, '_now_utc', side_effect=[stamp + timedelta(seconds=n) for n in range(10)]) as clock:
            replies = await asyncio.gather(c.post(URL), c.post(URL))
        assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
        saved = await db.invoices.find_one({'id': 'invoice'})
        assert {r.json()['viewed_at'] for r in replies} == {saved['viewed_at']}
        assert saved['viewed_at'] in {stamp.isoformat(), (stamp + timedelta(seconds=1)).isoformat()}
        assert clock.call_count == 2
        assert saved['status'] == 'open' and not saved.get('paid_at')
    asyncio.run(scenario(run, monkeypatch))


@pytest.mark.parametrize('change', ['delete', 'other_payer', 'other_barn', 'draft', 'new_assignment', 'assignment_version'])
def test_record_removed_or_reassigned_after_authorization_cannot_return_stale_view(monkeypatch, change):
    async def run(c, db, actors, holder):
        await db.invoices.insert_one(invoice()); holder['actor'] = {**actors['payer'], 'role': 'horse_owner'}
        original = billing.br.require_personal
        changed = False
        async def authorize_then_change(*args, **kwargs):
            nonlocal changed
            await original(*args, **kwargs)
            if not changed:
                changed = True
                if change == 'delete': await db.invoices.delete_one({'id': 'invoice'})
                else:
                    field, value = {'other_payer': ('owner_id', 'someone-else'), 'other_barn': ('barn_id', 'someone-else'), 'draft': ('status', 'draft'), 'new_assignment': ('payer_assignment_id', 'not-authorized'), 'assignment_version': ('payer_assignment_version', 2)}[change]
                    await db.invoices.update_one({'id': 'invoice'}, {'$set': {field: value}})
        monkeypatch.setattr(billing.br, 'require_personal', authorize_then_change)
        response = await c.post(URL)
        assert response.status_code == (409 if change == 'assignment_version' else 404)
        saved = await db.invoices.find_one({'id': 'invoice'})
        assert saved is None or not saved.get('viewed_at')
    asyncio.run(scenario(run, monkeypatch))


@pytest.mark.parametrize('actor', ['facility', 'guardian', 'groom'])
def test_nonpayer_cannot_mark_or_read_first_view(monkeypatch, actor):
    async def run(c, db, actors, holder):
        await db.invoices.insert_one(invoice()); holder['actor'] = actors[actor]
        assert (await c.post(URL)).status_code == 404
        assert not (await db.invoices.find_one({'id': 'invoice'})).get('viewed_at')
    asyncio.run(scenario(run, monkeypatch))


def test_missing_invoice_returns_no_timestamp(monkeypatch):
    async def run(c, db, actors, holder):
        holder['actor'] = {**actors['payer'], 'role': 'horse_owner'}
        response = await c.post(URL)
        assert response.status_code == 404 and response.json() == {'detail': 'Invoice not found'}
        assert await db.invoices.count_documents({}) == 0
    asyncio.run(scenario(run, monkeypatch))
