"""Signed raw HTTP and real isolated Mongo; no email/provider connections."""
import asyncio
import base64
import hashlib
import hmac
import json
import time
from copy import deepcopy

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core import invoice_email_delivery as evidence, invoice_notices
from routes.invoice_email_webhook import build_router, MAX_BODY
from tests.test_trainer_billing_authority import scenario

SECRET_BYTES = b'only-a-synthetic-webhook-key-for-tests'
SECRET = 'whsec_' + base64.b64encode(SECRET_BYTES).decode()
PATH = '/api/webhook/resend-invoice-delivery'


def signed(payload, identifier='evt-one', *, timestamp=None, version='v1'):
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode()
    stamp = str(timestamp if timestamp is not None else int(time.time()))
    digest = base64.b64encode(hmac.new(SECRET_BYTES, identifier.encode()+b'.'+stamp.encode()+b'.'+raw, hashlib.sha256).digest()).decode()
    return raw, {'svix-id': identifier, 'svix-timestamp': stamp, 'svix-signature': version+','+digest}


def payload(dispatch, kind='email.delivered', **changes):
    return {'type': kind, 'created_at': '2026-10-17T06:00:00Z', 'data': {
        'email_id': 'provider-one', 'to': ['synthetic@example.invalid'],
        'from': 'private sender', 'subject': 'private horse invoice',
        'tags': {evidence.TAG: dispatch}, 'bounce': {'message': 'private diagnostic'}, **changes}}


class NoDB:
    def __getattr__(self, _):
        raise AssertionError('Unauthenticated/irrelevant webhook must not access storage')


@pytest.mark.parametrize('case', ['missing-secret', 'bad-secret', 'bad-signature', 'changed-body', 'old', 'future', 'v2', 'missing-id', 'missing-timestamp', 'bad-timestamp', 'missing-signature', 'huge'])
def test_raw_signature_configuration_replay_and_body_boundaries(monkeypatch, case):
    monkeypatch.setenv('RESEND_INVOICE_WEBHOOK_SECRET', SECRET)
    app = FastAPI(); app.include_router(build_router(NoDB()), prefix='/api')
    raw, headers = signed(payload('a'*64))
    expected = 400
    if case == 'missing-secret': monkeypatch.delenv('RESEND_INVOICE_WEBHOOK_SECRET'); expected = 503
    if case == 'bad-secret': monkeypatch.setenv('RESEND_INVOICE_WEBHOOK_SECRET', 'whsec_!'); expected = 503
    if case == 'bad-signature': headers['svix-signature'] = 'v1,wrong'
    if case == 'changed-body': raw += b' '
    if case == 'old': raw, headers = signed(payload('a'*64), timestamp=int(time.time())-301)
    # A minute past the 300 s window: +301 landed on its edge whenever a second ticked between signing and verifying.
    if case == 'future': raw, headers = signed(payload('a'*64), timestamp=int(time.time())+360)
    if case == 'v2': raw, headers = signed(payload('a'*64), version='v2')
    if case == 'missing-id': headers.pop('svix-id')
    if case == 'missing-timestamp': headers.pop('svix-timestamp')
    if case == 'bad-timestamp': headers['svix-timestamp'] = 'not-a-number'
    if case == 'missing-signature': headers.pop('svix-signature')
    if case == 'huge': raw = b'x'*(MAX_BODY+1); expected = 413
    response = TestClient(app).post(PATH, content=raw, headers=headers)
    assert response.status_code == expected
    assert all(s not in response.text for s in ('synthetic@', 'private horse', SECRET))


def test_signed_opened_and_irrelevant_events_do_not_mark_viewed_or_touch_storage(monkeypatch):
    monkeypatch.setenv('RESEND_INVOICE_WEBHOOK_SECRET', SECRET)
    app = FastAPI(); app.include_router(build_router(NoDB()), prefix='/api')
    for kind in ('email.opened', 'email.clicked', 'email.sent', 'domain.updated'):
        raw, headers = signed(payload('a'*64, kind))
        assert TestClient(app).post(PATH, content=raw, headers=headers).json() == {'received': True, 'status': 'ignored'}


