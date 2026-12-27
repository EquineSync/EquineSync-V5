"""Actual backlog routes: current finance authority and canonical report amounts."""
import asyncio
from copy import deepcopy
import httpx
import pytest
from fastapi import FastAPI
from routes.backlog import build_router

def invoice(identity='invoice-a',**extra):
 return {'id':identity,'barn_id':'barn-a','owner_id':'payer-a','owner_name':'Payer A','status':'open','currency':'USD','total':695,'due_date':'2026-11-01','financial_ledger':{'version':'invoice-allocation-ledger-v1','currency':'USD','issued_cents':69500,'entries':[{'id':'pay-one','kind':'external_payment','currency':'USD','amount_cents':10000,'evidence_reference':'SYNTHETIC'}]},**extra}
def matches(row,query):
 for k,v in query.items():
  if k=='$or':
   if not any(matches(row,x) for x in v):return False
   continue
  field=row
  for part in k.split('.'):field=field.get(part) if isinstance(field,dict) else None
  if isinstance(v,dict):
   if '$in' in v and field not in v['$in']:return False
   if '$ne' in v and field==v['$ne']:return False
   if '$exists' in v and (field is not None)!=v['$exists']:return False
  elif field!=v:return False
 return True
class Cursor:
 def __init__(self,rows):self.rows=rows
 def sort(self,*a):return self
 def limit(self,n):self.rows=self.rows[:n];return self
 async def to_list(self,length=None):return deepcopy(self.rows if length is None else self.rows[:length])
class Collection:
 def __init__(self,db,name):self.db,self.name=db,name
 def find(self,q,projection=None):
  self.db.reads.append(self.name)
  if self.db.forbid_finance and self.name in {'invoices','expenses','payment_profiles','recurring_billing_rules'}:raise AssertionError('Unauthorized financial database read')
  rows=[r for r in self.db.rows.get(self.name,[]) if matches(r,q)]
  if projection and any(v==1 for v in projection.values()):rows=[{k:r[k] for k,v in projection.items() if v==1 and k in r} for r in rows]
  return Cursor(rows)
 async def find_one(self,q,projection=None):return next(iter(await self.find(q,projection).to_list(1)),None)
 async def count_documents(self,q):return len(await self.find(q).to_list())
 async def insert_one(self,row):self.db.writes.append((self.name,deepcopy(row)))
class DB:
 def __init__(self,rows=None,forbid_finance=False):self.rows=deepcopy(rows or {});self.reads=[];self.writes=[];self.forbid_finance=forbid_finance
 def __getitem__(self,n):return Collection(self,n)
 def __getattr__(self,n):return Collection(self,n)
def call(path,*,role='barn_manager',age='adult',rows=None,method='GET',body=None,forbid_finance=False,barn='barn-a',raise_errors=True):
 db=DB(rows,forbid_finance)
 async def user():return {'id':'actor','barn_id':barn,'role':role,'minor_status':age}
 app=FastAPI();app.include_router(build_router(db=db,get_current_user=user,new_id=lambda:'audit-one'),prefix='/api')
 async def request():
  async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,raise_app_exceptions=raise_errors),base_url='http://isolated') as c:return await c.request(method,'/api'+path,json=body)
 return asyncio.run(request()),db

@pytest.mark.parametrize('age',['under_13','minor_13_to_17','unknown'])
def test_minor_cannot_read_quickbooks_data_before_database(age):
 r,db=call('/integrations/quickbooks/export',age=age,method='POST',body={},forbid_finance=True)
 assert r.status_code==403;assert not db.reads and not db.writes
@pytest.mark.parametrize('role,age',[('trainer','adult'),('trainer','minor_13_to_17'),('barn_manager','minor_13_to_17'),('barn_owner','unknown')])
def test_operational_dashboard_retained_without_any_financial_reads(role,age):
 r,db=call('/reports/backlog-dashboard',role=role,age=age,forbid_finance=True,rows={'stall_assignments':[{'id':'s','barn_id':'barn-a','data':{'status':'occupied'}}]})
 assert r.status_code==200;assert r.json()['financial']['status']=='not_authorized';assert r.json()['occupancy']['occupied']==1
 assert not any(x in {'invoices','expenses'} for x in db.reads)
def test_dashboard_partial_balance_is_not_invoice_face_value_or_revenue():
 r,db=call('/reports/backlog-dashboard',rows={'invoices':[invoice()]})
 assert r.status_code==200;r=r.json()['financial'];assert r['status']=='ready'
 group=r['groups'][0];assert group['issued_service_amount_cents']==69500;assert group['remaining_service_amount_cents']==59500;assert group['recorded_payment_cents']==10000
 assert r['profit_loss_available'] is False and 'revenue' not in r;assert not db.writes

def expense(identity='expense-a',amount=25,currency='USD',**extra):
 return {'id':identity,'barn_id':'barn-a','data':{'amount':amount,'currency':currency,'vendor':'Hay store','spent_at':'2026-10-01','category':'feed'},**extra}

