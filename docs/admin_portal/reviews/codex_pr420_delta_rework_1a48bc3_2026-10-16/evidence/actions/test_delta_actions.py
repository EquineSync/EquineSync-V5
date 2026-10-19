"""Reviewer offline delta probes. Assertions document current defects, not desired behavior."""
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
import test_admin_audit_durability_p01e as s
from core import audit
from routes import admin_billing_actions as billing


@pytest.fixture
def env(monkeypatch):
    store = s._AuditColl()
    monkeypatch.setattr(audit, 'db', SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    fake = s._FakeStripeOps()
    monkeypatch.setattr(billing, 'stripe_client', lambda key: fake)
    monkeypatch.setattr(billing, 'stripe_key_mode', lambda key: 'test')
    db = s._db()
    client = s._app(db, s.PA)
    return db, client, fake, store


def test_first_page_without_marker_is_promoted_to_not_effected(env):
    db, c, fake, store = env
    fake.lose_reply_on = {1}
    op = 'page-overflow-credit'
    assert s._credit(c, op=op).status_code == 502
    real_effect = deepcopy(fake.committed[0])
    first_page = [{'id': 'unrelated_' + str(i), 'metadata': {}} for i in range(100)]
    calls = []
    def listing(customer, params=None, options=None):
        calls.append(params)
        if params and params.get('starting_after'):
            return {'data': [real_effect], 'has_more': False}
        return {'data': first_page, 'has_more': True}
    fake.v1.customers.balance_transactions.list = listing
    rec = c.post('/api/admin/billing/operations/' + op + '/reconcile')
    print('TRUNCATED_NEGATIVE=' + json.dumps({'status': rec.status_code, 'state': rec.json().get('state'),
              'retry': rec.json().get('retry'), 'provider_reads': calls, 'effect_on_page_2': real_effect['id']}, sort_keys=True))
    assert rec.status_code == 200 and rec.json()['state'] == 'not_effected'
    assert len(calls) == 1 and rec.json()['retry'] == 'allowed with the same operation_id'


def test_same_key_retry_changes_provider_parameters(env):
    db, c, fake, store = env
    fake.lose_reply_on = {1}
    op = 'same-key-different-payload'
    assert s._credit(c, op=op).status_code == 502
    fake.committed.clear()
    assert c.post('/api/admin/billing/operations/' + op + '/reconcile').json()['state'] == 'not_effected'
    fake.lose_reply_on = set()
    assert s._credit(c, op=op).status_code == 200
    first, second = fake.create_calls
    print('CHANGED_PROVIDER_PARAMS=' + json.dumps({'keys': [first['options'], second['options']],
              'audit_ids': [first['params']['metadata']['equinesync_audit_action_id'], second['params']['metadata']['equinesync_audit_action_id']]}, sort_keys=True))
    assert first['options'] == second['options']
    assert first['params'] != second['params']
    one, two = deepcopy(first['params']), deepcopy(second['params'])
    one['metadata'].pop('equinesync_audit_action_id')
    two['metadata'].pop('equinesync_audit_action_id')
    assert one == two


def test_refund_reconciliation_overwrites_a_later_successful_refund(env, monkeypatch):
    db, c, fake, store = env
    update = db.admin_operations.update_one
    ledger_insert = db.billing_actions.insert_one
    faults = {'flag': 0, 'ledger': 0}
    async def lose_flag(query, patch, *args, **kwargs):
        if query.get('_id') == 'refund-operation-a' and patch.get('$set') == {'local_applied': True}:
            faults['flag'] += 1
            if faults['flag'] == 1:
                raise TimeoutError('synthetic flag write failure')
        return await update(query, patch, *args, **kwargs)
    async def lose_ledger(doc):
        if doc.get('operation_id') == 'refund-operation-a':
            faults['ledger'] += 1
            if faults['ledger'] == 1:
                raise TimeoutError('synthetic ledger write failure')
        return await ledger_insert(doc)
    monkeypatch.setattr(db.admin_operations, 'update_one', lose_flag)
    monkeypatch.setattr(db.billing_actions, 'insert_one', lose_ledger)
    first = c.post(s.REFUND, json={'operation_id':'refund-operation-a', 'amount_cents':1000, 'reason':'A'})
    assert first.status_code == 502 and db.payments.rows[0]['refunded_amount_cents'] == 1000
    second = c.post(s.REFUND, json={'operation_id':'refund-operation-b', 'amount_cents':1000, 'reason':'B'})
    assert second.status_code == 200 and db.payments.rows[0]['refunded_amount_cents'] == 2000
    rec = c.post('/api/admin/billing/operations/refund-operation-a/reconcile')
    print('REFUND_TOTAL_REWIND=' + json.dumps({'first':first.status_code, 'second':second.status_code,
         'reconcile':rec.status_code, 'before_reconcile':2000, 'after_reconcile':db.payments.rows[0]['refunded_amount_cents'],
         'provider_refund_calls':len(fake.refund_calls)}, sort_keys=True))
    assert rec.status_code == 200 and db.payments.rows[0]['refunded_amount_cents'] == 1000
    assert len(fake.refund_calls) == 2


def test_provider_full_refund_cannot_replay_succeeded_operation(env):
    db, c, fake, store = env
    db.provider_invoices.rows.append({'id':'pinv-replay', 'status':'paid', 'total':50,
                       'stripe_payment_intent_id':'pi_provider', 'refunded_amount_cents':0})
    body = {'operation_id':'provider-full-refund', 'reason':'duplicate'}
    path = '/api/admin/billing/provider-invoices/pinv-replay/refund'
    first, second = c.post(path, json=body), c.post(path, json=body)
    print('PROVIDER_REPLAY=' + json.dumps({'first':first.status_code,'second':second.status_code,'second_body':second.json(),
          'provider_calls':len(fake.refund_calls)}, sort_keys=True))
    assert first.status_code == 200 and second.status_code == 422
    assert len(fake.refund_calls) == 1


def test_provider_ledger_landed_insert_is_duplicated_by_reconcile(env, monkeypatch):
    db, c, fake, store = env
    db.provider_invoices.rows.append({'id':'pinv-ledger', 'status':'paid', 'total':50,
                       'stripe_payment_intent_id':'pi_provider', 'refunded_amount_cents':0})
    original = db.provider_billing_actions.insert_one
    calls = 0
    async def landed_insert(doc):
        nonlocal calls
        calls += 1
        await original(doc)
        if calls == 1:
            raise TimeoutError('synthetic acknowledgment lost after ledger committed')
    monkeypatch.setattr(db.provider_billing_actions, 'insert_one', landed_insert)
    first = c.post('/api/admin/billing/provider-invoices/pinv-ledger/refund', json={
        'operation_id':'provider-landed-ledger','amount_cents':1000,'reason':'duplicate'})
    rec = c.post('/api/admin/billing/operations/provider-landed-ledger/reconcile')
    print('PROVIDER_LEDGER_DUPLICATE=' + json.dumps({'first':first.status_code,'reconcile':rec.status_code,
         'ledger_rows':len(db.provider_billing_actions.rows), 'operation_ids':[r['operation_id'] for r in db.provider_billing_actions.rows],
         'provider_calls':len(fake.refund_calls)}, sort_keys=True))
    assert first.status_code == 502 and rec.status_code == 200
    assert len(db.provider_billing_actions.rows) == 2 and len(fake.refund_calls) == 1


def test_missing_context_is_treated_as_no_provider_effect_without_any_read(env, monkeypatch):
    db, c, fake, store = env
    update = db.admin_operations.update_one
    async def lose_context(query, patch, *args, **kwargs):
        if 'context' in patch.get('$set', {}):
            raise TimeoutError('synthetic reconciliation context write failure')
        return await update(query, patch, *args, **kwargs)
    monkeypatch.setattr(db.admin_operations, 'update_one', lose_context)
    fake.lose_reply_on = {1}
    op = 'credit-no-context'
    first = s._credit(c, op=op)
    assert first.status_code == 502 and len(fake.committed) == 1
    rec = c.post('/api/admin/billing/operations/' + op + '/reconcile')
    print('MISSING_CONTEXT_NEGATIVE=' + json.dumps({'first':first.status_code,'reconcile':rec.status_code,
          'state':rec.json()['state'],'provider_lookup_calls':fake.list_calls,'committed_effects':len(fake.committed)}, sort_keys=True))
    assert rec.status_code == 200 and rec.json()['state'] == 'not_effected' and fake.list_calls == 0


def test_failed_refund_marker_is_treated_as_successful_refund(env):
    db, c, fake, store = env
    fake.lose_reply_on = {1}
    first = c.post(s.REFUND, json={'operation_id':'failed-provider-refund','amount_cents':1000,'reason':'A'})
    assert first.status_code == 502
    # A provider refund object exists, but it has definitively failed.
    fake.committed[0]['status'] = 'failed'
    rec = c.post('/api/admin/billing/operations/failed-provider-refund/reconcile')
    print('FAILED_PROVIDER_REFUND=' + json.dumps({'first':first.status_code,'reconcile':rec.status_code,
          'provider_status':'failed','operation_state':rec.json()['state'],
          'local_refunded_amount_cents':db.payments.rows[0]['refunded_amount_cents']}, sort_keys=True))
    assert rec.status_code == 200 and rec.json()['state'] == 'succeeded'
    assert db.payments.rows[0]['refunded_amount_cents'] == 1000
