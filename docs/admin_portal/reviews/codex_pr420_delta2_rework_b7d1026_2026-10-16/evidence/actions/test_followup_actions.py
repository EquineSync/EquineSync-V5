"""Reviewer-only offline probes for the b7d1026 delta; no provider calls."""
import asyncio
import json
from types import SimpleNamespace

import httpx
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


def test_credit_mismatch_becomes_success_on_second_reconcile(env):
    db, c, fake, store = env
    fake.lose_reply_on = {1}
    op = 'credit-mismatch-repeat'
    assert s._credit(c, op=op).status_code == 502
    fake.committed[0]['amount'] = -50
    one = c.post('/api/admin/billing/operations/' + op + '/reconcile')
    before_reads = fake.list_calls
    two = c.post('/api/admin/billing/operations/' + op + '/reconcile')
    print('CREDIT_MISMATCH_REPEAT=' + json.dumps({'first_verdict':one.json().get('reconciled'),
          'first_reason':one.json().get('reason'),'second_verdict':two.json().get('reconciled'),
          'second_provider_reads':fake.list_calls-before_reads,'ledger_amount':db.billing_actions.rows[0]['amount_cents'],
          'actual_provider_amount':fake.committed[0]['amount']}, sort_keys=True))
    assert one.json()['reconciled'] == 'insufficient_evidence'
    assert one.json()['reason'] == 'amount_mismatch'
    assert two.json()['reconciled'] == 'succeeded' and fake.list_calls == before_reads
    assert db.billing_actions.rows[0]['amount_cents'] == 1000


def test_pinned_provider_payment_and_local_payment_diverge_on_retry(env):
    db, c, fake, store = env
    fake.fail_before_commit_on = {1}
    op = 'refund-target-changed'
    body = {'operation_id':op,'amount_cents':1000,'reason':'requested'}
    assert c.post(s.REFUND, json=body).status_code == 502
    assert c.post('/api/admin/billing/operations/' + op + '/reconcile').json()['reconciled'] == 'not_effected'
    db.payments.rows.append({'id':'p2','subscription_id':'sub_x','status':'succeeded','amount_cents':5000,
                'refunded_amount_cents':0,'stripe_payment_intent_id':'pi_new','processed_at':'2026-10-17T00:00:00+00:00'})
    retry = c.post(s.REFUND, json=body)
    amounts = {r['stripe_payment_intent_id']:r['refunded_amount_cents'] for r in db.payments.rows}
    row = next(r for r in db.admin_operations.rows if r['_id'] == op)
    print('PINNED_TARGET_DRIFT=' + json.dumps({'retry':retry.status_code,'provider_pi':fake.refund_calls[-1]['params']['payment_intent'],
          'local_totals':amounts,'recovery_context_pi':row['context']['stripe_payment_intent_id'],
          'ledger_pi':db.billing_actions.rows[0]['stripe_payment_intent_id']}, sort_keys=True))
    assert retry.status_code == 200
    assert fake.refund_calls[-1]['params']['payment_intent'] == 'pi_x'
    assert amounts == {'pi_x':0,'pi_new':1000}
    assert row['context']['stripe_payment_intent_id'] == 'pi_new'


def test_distinct_refunds_can_rewind_derived_status(env, monkeypatch):
    db, c, fake, store = env
    original = db.payments.find_one
    async def run():
        paused, release = asyncio.Event(), asyncio.Event()
        async def read_then_pause(query, projection=None):
            row = await original(query, projection)
            if projection == {'_id':0,'amount_cents':1,'refunded_amount_cents':1} and row['refunded_amount_cents'] == 1000:
                paused.set()
                await release.wait()
            return row
        monkeypatch.setattr(db.payments, 'find_one', read_then_pause)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=c.app, raise_app_exceptions=False),base_url='http://test') as client:
            a = asyncio.create_task(client.post(s.REFUND,json={'operation_id':'refund-status-a','amount_cents':1000,'reason':'A'}))
            await asyncio.wait_for(paused.wait(),3)
            b = await client.post(s.REFUND,json={'operation_id':'refund-status-b','amount_cents':4000,'reason':'B'})
            status_before = db.payments.rows[0]['status']
            release.set()
            ar = await a
        return ar,b,status_before
    a,b,between = asyncio.run(run())
    print('REFUND_STATUS_RACE=' + json.dumps({'a':a.status_code,'b':b.status_code,'status_before_resume':between,
          'final_status':db.payments.rows[0]['status'],'refunded':db.payments.rows[0]['refunded_amount_cents'],
          'paid':db.payments.rows[0]['amount_cents'],'provider_calls':len(fake.refund_calls)}, sort_keys=True))
    assert a.status_code == 200 and b.status_code == 200
    assert between == 'refunded' and db.payments.rows[0]['status'] == 'succeeded'
    assert db.payments.rows[0]['refunded_amount_cents'] == 5000


def test_direct_pending_refund_is_terminal_succeeded(env):
    db, c, fake, store = env
    fake.refund_status = 'pending'
    body = {'operation_id':'pending-direct-refund','amount_cents':1000,'reason':'requested'}
    first = c.post(s.REFUND, json=body)
    reconcile = c.post('/api/admin/billing/operations/pending-direct-refund/reconcile')
    print('PENDING_DIRECT=' + json.dumps({'first':first.status_code,'provider_status':fake.committed[0]['status'],
          'refunded':db.payments.rows[0]['refunded_amount_cents'],'operation_state':db.admin_operations.rows[0]['state'],
          'reconcile':reconcile.json().get('reconciled'),'provider_reads':fake.list_calls}, sort_keys=True))
    assert first.status_code == 200 and db.admin_operations.rows[0]['state'] == 'succeeded'
    assert db.payments.rows[0]['refunded_amount_cents'] == 1000
    assert reconcile.json()['reconciled'] == 'already_succeeded' and fake.list_calls == 0


