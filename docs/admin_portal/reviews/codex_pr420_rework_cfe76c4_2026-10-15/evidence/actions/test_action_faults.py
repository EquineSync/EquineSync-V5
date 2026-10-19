"""Reviewer-only offline reproductions; no provider calls or persistent data."""
import json
from types import SimpleNamespace

import pytest
import test_admin_audit_durability_p01e as shared
from core import audit
from routes import admin_billing_actions as billing


@pytest.fixture
def store(monkeypatch):
    coll = shared._AuditColl()
    monkeypatch.setattr(audit, 'db', SimpleNamespace(audit_log=coll))
    audit.reset_health_for_tests()
    return coll


def test_credit_after_lost_provider_reply_can_be_reissued_without_stable_identity(monkeypatch, store):
    db = shared._db()
    calls = []

    def create_balance_transaction(customer_id, *, params, **kwargs):
        calls.append({'customer': customer_id, 'params': params, 'options': kwargs})
        # The first effect committed at the provider but its reply is lost.
        if len(calls) == 1:
            raise TimeoutError('synthetic lost provider response after committed credit')
        return {'id': 'cbtxn_second_credit'}

    fake = SimpleNamespace(v1=SimpleNamespace(customers=SimpleNamespace(
        create_balance_transaction=create_balance_transaction)))
    monkeypatch.setattr(billing, 'stripe_client', lambda key: fake)
    monkeypatch.setattr(billing, 'stripe_key_mode', lambda key: 'test')
    client = shared._app(db, shared.PA)
    payload = {'amount_cents': 1000, 'reason': 'requested credit'}
    first = client.post('/api/admin/billing/subscriptions/sub_x/credit', json=payload)
    second = client.post('/api/admin/billing/subscriptions/sub_x/credit', json=payload)
    intents = store.by_action('admin.billing.credit.intent')
    outcomes = store.by_action('admin.billing.credit')
    evidence = {'first_status': first.status_code, 'first_body': first.text,
                'second_status': second.status_code, 'provider_calls': calls,
                'intent_ids': [r['metadata']['action_id'] for r in intents],
                'outcomes': [r['outcome'] for r in outcomes],
                'ledger_rows': len(db.billing_actions.rows)}
    print('CREDIT_RETRY=' + json.dumps(evidence, sort_keys=True))
    assert first.status_code == 500 and first.text == 'Internal Server Error'
    assert second.status_code == 200 and len(calls) == 2
    assert all(call['options'] == {} and 'metadata' not in call['params'] for call in calls)
    assert len({r['metadata']['action_id'] for r in intents}) == 2
    assert [r['outcome'] for r in outcomes] == ['uncertain', 'success']
    assert len(db.billing_actions.rows) == 1


def test_suspend_landed_update_then_read_error_is_misreported_failed(monkeypatch, store):
    db = shared._db()
    original = db.users.update_one

    async def landed_update(*args, **kwargs):
        await original(*args, **kwargs)
        raise TimeoutError('synthetic acknowledgment lost after write committed')

    monkeypatch.setattr(db.users, 'update_one', landed_update)
    reply = shared._app(db, shared.SA).post('/api/admin/portal/users/u1/suspend')
    target = next(r for r in db.users.rows if r['id'] == 'u1')
    outcome = store.by_action('admin.user.suspend')[0]
    evidence = {'status': reply.status_code, 'target_account_status': target['account_status'],
                'audit_outcome': outcome['outcome'], 'audit_metadata': outcome['metadata']}
    print('SUSPEND_LANDED=' + json.dumps(evidence, sort_keys=True))
    assert reply.status_code == 500
    assert target['account_status'] == 'suspended'
    assert outcome['outcome'] == 'failed'
    assert outcome['metadata']['external_started_at'] is None


def test_facility_disable_landed_update_is_misreported_failed(monkeypatch, store):
    db = shared._db()
    original = db.barns.update_one

    async def landed_update(*args, **kwargs):
        await original(*args, **kwargs)
        raise TimeoutError('synthetic acknowledgment lost after write committed')

    monkeypatch.setattr(db.barns, 'update_one', landed_update)
    reply = shared._app(db, shared.SA).post('/api/admin/portal/facilities/b1/disable',
                json={'reason_category': 'security', 'reason_details': 'Synthetic reason'})
    target = next(r for r in db.barns.rows if r['id'] == 'b1')
    print('FACILITY_LANDED=' + json.dumps({'status': reply.status_code, 'body': reply.text,
              'target_status': target['status'], 'outcomes': store.by_action('admin.facility.disabled')}, sort_keys=True))
    assert reply.status_code == 500
    assert target['status'] == 'disabled'
    outcome = store.by_action('admin.facility.disabled')[0]
    assert outcome['outcome'] == 'failed' and outcome['metadata']['external_started_at'] is None
