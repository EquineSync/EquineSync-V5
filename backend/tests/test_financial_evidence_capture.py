"""Prospective evidence at real writer/verification boundaries, with offline storage."""
import asyncio
from copy import deepcopy
import hashlib,hmac,json,time
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from fastapi import HTTPException
from core import financial_evidence as evidence, financial_journal as journal, connect_webhook_ledger as ledger
from core.finance_editor_commands import CURRENT_COMMAND
from test_barn_invoice_payments import _FakeDB,_invoice,_admin,_webhook_client


def run(coro):return asyncio.run(coro)

def body():return {'request_id':'original-payment-01','kind':'external_payment','amount_cents':100,'confirmed':True,'reason':'Actual synthetic receipt','evidence_reference':'receipt-01','payment_method':'cash','received_date':'2026-10-01'}

def setup():
 db=_FakeDB();row=_invoice(total=25,currency='USD');db.invoices.rows=[deepcopy(row)]
 return db,row


def test_allocation_captures_reviewed_authority_source_and_same_receipt(monkeypatch):
 db,row=setup();actor=_admin(full_name='Synthetic reviewer');proof={'request_id':'editor-01','actor_id':actor['id'],'adapter':'financial_reconciliation','action':'adjust','base_version':'base-01','source_version':'everyday-editor:v1'}
 async def work():
  token=CURRENT_COMMAND.set(proof)
  try:first=await journal._record(db,actor,row,body(),authorize=AsyncMock())
  finally:CURRENT_COMMAND.reset(token)
  stored=deepcopy(db.invoices.rows[0]);entry=stored['financial_ledger']['entries'][0];captured=entry['evidence']
  assert captured['actor']=={'id':actor['id'],'role':'admin'} and captured['authority']['owner_id']=='owner-1'
  assert captured['source']['reviewed_base_version']=='base-01' and captured['links']['entry_id']==first['entry_id']
  assert captured['amount_cents']==100 and captured['times']['effective_at']=='2026-10-01'
  assert captured['times']['recorded_at'] != captured['times']['effective_at']
  again=await journal._record(db,actor,stored,body(),authorize=AsyncMock())
  assert again==first and db.invoices.rows[0]==stored and len(db.invoice_financial_commands.rows)==1
 run(work())


@pytest.mark.parametrize('details,expected_request_id', [
 ({'proceeds_cents':2500}, 'editor-claim-01'),
 ({'request_id':None}, 'editor-claim-01'),
 ({'request_id':'explicit-claim-01'}, 'explicit-claim-01'),
])
def test_claim_evidence_keeps_registered_request_when_details_have_none(details,expected_request_id):
 from core import invoice_financial_commands as commands
 db,row=setup();actor=_admin()
 proof={'request_id':'editor-claim-01','actor_id':actor['id'],
        'adapter':'financial_reconciliation','action':'adjust','base_version':'base-claim-01'}
 async def work():
  token=CURRENT_COMMAND.set(proof)
  try:claim=await commands.claim(db,row,actor_id=actor['id'],actor=actor,kind='checkout',details=details)
  finally:CURRENT_COMMAND.reset(token)
  assert len(db.invoice_financial_commands.rows)==1
  stored=db.invoice_financial_commands.rows[0]
  assert stored['details']==details and stored['evidence']['links']['request_id']==expected_request_id
  assert stored['evidence']['links']['command_id']==claim['id']
  assert stored['evidence']['source']['reviewed_base_version']=='base-claim-01'
  assert stored['state']=='processing' and not db.invoices.rows[0].get('financial_ledger')
 run(work())


def test_audit_sink_failure_cannot_repeat_applied_allocation(monkeypatch):
 from core import audit
 monkeypatch.setattr(audit,'record',AsyncMock(side_effect=RuntimeError('synthetic audit sink unavailable')))
 db,row=setup()
 async def work():
  result=await journal._record(db,_admin(),row,body(),authorize=AsyncMock())
  again=await journal._record(db,_admin(),deepcopy(db.invoices.rows[0]),body(),authorize=AsyncMock())
  assert result==again and len(db.invoices.rows[0]['financial_ledger']['entries'])==1
  assert len(db.invoice_financial_commands.rows)==1
 run(work())


