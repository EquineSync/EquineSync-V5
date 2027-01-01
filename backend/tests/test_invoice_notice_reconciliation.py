"""Real billing routes with controlled persistence/mail; no external sends."""
import copy
import pytest
import mailer
import routes.billing as billing
from test_invoice_send_integrity import setup as base_setup, create_draft
from test_barn_invoice_payments import _billing_client, _admin, _owner


@pytest.fixture
def setup(base_setup):
    db, client, calls = base_setup
    class Session:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def with_transaction(self, callback, **kwargs): return await callback(self)
    class Client:
        async def start_session(self): return Session()
    db.client = Client()
    return db, client, calls


def test_pending_is_durable_before_channel_dispatch(setup, monkeypatch):
    db, client, calls = setup
    states = []
    original = db.notifications.insert_one
    async def observe(doc):
        states.append(copy.deepcopy(db.invoices.rows[0].get('last_delivery')))
        return await original(doc)
    monkeypatch.setattr(db.notifications, 'insert_one', observe)
    draft = create_draft(client)
    response = client.post(f"/api/invoices/{draft['id']}/send", json={'request_id': 'pending-proof'})
    assert response.status_code == 200, response.text
    assert states[0]['in_app']['status'] == 'pending'
    assert states[0]['email']['status'] == 'pending'
    assert states[0]['inbox_reconciliation_available'] is True
    assert billing.invoice_delivery_state({'status':'open','sent_at':'now','last_delivery':states[0]}) == 'notification_pending'


def test_actual_mailer_transport_timeout_is_unknown_not_failed(setup, monkeypatch, caplog):
    import resend
    monkeypatch.setenv('RESEND_API_KEY', 'synthetic-not-a-real-key')
    def timeout(_): raise TimeoutError('synthetic ambiguous transport')
    monkeypatch.setattr(resend.Emails, 'send', timeout)
    monkeypatch.setattr(billing, 'mailer_send', mailer.send)
    db, client, _ = setup
    draft = create_draft(client)
    response = client.post(f"/api/invoices/{draft['id']}/send", json={'request_id':'timeout'})
    assert response.status_code == 200, response.text
    assert response.json()['delivery']['email']['status'] == 'unknown'
    assert response.json()['delivery']['email']['failed'] == 0
    assert 'send outcome=unknown' in caplog.text
    assert 'synthetic ambiguous transport' not in caplog.text


def test_inbox_only_reconciliation_preserves_send_receipt_and_never_emails(setup, monkeypatch):
    db, client, calls = setup
    original = db.notifications.insert_one
    async def fail(_): raise RuntimeError('ambiguous local insert failure')
    monkeypatch.setattr(db.notifications,'insert_one',fail)
    draft = create_draft(client); command={'request_id':'repair-inbox'}
    sent = client.post(f"/api/invoices/{draft['id']}/send",json=command)
    assert sent.status_code == 200, sent.text
    original_receipt = copy.deepcopy(sent.json())
    monkeypatch.setattr(db.notifications,'insert_one',original)
    url=f"/api/invoices/{draft['id']}/notifications/inbox/reconcile"
    repaired=client.post(url,json=command)
    assert repaired.status_code == 200, repaired.text
    assert repaired.json()['delivery']['in_app']['status']=='created'
    assert client.post(url,json=command).status_code==200
    assert len(db.notifications.rows)==1 and len(calls)==1
    assert client.post(f"/api/invoices/{draft['id']}/send",json=command).json()==original_receipt
    assert db.invoices.rows[0]['last_delivery']['in_app']['status']=='created'
    assert db.invoices.rows[0]['last_delivery']['email']==original_receipt['delivery']['email']


def test_legacy_sent_without_channel_evidence_is_unknown():
    assert billing.invoice_delivery_state({'status':'open','sent_at':'historical'})=='notification_unknown'


@pytest.mark.parametrize('code,kind,expected', [(400,'validation_error','failed'), (403,'invalid_api_key','failed'),
    (429,'rate_limit_exceeded','failed'), (500,'application_error','unknown'), (500,'HttpClientError','unknown')])
def test_actual_sdk_structured_rejection_is_distinct_from_ambiguity(setup, monkeypatch, code, kind, expected):
    import resend
    from resend.exceptions import ResendError
    monkeypatch.setenv('RESEND_API_KEY','synthetic-not-a-real-key')
    def reject(_): raise ResendError(code,kind,'private-provider-text','')
    monkeypatch.setattr(resend.Emails,'send',reject);monkeypatch.setattr(billing,'mailer_send',mailer.send)
    db,client,calls=setup;draft=create_draft(client)
    response=client.post(f"/api/invoices/{draft['id']}/send",json={'request_id':'structured'})
    assert response.status_code==200,response.text
    assert response.json()['delivery']['email']['status']==expected
    assert 'private-provider-text' not in response.text


