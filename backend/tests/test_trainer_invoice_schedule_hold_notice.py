"""G-108: a held scheduled trainer invoice tells whoever may manage the schedule, once each per month.

A scheduled run that holds a month records the hold on the schedule only. These tests pin who is told, when, and
in which words:

* the program's trainer, and whoever set the schedule when that is someone else, each only while they may still
  manage it and open the page the notice links to (``require_action`` with ``manage_recurring`` and
  ``read_issuer``);
* once per person, schedule and month, under an id the bell can mark read, in the schedule's barn: the next
  day's rerun writes nothing new (a notice read stays read), and the next month tells again;
* the terms wording only while the agreement is active and an accepted version other than the schedule's is in
  force in the month; any other hold, a revoked agreement's among them, gets the general wording;
* nobody for a month that was invoiced, nor for a hold that only races someone's own edit of the schedule;
* a notice that can't be written leaves the hold recorded and the run going.

Loopback replica-set tests (the ``scenario`` of test_trainer_billing_authority); no providers or messages.
"""
import asyncio
from datetime import date
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from core import in_app_notices, trainer_billing_authority as tba, trainer_invoice_operations as ops
from routes.notification_reads import MAX_ID_LENGTH
from tests.test_trainer_billing_authority import accepted, scenario

TITLE = 'Monthly invoice not sent: North trainer program for Adult rider without horse'
LINK = ('/billing/trainer-agreements', 'Review Schedule', 'billing')
STAFF = {'id': '5f0c8a52-7d3e-4b9a-9c21-3e6f1d2a8b47', 'role': 'groom', 'barn_id': 'barn',
         'minor_status': 'adult', 'full_name': 'Delegated staff member'}   # a real account id's length (uuid4)
GRANT = {'grantee_user_id': STAFF['id'], 'actions': ['read_issuer', 'issue_invoice', 'manage_recurring'],
         'effective_from': '2020-01-01', 'effective_through': None,
         'source_reference': 'Reviewed scoped staff authority', 'confirmed': True}


def changed(month):
    return (f"The {month} invoice was not sent because the accepted terms changed. Set the schedule again from the "
            "new terms' first month. For a month already past, issue its invoice by hand.")


def general(month):
    return f"The {month} invoice was not sent automatically. Open the schedule to see why it is held."


async def scheduled(c, db, actors, holder, monkeypatch, *, by=None, actions=GRANT['actions']):
    """An accepted monthly agreement with a schedule from October 2026, set by the trainer or by ``by``, a staff
    member the trainer delegates to; October is invoiced."""
    binding = await accepted(c, actors, holder)
    monkeypatch.setattr('routes.billing.notify_owner_billing',
                        AsyncMock(return_value={'inbox': True, 'email': {'status': 'disabled'}}))
    monkeypatch.setenv('ENABLE_TRAINER_INVOICE_AUTOMATION', 'true')
    grant = None
    if by:
        await db.users.insert_one(dict(by))
        response = await c.post(f"/api/billing/trainer-bindings/programs/{binding['program_id']}/grants",
                                json={**GRANT, 'actions': list(actions)})
        assert response.status_code == 200, response.text
        grant = response.json()
        holder['actor'] = dict(by)
    body = {'request_id': 'schedule-0001', 'program_id': binding['program_id'], 'agreement_id': binding['agreement_id'],
            'agreement_version': 1, 'starts_on': '2026-10-01', 'due_day': 15, 'enabled': True,
            'expected_revision': None, 'confirmed': True}
    response = await c.post('/api/billing/trainer-invoice-schedules', json=body)
    assert response.status_code == 200, response.text
    holder['actor'] = actors['trainer']
    assert (await ops.run_scheduled(db, today=date(2026, 10, 14)))['created'] == 1
    return binding, grant


async def amend(db, binding, starts='2026-11-01'):
    """An accepted amendment from ``starts``, stored as respond() leaves one: a second accepted version, the first
    unchanged. Under the next-whole-month rule it starts on a month's first day."""
    agreement = await db[tba.AGREEMENTS].find_one({'id': binding['agreement_id']})
    second = {**agreement['versions'][0], 'version': 2, 'effective_from': starts}
    await db[tba.AGREEMENTS].update_one({'id': binding['agreement_id']},
                                        {'$push': {'versions': second}, '$inc': {'revision': 1}})


