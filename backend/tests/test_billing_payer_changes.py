"""Prospective responsibility: real Mongo CAS, immutable history, no providers."""
import asyncio
from copy import deepcopy
from datetime import date
import pytest
from test_designated_adult_payers import scenario, accept, invoice


async def setup(c, db, actors, actor):
    old = await accept(c, actors, actor)
    new = await accept(c, actors, actor, payer_user_id='other', source_reference='Replacement agreement')
    actor['value'] = actors['issuer']
    draft = (await c.post('/api/invoices', json=invoice(old, status='draft'))).json()
    assert draft.get('id'), draft
    issued = (await c.post('/api/invoices', json=invoice(old))).json()
    issued_before = await db.invoices.find_one({'id': issued['id']})
    await db.invoice_send_attempts.insert_one({'id': 'old-send', 'invoice_id': issued['id'], 'response': deepcopy(issued)})
    return old, new, draft, issued_before


def command(old, new, items):
    return {'source_assignment_id': old['id'], 'source_assignment_version': old['version'],
            'target_assignment_id': new['id'], 'target_assignment_version': new['version'],
            'effective_date': date.today().isoformat(), 'items': items}


async def preview(c, body):
    response = await c.post('/api/billing/payer-changes/preview', json=body)
    assert response.status_code == 200, response.text
    return response.json()['preview_id']


async def apply(c, key):
    return await c.post(f'/api/billing/payer-changes/{key}/apply', json={'confirm_reviewed_preview': True})


def test_selected_draft_changes_only_while_issued_history_and_receipts_stay_identical(monkeypatch):
    async def check(c, db, actors, actor):
        old, new, draft, before = await setup(c, db, actors, actor)
        key = await preview(c, command(old, new, [{'kind': 'draft_invoice', 'id': draft['id']}]))
        result = await apply(c, key)
        assert result.status_code == 200 and result.json()['status'] == 'complete', result.text
        changed = await db.invoices.find_one({'id': draft['id']})
        assert changed['owner_id'] == 'other' and changed['payer_assignment_id'] == new['id']
        assert changed['total'] == draft['total'] and changed['status'] == 'draft' and not changed['sent_at']
        assert await db.invoices.find_one({'id': before['id']}) == before
        assert (await db.invoice_send_attempts.find_one({'id': 'old-send'}))['response']['owner_id'] == 'payer'
        assert (await apply(c, key)).json() == result.json()
        actor['value'] = actors['other']
        assert before['id'] not in [r['id'] for r in (await c.get('/api/billing/my-invoices')).json()]
        assert (await c.get(f'/api/billing/payer-changes/{key}/receipt')).status_code == 403
        assert await db.notifications.count_documents({}) == 0
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize('change', ['amount', 'issued', 'target_revoked', 'target_adult_removed', 'subject_move'])
def test_stale_preview_rejected_before_mutation(monkeypatch, change):
    async def check(c, db, actors, actor):
        old, new, draft, _ = await setup(c, db, actors, actor)
        key = await preview(c, command(old, new, [{'kind': 'draft_invoice', 'id': draft['id']}]))
        if change == 'amount': await db.invoices.update_one({'id': draft['id']}, {'$set': {'total': 999}})
        if change == 'issued': await db.invoices.update_one({'id': draft['id']}, {'$set': {'status': 'open', 'sent_at': 'now'}})
        if change == 'target_revoked': await db.billing_responsibilities.update_one({'id': new['id']}, {'$set': {'status': 'revoked'}, '$inc': {'version': 1}})
        if change == 'target_adult_removed': await db.users.update_one({'id': 'other'}, {'$set': {'minor_status': 'unknown'}})
        if change == 'subject_move': await db.horses.update_one({'id': 'horse'}, {'$set': {'barn_id': 'elsewhere'}})
        result = await apply(c, key)
        assert result.status_code == 409, result.text
        assert (await db.invoices.find_one({'id': draft['id']}))['owner_id'] == 'payer'
        assert await db.billing_payer_change_receipts.count_documents({}) == 0
    asyncio.run(scenario(check, monkeypatch))


def test_two_competing_previews_never_both_reassign_same_draft(monkeypatch):
    async def check(c, db, actors, actor):
        old, new, draft, _ = await setup(c, db, actors, actor)
        third = await accept(c, actors, actor, payer_user_id='mixed', source_reference='Third adult agreement')
        actor['value'] = actors['issuer']
        item = [{'kind': 'draft_invoice', 'id': draft['id']}]
        first, second = await preview(c, command(old, new, item)), await preview(c, command(old, third, item))
        results = await asyncio.gather(apply(c, first), apply(c, second))
        assert sum(r.status_code == 200 and r.json()['status'] == 'complete' for r in results) == 1
        assert all(r.status_code == 409 or r.json()['status'] in {'complete', 'not_applied'} for r in results)
        stored = await db.invoices.find_one({'id': draft['id']})
        assert stored['payer_change_revision'] == 1 and len(stored['payer_change_history']) == 1
    asyncio.run(scenario(check, monkeypatch))


