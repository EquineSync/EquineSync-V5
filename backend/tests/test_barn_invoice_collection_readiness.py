"""Provider-free route contract: readable payee and only currently permitted rails."""
from copy import deepcopy
import pytest
from unittest.mock import AsyncMock
from test_barn_invoice_payments import _FakeDB, _billing_client, _owner, _invoice, _onboarded_barn, _patch_stripe
from core import invoice_financial_commands


def _audit_failure_diagnostics(audit, captured_count):
    """Failure-only observations; counts/list are not an atomic time snapshot."""
    def attribute(value, name):
        try:
            return getattr(value, name, None)
        except Exception:
            return None

    def scalar(value):
        return value if type(value) in (str, int, float, bool) else None

    # Copy once: another thread may append after the assertion has failed.
    try:
        sequence = list(audit.await_args_list)
    except Exception:
        sequence = None
    current_count = attribute(audit, 'await_count')
    boundary = captured_count if type(captured_count) is int else None
    entries = []
    for ordinal, call in enumerate(sequence or [], start=1):
        kwargs = attribute(call, 'kwargs')
        kwargs = kwargs if type(kwargs) is dict else {}
        scope = attribute(kwargs.get('request'), 'scope')
        scope = scope if type(scope) is dict else {}
        path = scope.get('path')
        path = path.split('?', 1)[0].split('#', 1)[0] if type(path) is str and path.startswith('/') else None
        entries.append({
            'ordinal': ordinal,
            'after_captured_count': ordinal > boundary if boundary is not None else None,
            **{key: scalar(kwargs.get(key)) for key in
               ('action', 'resource_type', 'resource_id', 'outcome', 'status_code')},
            'request_method': scalar(scope.get('method')),
            'request_path': path,
        })
    return {
        'captured_count': boundary,
        'diagnostic_await_count': current_count if type(current_count) is int else None,
        'copied_sequence_length': len(sequence) if sequence is not None else None,
        'count_boundary_after_ordinal': boundary,
        'audit_calls': entries,
    }


def setup(monkeypatch, *, key='sk_test_local_only', barn_changes=None, invoice_changes=None):
    monkeypatch.setattr("routes.billing.audit.record", AsyncMock())
    calls = _patch_stripe(monkeypatch, key=key)
    db = _FakeDB()
    db.barns.rows.append({**_onboarded_barn(), 'name': 'Synthetic Current Facility', **(barn_changes or {})})
    db.invoices.rows.append(_invoice(**(invoice_changes or {})))
    client, db = _billing_client(_owner(), db)
    return client, db, calls


def preview(client):
    response = client.get('/api/invoices/inv-1/fee-preview')
    assert response.status_code == 200, response.text
    return response.json()


def test_invoice_specific_safe_merchant_and_eligible_test_rails_without_provider(monkeypatch):
    client, db, calls = setup(monkeypatch)
    before = deepcopy(db.barns.rows)
    data = preview(client)
    assert data['invoice_id'] == 'inv-1' and data['currency'] == 'USD'
    assert data['merchant'] == {'id': 'barn-1', 'display_name': 'Synthetic Current Facility'}
    assert data['payment_options']['status'] == 'ready'
    assert [r['rail'] for r in data['payment_options']['rails']] == ['card', 'bank_transfer']
    assert data['collectable'] is True and data['collection_hold'] is None
    assert data['buyer_price_cents'] == data['amount_cents'] + data['fee_cents']
    assert 'acct_' not in str(data) and 'stripe_connect_account_id' not in str(data)
    assert calls == [] and db.barns.rows == before


@pytest.mark.parametrize('key', ['', 'unrecognized', 'pk_test_not_a_server_key', 'sk_live_local_only'])
def test_unknown_missing_or_unapproved_live_configuration_withholds_all_rails(monkeypatch, key):
    client, db, calls = setup(monkeypatch, key=key)
    monkeypatch.delenv('STRIPE_LIVE_BARN_INVOICES_ENABLED', raising=False)
    data = preview(client)
    assert data['payment_options'] == {'status': 'unavailable', 'rails': []}
    assert data['collectable'] is False and data['collection_hold']
    assert data['amount_cents'] == 10000  # valid balance survives a collection hold
    assert client.post('/api/invoices/inv-1/checkout').status_code == 503
    assert calls == [] and not db.invoices.rows[0].get('financial_command')


@pytest.mark.parametrize('barn_changes', [
    {'stripe_connect_account_id': None}, {'stripe_connect_status': 'pending'}, {'name': ''}, {'name': None},
    {'payout_eligibility': {'stripe_status': 'active', 'admin_hold': {'active': True, 'reason': 'private KYC detail'}}},
])
def test_unready_merchant_or_active_admin_hold_blocks_preview_and_checkout(monkeypatch, barn_changes):
    client, db, calls = setup(monkeypatch, barn_changes=barn_changes)
    data = preview(client)
    assert data['collectable'] is False and data['payment_options'] == {'status': 'unavailable', 'rails': []}
    assert data['collection_hold'] and 'private KYC detail' not in str(data)
    assert client.post('/api/invoices/inv-1/checkout').status_code == 409
    assert calls == []