async def told(db, user_id):
    """The person's hold notices, oldest first (their ids are hashes, so they carry no order)."""
    rows = await db.notifications.find({'user_id': user_id, 'event_type': 'trainer_invoice.schedule_held'},
                                       {'_id': 0}).sort([('created_at', 1), ('id', 1)]).to_list(length=None)
    assert all(len(row['id']) <= MAX_ID_LENGTH for row in rows), [row['id'] for row in rows]
    return [(row['title'], row['summary'], row['link'], row['link_label'], row['category']) for row in rows]


@pytest.mark.parametrize('hold', ['amended', 'revoked', 'amended_and_revoked'])
def test_a_held_month_tells_the_trainer_once_naming_the_month_and_agreement(monkeypatch, hold):
    async def run(c, db, actors, holder):
        binding, _ = await scheduled(c, db, actors, holder, monkeypatch)
        if hold != 'revoked':
            await amend(db, binding)
        if hold != 'amended':
            await db[tba.AGREEMENTS].update_one({'id': binding['agreement_id']}, {'$set': {'status': 'revoked'}})
        assert (await ops.run_scheduled(db, today=date(2026, 11, 1)))['held'] == 1
        summary = changed('November 2026') if hold == 'amended' else general('November 2026')
        assert await told(db, 'trainer') == [(TITLE, summary, *LINK)]
        assert [await told(db, uid) for uid in ('payer', 'guardian', 'groom', 'facility')] == [[], [], [], []]
        assert await db.notifications.distinct('barn_id', {'event_type': 'trainer_invoice.schedule_held'}) == ['barn']
        assert await db.invoices.count_documents({}) == 1
    asyncio.run(scenario(run, monkeypatch))


def test_the_same_hold_the_next_day_tells_nobody_again_and_the_next_month_tells_again(monkeypatch):
    async def run(c, db, actors, holder):
        binding, _ = await scheduled(c, db, actors, holder, monkeypatch)
        await amend(db, binding)
        assert (await ops.run_scheduled(db, today=date(2026, 11, 1)))['held'] == 1
        read = '2026-11-01T12:00:00+00:00'   # the trainer reads it before the next runs
        await db.notifications.update_many({'user_id': 'trainer'}, {'$set': {'read_at': read}})
        for day in (date(2026, 11, 2), date(2026, 11, 30)):
            assert (await ops.run_scheduled(db, today=day))['held'] == 1
        assert await told(db, 'trainer') == [(TITLE, changed('November 2026'), *LINK)]
        assert await db.notifications.distinct('read_at', {'user_id': 'trainer'}) == [read]
        assert (await ops.run_scheduled(db, today=date(2026, 12, 1)))['held'] == 1
        assert await told(db, 'trainer') == [(TITLE, changed('November 2026'), *LINK),
                                             (TITLE, changed('December 2026'), *LINK)]
    asyncio.run(scenario(run, monkeypatch))


def test_a_schedule_set_by_delegated_staff_tells_both_and_not_staff_whose_grant_ended(monkeypatch):
    async def run(c, db, actors, holder):
        binding, grant = await scheduled(c, db, actors, holder, monkeypatch, by=STAFF)
        await amend(db, binding)
        assert (await ops.run_scheduled(db, today=date(2026, 11, 1)))['held'] == 1
        november = [(TITLE, changed('November 2026'), *LINK)]
        assert (await told(db, 'trainer'), await told(db, STAFF['id'])) == (november, november)
        ended = await c.post(f"/api/billing/trainer-bindings/grants/{grant['id']}/revoke",
                             json={'revision': 1, 'reason': 'End prior duties', 'confirmed': True})
        assert ended.status_code == 200, ended.text
        assert (await ops.run_scheduled(db, today=date(2026, 12, 1)))['held'] == 1
        assert await told(db, 'trainer') == [*november, (TITLE, changed('December 2026'), *LINK)]
        assert await told(db, STAFF['id']) == november
    asyncio.run(scenario(run, monkeypatch))