@pytest.mark.parametrize('module',['expenses','payments','recurring-billing'])
@pytest.mark.parametrize('method,suffix,body',[('GET','',None),('POST','/records',{'data':{}}),('PATCH','/records/record-a',{'data':{}}),('DELETE','/records/record-a',None)])
def test_minor_direct_financial_module_operations_stop_before_collection(module,method,suffix,body):
 r,db=call('/feature-modules/'+module+suffix,age='minor_13_to_17',method=method,body=body,forbid_finance=True)
 assert r.status_code==403;assert not db.reads and not db.writes

def test_minor_module_catalogue_omits_finance_but_keeps_care():
 r,db=call('/feature-modules',age='minor_13_to_17',forbid_finance=True)
 assert r.status_code==200;keys={x['key'] for x in r.json()}
 assert not {'expenses','payments','recurring-billing'} & keys
 assert 'stall-map' in keys

def test_minor_financial_export_is_denied_before_any_source_read():
 r,db=call('/reports/export',age='minor_13_to_17',method='POST',body={'name':'Synthetic','module_keys':['stall-map','expenses']},forbid_finance=True)
 assert r.status_code==403 and not db.reads and not db.writes

def test_minor_operational_module_still_readable():
 r,db=call('/feature-modules/stall-map',age='minor_13_to_17',rows={'stall_assignments':[{'id':'stall-a','barn_id':'barn-a','data':{'status':'occupied'}}]},forbid_finance=True)
 assert r.status_code==200 and r.json()['records'][0]['id']=='stall-a'

def test_quickbooks_uses_issued_and_remaining_separately_and_keeps_currencies_separate():
 rows={'invoices':[invoice(notes='PRIVATE_INVOICE_NOTE',editor_proofs=[{'secret':'PROOF'}],legacy_program_binding={'original':{'private':'ORIGINAL'}}),invoice('foreign',barn_id='barn-b'),invoice('trainer',trainer_program_id='trainer-program'),invoice('draft',status='draft'),invoice('archived',archived_at='yesterday')], 'expenses':[expense(),expense('eur',30,'EUR'),expense('old',999,archived_at='yesterday'),expense('foreign',999,barn_id='barn-b')]}
 r,db=call('/integrations/quickbooks/export',method='POST',body={},rows=rows)
 assert r.status_code==200;r=r.json();assert r['row_count']==3
 inv=next(x for x in r['rows'] if x['source']=='invoice')
 assert inv['transaction_id']=='invoice-a' and inv['amount']=='695.00'
 assert inv['issued_service_amount_cents']==69500 and inv['remaining_service_amount_cents']==59500 and inv['recorded_payment_cents']==10000
 assert 'total_amount' not in r
 assert r['totals']==[{'transaction_type':'Expense','currency':'EUR','amount_cents':3000},{'transaction_type':'Expense','currency':'USD','amount_cents':2500},{'transaction_type':'Invoice','currency':'USD','amount_cents':69500}]
 text=str(r);assert not any(k in text for k in ['PRIVATE_INVOICE_NOTE','PROOF','ORIGINAL','financial_ledger','editor_proofs'])
 assert len(db.writes)==1 and db.writes[0][0]=='backlog_audit_events'

@pytest.mark.parametrize('collection,rows',[('invoices',[invoice(str(i)) for i in range(1001)]),('expenses',[expense(str(i)) for i in range(1001)])])
def test_complete_report_limit_does_not_silently_export_or_sum_partial_data(collection,rows):
 r,db=call('/integrations/quickbooks/export',method='POST',body={},rows={collection:rows})
 assert r.status_code==409 and not db.writes
 r,db=call('/reports/backlog-dashboard',rows={collection:rows});assert r.status_code==200
 assert r.json()['financial']['status']=='review_required' and r.json()['financial']['groups']==[]

@pytest.mark.parametrize('bad',[None,True,'nan','1.001','no amount',90071992547410])
def test_invalid_expense_is_held_never_zero(bad):
 r,db=call('/integrations/quickbooks/export',method='POST',body={},rows={'expenses':[expense(amount=bad)]})
 assert r.status_code==409 and not db.writes
 r,_=call('/reports/backlog-dashboard',rows={'expenses':[expense(amount=bad)]})
 data=r.json()['financial'];assert data['status']=='review_required' and data['groups']==[]
 assert data['expense_rows'][0]['amount_cents'] is None

