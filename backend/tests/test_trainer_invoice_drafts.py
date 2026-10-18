"""Actual program owner/registered routes; synthetic database and notice sink."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError
from core import trainer_invoice_drafts as drafts, trainer_invoice_operations as ops, trainer_billing_authority as tba
from routes.trainer_invoice_operations import build_router

MISSING=object()
def field(row,key):
    for part in key.split('.'):
        if not isinstance(row,dict) or part not in row:return MISSING
        row=row[part]
    return row

def matches(row,query):
    for key,wanted in query.items():
        if key=='$or':
            if not any(matches(row,q) for q in wanted):return False
            continue
        actual=field(row,key)
        if isinstance(wanted,dict) and any(k.startswith('$') for k in wanted):
            for op,value in wanted.items():
                if op=='$exists' and (actual is not MISSING)!=value:return False
                if op=='$in' and actual not in value:return False
                if op=='$lte' and (actual is MISSING or actual>value):return False
                if op=='$gte' and (actual is MISSING or actual<value):return False
                if op=='$elemMatch' and (not isinstance(actual,list) or not any(matches(v,value) for v in actual if isinstance(v,dict))):return False
        elif wanted is None:
            if actual is not MISSING and actual is not None:return False
        elif isinstance(actual,list):
            if wanted not in actual:return False
        elif actual is MISSING or actual!=wanted:return False
    return True

def project(row,projection):
    row=deepcopy(row)
    if not projection:return row
    if any(v==1 for v in projection.values()):return {k:v for k,v in row.items() if projection.get(k)==1 or k=='_id' and projection.get('_id')!=0}
    return {k:v for k,v in row.items() if projection.get(k)!=0}

class Cursor:
    def __init__(self,rows):self.rows=rows
    def sort(self,key,direction):self.rows.sort(key=lambda r:str(r.get(key,'')),reverse=direction<0);return self
    async def to_list(self,length=None):return deepcopy(self.rows[:length])

class Collection:
    def __init__(self,db,name):self.db,self.name,self.rows=db,name,[]
    async def find_one(self,query,projection=None):
        return next((project(r,projection) for r in self.rows if matches(r,query)),None)
    def find(self,query,projection=None):return Cursor([project(r,projection) for r in self.rows if matches(r,query)])
    async def insert_one(self,row):
        assert self.name in {drafts.COLLECTION,'invoices','registered_editor_command_receipts'},self.name
        if any(r.get('_id')==row.get('_id') for r in self.rows):raise DuplicateKeyError('duplicate')
        self.rows.append(deepcopy(row));self.db.writes.append((self.name,'insert'))
        if self.db.after_insert and self.db.after_insert[0]==self.name:
            _,callback=self.db.after_insert;self.db.after_insert=None;await callback(row)
        return SimpleNamespace(inserted_id=row['_id'])
    async def update_one(self,query,update,**kwargs):
        assert self.name in {tba.PROGRAMS,'invoices','registered_editor_command_receipts','trainer_invoice_schedules'},self.name
        row=next((r for r in self.rows if matches(r,query)),None)
        if row is None:return SimpleNamespace(matched_count=0,modified_count=0)
        if self.db.before_update:
            callback,self.db.before_update=self.db.before_update,None
            await callback(self.name,row,update)
            if not matches(row,query):return SimpleNamespace(matched_count=0,modified_count=0)
        for op,values in update.items():
            for key,value in values.items():
                assert '.' not in key
                if op=='$set':row[key]=deepcopy(value)
                elif op=='$push':row.setdefault(key,[]).append(deepcopy(value))
                else:raise AssertionError(op)
        self.db.writes.append((self.name,'update'));return SimpleNamespace(matched_count=1,modified_count=1)
    async def count_documents(self,query):return sum(matches(r,query) for r in self.rows)

class Store(dict):
    def __init__(self):super().__init__();self.writes=[];self.after_insert=None;self.before_update=None
    def __getitem__(self,key):
        if key not in self:self[key]=Collection(self,key)
        return dict.__getitem__(self,key)
    def __getattr__(self,key):return self[key]

ROOT='/api/billing/trainer-invoice-drafts'
EDITOR='/api/editor-commands/trainer_financial_operations/'

def setup(monkeypatch):
    db=Store();actors={k:{'id':k,'role':role,'barn_id':'barn','minor_status':'adult'} for k,role in [('trainer','trainer'),('payer','rider'),('other','trainer'),('staff','groom'),('facility','barn_owner'),('minor','rider')]}
    actors['minor']['minor_status']='under_13';db.users.rows=list(deepcopy(actors).values());db.barns.rows=[{'id':'barn','status':'active'}]
    db.riders.rows=[{'id':'beneficiary','barn_id':'barn','minor_status':'adult','account_user_id':'payer'}]
    db[tba.PROGRAMS].rows=[{'id':'program','_id':'program','barn_id':'barn','trainer_user_id':'trainer','name':'Independent program','version':1,'status':'active'}]
    pricing=tba.pricing_disclosure(10000,'USD')
    terms={'version':1,'status':'accepted','payer_user_id':'payer','beneficiary':{'kind':'rider','id':'beneficiary'},'effective_from':'2020-01-01','effective_through':None,'cadence':'monthly','currency':'USD','price_cents':10000,'source_reference':'signed terms','source_hash':'accepted-hash','accepted_source_hash':'accepted-hash','accepted_by':'payer','pricing_disclosure':pricing,'accepted_pricing_disclosure_hash':pricing['hash']}
    db[tba.AGREEMENTS].rows=[{'id':'agreement','_id':'agreement','barn_id':'barn','program_id':'program','status':'active','revision':2,'versions':[terms]}]
    actor=deepcopy(actors['trainer'])
    async def current():return deepcopy(actor)
    async def guard(**kw):raise AssertionError('No payment guard call')
    app=FastAPI();app.include_router(build_router(db=db,get_current_user=current,payment_guard=guard),prefix='/api')
    notice=AsyncMock(return_value={'inbox':True,'email':{'status':'simulated'}});monkeypatch.setattr('routes.billing.notify_owner_billing',notice)
    return db,actors,actor,TestClient(app,raise_server_exceptions=False),notice

def body(**extra):return {'request_id':'draft-request-001','program_id':'program','agreement_id':'agreement','agreement_version':1,'service_from':'2026-11-01','service_through':'2026-11-30','due_date':'2026-11-30','confirmed':True,**extra}
def saved(c):
    response=c.post(ROOT,json=body());assert response.status_code==200,response.text
    return c.get(ROOT,params={'program_id':'program'}).json()['drafts'][0]
def issue_body(row,**extra):return {'request_id':'issue-request-001','program_id':'program','expected_version':row['version'],'expected_source_hash':row['source_hash'],'confirmed':True,**extra}
def command(c,action,payload,target_id=None,request_id='editor-request-001'):
    source=c.get('/api/editor-sources/trainer_financial_operations',params={'subject_id':'program'});assert source.status_code==200,source.text
    return {'request_id':request_id,'base_version':source.json()['source_version'],'context':{'subject_id':'program','source_version':'everyday-editor:v1'},'data':{'payload':payload,**({'target_id':target_id} if target_id else {})}}

def grant(db,actions):
    db[tba.GRANTS].rows=[{'id':'grant','barn_id':'barn','program_id':'program','grantee_user_id':'staff','grantor_user_id':'trainer','program_version':1,'source_reviewed_by':'trainer','source_reviewed_at':'now','source_reference':'reviewed delegation','status':'active','actions':actions,'effective_from':'2020-01-01','effective_through':None}]


def test_saved_draft_is_not_invoice_ledger_notice_or_payer_data(monkeypatch):
    db,actors,actor,c,notice=setup(monkeypatch);row=saved(c)
    assert row['status']=='draft' and row['amount_cents']==10000 and row['can_issue']
    assert len(db[drafts.COLLECTION].rows)==1 and db.invoices.rows==[] and notice.await_count==0
    assert not any(k in db[drafts.COLLECTION].rows[0] for k in ['financial_ledger','issued_at','sent_at','financial_commands'])
    actor.update(actors['payer']);assert c.get(ROOT,params={'program_id':'program'}).status_code==404
    assert c.get('/api/billing/trainer-invoices').json()==[]
    assert c.get('/api/billing/trainer-invoices/'+row['invoice_id']+'/payment-preview').status_code==404


def test_separate_issue_revalidates_and_notifies_once(monkeypatch):
    db,_,_,c,notice=setup(monkeypatch);row=saved(c);url=ROOT+'/'+row['id']+'/issue';b=issue_body(row)
    first=c.post(url,json=b);assert first.status_code==200,first.text
    second=c.post(url,json=b);assert second.status_code==200,second.text
    assert first.json()['id']==second.json()['id'] and notice.await_count==1 and len(db.invoices.rows)==1
    invoice=db.invoices.rows[0];assert invoice['issuer_payee_user_id']=='trainer' and invoice['trainer_draft_id']==row['id'] and invoice['status']=='open'
    assert c.get(ROOT,params={'program_id':'program'}).json()['drafts'][0]['status']=='issued'


def test_direct_and_scheduled_issue_do_not_publish_saved_draft(monkeypatch):
    db,_,actor,c,notice=setup(monkeypatch);saved(c)
    assert c.post('/api/billing/trainer-invoices',json=body()).status_code==409
    monkeypatch.setenv('ENABLE_TRAINER_INVOICE_AUTOMATION','true')
    db.trainer_invoice_schedules.rows=[{'id':'schedule','enabled':True,'starts_on':'2026-11-01','activated_by':'trainer','barn_id':'barn','program_id':'program','agreement_id':'agreement','agreement_version':1,'version':1,'due_day':30}]
    from datetime import date
    result=asyncio.run(ops.run_scheduled(db,today=date(2026,11,1)))
    assert result['held']==1 and len(db.invoices.rows)==0 and notice.await_count==0


def test_existing_direct_issue_unchanged_and_draft_for_issued_period_refused(monkeypatch):
    db,_,_,c,notice=setup(monkeypatch)
    response=c.post('/api/billing/trainer-invoices',json=body());assert response.status_code==200,response.text
    assert c.post('/api/billing/trainer-invoices',json=body()).status_code==200
    assert c.post(ROOT,json=body()).status_code==409 and not db[drafts.COLLECTION].rows
    assert len(db.invoices.rows)==1 and notice.await_count==1


@pytest.mark.parametrize('actor_id',['payer','other','facility','minor'])
def test_no_unrelated_actor_draft_or_disclosure(monkeypatch,actor_id):
    db,actors,actor,c,notice=setup(monkeypatch);saved(c);actor.update(actors[actor_id]);before=deepcopy(db[drafts.COLLECTION].rows)
    assert c.get(ROOT,params={'program_id':'program'}).status_code in {403,404,409}
    assert c.post(ROOT,json=body()).status_code in {403,404,409}
    assert db[drafts.COLLECTION].rows==before and notice.await_count==0


def test_draft_only_grant_cannot_issue_and_revoke_hides_source(monkeypatch):
    db,actors,actor,c,notice=setup(monkeypatch);grant(db,['read_issuer','draft_invoice']);actor.update(actors['staff']);row=saved(c)
    assert not row['can_issue'] and c.post(ROOT+'/'+row['id']+'/issue',json=issue_body(row)).status_code==404
    db[tba.GRANTS].rows[0]['status']='revoked';assert c.get(ROOT,params={'program_id':'program'}).status_code==404
    assert not db.invoices.rows and notice.await_count==0


@pytest.mark.parametrize('mutation',['price','payer','beneficiary','version','program','revoked','due','source'])
def test_changed_accepted_terms_or_review_binding_cannot_issue(monkeypatch,mutation):
    db,_,_,c,notice=setup(monkeypatch);row=saved(c);b=issue_body(row);terms=db[tba.AGREEMENTS].rows[0]['versions'][0]
    if mutation=='price':terms['price_cents']=20000
    elif mutation=='payer':terms['payer_user_id']='other'
    elif mutation=='beneficiary':terms['beneficiary']={'kind':'rider','id':'missing'}
    elif mutation=='version':b['expected_version']=2
    elif mutation=='program':db[tba.PROGRAMS].rows[0]['version']=2
    elif mutation=='revoked':db[tba.AGREEMENTS].rows[0]['status']='revoked'
    elif mutation=='due':db[drafts.COLLECTION].rows[0]['due_date']='2026-12-01'
    else:terms['source_hash']=terms['accepted_source_hash']='new accepted source'
    assert c.post(ROOT+'/'+row['id']+'/issue',json=b).status_code in {404,409}
    assert not db.invoices.rows and notice.await_count==0


def test_same_period_preserves_original_and_changed_due_cannot_replace(monkeypatch):
    db,_,_,c,_=setup(monkeypatch);row=saved(c)
    assert c.post(ROOT,json=body(request_id='another-request')).json()['id']==row['id']
    assert c.post(ROOT,json=body(due_date='2026-12-01')).status_code==409
    assert len(db[drafts.COLLECTION].rows)==1


@pytest.mark.parametrize('key,value', [('amount_cents', 1), ('program_name', 'Changed preview'),
    ('owner_id', 'other'), ('invoice_id', 'different-invoice'), ('agreement_source_reference', 'different source')])
def test_saved_preview_must_match_exact_issuing_source(monkeypatch,key,value):
    db,_,_,c,notice=setup(monkeypatch);row=saved(c)
    db[drafts.COLLECTION].rows[0][key]=value
    assert not c.get(ROOT,params={'program_id':'program'}).json()['drafts'][0]['can_issue']
    assert c.post(ROOT+'/'+row['id']+'/issue',json=issue_body(row)).status_code==409
    assert c.post(ROOT,json=body(request_id='another-draft-save')).status_code==409
    assert not db.invoices.rows and notice.await_count==0


def test_saved_preview_change_during_program_claim_is_held(monkeypatch):
    db,_,_,c,notice=setup(monkeypatch);row=saved(c)
    async def changed(name,record,update):db[drafts.COLLECTION].rows[0]['amount_cents']=1
    db.before_update=changed
    assert c.post(ROOT+'/'+row['id']+'/issue',json=issue_body(row)).status_code==409
    assert not db.invoices.rows and notice.await_count==0


def test_other_program_target_and_revoked_command_receipt_are_not_released(monkeypatch):
    db,actors,actor,c,notice=setup(monkeypatch);grant(db,['read_issuer','draft_invoice']);actor.update(actors['staff'])
    b=command(c,'draft',body());assert c.post(EDITOR+'draft',json=b).status_code==200
    row=db[drafts.COLLECTION].rows[0]
    actor.update(actors['trainer'])
    assert c.post(ROOT+'/'+row['id']+'/issue',json=issue_body(row,program_id='other-program')).status_code==404
    actor.update(actors['staff']);db[tba.GRANTS].rows[0]['status']='revoked'
    assert c.get(EDITOR+'draft/'+b['request_id']).status_code==404
    assert not db.invoices.rows and notice.await_count==0


def test_editor_replay_and_changed_body_are_bound_to_original_command(monkeypatch):
    db,_,_,c,notice=setup(monkeypatch);b=command(c,'draft',body());url=EDITOR+'draft'
    first=c.post(url,json=b);assert first.status_code==200,first.text
    assert c.post(url,json=b).json()==first.json()
    changed=deepcopy(b);changed['data']['payload']['due_date']='2026-12-01'
    assert c.post(url,json=changed).status_code==409
    assert len(db[drafts.COLLECTION].rows)==1 and notice.await_count==0


def test_lost_draft_ack_reconciles_real_proof_without_replay(monkeypatch):
    db,_,_,c,notice=setup(monkeypatch);b=command(c,'draft',body())
    async def lost(row):raise RuntimeError('lost after draft insert')
    db.after_insert=(drafts.COLLECTION,lost)
    assert c.post(EDITOR+'draft',json=b).status_code==500
    assert db[tba.PROGRAMS].rows[0]['authority_command']
    receipt=c.get(EDITOR+'draft/'+b['request_id']);assert receipt.status_code==200,receipt.text
    assert receipt.json()['state']=='completed' and not db[tba.PROGRAMS].rows[0]['authority_command']
    assert len(db[drafts.COLLECTION].rows)==1 and notice.await_count==0


def test_lost_invoice_ack_reconciles_without_notification_replay(monkeypatch):
    db,_,_,c,notice=setup(monkeypatch);row=saved(c);b=command(c,'issue_draft',issue_body(row),row['id'])
    async def lost(row):raise RuntimeError('lost after invoice insert')
    db.after_insert=('invoices',lost)
    assert c.post(EDITOR+'issue_draft',json=b).status_code==500
    receipt=c.get(EDITOR+'issue_draft/'+b['request_id']);assert receipt.status_code==200,receipt.text
    assert receipt.json()['state']=='completed' and len(db.invoices.rows)==1 and notice.await_count==0
    assert c.post(EDITOR+'issue_draft',json=b).json()==receipt.json() and notice.await_count==0


def test_unknown_before_invoice_insert_keeps_original_claim_and_does_not_retry(monkeypatch):
    db,_,_,c,notice=setup(monkeypatch);row=saved(c);b=command(c,'issue_draft',issue_body(row),row['id'])
    original=db.invoices.insert_one
    async def fail(row):raise RuntimeError('unknown insert')
    db.invoices.insert_one=fail
    assert c.post(EDITOR+'issue_draft',json=b).status_code==500
    db.invoices.insert_one=original
    receipt=c.get(EDITOR+'issue_draft/'+b['request_id']);assert receipt.status_code==200,receipt.text
    assert receipt.json()['state']=='pending' and db[tba.PROGRAMS].rows[0]['authority_command']
    assert c.post(EDITOR+'issue_draft',json=b).json()['state']=='pending'
    assert not db.invoices.rows and notice.await_count==0


def test_program_cas_conflict_does_not_save_or_issue(monkeypatch):
    db,_,_,c,notice=setup(monkeypatch)
    async def changed(name,row,update):row['version']=2
    db.before_update=changed
    assert c.post(ROOT,json=body()).status_code==409
    assert not db[drafts.COLLECTION].rows and not db.invoices.rows and notice.await_count==0


def test_current_source_change_after_editor_preflight_is_held(monkeypatch):
    db,_,_,c,notice=setup(monkeypatch);b=command(c,'draft',body())
    async def changed(row):db[tba.PROGRAMS].rows[0]['name']='Changed program name'
    db.after_insert=('registered_editor_command_receipts',changed)
    assert c.post(EDITOR+'draft',json=b).status_code==409
    assert not db[drafts.COLLECTION].rows and not db.invoices.rows and notice.await_count==0


def test_concurrent_same_editor_identity_has_one_owner(monkeypatch):
    db,_,_,c,notice=setup(monkeypatch);b=command(c,'draft',body())
    async def run():
        import httpx
        entered=asyncio.Event();release=asyncio.Event()
        async def pause(row):entered.set();await release.wait()
        db.after_insert=('registered_editor_command_receipts',pause)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=c.app),base_url='http://synthetic') as client:
            first=asyncio.create_task(client.post(EDITOR+'draft',json=b));await entered.wait()
            follower=await client.post(EDITOR+'draft',json=b)
            assert follower.status_code==200 and follower.json()['state']=='pending'
            release.set();completed=await first
            assert completed.status_code==200 and completed.json()['state']=='completed'
    asyncio.run(run());assert len(db[drafts.COLLECTION].rows)==1 and not db.invoices.rows and notice.await_count==0


def test_direct_issue_racing_an_owned_draft_keeps_invoice_absent(monkeypatch):
    db,_,_,c,notice=setup(monkeypatch)
    async def competing_issue(row):
        with pytest.raises(HTTPException) as error:await ops.issue(db,{'id':'trainer','role':'trainer','barn_id':'barn','minor_status':'adult'},body())
        assert error.value.status_code==409
    db.after_insert=(drafts.COLLECTION,competing_issue)
    assert c.post(ROOT,json=body()).status_code==200
    assert len(db[drafts.COLLECTION].rows)==1 and not db.invoices.rows and notice.await_count==0


@pytest.mark.parametrize('change',[{'service_from':'2026-11-02'},{'service_through':'2026-12-01'},{'confirmed':False},{'confirmed':'true'},{'total':1}])
def test_unreviewed_partial_period_or_client_override_has_no_draft(monkeypatch,change):
    db,_,_,c,notice=setup(monkeypatch)
    assert c.post(ROOT,json=body(**change)).status_code in {409,422}
    assert not db[drafts.COLLECTION].rows and not db.invoices.rows and notice.await_count==0