def test_future_period_selection_preserves_unselected_periods_and_materializes_chosen_payer(monkeypatch):
    async def check(c, db, actors, actor):
        old, new, _, _ = await setup(c, db, actors, actor)
        body = {**invoice(old), 'description': 'Monthly board', 'start_date': '2098-01-01', 'day_of_month': 1}
        made = await c.post('/api/recurring-charges', json=body)
        assert made.status_code == 200, made.text
        charge = made.json()
        items = [{'kind': 'recurring_period', 'id': charge['id'], 'period': p} for p in ['2098-01', '2098-03']]
        key = await preview(c, command(old, new, items))
        applied = await apply(c, key)
        assert applied.json()['status'] == 'complete', applied.text
        row = await db.recurring_charges.find_one({'id': charge['id']})
        assert row['owner_id'] == 'payer' and set(row['payer_period_overrides']) == {'2098-01', '2098-03'}
        for period, payer in [('2098-01', 'other'), ('2098-02', 'payer'), ('2098-03', 'other')]:
            result = await c.post('/api/admin/recurring-charges/run', json={'period': period})
            assert result.status_code == 200 and result.json()['generated_count'] == 1, result.text
            generated = await db.invoices.find_one({'recurring_charge_id': charge['id'], 'period_key': period})
            assert generated['owner_id'] == payer
        again = await c.post('/api/admin/recurring-charges/run', json={'period': '2098-01'})
        assert again.json()['generated_count'] == 0
        assert await db.invoices.count_documents({'recurring_charge_id': charge['id']}) == 3
    asyncio.run(scenario(check, monkeypatch))


def test_period_materialization_wins_race_then_preview_cannot_reassign_issued_history(monkeypatch):
    async def check(c, db, actors, actor):
        old, new, _, _ = await setup(c, db, actors, actor)
        made = await c.post('/api/recurring-charges', json={**invoice(old), 'description': 'Monthly board', 'start_date': '2098-01-01', 'day_of_month': 1})
        charge = made.json()
        key = await preview(c, command(old, new, [{'kind': 'recurring_period', 'id': charge['id'], 'period': '2098-01'}]))
        result = await c.post('/api/admin/recurring-charges/run', json={'period': '2098-01'})
        assert result.json()['generated_count'] == 1, result.text
        assert (await apply(c, key)).status_code == 409
        assert (await db.invoices.find_one({'recurring_charge_id': charge['id']}))['owner_id'] == 'payer'
    asyncio.run(scenario(check, monkeypatch))


def test_reject_past_effective_date_issued_selection_wrong_subject_and_unaccepted_target(monkeypatch):
    async def check(c, db, actors, actor):
        old, new, draft, issued = await setup(c, db, actors, actor)
        body = command(old, new, [{'kind': 'draft_invoice', 'id': draft['id']}])
        assert (await c.post('/api/billing/payer-changes/preview', json={**body, 'effective_date': '2020-01-01'})).status_code == 409
        assert (await c.post('/api/billing/payer-changes/preview', json={**body, 'items': [{'kind': 'draft_invoice', 'id': issued['id']}]})).status_code == 409
        await db.billing_responsibilities.update_one({'id': new['id']}, {'$set': {'status': 'pending', 'accepted_version': None}})
        assert (await c.post('/api/billing/payer-changes/preview', json=body)).status_code == 409
        await db.billing_responsibilities.update_one({'id': new['id']}, {'$set': {'status': 'active', 'accepted_version': 1, 'horse_id': None}})
        assert (await c.post('/api/billing/payer-changes/preview', json=body)).status_code == 409
    asyncio.run(scenario(check, monkeypatch))


def test_other_facility_and_trainer_cannot_use_preview(monkeypatch):
    async def check(c, db, actors, actor):
        old, new, draft, _ = await setup(c, db, actors, actor)
        key = await preview(c, command(old, new, [{'kind': 'draft_invoice', 'id': draft['id']}]))
        actor['value'] = actors['trainer']
        assert (await apply(c, key)).status_code == 403
        actor['value'] = {**actors['issuer'], 'barn_id': 'elsewhere'}
        assert (await apply(c, key)).status_code == 404
    asyncio.run(scenario(check, monkeypatch))


def test_send_started_on_old_payer_cannot_issue_after_draft_reassignment(monkeypatch):
    async def check(c, db, actors, actor):
        old, new, draft, _ = await setup(c, db, actors, actor)
        key = await preview(c, command(old, new, [{'kind': 'draft_invoice', 'id': draft['id']}]))
        reached, release = asyncio.Event(), asyncio.Event()
        collection_type = type(db.invoices)
        original = collection_type.update_one
        async def gated(collection, scope, update, *args, **kwargs):
            if collection.name == 'invoices' and update.get('$set', {}).get('sent_at'):
                reached.set()
                await release.wait()
            return await original(collection, scope, update, *args, **kwargs)
        monkeypatch.setattr(collection_type, 'update_one', gated)
        sending = asyncio.create_task(c.post(f"/api/invoices/{draft['id']}/send", json={'request_id': 'concurrent-send-123'}))
        await asyncio.wait_for(reached.wait(), timeout=5)
        changed = await apply(c, key)
        assert changed.json()['status'] == 'complete', changed.text
        release.set()
        sent = await sending
        assert sent.status_code == 409, sent.text
        row = await db.invoices.find_one({'id': draft['id']})
        assert row['owner_id'] == 'other' and row['status'] == 'draft'
        assert await db.notifications.count_documents({}) == 0
    asyncio.run(scenario(check, monkeypatch))