def test_unmatched_allocation_write_does_not_store_completed_entry_evidence():
 db,row=setup();original=db.invoices.update_one
 async def update(query,change,**kwargs):
  if 'financial_ledger' in change.get('$set',{}):return SimpleNamespace(matched_count=0,acknowledged=True)
  return await original(query,change,**kwargs)
 db.invoices.update_one=update
 with pytest.raises(HTTPException):run(journal._record(db,_admin(),row,body(),authorize=AsyncMock()))
 assert not db.invoices.rows[0].get('financial_ledger')
 assert db.invoices.rows[0]['financial_command']['state']=='processing'
 assert db.invoice_financial_commands.rows[0]['evidence']['state']=='claimed'


def test_lost_claim_acknowledgment_does_not_invent_an_entry():
 db,row=setup();original=db.invoices.update_one
 async def update(query,change,**kwargs):
  await original(query,change,**kwargs)
  raise OSError('synthetic unknown write acknowledgment')
 db.invoices.update_one=update
 with pytest.raises(OSError):run(journal._record(db,_admin(),row,body(),authorize=AsyncMock()))
 assert not db.invoices.rows[0].get('financial_ledger') and not db.invoice_financial_commands.rows
 assert db.invoices.rows[0]['financial_command']


def event():return {'id':'evt_evidence','object':'event','created':1790812800,'type':'checkout.session.completed','data':{'object':{'id':'cs_evidence','object':'checkout.session','payment_status':'paid','currency':'usd','amount_total':2700,'payment_intent':'pi_evidence','metadata':{'equinesync_invoice_id':'inv-1'}}}}

def signed(raw,secret):
 stamp=str(int(time.time()));return 't='+stamp+',v1='+hmac.new(secret.encode(),stamp.encode()+b'.'+raw,hashlib.sha256).hexdigest()


def webhook_setup(monkeypatch,signed_mode=True):
 monkeypatch.setenv('APP_ENV','test');monkeypatch.setenv('ENVIRONMENT','test');monkeypatch.delenv('STRIPE_CONNECT_WEBHOOK_SECRET',raising=False)
 if signed_mode:monkeypatch.setenv('STRIPE_BARN_INVOICE_WEBHOOK_SECRET','whsec_synthetic_local_only')
 else:monkeypatch.delenv('STRIPE_BARN_INVOICE_WEBHOOK_SECRET',raising=False)
 db=_FakeDB();db.invoices.rows=[_invoice(total=25,currency='USD',financial_command={'id':'claim','kind':'checkout','state':'provider_pending','session_id':'cs_evidence'},financial_revision=1,stripe_checkout_session_id='cs_evidence',amount_charged_cents=2700,stripe_destination_account_id='acct_synthetic',financial_ledger={'version':journal.VERSION,'currency':'USD','issued_cents':2500,'entries':[]})]
 db.invoice_financial_commands.rows=[{'_id':'claim','id':'claim','invoice_id':'inv-1','barn_id':'barn-1','kind':'checkout','state':'provider_pending','session_id':'cs_evidence','details':{'proceeds_cents':2500}}]
 return db,_webhook_client(db)


def test_actual_signed_event_preserves_integrity_source_time_terminal_join_and_duplicate(monkeypatch):
 db,client=webhook_setup(monkeypatch);raw=json.dumps(event(),separators=(',',':')).encode();header=signed(raw,'whsec_synthetic_local_only')
 response=client.post('/api/webhook/stripe-barn-invoices',content=raw,headers={'stripe-signature':header,'content-type':'application/json'})
 assert response.status_code==200,response.text
 inv=deepcopy(db.invoices.rows[0]);entry=inv['financial_ledger']['entries'][0];proof=entry['evidence']
 assert entry['kind']=='processor_payment' and entry['amount_cents']==2500
 assert proof['provider']['authenticity']=='signature_verified' and proof['provider']['raw_sha256']==hashlib.sha256(raw).hexdigest()
 assert proof['times']['source_at']==1790812800 and proof['times']['recorded_at'] != 1790812800
 assert proof['links']=={'command_id':'claim','provider_event_id':'evt_evidence','checkout_session_id':'cs_evidence','payment_intent_id':'pi_evidence','entry_id':'processor:cs_evidence'}
 first=deepcopy(db.barn_invoice_billing_events.rows[0]['first_delivery'])
 duplicate=client.post('/api/webhook/stripe-barn-invoices',content=raw,headers={'stripe-signature':header})
 assert duplicate.json()['duplicate'] is True and db.invoices.rows[0]==inv
 row=db.barn_invoice_billing_events.rows[0]
 assert row['first_delivery']==first and row['delivery_count']==2 and row['last_delivery_matches_first'] is True
 assert row['resource_id']=='inv-1' and row['processing_status']=='ok'