async def setup(c, db, actors, holder, monkeypatch, count=1, request='send-one', barn='barn'):
    monkeypatch.setenv('RESEND_INVOICE_WEBHOOK_SECRET', SECRET)
    c._transport.app.include_router(build_router(db), prefix='/api')
    invoice = {'id': 'invoice-'+request, 'barn_id': barn, 'owner_id': 'payer', 'status': 'open',
               'total_amount': 25, 'sent_at': '2026-10-17T05:59:00Z', 'due_date': '2026-11-02'}
    await db.invoices.insert_one(deepcopy(invoice))
    attempt, _ = await invoice_notices.begin(db, invoice, {**actors['facility'], 'barn_id': barn}, request)
    deliveries = [{'user_id': f'payer-{i}', 'address': f'synthetic{i or ""}@example.invalid'} for i in range(count)]
    ids = await evidence.prepare(db, attempt, deliveries, 0)
    for i, identifier in enumerate(ids):
        await evidence.record_transport(db, identifier, {'status': 'provider_accepted', 'provider_id': f'provider-{i or "one"}'})
    original = await invoice_notices.finish(db, attempt, {'status': 'provider_accepted', 'provider_accepted': count})
    invoice = await db.invoices.find_one({'id': invoice['id']})
    return invoice, attempt, ids, original


async def post(c, data, identifier='evt-one'):
    raw, headers = signed(data, identifier)
    return await c.post(PATH, content=raw, headers=headers)


def test_delivery_duplicates_and_original_receipts_privacy_and_finances(monkeypatch):
    async def run(c,db,actors,holder):
        invoice, attempt, ids, original = await setup(c,db,actors,holder,monkeypatch)
        before_invoice = deepcopy(invoice)
        outcomes = await asyncio.gather(*(post(c,payload(ids[0])) for _ in range(4)))
        assert all(r.status_code in {200,503} for r in outcomes), [r.text for r in outcomes]
        assert (await post(c,payload(ids[0]))).json()['status'] == 'applied'
        assert await db.invoice_email_events.count_documents({}) == 1
        current = await db.invoice_notice_attempts.find_one({'_id': attempt['_id']})
        assert current['original_delivery'] == original
        assert await db.invoices.find_one({'id': invoice['id']}) == before_invoice
        assert (await evidence.project_current(db, invoice))['status'] == 'delivered'
        for name in ('notifications','invoice_payments','invoice_manual_payments'):
            assert await db[name].count_documents({}) == 0
        stored = await db.invoice_email_events.find_one({})
        public = json.dumps(stored)
        assert all(s not in public for s in ('synthetic@', 'private sender', 'private horse', 'private diagnostic', 'recipient_digest'))
        changed = payload(ids[0]); changed['created_at'] = '2026-10-17T06:01:00Z'
        assert (await post(c,changed)).status_code == 409
    asyncio.run(scenario(run,monkeypatch))


@pytest.mark.parametrize('reverse', [False,True])
def test_out_of_order_terminal_facts_are_preserved_as_conflict(monkeypatch, reverse):
    async def run(c,db,actors,holder):
        invoice,attempt,ids,_=await setup(c,db,actors,holder,monkeypatch)
        events=[payload(ids[0]),payload(ids[0],'email.bounced')]
        events[1]['created_at']='2026-10-17T06:02:00Z'
        for data in events[::-1] if reverse else events:
            assert (await post(c,data,data['type'])).status_code == 200
        view=await evidence.project_current(db,invoice)
        assert view['status']=='conflicting' and view['conflicting']==1
        row=await db.invoice_email_dispatches.find_one({'_id':ids[0]})
        assert row['delivered_at']=='2026-10-17T06:00:00+00:00' and row['bounced_at']=='2026-10-17T06:02:00+00:00'
    asyncio.run(scenario(run,monkeypatch))


@pytest.mark.parametrize('change,reason', [
    ({'to':['another@example.invalid']},'recipient_mismatch'),
    ({'to':['synthetic@example.invalid','other@example.invalid']},'recipient_mismatch'),
    ({'tags':{}},'unmatched_dispatch'),
    ({'tags':{evidence.TAG:'0'*64}},'unmatched_dispatch'),
    ({'email_id':'other-message'},'message_mismatch'),
])
def test_missing_or_ambiguous_correlation_is_held_without_guessing(monkeypatch,change,reason):
    async def run(c,db,actors,holder):
        invoice,attempt,ids,original=await setup(c,db,actors,holder,monkeypatch)
        result=await post(c,payload(ids[0],**change))
        assert result.status_code==200 and result.json()['status']=='held'
        row=await db.invoice_email_events.find_one({});assert row['reason']==reason
        assert (await evidence.project_current(db,invoice))['status']=='awaiting_receipt'
        assert (await db.invoice_notice_attempts.find_one({'_id':attempt['_id']}))['original_delivery']==original
    asyncio.run(scenario(run,monkeypatch))