def test_real_mongo_distinct_refunds_rewind_derived_status(env):
    import os
    from fastapi import FastAPI
    from pymongo import MongoClient
    from test_onboarding_recovery_commands import run_db
    _, _, fake, _ = env
    temporary_names = []

    async def check(raw):
        temporary_names.append(raw.name)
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
                if projection == {'_id':0,'amount_cents':1,'refunded_amount_cents':1} and row['refunded_amount_cents'] == 1000:
                    paused.set()
                    await release.wait()
                return row
        class DB:
            def __getitem__(self, key):
                return Payments() if key == 'payments' else raw[key]
            def __getattr__(self, key):
                return self[key]
        async def current():
            return dict(s.PA)
        app = FastAPI()
        app.include_router(billing.build_router(db=DB(), get_current_user=current), prefix='/api')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,raise_app_exceptions=False),base_url='http://test') as client:
            a = asyncio.create_task(client.post(s.REFUND,json={'operation_id':'mongo-status-a','amount_cents':1000,'reason':'A'}))
            try:
                await asyncio.wait_for(paused.wait(),5)
                b = await client.post(s.REFUND,json={'operation_id':'mongo-status-b','amount_cents':4000,'reason':'B'})
                between = (await raw.payments.find_one({}))['status']
            finally:
                release.set()
            ar = await a
        row = await raw.payments.find_one({})
        serialization_error = None
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,raise_app_exceptions=True),base_url='http://test') as client:
            try:
                await client.get('/api/admin/billing/operations/mongo-status-a')
            except ValueError as exc:
                serialization_error = str(exc)
        print('REAL_MONGO_STATUS_RACE=' + json.dumps({'a':ar.status_code,'b':b.status_code,'status_before_resume':between,
              'final_status':row['status'],'refunded':row['refunded_amount_cents'],'paid':row['amount_cents'],
              'markers':sorted(row['refund_operations']),'provider_calls':len(fake.refund_calls),
              'receipt_serialization_error':serialization_error}, sort_keys=True))
        # Real Mongo mutates the ledger input with ObjectId; receipt serialization
        # is a separate defect from the deterministic status regression.
        assert ar.status_code == 500 and b.status_code == 500
        assert 'ObjectId' in serialization_error
        assert between == 'refunded' and row['status'] == 'succeeded' and row['refunded_amount_cents'] == 5000
    run_db(check)
    verification = MongoClient(os.environ['MONGO_URL'], serverSelectionTimeoutMS=3000)
    try:
        leftovers = sorted(set(temporary_names) & set(verification.list_database_names()))
    finally:
        verification.close()
    print('LOCAL_MONGO_CLEANUP=' + json.dumps({'temporary_database_names':temporary_names,
                                             'remaining_database_names':leftovers, 'verified_removed':not leftovers},sort_keys=True))
    assert leftovers == []


def test_real_mongo_normal_credit_get_and_replay_have_bson_receipts(env):
    import os
    from fastapi import FastAPI
    from pymongo import MongoClient
    from test_onboarding_recovery_commands import run_db
    _, _, fake, _ = env
    temporary_names = []

    async def check(raw):
        temporary_names.append(raw.name)
        await raw.subscriptions.insert_one({'id':'s1','stripe_subscription_id':'sub_x','status':'active',
                              'billing_provider':'stripe','stripe_customer_id':'cus_x'})
        async def current():
            return dict(s.PA)
        app = FastAPI()
        app.include_router(billing.build_router(db=raw, get_current_user=current), prefix='/api')
        body = {'operation_id':'mongo-normal-credit','amount_cents':1000,'reason':'synthetic'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,raise_app_exceptions=False),base_url='http://test') as client:
            first = await client.post(s.CREDIT,json=body)
            get = await client.get('/api/admin/billing/operations/mongo-normal-credit')
            replay = await client.post(s.CREDIT,json=body)
        op = await raw.admin_operations.find_one({'_id':'mongo-normal-credit'})
        bson_type = type(op['receipt']['action']['_id']).__name__
        rows = await raw.billing_actions.count_documents({'operation_id':'mongo-normal-credit'})
        print('REAL_MONGO_NORMAL_RECEIPT=' + json.dumps({'post_status':first.status_code,'get_status':get.status_code,
            'replay_status':replay.status_code,'stored_operation_state':op['state'],'stored_receipt_id_type':bson_type,
            'provider_create_calls':len(fake.create_calls),'provider_committed_effects':len(fake.committed),'ledger_rows':rows},sort_keys=True))
        assert first.status_code == 500 and get.status_code == 500 and replay.status_code == 500
        assert op['state'] == 'succeeded' and bson_type == 'ObjectId'
        assert len(fake.create_calls) == 1 and len(fake.committed) == 1 and rows == 1
    run_db(check)
    verification = MongoClient(os.environ['MONGO_URL'], serverSelectionTimeoutMS=3000)
    try:
        leftovers = sorted(set(temporary_names) & set(verification.list_database_names()))
    finally:
        verification.close()
    print('NORMAL_RECEIPT_MONGO_CLEANUP=' + json.dumps({'temporary_database_names':temporary_names,
                                             'remaining_database_names':leftovers,'verified_removed':not leftovers},sort_keys=True))
    assert leftovers == []