def test_current_invoice_journal_and_expense_positions_group_by_currency_and_due_date():
 r,_=call('/reports/backlog-dashboard?as_of_date=2026-10-15',rows={'barns':[{'id':'barn-a','timezone':'America/New_York'}],'invoices':[invoice(due_date='2026-10-14')],'expenses':[expense(),expense('eur',30,'EUR')]})
 data=r.json()['financial'];assert data['status']=='ready';groups={x['currency']:x for x in data['groups']}
 assert groups['USD']['overdue_service_amount_cents']==59500 and groups['EUR']['overdue_service_amount_cents']==0
 assert groups['USD']['remaining_service_amount_cents']==59500 and groups['EUR']['remaining_service_amount_cents']==0
 assert groups['USD']['expense_amount_cents']==2500 and groups['EUR']['expense_amount_cents']==3000

def test_existing_unsupported_invoice_currency_remains_held():
 eur=invoice('eur',currency='EUR',total=20,financial_ledger={'version':'invoice-allocation-ledger-v1','currency':'EUR','issued_cents':2000,'entries':[]})
 r,_=call('/reports/backlog-dashboard',rows={'invoices':[eur]})
 assert r.json()['financial']['status']=='review_required' and r.json()['financial']['groups']==[]

def test_corrupt_journal_or_duplicate_invoice_ids_hold_totals_and_export():
 for rows in ([invoice(financial_ledger={'bad':'ledger'})],[invoice(),invoice()]):
  r,_=call('/reports/backlog-dashboard',rows={'invoices':rows});assert r.json()['financial']['status']=='review_required';assert r.json()['financial']['groups']==[]
  r,db=call('/integrations/quickbooks/export',method='POST',body={},rows={'invoices':rows});assert r.status_code==409 and not db.writes

def test_bookkeeping_paid_without_payment_evidence_is_not_reported_as_cash():
 paid=invoice(status='paid',financial_ledger=None)
 r,_=call('/reports/backlog-dashboard',rows={'invoices':[paid]})
 data=r.json()['financial'];assert data['status']=='review_required' and data['groups']==[]
 assert data['invoice_rows'][0]['remaining_service_amount_cents']==0
 assert data['invoice_rows'][0]['recorded_payment_cents'] is None

@pytest.mark.parametrize('barn',[None,'',' '])
@pytest.mark.parametrize('path,method,body',[('/integrations/quickbooks/export','POST',{}),('/feature-modules/expenses','GET',None),('/feature-modules/payments/records','POST',{'data':{}})])
def test_financial_sources_require_explicit_active_facility_before_read(barn,path,method,body):
 r,db=call(path,barn=barn,method=method,body=body,forbid_finance=True)
 assert r.status_code==403 and not db.reads and not db.writes

def test_unallocated_credit_holds_report_and_manual_export():
 credit={'id':'credit-a','barn_id':'barn-a','owner_id':'payer-a','status':'credit','total':-20,'credit_for_invoice_id':'invoice-a','currency':'USD'}
 r,_=call('/reports/backlog-dashboard',rows={'invoices':[invoice(),credit]})
 assert r.json()['financial']['status']=='review_required' and r.json()['financial']['groups']==[]
 r,db=call('/integrations/quickbooks/export',method='POST',body={},rows={'invoices':[invoice(),credit]})
 assert r.status_code==409 and not db.writes

def test_expense_module_exposes_canonical_positions_with_currencies_without_changing_editor_records():
 records=[expense(),expense('eur',30,'EUR')]
 r,_=call('/feature-modules/expenses',rows={'expenses':records});assert r.status_code==200
 assert r.json()['records']==records;report=r.json()['expense_report'];assert report['status']=='ready'
 assert {r['currency']:r['expense_amount_cents'] for r in report['groups']}=={'USD':2500,'EUR':3000}
 assert [r['amount_cents'] for r in report['expense_rows']]==[2500,3000]

@pytest.mark.parametrize('records',[[expense(amount='not a number')],[expense(),expense()],[expense(str(i)) for i in range(501)]])
def test_expense_module_invalid_duplicate_or_incomplete_totals_stay_unavailable(records):
 r,_=call('/feature-modules/expenses',rows={'expenses':records});assert r.status_code==200
 assert r.json()['expense_report']['status']=='review_required' and r.json()['expense_report']['groups']==[]
def test_dashboard_occupancy_leaves_out_ended_stall_assignments():
 # FF-37-R003: ending an assignment sets archived_at (routes/backlog.py archive); an ended stay is history, not occupancy.
 rows={'stall_assignments':[{'id':'live','barn_id':'barn-a','data':{'status':'occupied'}},
  {'id':'ended','barn_id':'barn-a','archived_at':'2026-11-01T00:00:00+00:00','ended_reason':'moved','data':{'status':'occupied'}},
  {'id':'vacant','barn_id':'barn-a','data':{'status':'vacant'}},
  {'id':'other-barn','barn_id':'barn-b','data':{'status':'occupied'}}]}
 r,_=call('/reports/backlog-dashboard',rows=rows)
 assert r.status_code==200;assert r.json()['occupancy']=={'occupied':1,'total_stalls':2}


