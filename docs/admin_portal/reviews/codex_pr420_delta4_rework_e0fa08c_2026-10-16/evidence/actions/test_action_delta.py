"""Independent reviewer probes for e0fa08c. All provider methods are offline fakes."""
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import test_admin_audit_durability_p01e as s
from core import audit
from routes import admin_billing_actions as billing

RESULTS = Path(__file__).with_name('action_probe_results.jsonl')


def record(case, **fields):
    result = {'case': case, **fields}
    with RESULTS.open('a') as stream:
        stream.write(json.dumps(result, sort_keys=True) + '\n')
    print(json.dumps(result, sort_keys=True))


@pytest.fixture
def env(monkeypatch):
    store = s._AuditColl()
    monkeypatch.setattr(audit, 'db', SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    fake = s._FakeStripeOps()
    monkeypatch.setattr(billing, 'stripe_client', lambda key: fake)
    monkeypatch.setattr(billing, 'stripe_key_mode', lambda key: 'test')
    db = s._db()
    return db, s._app(db, s.PA), fake, store


def test_cached_credit_mismatch_is_revalidated(env):
    db, c, fake, _ = env
    fake.lose_reply_on = {1}
    op = 'credit-mismatch-repeat'
    first = s._credit(c, op=op)
    assert first.status_code == 502
    fake.committed[0]['amount'] = -50
    one = c.post('/api/admin/billing/operations/' + op + '/reconcile')
    reads = fake.list_calls
    two = c.post('/api/admin/billing/operations/' + op + '/reconcile')
    assert (one.json()['reconciled'], one.json()['reason']) == ('insufficient_evidence', 'amount_mismatch')
    assert (two.json()['reconciled'], two.json()['reason']) == ('insufficient_evidence', 'amount_mismatch')
    assert fake.list_calls == reads + 1 and db.billing_actions.rows == []
    fake.committed[0]['amount'] = -1000
    three = c.post('/api/admin/billing/operations/' + op + '/reconcile')
    assert three.json()['reconciled'] == 'succeeded' and len(db.billing_actions.rows) == 1
    assert len(fake.create_calls) == 1
    record('cached_credit_validation', statuses=[r.status_code for r in (first, one, two, three)],
           verdicts=[r.json().get('reconciled') for r in (one, two, three)],
           provider_calls=len(fake.create_calls), provider_reads=fake.list_calls, ledger_rows=len(db.billing_actions.rows))


@pytest.mark.parametrize('provider_status,omit,status,verdict', [
    ('pending', set(), 202, 'in_flight'),
    ('failed', set(), 409, 'provider_failed'),
    ('succeeded', {'amount'}, 502, 'uncertain'),
])
def test_direct_refund_non_success_never_applies_money(env, provider_status, omit, status, verdict):
    db, c, fake, store = env
    fake.refund_status, fake.omit_fields = provider_status, omit
    body = {'operation_id':'direct-' + provider_status + ('-missing' if omit else ''), 'amount_cents':1000, 'reason':'requested'}
    first = c.post(s.REFUND, json=body)
    assert first.status_code == status and first.json()['state'] == verdict
    outcomes = [r for r in store.by_action('admin.billing.refund') if r['metadata'].get('phase') == 'outcome']
    assert len(outcomes) == 1 and outcomes[0]['status_code'] == status
    expected_outcome = 'pending' if provider_status == 'pending' else 'failed' if provider_status == 'failed' else 'uncertain'
    assert outcomes[0]['outcome'] == expected_outcome
    assert db.payments.rows[0]['refunded_amount_cents'] == 0 and db.billing_actions.rows == []
    replay = c.post(s.REFUND, json=body)
    assert replay.status_code == 409 and len(fake.refund_calls) == 1
    if provider_status != 'failed':
        fake.committed[0]['status'] = 'succeeded'
        fake.omit_fields = set()
        reconcile = c.post('/api/admin/billing/operations/' + body['operation_id'] + '/reconcile')
        assert reconcile.json()['reconciled'] == 'succeeded'
        assert db.payments.rows[0]['refunded_amount_cents'] == 1000 and len(db.billing_actions.rows) == 1
    record('direct_refund_' + provider_status + ('_missing' if omit else ''), statuses=[first.status_code, replay.status_code],
           verdict=first.json()['state'], audit_status=outcomes[0]['status_code'], audit_outcome=outcomes[0]['outcome'],
           provider_calls=len(fake.refund_calls), ledger_rows=len(db.billing_actions.rows))


def test_retry_keeps_pinned_payment_and_amount(env):
    db, c, fake, _ = env
    fake.fail_before_commit_on = {1}
    op = 'refund-target-changed'
    body = {'operation_id':op,'amount_cents':1000,'reason':'requested'}
    first = c.post(s.REFUND, json=body)
    assert first.status_code == 502
    assert c.post('/api/admin/billing/operations/' + op + '/reconcile').json()['reconciled'] == 'not_effected'
    db.payments.rows.append({'id':'p2','subscription_id':'sub_x','status':'succeeded','amount_cents':5000,
                            'refunded_amount_cents':0,'stripe_payment_intent_id':'pi_new','processed_at':'2026-10-17T00:00:00+00:00'})
    retry = c.post(s.REFUND, json=body)
    amounts = {r['stripe_payment_intent_id']:r['refunded_amount_cents'] for r in db.payments.rows}
    row = next(r for r in db.admin_operations.rows if r['_id'] == op)
    assert retry.status_code == 200 and fake.refund_calls[-1]['params']['payment_intent'] == 'pi_x'
    assert amounts == {'pi_x':1000,'pi_new':0}
    assert row['context']['stripe_payment_intent_id'] == 'pi_x'
    assert db.billing_actions.rows[0]['stripe_payment_intent_id'] == 'pi_x'
    record('pinned_refund_binding', statuses=[first.status_code,retry.status_code], provider_pi=fake.refund_calls[-1]['params']['payment_intent'],
           local_totals=amounts, provider_calls=len(fake.refund_calls), provider_effects=len(fake.committed))


def test_pinned_credit_currency_is_preserved_after_failed_intent(env):
    """Original defect schedule, inverted: first provider request honors pinned USD."""
    db, c, fake, store = env
    db.subscriptions.rows[0]['currency'] = 'usd'
    store.fail_on_call = {1}
    first = s._credit(c, op='credit-currency-drift')
    row = db.admin_operations.rows[0]
    assert first.status_code == 503 and row['context']['currency'] == 'usd'
    assert not row.get('provider_request') and fake.create_calls == []
    db.subscriptions.rows[0]['currency'] = 'eur'
    retry = s._credit(c, op='credit-currency-drift')
    assert retry.status_code == 200
    assert fake.create_calls[0]['params']['currency'] == 'usd'
    assert row['context']['currency'] == 'usd' and row['provider_request']['currency'] == 'usd'
    record('pinned_credit_currency_preserved', statuses=[first.status_code,retry.status_code],
           pinned_currency=row['context']['currency'], provider_currency=fake.create_calls[0]['params']['currency'],
           operation_state=row['state'], provider_calls=len(fake.create_calls), provider_effects=len(fake.committed),
           ledger_rows=len(db.billing_actions.rows))


@pytest.mark.parametrize('currency,reason', [('eur','currency_mismatch'), (None,'missing_fields')])
def test_direct_credit_currency_validation_and_audit_status(env, currency, reason):
    db, c, fake, store = env
    original = fake.v1.customers.balance_transactions.create
    def changed(*args, **kwargs):
        result = original(*args, **kwargs)
        result['currency'] = currency
        return result
    fake.v1.customers.balance_transactions.create = changed
    op = 'credit-direct-currency-' + ('missing' if currency is None else currency)
    response = s._credit(c, op=op)
    assert response.status_code == 502 and response.json()['reason'] == reason
    assert db.billing_actions.rows == []
    outcomes = [r for r in store.by_action('admin.billing.credit') if r['metadata'].get('phase') == 'outcome']
    assert len(outcomes) == 1
    assert (outcomes[0]['outcome'], outcomes[0]['status_code']) == ('uncertain',502)
    again = c.post('/api/admin/billing/operations/' + op + '/reconcile')
    assert again.json()['reconciled'] == 'insufficient_evidence' and again.json()['reason'] == reason
    assert fake.list_calls == 1 and db.billing_actions.rows == []
    fake.committed[0]['currency'] = 'usd'
    final = c.post('/api/admin/billing/operations/' + op + '/reconcile')
    assert final.json()['reconciled'] == 'succeeded'
    assert len(fake.create_calls) == 1 and len(db.billing_actions.rows) == 1
    record('direct_credit_currency_' + reason, statuses=[response.status_code,again.status_code,final.status_code],
           direct_reason=reason, audit_outcome=outcomes[0]['outcome'], audit_status=outcomes[0]['status_code'],
           provider_calls=len(fake.create_calls),provider_reads=fake.list_calls,ledger_rows=len(db.billing_actions.rows))


def test_lost_reply_credit_currency_revalidated_for_list_and_cached_reference(env):
    db, c, fake, _ = env
    fake.lose_reply_on = {1}
    op = 'credit-lost-currency'
    first = s._credit(c, op=op)
    assert first.status_code == 502
    fake.committed[0]['currency'] = 'eur'
    rec_path = '/api/admin/billing/operations/' + op + '/reconcile'
    first_read = c.post(rec_path)
    cached_read = c.post(rec_path)
    for response in (first_read,cached_read):
        assert response.json()['reconciled'] == 'insufficient_evidence' and response.json()['reason'] == 'currency_mismatch'
    assert fake.list_calls == 2 and db.billing_actions.rows == []
    fake.committed[0]['currency'] = 'usd'
    settled = c.post(rec_path)
    assert settled.json()['reconciled'] == 'succeeded' and len(db.billing_actions.rows) == 1
    assert len(fake.create_calls) == 1
    record('lost_reply_credit_currency',statuses=[r.status_code for r in (first,first_read,cached_read,settled)],
           verdicts=[r.json().get('reconciled') for r in (first_read,cached_read,settled)],
           provider_calls=len(fake.create_calls),provider_reads=fake.list_calls,ledger_rows=len(db.billing_actions.rows))


def mongo_check(check):
    from pymongo import MongoClient
    from test_onboarding_recovery_commands import run_db
    temporary_names = []
    async def wrapped(raw):
        temporary_names.append(raw.name)
        await check(raw)
    try:
        run_db(wrapped)
    finally:
        verification = MongoClient(os.environ['MONGO_URL'], serverSelectionTimeoutMS=3000)
        try:
            leftovers = sorted(set(temporary_names) & set(verification.list_database_names()))
        finally:
            verification.close()
        record('local_mongo_cleanup', databases=temporary_names, remaining=leftovers, verified_removed=not leftovers)
        assert leftovers == []


def app_for(db):
    from fastapi import FastAPI
    async def current():
        return dict(s.PA)
    app = FastAPI()
    app.include_router(billing.build_router(db=db, get_current_user=current), prefix='/api')
    return app


def test_real_mongo_refund_status_race_is_cas_protected(env):
    _, _, fake, _ = env
    async def check(raw):
        await raw.subscriptions.insert_one({'id':'s1','stripe_subscription_id':'sub_x','status':'active',
                                          'billing_provider':'stripe','stripe_customer_id':'cus_x'})
        await raw.payments.insert_one({'id':'p1','subscription_id':'sub_x','status':'succeeded','amount_cents':5000,
                                      'refunded_amount_cents':0,'stripe_payment_intent_id':'pi_x','processed_at':'2026-10-15T00:00:00+00:00'})
        paused, release = asyncio.Event(), asyncio.Event()
        class Payments:
            def __getattr__(self, key):
                return getattr(raw.payments, key)
            async def find_one(self, query, projection=None):
                row = await raw.payments.find_one(query, projection)
                if projection and projection.get('refunded_amount_cents') == 1 and projection.get('amount_cents') == 1 and row['refunded_amount_cents'] == 1000:
                    paused.set()
                    await release.wait()
                return row
        class DB:
            def __getitem__(self, key):
                return Payments() if key == 'payments' else raw[key]
            def __getattr__(self, key):
                return self[key]
        app = app_for(DB())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,raise_app_exceptions=False),base_url='http://test') as client:
            a = asyncio.create_task(client.post(s.REFUND,json={'operation_id':'mongo-status-a','amount_cents':1000,'reason':'A'}))
            try:
                await asyncio.wait_for(paused.wait(),5)
                b = await client.post(s.REFUND,json={'operation_id':'mongo-status-b','amount_cents':4000,'reason':'B'})
                between = (await raw.payments.find_one({}))['status']
            finally:
                release.set()
            ar = await a
            read = await client.get('/api/admin/billing/operations/mongo-status-a')
        row = await raw.payments.find_one({})
        assert [ar.status_code,b.status_code,read.status_code] == [200,200,200]
        assert between == row['status'] == 'refunded' and row['refunded_amount_cents'] == 5000
        assert len(fake.refund_calls) == 2
        record('real_mongo_refund_status_CAS', statuses=[ar.status_code,b.status_code,read.status_code],
               status_before_resume=between, final_status=row['status'], refunded=row['refunded_amount_cents'],
               provider_calls=len(fake.refund_calls), ledger_rows=await raw.billing_actions.count_documents({}))
    mongo_check(check)