def test_multiple_recipients_latest_attempt_and_reassignment_never_share_evidence(monkeypatch):
    async def run(c,db,actors,holder):
        invoice,attempt,ids,_=await setup(c,db,actors,holder,monkeypatch,count=2)
        assert (await post(c,payload(ids[0]))).status_code==200
        view=await evidence.project_current(db,invoice)
        assert view['status']=='partial' and view['delivered']==1 and view['awaiting_receipt']==1
        assert (await evidence.project_current(db,{**invoice,'owner_id':'another'})) is None
        assert (await evidence.project_current(db,{**invoice,'barn_id':'foreign'})) is None
        pending = invoice_notices.pending('newer-send', invoice['sent_at'])
        await db.invoices.update_one({'id': invoice['id'], 'barn_id': invoice['barn_id']},
                                     {'$set': {'last_delivery': pending}})
        newer,fresh=await invoice_notices.begin(db,{**invoice, 'last_delivery': pending},actors['facility'],'newer-send')
        assert fresh
        await evidence.prepare(db,newer,[{'user_id':'payer','address':'synthetic@example.invalid'}],0)
        current=await db.invoices.find_one({'id':invoice['id']})
        assert (await evidence.project_current(db,current))['delivered']==0
        assert (await post(c,payload(ids[0],'email.bounced'),'old-bounce')).status_code==200
        assert (await evidence.project_current(db,current))['delivered']==0
    asyncio.run(scenario(run,monkeypatch))


@pytest.mark.parametrize('returned_id', ['provider-one','contradictory-provider-id'])
def test_event_during_actual_send_precedes_reply_and_does_not_mutate_send_replay(monkeypatch,returned_id):
    import routes.billing as billing
    async def run(c,db,actors,holder):
        monkeypatch.setenv('RESEND_INVOICE_WEBHOOK_SECRET',SECRET)
        c._transport.app.include_router(build_router(db),prefix='/api')
        await db.users.update_one({'id':'payer'},{'$set':{'role':'horse_owner'}})
        holder['actor']=actors['facility']; calls=[]
        async def resolve(*a,**k):return {'deliveries':[{'user_id':'payer','address':'synthetic@example.invalid'}],'held':[]}
        async def send(*a,**k):
            identifier=k['invoice_notice_dispatch'];calls.append(identifier)
            assert await db.invoice_email_dispatches.find_one({'_id':identifier})
            assert (await post(c,payload(identifier))).status_code==200
            return {'status':'sent','id':returned_id,'dev':False}
        monkeypatch.setattr(billing,'resolve_delivery_recipients',resolve);monkeypatch.setattr(billing,'mailer_send',send)
        draft=await c.post('/api/invoices',json={'request_id':'create-for-delivery','owner_id':'payer','items':[{'description':'Synthetic board','amount':25}],
            'status':'draft','issue_date':'2026-10-17','due_date':'2026-11-02'})
        assert draft.status_code==200,draft.text
        url='/api/invoices/'+draft.json()['id']+'/send';body={'request_id':'delivery-send'}
        sent=await c.post(url,json=body);assert sent.status_code==200,sent.text
        assert (await c.post(url,json=body)).json()==sent.json() and len(calls)==1
        rows=(await c.get('/api/invoices')).json()
        assert rows[0]['email_delivery']['status']==('delivered' if returned_id=='provider-one' else 'conflicting')
        assert rows[0].get('viewed_at') is None and rows[0]['status']=='open'
        assert sent.json()['delivery']['email']['status']=='provider_accepted'
    asyncio.run(scenario(run,monkeypatch))