# ---------------------------------------------------------------------------------------------------------------------
# FF-37-R009 PR 2 (AC009, the lead's Q30 ruling on #1701): a held invoice withholds only its own currency's group.
# On main one held invoice emptied every currency group: with USD 60 held and EUR 10 in expenses, neither showed.
# The AC009 bill: issued 180, 120 confirmed through its allocation ledger, so 60 remains, with an attempt pending.
CLAIM='6f1e2d3c-4b5a-4978-8877-665544332211'   # a claim id is a UUID, as core/invoice_financial_commands.claim makes it
AC009_LEDGER={'version':'invoice-allocation-ledger-v1','currency':'USD','issued_cents':18000,'entries':[{'id':'pay-ac009','kind':'processor_payment','currency':'USD','amount_cents':12000,'evidence_reference':'pi_ac009','payment_basis':'verified_processor_terminal_event'}]}
PENDING='$60.00 remaining, payment attempt pending, not received'
BASIS='Issued service amounts, recorded payments and expenses are separate measures; no profit or processor settlement is inferred.'
def ac009(identity='inv-ac009',**extra):
 return invoice(identity,**{'total':180,'due_date':'2026-10-30','financial_ledger':deepcopy(AC009_LEDGER),**extra})
def claim(kind='checkout',state='processing',**extra):
 # What claim() stores on the bill; finish(state='provider_pending', session_id=..., release=False) adds the rest.
 return {'id':CLAIM,'kind':kind,'state':state,'started_at':'2026-10-13T21:00:00+00:00',**extra}
def with_stripe(session='cs_ac009',**extra):
 # A checkout Stripe has answered with a session (routes/billing.py checkout_invoice), its claim still held.
 return {'financial_command':claim(state='provider_pending',session_id=session,updated_at='2026-10-13T21:00:01+00:00'),
  'financial_revision':1,'stripe_checkout_session_id':session,'amount_charged_cents':6300,**extra}
EUR10=expense('exp-eur',10,'EUR')
def dashboard(*invoices,expenses=(EUR10,),raise_errors=True,**rows):
 r,db=call('/reports/backlog-dashboard',rows={'invoices':list(invoices),'expenses':list(expenses),**rows},raise_errors=raise_errors)
 assert r.status_code==200,r.text
 assert not db.writes
 return r.json()['financial']
def shown(data):return {g['currency']:g for g in data['groups']}
def withheld(data):return {g['currency']:g for g in (data.get('withheld_groups') or [])}
def row(data,identity='inv-ac009'):return next(x for x in data['invoice_rows'] if x.get('id')==identity)

# A pending attempt as each writer leaves it on the bill.
PENDING_ATTEMPTS={
 'card_checkout_with_stripe':with_stripe(),
 'ach_checkout_with_stripe':with_stripe(settlement_status='awaiting_authorization',payment_rail='bank_transfer'),
 'ach_processing_with_stripe':with_stripe(settlement_status='processing',payment_rail='bank_transfer',stripe_payment_intent_id='pi_ac009_pending'),
 'checkout_claimed_before_stripe_answered':{'financial_command':claim(),'financial_revision':1},
 'processing':{'settlement_status':'processing','stripe_payment_intent_id':'pi_ac009_pending','stripe_checkout_session_id':'cs_ac009'},
 'awaiting_authorization':{'settlement_status':'awaiting_authorization'},
 'payment_pending':{'payment_pending':True},
 'checkout_session':{'stripe_checkout_session_id':'cs_ac009'},
}

@pytest.mark.parametrize('attempt',PENDING_ATTEMPTS.values(),ids=PENDING_ATTEMPTS.keys())
def test_a_pending_attempt_withholds_only_its_currency_and_names_why(attempt):
 data=dashboard(ac009(**attempt),expenses=[EUR10,expense('exp-usd',70)])
 assert set(shown(data))=={'EUR'},data['groups']
 assert shown(data)['EUR']['expense_amount_cents']==1000
 usd=withheld(data)['USD']
 assert usd['reason']=='USD totals are withheld: 1 invoice has a payment attempt pending, not received.'
 assert usd['held_invoice_count']==1 and usd['pending_attempt_count']==1
 assert data['status']=='review_required' and data['review_required_count']==1
 assert data['profit_loss_available'] is False and data['message']==BASIS and 'revenue' not in data
 assert data.get('all_withheld_reason') is None

@pytest.mark.parametrize('attempt',PENDING_ATTEMPTS.values(),ids=PENDING_ATTEMPTS.keys())
def test_the_held_row_says_what_remains_after_confirmed_payments_only(attempt):
 held=row(dashboard(ac009(**attempt)))
 assert held.get('payment_attempt_summary')==PENDING
 assert held['payment_attempt']=='pending' and held['confirmed_remaining_service_amount_cents']==6000
 # The balance column keeps its meaning: a held row still has no remaining balance (the export reads the same rule).
 assert held['remaining_service_amount_cents'] is None and held['collection_hold']
 assert held['recorded_payment_cents']==12000 and held['issued_service_amount_cents']==18000