def test_real_mongo_credit_receipt_post_get_replay_are_json_safe(env):
    _, _, fake, _ = env
    async def check(raw):
        await raw.subscriptions.insert_one({'id':'s1','stripe_subscription_id':'sub_x','status':'active',
                                          'billing_provider':'stripe','stripe_customer_id':'cus_x'})
        body = {'operation_id':'mongo-normal-credit','amount_cents':1000,'reason':'synthetic'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_for(raw),raise_app_exceptions=False),base_url='http://test') as client:
            first = await client.post(s.CREDIT,json=body)
            get = await client.get('/api/admin/billing/operations/mongo-normal-credit')
            replay = await client.post(s.CREDIT,json=body)
        op = await raw.admin_operations.find_one({'_id':'mongo-normal-credit'})
        rows = await raw.billing_actions.count_documents({'operation_id':'mongo-normal-credit'})
        assert [first.status_code,get.status_code,replay.status_code] == [200,200,200]
        assert op['state'] == 'succeeded' and '_id' not in op['receipt']['action']
        json.dumps(op['receipt'])
        assert len(fake.create_calls) == len(fake.committed) == rows == 1
        record('real_mongo_normal_receipt', statuses=[first.status_code,get.status_code,replay.status_code],
               operation_state=op['state'], receipt_internal_id_present='_id' in op['receipt']['action'],
               provider_calls=len(fake.create_calls), provider_effects=len(fake.committed), ledger_rows=rows)
    mongo_check(check)
