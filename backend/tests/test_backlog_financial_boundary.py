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
def call(path,*,role='barn_manager',age='adult',rows=None,method='GET',body=None,forbid_finance=False,barn='barn-a'):
 db=DB(rows,forbid_finance)
 async def user():return {'id':'actor','barn_id':barn,'role':role,'minor_status':age}
 app=FastAPI();app.include_router(build_router(db=db,get_current_user=user,new_id=lambda:'audit-one'),prefix='/api')
 async def request():
  async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://isolated') as c:return await c.request(method,'/api'+path,json=body)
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