def test_existing_active_during_step_up_policy_is_preserved(monkeypatch):
    client, db, calls = setup(monkeypatch, barn_changes={'payout_eligibility': {'stripe_status': 'due_soon', 'currently_due': ['private_requirement']}})
    assert preview(client)['collectable'] is True
    assert calls == []


def test_live_card_only_or_enabled_bank_uses_exact_current_flags(monkeypatch):
    client, db, calls = setup(monkeypatch, key='sk_live_local_only')
    monkeypatch.setenv('STRIPE_LIVE_BARN_INVOICES_ENABLED', 'true')
    monkeypatch.delenv('STRIPE_LIVE_BARN_INVOICE_ACH_ENABLED', raising=False)
    assert [r['rail'] for r in preview(client)['payment_options']['rails']] == ['card']
    monkeypatch.setenv('STRIPE_LIVE_BARN_INVOICE_ACH_ENABLED', 'true')
    assert [r['rail'] for r in preview(client)['payment_options']['rails']] == ['card', 'bank_transfer']
    assert calls == []


@pytest.mark.parametrize('changes', [{'status': 'paid'}, {'status': 'void'}, {'financial_command': {'id': 'unknown-command', 'state': 'pending', 'kind': 'checkout'}}])
def test_noncollectable_invoice_never_offers_rails(monkeypatch, changes):
    client, db, calls = setup(monkeypatch, invoice_changes=changes)
    data = preview(client)
    assert data['collectable'] is False and data['payment_options'] == {'status': 'unavailable', 'rails': []}
    assert calls == []


def test_minor_payment_authorization_preview_is_read_only_and_unavailable(monkeypatch):
    client, db, calls = setup(monkeypatch, invoice_changes={'rider_id': 'minor'})
    db.riders.rows.append({'id': 'minor', 'barn_id': 'barn-1', 'minor_status': 'minor_13_to_17'})
    before = deepcopy(db.invoices.rows)
    data = preview(client)
    assert data['collectable'] is False and data['payment_options']['rails'] == []
    assert data['collection_hold'] == 'Payment authorization requires review. Contact the issuer.'
    assert db.invoices.rows == before and calls == []
    assert client.post('/api/invoices/inv-1/checkout').status_code == 403
    assert calls == []


@pytest.mark.parametrize('change', [{'payout_eligibility': {'admin_hold': {'active': True}}}, {'stripe_connect_account_id': 'acct_different'}])
def test_merchant_rechecked_after_invoice_claim_before_provider_effect(monkeypatch, change):
    client, db, calls = setup(monkeypatch)
    original = invoice_financial_commands.claim
    async def claim(*args, **kwargs):
        result = await original(*args, **kwargs)
        db.barns.rows[0].update(change)
        return result
    monkeypatch.setattr(invoice_financial_commands, 'claim', claim)
    denied = client.post('/api/invoices/inv-1/checkout')
    assert denied.status_code == 409, denied.text
    assert calls == [] and db.invoices.rows[0].get('financial_command') is None
    assert 'stripe_checkout_session_id' not in db.invoices.rows[0]


def test_wrong_payer_and_minor_are_denied_before_readable_merchant(monkeypatch):
    client, db, calls = setup(monkeypatch)
    for actor, code in [(_owner(id='other'),404), (_owner(minor_status='minor_13_to_17'),403)]:
        c, _ = _billing_client(actor, db)
        response = c.get('/api/invoices/inv-1/fee-preview')
        assert response.status_code == code and 'merchant' not in response.json() and 'Synthetic Current Facility' not in response.text
    assert calls == []


@pytest.mark.parametrize('revoke_during_claim', [False, True])
def test_exact_current_minor_consent_is_rechecked_for_quote_and_payment(monkeypatch, revoke_during_claim):
    import asyncio
    from test_billing_explicit_adult_subject import scenario, invoice
    from test_barn_invoice_payments import _FakeStripeClient
    async def run(c, db, holder, actors, audit):
        monkeypatch.setenv('STRIPE_API_KEY', 'sk_test_local_only')
        calls = []
        monkeypatch.setattr('routes.billing.stripe_client', lambda *a, **kw: _FakeStripeClient(calls))
        await db.barns.update_one({'id': 'barn'}, {'$set': {'stripe_connect_account_id': 'acct_synthetic', 'stripe_connect_status': 'active'}})
        await db.guardian_workflow_consents.insert_one({'id': 'child_payment_consent', 'barn_id': 'barn',
            'student_profile_id': 'child', 'guardian_user_id': 'guardian', 'workflow': 'payment',
            'scope_reference': 'billing_agreement:synthetic-child', 'policy_version': 'billing-payment-v1',
            'status': 'granted', 'version': 1})
        created = await c.post('/api/invoices', json=invoice(student_profile_id='child', billing_agreement_id='synthetic-child', status='open'))
        assert created.status_code == 200, created.text
        inv = created.json()
        holder['user'] = actors['guardian']
        allowed = await c.get('/api/invoices/' + inv['id'] + '/fee-preview')
        assert allowed.status_code == 200 and allowed.json()['collectable'] is True
        before = await db.invoices.find_one({'id': inv['id']})
        audit_count = audit.await_count
        async def revoke():
            await db.guardian_workflow_consents.update_one({'id': 'child_payment_consent'}, {'$set': {'status': 'revoked', 'version': 2}})
        if revoke_during_claim:
            original = invoice_financial_commands.claim
            async def claim(*args, **kwargs):
                result = await original(*args, **kwargs)
                await revoke()
                return result
            monkeypatch.setattr(invoice_financial_commands, 'claim', claim)
        else:
            await revoke()
            denied = await c.get('/api/invoices/' + inv['id'] + '/fee-preview')
            assert denied.status_code == 200, denied.text
            assert denied.json()['collectable'] is False and denied.json()['payment_options']['rails'] == []
            assert denied.json()['collection_hold'] == 'Payment authorization requires review. Contact the issuer.'
            assert await db.invoices.find_one({'id': inv['id']}) == before
            assert audit.await_count == audit_count  # preview is read-only, even on denial
        checkout = await c.post('/api/invoices/' + inv['id'] + '/checkout')
        assert checkout.status_code == 403, checkout.text
        current = await db.invoices.find_one({'id': inv['id']})
        assert calls == [] and not current.get('financial_command') and not current.get('stripe_checkout_session_id')
    asyncio.run(scenario(monkeypatch, run))