@pytest.mark.parametrize('actor,status', [(_owner(),403),(_admin(role='groom'),403),(_admin(barn_id='other'),404),(_admin(disabled=True),403)])
def test_repair_requires_current_role_and_barn(setup, actor, status):
    db,client,calls=setup;draft=create_draft(client)
    sent=client.post(f"/api/invoices/{draft['id']}/send",json={'request_id':'scope'})
    assert sent.status_code==200
    before=copy.deepcopy(db.notifications.rows)
    denied=_billing_client(actor,db)[0].post(f"/api/invoices/{draft['id']}/notifications/inbox/reconcile",json={'request_id':'scope'})
    assert denied.status_code==status,denied.text
    assert db.notifications.rows==before and len(calls)==1


@pytest.mark.parametrize('change',[{'owner_id':'parent-1'},{'payer_assignment_version':2},{'status':'paid'},
    {'last_delivery':{'request_id':'later-send'}},{'horse_id':'different-horse'}])
def test_repair_never_bypasses_changed_current_invoice(setup,change):
    db,client,calls=setup;draft=create_draft(client)
    assert client.post(f"/api/invoices/{draft['id']}/send",json={'request_id':'change'}).status_code==200
    db.invoices.rows[0].update(change)
    before=copy.deepcopy(db.notifications.rows)
    denied=client.post(f"/api/invoices/{draft['id']}/notifications/inbox/reconcile",json={'request_id':'change'})
    assert denied.status_code==409,denied.text
    assert db.notifications.rows==before and len(calls)==1


def test_legacy_untracked_inbox_is_not_recreated(setup):
    db,client,calls=setup;draft=create_draft(client)
    db.invoices.rows[0].update(status='open',sent_at='historical',last_delivery={'inbox':False,'email':{'status':'unknown'}})
    denied=client.post(f"/api/invoices/{draft['id']}/notifications/inbox/reconcile",json={'request_id':'legacy'})
    assert denied.status_code==409 and not db.notifications.rows and not calls


def test_lost_insert_ack_is_reconciled_without_false_failure(setup,monkeypatch):
    db,client,calls=setup;original=db.notifications.insert_one
    async def lost(doc,**kwargs):
        await original(doc,**kwargs)
        raise TimeoutError('insert ack lost')
    monkeypatch.setattr(db.notifications,'insert_one',lost)
    draft=create_draft(client)
    response=client.post(f"/api/invoices/{draft['id']}/send",json={'request_id':'lost-ack'})
    assert response.status_code==200,response.text
    assert response.json()['delivery']['in_app']['status']=='created'
    assert len(db.notifications.rows)==len(calls)==1


def test_actual_mailer_legacy_caller_contract_unchanged(monkeypatch):
    import asyncio,resend
    monkeypatch.setenv('RESEND_API_KEY','synthetic-not-a-real-key')
    def timeout(_):raise TimeoutError('synthetic')
    monkeypatch.setattr(resend.Emails,'send',timeout)
    result=asyncio.run(mailer.send('x@example.invalid','Synthetic',text='Synthetic'))
    assert result['status']=='error'


def test_actual_mailer_render_failure_is_failed_render_failed_on_the_stored_dispatch_row(setup, monkeypatch):
    """FF-29-R007 PR 1: a notice whose template fails to render reaches no provider and is recorded failed /
    render_failed, never unknown. The stored dispatch row is read itself: the list view fills a pending or unknown row
    from the saved outcomes, so a row left wrong would not show there (D02 in the first build)."""
    import resend
    monkeypatch.setenv('RESEND_API_KEY', 'synthetic-not-a-real-key')
    handed = []
    monkeypatch.setattr(resend.Emails, 'send', lambda params: handed.append(params) or {'id': 'synthetic-never-used'})
    real = mailer._load_template
    monkeypatch.setattr(mailer, '_load_template',
                        lambda name: '<style>p { color: red }</style>' if name == 'barn_invoice_notice' else real(name))
    monkeypatch.setattr(billing, 'mailer_send', mailer.send)
    db, client, _ = setup
    draft = create_draft(client)
    response = client.post(f"/api/invoices/{draft['id']}/send", json={'request_id': 'render-failed'})
    assert response.status_code == 200, response.text
    assert [row['transport_status'] for row in db.invoice_email_dispatches.rows] == ['failed']
    email = response.json()['delivery']['email']
    assert (email['status'], email['failed'], email['unknown'], email['provider_accepted']) == ('failed', 1, 0, 0)
    assert email['outcomes'] == [{'user_id': 'owner-1', 'status': 'failed', 'reason': 'render_failed'}]
    assert db.invoice_notice_attempts.rows[0]['original_delivery']['email']['status'] == 'failed'
    assert handed == []
    row = client.get('/api/invoices').json()[0]
    assert row['email_delivery']['status'] == 'not_sent' and row['last_delivery']['email']['status'] == 'failed'
    assert row['delivery_state'] == 'sent'   # Q3: the in-app notice was made; the list pill adds "Email not sent"