def test_staff_who_may_manage_the_schedule_but_not_open_its_page_are_not_told(monkeypatch):
    """A staff member holding manage_recurring without read_issuer set the schedule. The trainer agreements page
    lists a delegated program only through read_issuer, so a notice would name the beneficiary to someone who
    can't open the page it links to: only the trainer is told."""
    async def run(c, db, actors, holder):
        binding, _ = await scheduled(c, db, actors, holder, monkeypatch, by=STAFF,
                                     actions=['issue_invoice', 'manage_recurring'])
        await amend(db, binding)
        assert (await ops.run_scheduled(db, today=date(2026, 11, 1)))['held'] == 1
        november = [(TITLE, changed('November 2026'), *LINK)]
        assert (await told(db, 'trainer'), await told(db, STAFF['id'])) == (november, [])
    asyncio.run(scenario(run, monkeypatch))


def test_a_month_that_was_invoiced_tells_nobody(monkeypatch):
    """Passes on main too: only a hold tells anyone."""
    async def run(c, db, actors, holder):
        await scheduled(c, db, actors, holder, monkeypatch)
        assert (await ops.run_scheduled(db, today=date(2026, 10, 15)))['skipped'] == 1
        assert (await ops.run_scheduled(db, today=date(2026, 11, 1)))['created'] == 1
        assert await db.notifications.count_documents({'event_type': 'trainer_invoice.schedule_held'}) == 0
    asyncio.run(scenario(run, monkeypatch))


@pytest.mark.parametrize('call', [1, 2], ids=['before_the_run_checks_it', 'while_its_invoice_is_issued'])
def test_a_hold_that_races_an_edit_of_the_schedule_tells_nobody(monkeypatch, call):
    """Passes on main too. Someone edits the schedule after the run has read it. Before the run checks the schedule
    again, the run holds with "The schedule was changed"; once issue() has begun, issue() holds with "The
    scheduled-run authority changed". The next daily run reads the edited schedule, so nobody is told of either."""
    async def run(c, db, actors, holder):
        binding, _ = await scheduled(c, db, actors, holder, monkeypatch)
        original, calls, issue, raised = tba.require_action, [], ops.issue, []

        async def require_action(db_, user, program_id, action):
            calls.append(action)
            if len(calls) == call:   # the edit lands now: after the run's read, before the check of this call's step
                await db.trainer_invoice_schedules.update_one({'program_id': program_id}, {'$inc': {'version': 1}})
            return await original(db_, user, program_id, action)

        async def issuing(*args, **kwargs):
            try:
                return await issue(*args, **kwargs)
            except HTTPException as error:
                raised.append(error.detail)
                raise
        monkeypatch.setattr(tba, 'require_action', require_action)
        monkeypatch.setattr(ops, 'issue', issuing)
        assert (await ops.run_scheduled(db, today=date(2026, 11, 1)))['held'] == 1
        assert raised == ([] if call == 1 else ['The scheduled-run authority changed'])
        assert await db.invoices.count_documents({}) == 1
        assert await db.notifications.count_documents({'event_type': 'trainer_invoice.schedule_held'}) == 0
    asyncio.run(scenario(run, monkeypatch))


def test_a_notice_that_cannot_be_written_leaves_the_hold_recorded_and_the_run_going(monkeypatch):
    """The hold is recorded before anyone is told, and a notice whose write fails is logged, not raised. Fails on
    main, where no notice is attempted."""
    async def run(c, db, actors, holder):
        binding, _ = await scheduled(c, db, actors, holder, monkeypatch)
        await amend(db, binding)
        writer = AsyncMock(side_effect=RuntimeError('notice store down'))
        monkeypatch.setattr(in_app_notices, 'update_one', writer)
        try:
            result = await ops.run_scheduled(db, today=date(2026, 11, 1))
        except RuntimeError as error:
            result = repr(error)
        assert (result, writer.await_count) == ({'created': 0, 'skipped': 0, 'held': 1}, 1)
        schedule = await db.trainer_invoice_schedules.find_one({'program_id': binding['program_id']})
        assert schedule['last_state'] == 'held'
    asyncio.run(scenario(run, monkeypatch))
