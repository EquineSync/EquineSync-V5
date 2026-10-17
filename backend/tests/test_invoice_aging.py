"""Aging is an explicit issuer calendar projection, never payment authority."""
import asyncio
from copy import deepcopy
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock

import pytest

from core import invoice_aging as aging
from core.financial_journal import initialize


def row(**values):
    return {'id': 'invoice', 'barn_id': 'barn', 'created_by_role': 'barn_owner',
            'status': 'open', 'due_date': '2026-11-01', 'total': 100, **values}


def basis(zone='America/Chicago'):
    return aging.setting_basis('barn', {'timezone': zone})


@pytest.mark.parametrize('instant,expected', [
    ('2026-11-01T05:00:00+00:00', 'due'),
    ('2026-11-02T04:30:00+00:00', 'due'),
    ('2026-11-02T05:59:59.999999+00:00', 'due'),
    ('2026-11-02T06:00:00+00:00', 'past_due'),
    ('2026-11-02T06:30:00+00:00', 'past_due'),
])
def test_fall_dst_due_day_is_never_shortened(instant, expected):
    original = row(); saved = deepcopy(original)
    result = aging.project(original, basis(), now=datetime.fromisoformat(instant))
    assert result['state'] == expected and result['issuer_timezone'] == 'America/Chicago'
    assert result['basis'] == 'legacy_current_facility_setting'
    assert original == saved


@pytest.mark.parametrize('zone,due,instant,expected', [
    ('America/Chicago', '2026-03-08', '2026-03-09T04:59:59+00:00', 'due'),
    ('America/Chicago', '2026-03-08', '2026-03-09T05:00:00+00:00', 'past_due'),
    ('Asia/Tokyo', '2026-12-31', '2026-12-31T15:00:00+00:00', 'past_due'),
    ('UTC', '2028-02-29', '2028-03-01T00:00:00+00:00', 'past_due'),
])
def test_calendar_boundaries_not_fixed_offsets(zone, due, instant, expected):
    assert aging.project(row(due_date=due), basis(zone), now=datetime.fromisoformat(instant))['state'] == expected


@pytest.mark.parametrize('zone', [None, '', 'invalid/zone'])
def test_unknown_zone_is_not_utc_default_or_payment_hold(zone):
    result = aging.project(row(), basis(zone))
    assert result['state'] == 'unavailable' and result['issuer_timezone'] is None
    assert 'collection_hold' not in result and 'collectable' not in result


@pytest.mark.parametrize('due', ['2026-02-30', '2026-11-01T12:00:00Z', None, 'junk'])
def test_unknown_due_day_is_not_silently_normalized(due):
    assert aging.project(row(due_date=due), basis())['state'] == 'unavailable'


def test_snapshot_stays_fixed_while_legacy_current_basis_changes():
    now = datetime(2026, 11, 2, 4, 30, tzinfo=timezone.utc)
    snapshot = aging.snapshot(basis(), actor_id='issuer', now=now)
    fixed = aging.project(row(aging_basis=snapshot), basis('Asia/Tokyo'), now=now)
    legacy = aging.project(row(), basis('Asia/Tokyo'), now=now)
    assert fixed['state'] == 'due' and fixed['basis'] == 'issuance_snapshot'
    assert legacy['state'] == 'past_due' and legacy['basis'] == 'legacy_current_facility_setting'
    assert fixed['basis_version'] != legacy['basis_version']
    assert aging.project(row(aging_basis={**snapshot, 'barn_id': 'another'}), basis(), now=now)['state'] == 'unavailable'


def test_unknown_snapshot_does_not_later_claim_new_setting_as_historical_terms():
    unknown = aging.snapshot(basis(None), actor_id='issuer')
    assert aging.project(row(aging_basis=unknown), basis(), now=datetime.now(timezone.utc))['state'] == 'unavailable'


@pytest.mark.parametrize('extra', [{'created_by_role': 'trainer'}, {'issuer_kind': 'trainer_program'}, {'issuer_kind': 'provider'}])
def test_independent_issuer_does_not_borrow_facility_zone(extra):
    assert aging.project(row(**extra), basis())['state'] == 'unavailable'


@pytest.mark.parametrize('status', ['draft', 'paid', 'void', 'credit', 'disputed'])
def test_calendar_does_not_replace_financial_states(status):
    assert aging.project(row(status=status), basis())['state'] == 'not_applicable'