def test_mid_apply_race_reports_partial_receipt_and_never_reapplies_success(monkeypatch):
    async def check(c, db, actors, actor):
        old, new, draft, _ = await setup(c, db, actors, actor)
        second = (await c.post('/api/invoices', json=invoice(old, status='draft'))).json()
        key = await preview(c, command(old, new, [{'kind': 'draft_invoice', 'id': r['id']} for r in [draft, second]]))
        collection_type = type(db.invoices)
        original = collection_type.update_one
        async def racing(collection, scope, update, *args, **kwargs):
            if collection.name == 'invoices' and scope.get('id') == second['id'] and update.get('$inc', {}).get('payer_change_revision'):
                await original(collection, {'id': second['id']}, {'$set': {'total': 999}})
            return await original(collection, scope, update, *args, **kwargs)
        monkeypatch.setattr(collection_type, 'update_one', racing)
        result = await apply(c, key)
        assert result.json()['status'] == 'partial', result.text
        assert [r['status'] for r in result.json()['outcomes']] == ['applied', 'not_applied']
        replay = await apply(c, key)
        assert replay.json() == result.json()
        assert (await db.invoices.find_one({'id': draft['id']}))['payer_change_revision'] == 1
        assert (await db.invoices.find_one({'id': second['id']}))['owner_id'] == 'payer'
    asyncio.run(scenario(check, monkeypatch))


def test_invalid_historical_bill_day_has_actionable_hold(monkeypatch):
    async def check(c, db, actors, actor):
        old, new, _, _ = await setup(c, db, actors, actor)
        made = await c.post('/api/recurring-charges', json={**invoice(old), 'description': 'Monthly board', 'start_date': '2098-01-01', 'day_of_month': 1})
        charge = made.json()
        await db.recurring_charges.update_one({'id': charge['id']}, {'$set': {'day_of_month': 'invalid'}})
        result = await c.post('/api/billing/payer-changes/preview', json=command(old, new, [{'kind': 'recurring_period', 'id': charge['id'], 'period': '2098-01'}]))
        assert result.status_code == 409 and 'correction' in result.text
    asyncio.run(scenario(check, monkeypatch))


def test_overridden_month_is_reachable_for_another_prospective_change(monkeypatch):
    async def check(c, db, actors, actor):
        old, new, _, _ = await setup(c, db, actors, actor)
        third = await accept(c, actors, actor, payer_user_id='mixed', source_reference='Third reviewed responsibility')
        actor['value'] = actors['issuer']
        made = await c.post('/api/recurring-charges', json={**invoice(old), 'description': 'Monthly board', 'start_date': '2098-01-01', 'day_of_month': 1})
        charge = made.json()
        item = [{'kind': 'recurring_period', 'id': charge['id'], 'period': '2098-01'}]
        assert (await apply(c, await preview(c, command(old, new, item)))).json()['status'] == 'complete'
        candidates = (await c.get(f"/api/billing/payer-change-candidates/{new['id']}")).json()['items']
        assert len(candidates) == 1 and candidates[0]['assigned_periods'] == ['2098-01']
        assert candidates[0]['default_assignment'] is False
        assert (await apply(c, await preview(c, command(new, third, item)))).json()['status'] == 'complete'
        stored = await db.recurring_charges.find_one({'id': charge['id']})
        assert stored['owner_id'] == 'payer' and stored['payer_period_overrides']['2098-01']['binding']['owner_id'] == 'mixed'
    asyncio.run(scenario(check, monkeypatch))


def test_accepted_future_responsibility_can_be_planned_without_current_issue_authority(monkeypatch):
    async def check(c, db, actors, actor):
        old = await accept(c, actors, actor)
        new = await accept(c, actors, actor, payer_user_id='other', source_reference='Future replacement', effective_from='2098-01-01')
        actor['value'] = actors['issuer']
        draft = (await c.post('/api/invoices', json=invoice(old, status='draft', issue_date='2098-01-01'))).json()
        body = command(old, new, [{'kind': 'draft_invoice', 'id': draft['id']}])
        body['effective_date'] = '2098-01-01'
        key = await preview(c, body)
        assert (await apply(c, key)).json()['status'] == 'complete'
        sent = await c.post(f"/api/invoices/{draft['id']}/send", json={'request_id': 'future-still-held-123'})
        assert sent.status_code == 409
        assert await db.notifications.count_documents({}) == 0
    asyncio.run(scenario(check, monkeypatch))