def test_invalid_signature_retains_no_trusted_evidence(monkeypatch):
 db,client=webhook_setup(monkeypatch);raw=json.dumps(event()).encode()
 response=client.post('/api/webhook/stripe-barn-invoices',content=raw,headers={'stripe-signature':signed(raw,'wrong_local_test_secret')})
 assert response.status_code==400 and not db.barn_invoice_billing_events.rows
 assert not db.invoices.rows[0].get('payment_evidence') and not db.invoices.rows[0]['financial_ledger']['entries']


def test_development_unsigned_label_and_missing_source_time_stay_honest(monkeypatch):
 db,client=webhook_setup(monkeypatch,False);data=event();data.pop('created')
 assert client.post('/api/webhook/stripe-barn-invoices',json=data).status_code==200
 proof=db.barn_invoice_billing_events.rows[0]['first_delivery']
 assert proof['authenticity']=='development_unsigned' and proof['source_created'] is None


def test_failed_event_replay_keeps_first_facts_and_separate_last_attempt():
 from test_connect_webhook_ledger import _DB
 db=_DB();data=event();first=evidence.webhook_evidence(b'first',data,verified=True);last={**first,'received_at':'later','raw_sha256':'changed'}
 async def work():
  await ledger.claim(db,'events',data,delivery_evidence=first)
  await ledger.finalize(db,'events',data,ledger.STATUS_FAILED,resource_id='inv-1')
  assert await ledger.claim(db,'events',data,delivery_evidence=last)==ledger.CLAIM_REPLAY
 run(work());row=db['events'].rows[0]
 assert row['first_delivery']==first and row['last_delivery']==last and row['last_delivery_matches_first'] is False and row['retry_count']==1


def test_historical_event_does_not_backfill_first_delivery():
 from test_connect_webhook_ledger import _DB
 db=_DB();data=event();run(ledger.claim(db,'events',data));run(ledger.finalize(db,'events',data,ledger.STATUS_OK))
 run(ledger.claim(db,'events',data,delivery_evidence=evidence.webhook_evidence(b'new',data,verified=True)))
 row=db['events'].rows[0];assert 'first_delivery' not in row and row['last_delivery_matches_first'] is None


def test_send_and_first_view_retain_original_actor_without_repeat(monkeypatch):
 from test_barn_invoice_payments import _billing_client,_owner,_invoice_body
 import routes.billing as billing
 monkeypatch.setattr(billing,'mailer_send',AsyncMock(return_value={'status':'sent','id':'synthetic-mail','dev':False}))
 db=_FakeDB();db.users.rows=[{**_owner(),'email_verified':True}];db.barns.rows=[{'id':'barn-1','name':'Synthetic'}]
 staff,_=_billing_client(_admin(),db)
 draft=staff.post('/api/invoices',json=_invoice_body(status='draft')).json()
 response=staff.post('/api/invoices/'+draft['id']+'/send',json={'request_id':'send-evidence-01'})
 assert response.status_code==200,response.text
 attempt=deepcopy(db.invoice_send_attempts.rows[0]);assert attempt['evidence']['actor']['role']=='admin'
 assert attempt['evidence']['amount_cents']==int(draft['total']*100)
 created=deepcopy(db.invoices.rows[0]['creation_evidence']);assert created['amount_cents']==int(draft['total']*100) and created['record']['status']=='draft'
 assert created['actor']['role']=='admin' and created['source']['record_version']
 replay=staff.post('/api/invoices/'+draft['id']+'/send',json={'request_id':'send-evidence-01'})
 assert replay.status_code==200 and len(db.invoice_send_attempts.rows)==1 and db.invoice_send_attempts.rows[0]['evidence']==attempt['evidence']
 owner,_=_billing_client(_owner(),db)
 assert owner.post('/api/invoices/'+draft['id']+'/viewed').status_code==200
 first=deepcopy(db.invoices.rows[0]['view_evidence']);assert first['actor']['role']=='horse_owner'
 assert owner.post('/api/invoices/'+draft['id']+'/viewed').status_code==200
 assert db.invoices.rows[0]['view_evidence']==first and first['amount_cents']==int(draft['total']*100)
 assert db.invoices.rows[0]['creation_evidence']==created
 listing=owner.get('/api/billing/my-invoices');assert listing.status_code==200
 assert all(key not in json.dumps(listing.json()) for key in ('creation_evidence','view_evidence','payment_evidence','reviewed_base_version'))