def test_explicit_report_day_is_labeled_and_does_not_use_clock_day():
    p = aging.project(row(), basis(), report_day=date(2026, 11, 1), now=datetime(2026, 11, 8, tzinfo=timezone.utc))
    assert p['state'] == 'due' and p['as_of_date'] == '2026-11-01'
    assert p['clock_basis'] == 'explicit_report_calendar_date'


def test_enrichment_resolves_invoice_issuer_once_and_does_not_modify_rows(monkeypatch):
    find = AsyncMock(return_value={'timezone': 'America/Chicago'})
    monkeypatch.setattr(aging, 'find_barn_doc', find)
    rows = [row(id='one'), row(id='two')]; before = deepcopy(rows)
    result = asyncio.run(aging.enrich(object(), rows, now=datetime(2026, 11, 2, 6, 30, tzinfo=timezone.utc)))
    assert [r['aging_projection']['state'] for r in result] == ['past_due', 'past_due']
    assert rows == before and find.await_count == 1
    assert find.call_args.args[1] == 'barn'


def test_unknown_aging_preserves_verified_owner_and_report_balances():
    from routes.billing_summary import summarize_invoices
    from routes.backlog import _financial_report_summary
    from core.billing_projection import project_invoice
    from core.financial_report_projection import _public_row, INVOICE_FIELDS
    original = row(owner_id='payer')
    original['financial_ledger'] = initialize(original)
    original['aging_projection'] = aging.project(original, basis(None))
    p = project_invoice(original)
    summary = summarize_invoices([original], barn_id='barn')
    group = summary['groups'][0]
    assert summary['status'] == 'ready' and group['amount_due_cents'] == p['quote']['buyer_price_cents']
    assert group['overdue_cents'] is None and group['aging_review_count'] == 1
    report = _financial_report_summary([_public_row(original, p, INVOICE_FIELDS)], [], as_of=date(2026, 11, 2))
    assert report['status'] == 'ready'
    assert report['groups'][0]['remaining_service_amount_cents'] == 10000
    assert report['groups'][0]['overdue_service_amount_cents'] is None


def test_same_issuer_day_controls_owner_and_report_aging():
    from routes.billing_summary import summarize_invoices
    from routes.backlog import _financial_report_summary
    from core.billing_projection import project_invoice
    from core.financial_report_projection import _public_row, INVOICE_FIELDS
    for instant, overdue in [('2026-11-02T04:30:00+00:00', False), ('2026-11-02T06:30:00+00:00', True)]:
        original = row(owner_id='payer')
        original['financial_ledger'] = initialize(original)
        original['aging_projection'] = aging.project(original, basis(), now=datetime.fromisoformat(instant))
        p = project_invoice(original)
        summary = summarize_invoices([original], barn_id='barn')['groups'][0]
        report = _financial_report_summary([_public_row(original, p, INVOICE_FIELDS)], [])['groups'][0]
        assert summary['overdue_cents'] == (p['quote']['buyer_price_cents'] if overdue else 0)
        assert report['overdue_service_amount_cents'] == (10000 if overdue else 0)


def test_naive_instant_is_unknown_without_process_timezone_conversion():
    p = aging.project(row(), basis(), now=datetime(2026, 11, 2, 4, 30))
    assert p['state'] == 'unavailable' and p['as_of_instant'] is None


def test_explicit_report_rows_and_totals_share_selected_day_without_mutation():
    from routes.backlog import _financial_report_summary
    from core.billing_projection import project_invoice
    from core.financial_report_projection import _public_row, INVOICE_FIELDS
    original = row(owner_id='payer')
    original['financial_ledger'] = initialize(original)
    original['aging_projection'] = aging.project(original, basis(), now=datetime(2026, 11, 2, 6, 30, tzinfo=timezone.utc))
    public = _public_row(original, project_invoice(original), INVOICE_FIELDS)
    before = deepcopy(public)
    report = _financial_report_summary([public], [], as_of=date(2026, 11, 1))
    assert report['clock_basis'] == 'explicit_report_calendar_date'
    assert report['groups'][0]['overdue_service_amount_cents'] == 0
    assert report['invoice_rows'][0]['aging_projection']['state'] == 'due'
    assert report['invoice_rows'][0]['aging_projection']['as_of_date'] == report['aging_bases'][0]['as_of_date'] == '2026-11-01'
    assert public == before