def test_a_bill_with_no_ledger_has_no_confirmed_payment_so_its_issued_amount_remains():
 legacy=invoice('legacy',total=60,financial_ledger=None,stripe_checkout_session_id='cs_legacy')
 data=dashboard(legacy)
 assert row(data,'legacy').get('payment_attempt_summary')==PENDING
 assert row(data,'legacy')['confirmed_remaining_service_amount_cents']==6000
 assert set(shown(data))=={'EUR'} and set(withheld(data))=={'USD'}

def test_the_other_currencies_still_show_their_figures_beside_a_withheld_one():
 data=dashboard(ac009(**with_stripe()),invoice('usd-clear'),expenses=[expense('exp-usd',70),EUR10,expense('exp-eur2',5,'EUR')])
 assert [g['currency'] for g in data['groups']]==['EUR']
 eur=data['groups'][0]
 assert eur['expense_amount_cents']==1500 and eur['issued_service_amount_cents']==0 and eur['invoice_count']==0
 # The USD bill with no hold is withheld with its currency: no USD figure is shown at all.
 assert 'USD' not in shown(data) and withheld(data)['USD']['held_invoice_count']==1
 assert row(data,'usd-clear')['remaining_service_amount_cents']==59500

# Every invoice hold with a readable currency withholds that currency only (the lead, Q2: keep it as built).
OTHER_HOLDS={
 'duplicate':lambda:[ac009(),ac009()],
 'corrupt_ledger':lambda:[ac009(financial_ledger={**deepcopy(AC009_LEDGER),'issued_cents':99999})],
 'unallocated_credit':lambda:[ac009(),{'id':'credit-a','barn_id':'barn-a','owner_id':'payer-a','status':'credit','total':-20,'credit_for_invoice_id':'inv-ac009','currency':'USD'}],
 'returned_payment':lambda:[invoice('inv-ac009',financial_ledger=None,settlement_status='returned',returned_payment_fee_due_cents=1500)],
 'bookkeeping_paid_without_evidence':lambda:[invoice('inv-ac009',status='paid',financial_ledger=None)],
 'adjustment_claim':lambda:[ac009(financial_command=claim('credit'),financial_revision=1)],
}

@pytest.mark.parametrize('rows',OTHER_HOLDS.values(),ids=OTHER_HOLDS.keys())
def test_every_invoice_hold_with_a_readable_currency_withholds_only_that_currency(rows):
 data=dashboard(*rows())
 assert set(shown(data))=={'EUR'} and shown(data)['EUR']['expense_amount_cents']==1000
 usd=withheld(data)['USD']
 assert usd['pending_attempt_count']==0 and usd['held_invoice_count']>=1
 assert usd['reason']==f"USD totals are withheld: {'1 invoice needs' if usd['held_invoice_count']==1 else '2 invoices need'} review."
 assert not any(r.get('payment_attempt') or r.get('payment_attempt_summary') for r in data['invoice_rows'])

def test_an_unsupported_invoice_currency_withholds_that_currency_and_not_usd():
 eur=invoice('eur',currency='EUR',total=20,financial_ledger={'version':'invoice-allocation-ledger-v1','currency':'EUR','issued_cents':2000,'entries':[]})
 data=dashboard(eur,expenses=[expense('exp-usd',70)])
 assert set(shown(data))=={'USD'} and shown(data)['USD']['expense_amount_cents']==7000
 assert withheld(data)['EUR']['reason']=='EUR totals are withheld: 1 invoice needs review.'

def test_pending_and_review_holds_in_one_currency_are_counted_apart():
 data=dashboard(ac009(**with_stripe()),ac009('dup'),ac009('dup'))
 usd=withheld(data).get('USD') or {}
 assert usd.get('held_invoice_count')==3 and usd.get('pending_attempt_count')==1
 assert usd['reason']=='USD totals are withheld: 1 invoice has a payment attempt pending, not received; 2 invoices need review.'

# Only a checkout's claim is a payment attempt. Every other writer's claim is an adjustment awaiting confirmation.
@pytest.mark.parametrize('kind',['void','credit','record_refund','processor_refund','ledger_processor_refund','allocation','legacy_reconciliation','barn_credit_give_back',None])
def test_only_a_checkout_claim_is_labelled_a_payment_attempt(kind):
 command=claim(kind) if kind else {k:v for k,v in claim().items() if k!='kind'}
 data=dashboard(ac009(financial_command=command,financial_revision=1))
 assert set(shown(data))=={'EUR'} and withheld(data)['USD']['pending_attempt_count']==0
 assert 'payment_attempt' not in row(data) and 'payment_attempt_summary' not in row(data)
 data=dashboard(ac009(financial_command=claim('checkout'),financial_revision=1))
 assert row(data)['payment_attempt_summary']==PENDING and withheld(data)['USD']['pending_attempt_count']==1