def test_lost_commit_acknowledgement_replays_same_event_without_second_fact(monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClientSession
    from pymongo.errors import AutoReconnect
    async def run(c,db,actors,holder):
        invoice,attempt,ids,_=await setup(c,db,actors,holder,monkeypatch)
        original=AsyncIOMotorClientSession.with_transaction; lost={'once':True}
        async def commit(self,*a,**k):
            result=await original(self,*a,**k)
            if lost['once']:lost['once']=False;raise AutoReconnect('Synthetic acknowledgement lost')
            return result
        monkeypatch.setattr(AsyncIOMotorClientSession,'with_transaction',commit)
        assert (await post(c,payload(ids[0]))).status_code==503
        assert (await post(c,payload(ids[0]))).status_code==200
        assert await db.invoice_email_events.count_documents({})==1
        assert (await evidence.project_current(db,invoice))['delivered']==1
    asyncio.run(scenario(run,monkeypatch))


def test_current_sdk_receives_only_opaque_correlation_and_one_recipient(monkeypatch):
    import resend, mailer
    monkeypatch.setenv('RESEND_API_KEY','synthetic-offline-key')
    calls=[]
    def send(params):calls.append(params);return {'id':'provider-one'}
    monkeypatch.setattr(resend.Emails,'send',send)
    result=asyncio.run(mailer.send('synthetic@example.invalid','Synthetic',html='Synthetic',preserve_ambiguity=True,invoice_notice_dispatch='a'*64))
    assert result['status']=='sent'
    assert calls[0]['tags']==[{'name':evidence.TAG,'value':'a'*64}] and calls[0]['to']==['synthetic@example.invalid']


def test_pre_dispatch_storage_failure_prevents_email(monkeypatch):
    import routes.billing as billing
    from motor.motor_asyncio import AsyncIOMotorCollection
    async def run(c,db,actors,holder):
        await db.users.update_one({'id':'payer'},{'$set':{'role':'horse_owner'}})
        holder['actor']=actors['facility'];calls=[]
        async def resolve(*a,**k):return {'deliveries':[{'user_id':'payer','address':'synthetic@example.invalid'}],'held':[]}
        async def email(*a,**k):calls.append('email');raise AssertionError('Must not send')
        monkeypatch.setattr(billing,'resolve_delivery_recipients',resolve);monkeypatch.setattr(billing,'mailer_send',email)
        original=AsyncIOMotorCollection.insert_one
        async def insert(self,*a,**k):
            if self.name=='invoice_email_dispatches':raise TimeoutError('Synthetic pre-dispatch failure')
            return await original(self,*a,**k)
        monkeypatch.setattr(AsyncIOMotorCollection,'insert_one',insert)
        draft=await c.post('/api/invoices',json={'request_id':'held-create-request','owner_id':'payer','items':[{'description':'Synthetic','amount':25}], 'status':'draft','issue_date':'2026-10-17','due_date':'2026-11-02'})
        assert draft.status_code==200,draft.text
        result=await c.post('/api/invoices/'+draft.json()['id']+'/send',json={'request_id':'held-send'})
        assert result.status_code==200,result.text
        assert result.json()['delivery']['email']['status']=='held' and calls==[]
    asyncio.run(scenario(run,monkeypatch))


@pytest.mark.parametrize('error_type', [ValueError, TypeError])
def test_sdk_verification_exceptions_fail_closed_without_storage(monkeypatch, error_type):
    import resend
    monkeypatch.setenv('RESEND_INVOICE_WEBHOOK_SECRET', SECRET)
    def rejected(*args, **kwargs):
        raise error_type('Synthetic verifier detail must not leak')
    monkeypatch.setattr(resend.Webhooks, 'verify', rejected)
    app = FastAPI(); app.include_router(build_router(NoDB()), prefix='/api')
    raw, headers = signed(payload('a'*64))
    response = TestClient(app).post(PATH, content=raw, headers=headers)
    assert response.status_code == 400
    assert response.json() == {'detail': 'Invalid invoice email webhook'}


def test_provider_message_cannot_bind_a_second_barn_dispatch(monkeypatch):
    async def run(c,db,actors,holder):
        first,attempt,ids,_ = await setup(c,db,actors,holder,monkeypatch)
        assert (await post(c,payload(ids[0]),'first-delivered')).json()['status']=='applied'
        foreign = {'id':'foreign-invoice','barn_id':'other-barn','owner_id':'other-payer','status':'open'}
        await db.invoices.insert_one(deepcopy(foreign))
        other,_ = await invoice_notices.begin(db,foreign,{**actors['facility'],'barn_id':'other-barn'},'foreign-send')
        second = await evidence.prepare(db,other,[{'user_id':'other-payer','address':'other@example.invalid'}],0)
        result = await post(c,payload(second[0],to=['other@example.invalid']),'foreign-delivered')
        assert result.status_code==200 and result.json()['status']=='held'
        assert (await db.invoice_email_events.find_one({'_id':'foreign-delivered'}))['reason']=='message_conflict'
        assert (await evidence.project_current(db,first))['delivered']==1
        current = await db.invoices.find_one({'id':foreign['id']})
        assert (await evidence.project_current(db,current))['delivered']==0
        assert (await db.invoice_email_messages.find_one({'_id':'provider-one'}))['dispatch_id']==ids[0]
        assert await db.notifications.count_documents({})==0
    asyncio.run(scenario(run,monkeypatch))


def test_read_projection_rejects_inconsistent_stored_scope(monkeypatch):
    async def run(c,db,actors,holder):
        invoice,attempt,ids,_ = await setup(c,db,actors,holder,monkeypatch)
        await post(c,payload(ids[0]))
        assert (await evidence.project_current(db,invoice))['delivered']==1
        await db.invoice_email_dispatches.update_one({'_id':ids[0]},{'$set':{'barn_id':'other-barn'}})
        assert await evidence.project_current(db,invoice) is None
        await db.invoice_email_dispatches.update_one({'_id':ids[0]},{'$set':{'barn_id':invoice['barn_id']}})
        await db.invoice_notice_attempts.update_one({'_id':attempt['_id']},{'$set':{'invoice_id':'other-invoice'}})
        assert await evidence.project_current(db,invoice) is None
    asyncio.run(scenario(run,monkeypatch))