@pytest.mark.parametrize('later_change', [None, 'revoke', 'amend'])
def test_accepted_designated_payer_quote_uses_invoice_version_without_relaxing_checkout(monkeypatch, later_change):
    import asyncio
    from datetime import date
    from test_billing_explicit_adult_subject import scenario, invoice
    from test_barn_invoice_payments import _FakeStripeClient
    async def run(c, db, holder, actors, audit):
        monkeypatch.setenv('STRIPE_API_KEY', 'sk_test_local_only')
        calls = []
        monkeypatch.setattr('routes.billing.stripe_client', lambda *a, **kw: _FakeStripeClient(calls))
        await db.barns.update_one({'id': 'barn'}, {'$set': {'stripe_connect_account_id': 'acct_synthetic', 'stripe_connect_status': 'active'}})
        terms = {'request_id': 'synthetic-preview-assignment', 'payer_user_id': 'guardian', 'rider_id': 'rider_adult',
                 'source_reference': 'synthetic-adult-service', 'source_version': 'v1',
                 'reviewed_terms': 'Synthetic adult payer explicitly accepts this adult participant service.',
                 'effective_from': date.today().isoformat(), 'issuer_review_confirmed': True}
        proposed = await c.post('/api/billing/responsibilities', json=terms)
        assert proposed.status_code == 200, proposed.text
        assignment = proposed.json()
        holder['user'] = actors['guardian']
        accepted = await c.post('/api/billing/responsibilities/' + assignment['id'] + '/accept', json={'version': 1, 'accept_responsibility': True})
        assert accepted.status_code == 200, accepted.text
        holder['user'] = actors['issuer']
        created = await c.post('/api/invoices', json=invoice(rider_id='rider_adult', payer_assignment_id=assignment['id'],
            payer_assignment_version=1, billing_agreement_id=terms['source_reference'], status='open'))
        assert created.status_code == 200, created.text
        inv = created.json()
        holder['user'] = actors['guardian']
        before = await db.invoices.find_one({'id': inv['id']})
        count = audit.await_count
        result = await c.get('/api/invoices/' + inv['id'] + '/fee-preview')
        assert result.status_code == 200, result.text
        assert result.json()['collectable'] is True and result.json()['payment_options']['status'] == 'ready'
        assert result.json()['merchant'] == {'id': 'barn', 'display_name': 'Synthetic barn'}
        assert await db.invoices.find_one({'id': inv['id']}) == before and audit.await_count == count and calls == [], _audit_failure_diagnostics(audit, count)
        # A preview is not the payer's acceptance of a checkout quote/version.
        for body in ({}, {'payer_assignment_version': 2}):
            denied = await c.post('/api/invoices/' + inv['id'] + '/checkout', json=body)
            assert denied.status_code == 409, denied.text
        if later_change:
            await db.billing_responsibilities.update_one({'id': assignment['id']}, {'$set': {
                'status': 'revoked' if later_change == 'revoke' else 'active',
                'version': 2, 'accepted_version': None if later_change == 'revoke' else 2}})
            denied = await c.get('/api/invoices/' + inv['id'] + '/fee-preview')
            assert denied.status_code == 404 and 'merchant' not in denied.json()
            denied = await c.post('/api/invoices/' + inv['id'] + '/checkout', json={'payer_assignment_version': 1})
            assert denied.status_code == 404 and calls == []
        else:
            allowed = await c.post('/api/invoices/' + inv['id'] + '/checkout', json={'payer_assignment_version': 1})
            assert allowed.status_code == 200, allowed.text
            assert len(calls) == 1 and calls[0]['kind'] == 'checkout_session'
    asyncio.run(scenario(monkeypatch, run))