# The barn webhooks record Stripe's answer, then release the claim in a second write. A claim whose release failed, or
# that names a session the bill no longer has, is no attempt with Stripe: no label, and the bill is still withheld.
LEFT_BEHIND={
 'stale_session':with_stripe(stripe_checkout_session_id='cs_newer'),
 'waiting_claim_without_a_session':{**with_stripe(),'financial_command':claim(state='provider_pending'),'stripe_checkout_session_id':None},
 'after_paid':with_stripe(status='paid',paid_at='2026-10-14T10:00:00+00:00',paid_via='stripe_connect',stripe_payment_intent_id='pi_ac009',
   financial_ledger={**deepcopy(AC009_LEDGER),'entries':AC009_LEDGER['entries']+[{'id':'processor:cs_ac009','kind':'processor_payment','currency':'USD','amount_cents':6000,'evidence_reference':'pi_ac009_final','payment_basis':'verified_processor_terminal_event'}]}),
 'after_ach_paid':with_stripe(status='paid',settlement_status='settled',payment_rail='bank_transfer',paid_at='2026-10-14T10:00:00+00:00'),
 'after_returned':with_stripe(settlement_status='returned',payment_rail='bank_transfer',returned_payment_fee_due_cents=1500,stripe_payment_intent_id='pi_ac009_pending'),
 'after_expired':with_stripe(stripe_checkout_session_id=None,stripe_payment_intent_id=None,settlement_status=None,payment_attempt_status='expired',last_expired_checkout_session_id='cs_ac009'),
}

@pytest.mark.parametrize('left',LEFT_BEHIND.values(),ids=LEFT_BEHIND.keys())
def test_a_claim_left_behind_gets_no_label_and_the_bill_stays_withheld(left):
 data=dashboard(ac009(**left))
 assert set(shown(data))=={'EUR'}
 usd=withheld(data)['USD']
 assert usd['held_invoice_count']==1 and usd['pending_attempt_count']==0
 assert usd['reason']=='USD totals are withheld: 1 invoice needs review.'
 assert row(data)['collection_hold'] and row(data)['remaining_service_amount_cents'] is None
 assert 'payment_attempt' not in row(data) and 'payment_attempt_summary' not in row(data)

def test_a_checkout_claimed_before_stripe_answered_reads_pending_as_the_payer_reader_does():
 from core.trainer_invoice_payments import pending_claim_observation
 bill=ac009(financial_command=claim(),financial_revision=1)
 assert pending_claim_observation(bill,{'state':'pending_confirmation','collection_hold':row(dashboard(bill))['collection_hold']})
 data=dashboard(bill)
 assert row(data).get('payment_attempt_summary')==PENDING
 assert withheld(data)['USD']['pending_attempt_count']==1 and set(shown(data))=={'EUR'}

# A hold that can't be put in one currency still withholds every group, and says why.
def test_an_expense_hold_withholds_every_group():
 data=dashboard(ac009(**with_stripe()),invoice('usd-clear'),expenses=[EUR10,expense('bad','not a number','EUR'),expense('exp-usd',70)])
 assert data['status']=='review_required' and data['groups']==[]
 assert data.get('withheld_groups')==[]
 assert 'expense' in (data.get('all_withheld_reason') or '')
 assert data['all_withheld_reason'].startswith('No currency totals are shown.')
 assert data['profit_loss_available'] is False and data['message']==BASIS

def test_a_truncated_report_with_a_held_bill_withholds_every_group():
 rows=[ac009(**with_stripe())]+[invoice(f'bulk-{i}') for i in range(1000)]
 data=dashboard(*rows)
 assert data['status']=='review_required' and data['groups']==[]
 assert data.get('withheld_groups')==[]
 assert 'row limit' in (data.get('all_withheld_reason') or '')

@pytest.mark.parametrize('ledger',['usd_ledger','no_ledger'])
@pytest.mark.parametrize('currency',[None,'','US','DOLLARS',840])
def test_an_invoice_with_no_readable_currency_withholds_every_group(ledger,currency):
 bill=ac009(currency=currency,**with_stripe()) if ledger=='usd_ledger' else invoice('inv-ac009',currency=currency,financial_ledger=None,stripe_checkout_session_id='cs_ac009')
 data=dashboard(bill,expenses=[EUR10,expense('exp-usd',70)])
 assert data['status']=='review_required' and data['groups']==[],data['groups']
 assert data.get('withheld_groups')==[]
 assert "currency can't be read" in (data.get('all_withheld_reason') or '')