@pytest.mark.parametrize('mode,expected',[('denied',403),('preflight',409),('unknown',500),('success',200)])
def test_registered_financial_attempts_preserve_scoped_attribution(mode,expected):
 from fastapi import FastAPI,APIRouter
 from fastapi.testclient import TestClient
 from pydantic import BaseModel
 from core.editor_commands import register_editor_command
 class Input(BaseModel):name:str
 db=_FakeDB();router=APIRouter();actor=_admin()
 async def auth():return actor
 async def authorize(db,user,context):
  if mode=='denied':raise HTTPException(403,'Unavailable')
 async def preflight(*args):
  if mode=='preflight':raise HTTPException(409,'Changed source')
 async def execute(*args):
  if mode=='unknown':raise OSError('uncertain original effect')
  return {'id':'result'}
 register_editor_command(router,db=db,get_current_user=auth,adapter='financial_reconciliation',action='adjust',model=Input,authorize=authorize,preflight=preflight,execute=execute)
 app=FastAPI();app.include_router(router)
 client=TestClient(app,raise_server_exceptions=False)
 payload={'request_id':'editor-evidence-01','base_version':'reviewed-base','context':{'subject_id':'inv-1','record_id':'inv-1','source_version':'everyday-editor:v1'},'data':{'name':'Private input'}}
 response=client.post('/editor-commands/financial_reconciliation/adjust',json=payload)
 assert response.status_code==expected,response.text
 if mode in {'denied','preflight'}:assert not db.registered_editor_command_receipts.rows
 else:
  row=db.registered_editor_command_receipts.rows[0]
  assert row['execution_actor']=={'id':actor['id'],'role':'admin'} and row['base_version']=='reviewed-base'
  assert row['state']==('pending' if mode=='unknown' else 'completed')
 if mode!='success':
  audit=db.audit_log.rows[0];assert audit['resource_id']=='inv-1' and audit['actor_role']=='admin'
  assert audit['metadata']['request_id']=='editor-evidence-01' and 'Private input' not in json.dumps(audit)


@pytest.mark.parametrize('pending',[False,True])
def test_refund_allocation_keeps_original_claim_actor_amounts_and_context(pending):
 from core import financial_processor_refunds as refunds
 from unittest.mock import Mock
 db,row=setup();actor=_admin()
 row.update(status='paid',settlement_status='settled',financial_ledger={'version':journal.VERSION,'currency':'USD','issued_cents':2500,'entries':[{'id':'original-processor','kind':'processor_payment','amount_cents':2500,'currency':'USD','evidence_reference':'pi_exact','charged_cents':2700,'destination_account':'acct_exact','payment_basis':'verified_processor_terminal_event'}]})
 db.invoices.rows=[deepcopy(row)]
 request={'request_id':'refund-capture-01','payment_entry_id':'original-processor','amount_cents':1350,'reason':'Synthetic partial refund','confirmed':True}
 terminal={'id':'re_exact','status':'succeeded','currency':'usd','payment_intent':'pi_exact','amount':1350,'created':1790812800}
 create=Mock(return_value={**terminal,'status':'pending' if pending else 'succeeded'});retrieve=Mock(return_value=terminal)
 client=lambda:SimpleNamespace(v1=SimpleNamespace(refunds=SimpleNamespace(create=create,retrieve=retrieve)))
 async def work():
  token=CURRENT_COMMAND.set({'request_id':'outer-editor-refund','actor_id':actor['id'],'adapter':'financial_reconciliation','action':'processor_refund','base_version':'original-reviewed-base','source_version':'original-source'})
  try:
   if pending:
    with pytest.raises(HTTPException):await refunds._refund(db,actor,row,request,authorize=AsyncMock(),client=client)
   else:await refunds._refund(db,actor,row,request,authorize=AsyncMock(),client=client)
  finally:CURRENT_COMMAND.reset(token)
  if pending:
   changed_reader={**actor,'role':'barn_manager'}
   await refunds.reconcile(db,changed_reader,deepcopy(db.invoices.rows[0]),request['request_id'],client=client)
  stored=deepcopy(db.invoices.rows[0]);entry=stored['financial_ledger']['entries'][-1];proof=entry['evidence']
  assert entry['amount_cents']==1250 and entry['charged_refund_cents']==1350 and entry['fee_refund_cents']==100
  assert proof['actor']=={'id':actor['id'],'role':'admin'}
  assert proof['source']['reviewed_base_version']=='original-reviewed-base' and proof['source']['editor_source_version']=='original-source'
  assert proof['links']['refund_id']=='re_exact' and proof['links']['request_id']==request['request_id'] and proof['links']['entry_id']==entry['id']
  assert proof['times']['source_at']==1790812800 and proof['times']['effective_at'] is None
  assert proof['provider']['authenticity']=='authenticated_provider_response'
  # The saved claim is complete; a receipt check cannot create/retrieve a refund again.
  assert await refunds.reconcile(db,{**actor,'role':'barn_manager'},stored,request['request_id'],client=client) is None
  assert create.call_count==1 and retrieve.call_count==int(pending) and db.invoices.rows[0]==stored
 run(work())