# Currency evidence the dashboard reads as the shared projection does (core/financial_journal.position; refunds on a bill
# with no ledger, core/billing_projection.project_invoice). A held bill whose evidence names a second currency, or can't
# be read, withholds every group: its money could belong to another currency's figures.
def no_ledger_bill(**extra):return invoice('inv-ac009',**{'total':60,'financial_ledger':None,'stripe_checkout_session_id':'cs_ac009',**extra})
EVIDENCE={
 'usd_ledger-ledger_names_eur':lambda:ac009(financial_ledger={**deepcopy(AC009_LEDGER),'currency':'EUR'},**with_stripe()),
 'usd_ledger-entry_names_eur':lambda:ac009(financial_ledger={**deepcopy(AC009_LEDGER),'entries':[{**AC009_LEDGER['entries'][0],'currency':'EUR'}]},**with_stripe()),
 'usd_ledger-entry_names_no_currency':lambda:ac009(financial_ledger={**deepcopy(AC009_LEDGER),'entries':[{k:v for k,v in AC009_LEDGER['entries'][0].items() if k!='currency'}]},**with_stripe()),
 'usd_ledger-entries_unreadable':lambda:ac009(financial_ledger={**deepcopy(AC009_LEDGER),'entries':'pay-ac009'},**with_stripe()),
 'usd_ledger-an_entry_unreadable':lambda:ac009(financial_ledger={**deepcopy(AC009_LEDGER),'entries':['pay-ac009']},**with_stripe()),
 'ledger_unreadable':lambda:ac009(financial_ledger=['not','a','ledger'],**with_stripe()),
 'ledger_names_no_currency':lambda:ac009(financial_ledger={'bad':'ledger'},**with_stripe()),
 'no_ledger-refund_names_eur':lambda:no_ledger_bill(refunds=[{'id':'re-1','currency':'EUR','status':'succeeded','amount':10}]),
 'no_ledger-refund_names_no_currency':lambda:no_ledger_bill(refunds=[{'id':'re-1','status':'succeeded','amount':10}]),
 'no_ledger-refunds_unreadable':lambda:no_ledger_bill(refunds='re-1'),
 'no_ledger-a_refund_unreadable':lambda:no_ledger_bill(refunds=['re-1']),
 'no_ledger-claimed_refund_names_eur':lambda:no_ledger_bill(financial_command=claim(),financial_revision=1,stripe_checkout_session_id=None,refunds=[{'id':'re-1','currency':'EUR','status':'succeeded','amount':10}]),
}

@pytest.mark.parametrize('bill',EVIDENCE.values(),ids=EVIDENCE.keys())
def test_a_held_bill_naming_a_second_currency_or_unreadable_evidence_withholds_every_group(bill):
 data=dashboard(bill(),expenses=[EUR10,expense('exp-usd',70)])
 assert data['status']=='review_required' and data['groups']==[],data['groups']
 assert data.get('withheld_groups')==[]
 assert 'another currency' in (data.get('all_withheld_reason') or '')
 # Its money is in doubt, so the row shows no remaining figure either.
 assert 'payment_attempt_summary' not in row(data) and 'confirmed_remaining_service_amount_cents' not in row(data)

def test_usd_refund_evidence_in_lower_case_is_the_bills_own_currency_as_the_projection_reads_it():
 data=dashboard(no_ledger_bill(refunds=[{'id':'re-1','currency':'usd','status':'succeeded','amount':10}]))
 assert set(shown(data))=={'EUR'} and set(withheld(data))=={'USD'}

def test_a_report_with_no_hold_is_unchanged():
 data=dashboard(ac009(),expenses=[EUR10,expense('exp-usd',70)])
 assert data['status']=='ready' and data.get('withheld_groups')==[] and data.get('all_withheld_reason') is None
 assert shown(data)['USD']['remaining_service_amount_cents']==6000 and shown(data)['EUR']['expense_amount_cents']==1000
 assert 'payment_attempt' not in row(data)


# The AC009 fixture end to end on a real MongoDB, through the real report rows: the dashboard writes nothing.
@pytest.fixture
def real_db(mongo_url,_require_mongo):
 from motor.motor_asyncio import AsyncIOMotorClient
 from core.mongo import mongo_client_kwargs
 import uuid
 def run(scenario):
  async def go():
   client=AsyncIOMotorClient(mongo_url,serverSelectionTimeoutMS=5000,**mongo_client_kwargs(mongo_url))
   db=client['r009_'+uuid.uuid4().hex[:12]]
   try:
    async def user():return {'id':'manager-a','barn_id':'barn-a','role':'barn_manager','minor_status':'adult'}
    app=FastAPI();app.include_router(build_router(db=db,get_current_user=user,new_id=lambda:'audit-one'),prefix='/api')
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://isolated') as api:
     await scenario(db,api)
   finally:
    await client.drop_database(db.name);client.close()
  asyncio.run(go())
 return run

async def snapshot(db):
 return {name:sorted([{k:v for k,v in doc.items() if k!='_id'} for doc in await db[name].find({}).to_list(None)],key=repr)
         for name in sorted(await db.list_collection_names())}