def test_public_financial_projection_excludes_new_envelopes_without_changing_money():
 from core.billing_projection import project_rows,project_invoice
 row=_invoice(total=25,currency='USD',status='paid');proof={'version':evidence.VERSION,'actor':{'id':'PRIVATE_ACTOR','role':'admin'}}
 row.update(creation_evidence=proof,view_evidence=proof,payment_evidence=proof,financial_ledger={'version':journal.VERSION,'currency':'USD','issued_cents':2500,'entries':[{'id':'payment','kind':'external_payment','amount_cents':2500,'currency':'USD','evidence':proof}]})
 before=deepcopy(row);result=project_rows([row])[0]
 assert row==before and result['financial_projection']==project_invoice(row)
 assert 'PRIVATE_ACTOR' not in json.dumps(result)
 assert evidence.public_invoice(row)=={k:v for k,v in result.items() if k!='financial_projection'}



def test_recurring_creation_capture_is_persisted_once_with_original_source(monkeypatch):
 # Import the owning module before the document fixture patches Billing's
 # notification function, so its imported binding cannot leak a test mock.
 import routes.recurring_charges as recurring
 from test_invoice_documents import setup as document_setup
 from test_barn_invoice_payments import _recurring_client
 from core.editor_commands import version
 from core.invoice_financial_commands import FIELDS
 db,_,_=document_setup.__wrapped__(monkeypatch)
 monkeypatch.setattr(recurring,'notify_owner_barn_invoice',AsyncMock(return_value={'emails':0}))
 db.recurring_charges.rows.append({'id':'recurring-one','barn_id':'barn-1','owner_id':'owner-1',
  'active':True,'cadence':'monthly','start_date':'2026-10-01','day_of_month':1,'due_days':14,
  'items':[{'description':'Board','quantity':1,'unit_amount':25,'amount':25,
            'service_from':'2026-11-01','service_through':'2026-11-30'}]})
 client=_recurring_client(_admin(minor_status='adult'),db)
 first=client.post('/api/admin/recurring-charges/run',json={'period':'2026-11'})
 assert first.status_code==200 and first.json()['generated_count']==1,first.text
 row=deepcopy(db.invoices.rows[0]);proof=row['creation_evidence']
 assert proof['action']=='invoice.recurring_created' and proof['amount_cents']==2500
 assert proof['actor']['role']=='admin' and proof['record']['status']=='open'
 assert proof['record']['invoice_number']==row['invoice_number'] and proof['operation_id']=='recurring:recurring-one:2026-11'
 assert proof['record']['issue_date']=='2026-11-01' and proof['record']['due_date']=='2026-11-15'
 # This owner stores service dates on lines; do not invent invoice-level dates.
 assert 'service_through' not in proof['record'] and row['items'][0]['service_through']=='2026-11-30'
 assert proof['source']['record_version']==version({key:row.get(key) for key in FIELDS})
 again=client.post('/api/admin/recurring-charges/run',json={'period':'2026-11'})
 assert again.status_code==200 and again.json()['generated_count']==0
 assert db.invoices.rows==[row] and recurring.notify_owner_barn_invoice.await_count==1