def test_ac009_on_a_real_database_shows_eur_withholds_usd_and_writes_nothing(real_db):
 async def scenario(db,api):
  await db.barns.insert_one({'id':'barn-a','name':'Willow','timezone':'America/Chicago'})
  await db.invoices.insert_one(ac009(**PENDING_ATTEMPTS['ach_processing_with_stripe']))
  await db.expenses.insert_many([expense('exp-usd',70),deepcopy(EUR10)])
  before=await snapshot(db)
  counts={name:len(docs) for name,docs in before.items()}
  r=await api.get('/api/reports/backlog-dashboard')
  assert r.status_code==200,r.text
  data=r.json()['financial']
  assert [g['currency'] for g in data['groups']]==['EUR'] and data['groups'][0]['expense_amount_cents']==1000
  assert withheld(data)['USD']['reason']=='USD totals are withheld: 1 invoice has a payment attempt pending, not received.'
  assert row(data)['payment_attempt_summary']==PENDING
  assert data['profit_loss_available'] is False and data['message']==BASIS
  after=await snapshot(db)
  assert {name:len(docs) for name,docs in after.items()}==counts
  assert after==before
 real_db(scenario)

@pytest.mark.parametrize('status,settled',[('paid','processing'),('paid','awaiting_authorization'),('refunded','processing')])
def test_a_closed_bill_with_a_settlement_still_pending_gets_no_label_and_is_still_withheld(status,settled):
 data=dashboard(ac009(status=status,settlement_status=settled))
 assert set(shown(data))=={'EUR'}
 assert withheld(data)['USD']['reason']=='USD totals are withheld: 1 invoice needs review.'
 assert 'payment_attempt_summary' not in row(data)

def test_two_withheld_currencies_are_each_named_and_a_third_still_shows():
 eur=invoice('eur',currency='EUR',total=20,financial_ledger={'version':'invoice-allocation-ledger-v1','currency':'EUR','issued_cents':2000,'entries':[]})
 data=dashboard(ac009(**with_stripe()),eur,expenses=[expense('gbp',12,'GBP'),EUR10])
 assert [g['currency'] for g in data['groups']]==['GBP'] and data['groups'][0]['expense_amount_cents']==1200
 assert [(g['currency'],g['reason']) for g in data.get('withheld_groups') or []]==[
  ('EUR','EUR totals are withheld: 1 invoice needs review.'),
  ('USD','USD totals are withheld: 1 invoice has a payment attempt pending, not received.')]

def test_a_held_row_whose_bill_was_not_loaded_withholds_every_group():
 # The summary reads currency evidence only from the bills it was given. A held row with none can't be checked.
 from routes.backlog import _financial_report_summary
 held={'id':'inv-ac009','status':'open','currency':'USD','collection_hold':'Payment confirmation is pending; do not pay again.','projection_state':'pending_settlement','issued_service_amount_cents':18000}
 eur={'id':'exp-eur','currency':'EUR','amount_cents':1000,'collection_hold':None}
 data=_financial_report_summary([held],[eur])
 assert data['groups']==[] and data.get('withheld_groups')==[]
 assert 'another currency' in (data.get('all_withheld_reason') or '')
 assert 'payment_attempt_summary' not in data['invoice_rows'][0]

# Review of 6c131570 (L1): on a bill with no ledger the shared projection stops at its pending checks before it reads
# any refund, so a refund recorded there was never checked. Money came in, so what remains isn't known: no figure.
REFUND_EVIDENCE={
 'refunded_amount':{'refunded_amount':10},
 'a_succeeded_refund':{'refunded_amount':10,'refunds':[{'id':'re-1','currency':'USD','status':'succeeded','amount':10}]},
 'a_pending_refund':{'refunds':[{'id':'re-1','currency':'USD','status':'pending','amount':10}]},
}

@pytest.mark.parametrize('evidence',REFUND_EVIDENCE.values(),ids=REFUND_EVIDENCE.keys())
def test_a_bill_with_no_ledger_and_a_recorded_refund_gets_no_remaining_figure(evidence):
 data=dashboard(no_ledger_bill(**evidence))
 assert 'payment_attempt_summary' not in row(data) and 'confirmed_remaining_service_amount_cents' not in row(data)
 assert set(shown(data))=={'EUR'} and set(withheld(data))=={'USD'}
 assert withheld(data)['USD']['pending_attempt_count']==0

# Review of 6c131570 (L2): the summary keyed every loaded bill by its id, the program-bound bills the report rows leave
# out included, so one whose id is a list stopped the whole dashboard. (An in-scope bill whose id is a list already
# stops it on main, in the shared projection's credit read, core/billing_projection.py:219; that file isn't changed here.)
def test_a_program_bound_bill_whose_id_is_a_list_does_not_stop_the_dashboard():
 # An error that escapes the route is answered as the 500 a person would get, so it fails dashboard()'s status check.
 data=dashboard(invoice(['inv','list'],issuer_kind='trainer_program'),ac009(**with_stripe()),raise_errors=False)
 assert set(shown(data))=={'EUR'} and set(withheld(data))=={'USD'}
