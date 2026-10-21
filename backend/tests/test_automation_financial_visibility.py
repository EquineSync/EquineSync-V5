"""Mounted automation surfaces cannot turn financial authority into generic AI access."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
import httpx
import pytest
from fastapi import FastAPI
import test_backlog_financial_boundary as fixture
from routes.backlog import build_router
from routes.report_exports import build_router as export_router

MISSING = object()
def field(row, key):
    value = row
    for part in key.split('.'):
        if not isinstance(value, dict) or part not in value:return MISSING
        value = value[part]
    return value

def matches(row, query):
    import re
    for key, expected in query.items():
        if key == '$and':
            if not all(matches(row, q) for q in expected):return False
            continue
        if key == '$or':
            if not any(matches(row, q) for q in expected):return False
            continue
        if key == '$jsonSchema':
            if set(row) - set(expected['properties']):return False
            data=row.get('data')
            schema=expected['properties']['data']
            if not isinstance(data,dict) or set(schema['required']) - set(data):return False
            if set(data) - set(schema['properties']):return False
            for name,value in data.items():
                spec=schema['properties'][name]
                if 'enum' in spec and value not in spec['enum']:return False
                if spec.get('bsonType')=='string' and not isinstance(value,str):return False
                if isinstance(spec.get('bsonType'),list) and value is not None and not isinstance(value,(str,int,float,bool)):return False
            continue
        value=field(row,key)
        if isinstance(expected,dict):
            if not any(str(k).startswith('$') for k in expected):
                if value != expected:return False
                continue
            for op,wanted in expected.items():
                if op=='$in' and value not in wanted and not (value is MISSING and None in wanted):return False
                if op=='$nin' and value in wanted:return False
                if op=='$ne' and value==wanted:return False
                if op=='$exists' and (value is not MISSING)!=wanted:return False
                if op=='$not' and value is not MISSING and re.search(wanted['$regex'],str(value)):return False
                if op=='$eq' and value!=wanted:return False
        elif value!=expected and not (value is MISSING and expected is None):return False
    return True

class Collection(fixture.Collection):
    async def index_information(self):return {'id':{'unique':True,'key':[('id',1)]}}
    async def create_index(self,*a,**kw):return 'id'
    async def insert_one(self,row):
        await super().insert_one(row);self.db.rows.setdefault(self.name,[]).append(deepcopy(row))
    async def update_one(self,q,update,**kwargs):
        target=next((r for r in self.db.rows.get(self.name,[]) if matches(r,q)),None)
        if target is not None:
            target.update(deepcopy(update.get('$set',{})));self.db.writes.append((self.name,deepcopy(update)))
        return SimpleNamespace(matched_count=int(target is not None))
class DB(fixture.DB):
    def __getitem__(self,n):return Collection(self,n)
    def __getattr__(self,n):return Collection(self,n)

@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setattr(fixture,'matches',matches)
    async def audit(**kwargs):pass
    monkeypatch.setattr('core.audit.record',audit)

def suggestion(identity='billing', kind='billing_recommendation', **extra):
    return {'id':identity,'barn_id':'barn-a','data':{'suggestion_type':kind,'subject':'FINANCIAL_PRIVATE' if kind=='billing_recommendation' else 'Operational care','summary':'7 overdue invoices' if kind=='billing_recommendation' else 'Feed task needs review','status':'draft'},**extra}

def call(path,*,role='barn_manager',age='adult',rows=None,method='GET',body=None,forbid_finance=False,barn='barn-a'):
    db=DB(rows,forbid_finance)
    async def user():return {'id':'actor','barn_id':barn,'role':role,'minor_status':age}
    count=iter(range(10000));app=FastAPI();app.include_router(build_router(db=db,get_current_user=user,new_id=lambda:f'new-{next(count)}'),prefix='/api');app.include_router(export_router(db=db,get_current_user=user),prefix='/api')
    async def req():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://isolated') as c:return await c.request(method,'/api'+path,json=body)
    return asyncio.run(req()),db

@pytest.mark.parametrize('age',['under_13','minor_13_to_17','unknown'])
def test_minor_generator_keeps_operational_suggestions_without_financial_queries(age):
    r,db=call('/automation/generate-drafts',age=age,method='POST',forbid_finance=True)
    assert r.status_code==200
    assert len(r.json()['records'])==4
    assert all(x['data']['suggestion_type']!='billing_recommendation' for x in r.json()['records'])
    assert not {'invoices','payment_profiles'} & set(db.reads)

@pytest.mark.parametrize('role,age',[('trainer','adult'),('barn_manager','minor_13_to_17'),('barn_owner','unknown')])
def test_saved_billing_suggestion_is_absent_from_list_and_count(role,age):
    rows={'automation_suggestions':[suggestion(),suggestion('care','care_summary'),suggestion('foreign','care_summary',barn_id='barn-b')]}
    r,_=call('/feature-modules/ai-automation',role=role,age=age,rows=rows)
    assert r.status_code==200 and [x['id'] for x in r.json()['records']]==['care']
    r,_=call('/feature-modules',role=role,age=age,rows=rows)
    assert next(x for x in r.json() if x['key']=='ai-automation')['record_count']==1

@pytest.mark.parametrize('path',['/reports/export','/reports/export/file'])
def test_custom_export_cannot_reveal_saved_financial_suggestions(path):
    r,_=call(path,role='trainer',method='POST',body={'name':'Synthetic','module_keys':['ai-automation'],'format':'pdf'},rows={'automation_suggestions':[suggestion(),suggestion('care','care_summary')]})
    assert r.status_code==200
    assert b'FINANCIAL_PRIVATE' not in r.content
    if path.endswith('/file'):assert r.headers['x-equinesync-row-count']=='1'
    else:assert r.json()['row_count']==1

@pytest.mark.parametrize('method,path',[('POST','/feature-modules/ai-automation/records'),('PATCH','/feature-modules/ai-automation/records/billing'),('DELETE','/feature-modules/ai-automation/records/billing')])
def test_minor_cannot_create_reclassify_or_archive_financial_suggestion(method,path):
    r,db=call(path,age='minor_13_to_17',method=method,body={'data':suggestion()['data']} if method!='DELETE' else None,rows={'automation_suggestions':[suggestion()]})
    assert r.status_code in {403,404};assert not db.writes

@pytest.mark.parametrize('data',[
 {'subject':'Unknown','summary':'Missing type'},
 {'suggestion_type':'billing_recommendation','subject':'Secret','summary':'Finance'},
 {'suggestion_type':'care_summary','subject':'Care','summary':{'invoice_total':999}},
 {'suggestion_type':'care_summary','subject':'Care','summary':'Safe','invoice':{'total':999}},
 {'suggestion_type':'care_summary','subject':'Care','summary':'Safe','generated_key':'today:billing_recommendation'},
])
def test_minor_cannot_smuggle_unknown_or_embedded_financial_shape(data):
    r,db=call('/feature-modules/ai-automation/records',age='minor_13_to_17',method='POST',body={'data':data})
    assert r.status_code==403 and not db.writes

@pytest.mark.parametrize('age',['adult','minor_13_to_17'])
def test_permitted_operational_authoring_remains_available(age):
    r,db=call('/feature-modules/ai-automation/records',age=age,method='POST',body={'data':suggestion('care','care_summary')['data']})
    assert r.status_code==200;assert r.json()['data']['suggestion_type']=='care_summary'
    assert r.json().get('financial_context') is not True

def test_existing_financial_cannot_be_relabelled_into_operational_visibility():
    original=suggestion()
    r,db=call('/feature-modules/ai-automation/records/billing',method='PATCH',body={'data':{'suggestion_type':'care_summary'}},rows={'automation_suggestions':[original]})
    assert r.status_code==200 and r.json()['financial_context'] is True
    r,_=call('/feature-modules/ai-automation',role='trainer',rows={'automation_suggestions':db.rows['automation_suggestions']})
    assert r.status_code==200 and r.json()['records']==[]

def test_minor_cannot_upgrade_operational_record_to_financial_or_embed_data():
    for data in ({'suggestion_type':'billing_recommendation'},{'invoice_total':999}):
        r,db=call('/feature-modules/ai-automation/records/care',age='minor_13_to_17',method='PATCH',body={'data':data},rows={'automation_suggestions':[suggestion('care','care_summary')]})
        assert r.status_code==403 and not db.writes

def test_unknown_legacy_shapes_and_changed_type_markers_do_not_leak_counts_or_rows():
    unknown=suggestion('unknown','care_summary');unknown['data']['invoice_detail']={'total':999}
    relabelled=suggestion('relabelled','care_summary',financial_context=True)
    generated=suggestion('generated','care_summary');generated['data']['generated_key']='today:billing_recommendation'
    rows={'automation_suggestions':[unknown,relabelled,generated,suggestion('safe','care_summary')]}
    r,_=call('/feature-modules',role='trainer',rows=rows)
    assert next(x for x in r.json() if x['key']=='ai-automation')['record_count']==1
    r,_=call('/feature-modules/ai-automation',role='trainer',rows=rows)
    assert [x['id'] for x in r.json()['records']]==['safe']

def test_authorized_adult_generator_finance_scope_and_saved_classification():
    rows={'invoices':[{'id':'own','barn_id':'barn-a','status':'overdue'}, {'id':'other','barn_id':'barn-b','status':'overdue'}, {'id':'program','barn_id':'barn-a','status':'overdue','trainer_program_id':'p'}, {'id':'old','barn_id':'barn-a','status':'overdue','archived_at':'yesterday'}]}
    r,db=call('/automation/generate-drafts',method='POST',rows=rows)
    assert r.status_code==200
    billing=[x for x in r.json()['records'] if x['data']['suggestion_type']=='billing_recommendation']
    assert len(billing)==1 and billing[0]['financial_context'] is True
    assert '1 overdue invoice(s)' in billing[0]['data']['summary']
    assert len(r.json()['records'])==5

@pytest.mark.parametrize('hidden_shape',['flag','unknown_field'])
def test_minor_generated_key_collision_does_not_change_operational_results(hidden_shape):
    from datetime import datetime,timezone
    old=suggestion('hidden','care_summary',financial_context=True)
    old['data']['generated_key']=datetime.now(timezone.utc).date().isoformat()+':care_summary'
    if hidden_shape=='unknown_field':
        old.pop('financial_context');old['data']['invoice_total']=999
    r,db=call('/automation/generate-drafts',method='POST',age='minor_13_to_17',rows={'automation_suggestions':[old]},forbid_finance=True)
    assert r.status_code==200 and r.json()['skipped']==0
    assert 'hidden' not in r.text and r.json()['created']==4
    assert db.rows['automation_suggestions'][0]==old
    r,_=call('/automation/generate-drafts',method='POST',age='minor_13_to_17',rows=db.rows,forbid_finance=True)
    assert r.status_code==200 and r.json()['created']==0 and r.json()['skipped']==4

def test_minor_audit_cannot_release_financial_snapshot_or_prior_mixed_export_count():
    rows={'backlog_audit_events':[
      {'id':'financial','barn_id':'barn-a','module_key':'ai-automation','after':suggestion()},
      {'id':'relabelled','barn_id':'barn-a','module_key':'ai-automation','before':suggestion(),'after':suggestion('care','care_summary')},
      {'id':'export','barn_id':'barn-a','action':'report_export_requested','metadata':{'module_keys':['ai-automation'],'row_count':99}},
      {'id':'safe','barn_id':'barn-a','module_key':'ai-automation','after':suggestion('care','care_summary')},
    ]}
    r,_=call('/audit/backlog',age='minor_13_to_17',rows=rows)
    assert r.status_code==200 and [x['id'] for x in r.json()]==['safe']

def test_financial_reader_retains_exact_permitted_saved_rows_and_audit():
    rows={'automation_suggestions':[suggestion(),suggestion('care','care_summary')], 'backlog_audit_events':[{'id':'financial','barn_id':'barn-a','module_key':'ai-automation','after':suggestion()}]}
    r,_=call('/feature-modules/ai-automation',rows=rows)
    assert {x['id'] for x in r.json()['records']}=={'billing','care'}
    r,_=call('/audit/backlog',rows=rows);assert len(r.json())==1

def test_no_automation_recovery_adapter_is_added_or_admitted():
    from core import input_recovery,recovery_workspace
    from fastapi import HTTPException
    assert 'quick_add_ai_automation' not in input_recovery.QUICK_MODULE_ADAPTERS
    with pytest.raises(HTTPException) as e:
        asyncio.run(recovery_workspace.authorize(DB(),{'id':'actor','role':'barn_manager','minor_status':'adult','barn_id':'barn-a'}, {'adapter':'workspace_module','subject_id':'ai-automation','source_version':recovery_workspace.SOURCE_VERSION}))
    assert e.value.status_code==422


@pytest.mark.parametrize('path,method,body',[
    ('/feature-modules/ai-automation','GET',None),
    ('/reports/export','POST',{'name':'Synthetic','module_keys':['ai-automation'],'format':'pdf'}),
    ('/reports/export/file','POST',{'name':'Synthetic','module_keys':['ai-automation'],'format':'pdf'}),
])
def test_hidden_unknown_shapes_do_not_consume_visible_list_or_export_slots(path,method,body):
    hidden=[]
    for i in range(1100):
        row=suggestion(f'hidden-{i}','care_summary');row['data']['invoice_total']=999;hidden.append(row)
    r,_=call(path,role='trainer',method=method,body=body,rows={'automation_suggestions':hidden+[suggestion('safe','care_summary')]})
    assert r.status_code==200
    assert b'hidden-' not in r.content
    if path.endswith('/file'):assert r.headers['x-equinesync-row-count']=='1'
    elif path=='/reports/export':assert r.json()['row_count']==1
    else:assert [x['id'] for x in r.json()['records']]==['safe']


def test_malformed_legacy_export_metadata_is_withheld_not_released_or_crashed():
    rows={'backlog_audit_events':[{'id':'invalid','barn_id':'barn-a','metadata':{'module_keys':[{'source':'finance'}]}}]}
    r,_=call('/audit/backlog',age='minor_13_to_17',rows=rows)
    assert r.status_code==200 and r.json()==[]

@pytest.mark.parametrize('method',['PATCH','DELETE'])
@pytest.mark.parametrize('classification',[True,'unknown'])
def test_financial_classification_added_during_write_holds_stale_operational_actor(monkeypatch,method,classification):
    original_update=Collection.update_one
    async def concurrent(self,q,update,**kwargs):
        if self.name=='automation_suggestions':self.db.rows[self.name][0]['financial_context']=classification
        return await original_update(self,q,update,**kwargs)
    monkeypatch.setattr(Collection,'update_one',concurrent)
    r,db=call('/feature-modules/ai-automation/records/care',age='minor_13_to_17',method=method,
        body={'data':{'summary':'Edited operational note'}} if method=='PATCH' else None,
        rows={'automation_suggestions':[suggestion('care','care_summary')]})
    assert r.status_code==409 and not db.writes
    assert db.rows['automation_suggestions'][0]['data']['summary']=='Feed task needs review'


def test_update_reread_does_not_release_concurrent_financial_content(monkeypatch):
    original_update=Collection.update_one
    async def concurrent(self,q,update,**kwargs):
        result=await original_update(self,q,update,**kwargs)
        if self.name=='automation_suggestions':
            self.db.rows[self.name][0]['financial_context']=True
            self.db.rows[self.name][0]['data']=suggestion()['data']
        return result
    monkeypatch.setattr(Collection,'update_one',concurrent)
    r,_=call('/feature-modules/ai-automation/records/care',age='minor_13_to_17',method='PATCH',body={'data':{'summary':'Edited'}},
        rows={'automation_suggestions':[suggestion('care','care_summary')]})
    assert r.status_code==409 and 'FINANCIAL_PRIVATE' not in r.text


def test_actual_mongo_safe_shape_query_preserves_exact_scope_and_count():
    import os,uuid
    from urllib.parse import urlparse
    from pymongo import MongoClient
    from core import automation_visibility as access
    uri=os.getenv('AUTOMATION_VISIBILITY_TEST_MONGO_URL')
    if not uri:pytest.skip('Explicit isolated loopback Mongo URL required for BSON predicate proof')
    assert urlparse(uri).hostname in {'127.0.0.1','localhost'}
    client=MongoClient(uri,serverSelectionTimeoutMS=2000)
    name='es_item2_automation_predicate_'+uuid.uuid4().hex
    db=client[name]
    try:
        client.admin.command('ping')
        safe=suggestion('safe','care_summary');safe['data']['generated_key']='today:care_summary'
        unknown=suggestion('unknown','care_summary');unknown['data']['invoice_total']=999
        nested=suggestion('nested','care_summary');nested['data']['source']={'invoice':'private'}
        missing=suggestion('missing','care_summary');missing['data'].pop('suggestion_type')
        rows=[suggestion(),unknown,nested,missing,suggestion('marked','care_summary',financial_context=True),suggestion('foreign','care_summary',barn_id='barn-b'),safe]
        db.automation_suggestions.insert_many(deepcopy(rows))
        base={'barn_id':'barn-a','archived_at':{'$exists':False}}
        minor={'role':'barn_manager','minor_status':'minor_13_to_17','barn_id':'barn-a'}
        adult={'role':'barn_manager','minor_status':'adult','barn_id':'barn-a'}
        q=access.query(minor,base)
        assert db.automation_suggestions.count_documents(q)==1
        assert [r['id'] for r in db.automation_suggestions.find(q).limit(1)]==['safe']
        assert db.automation_suggestions.count_documents(access.query(adult,base))==6
        assert db.automation_suggestions.find_one(access.query(minor,{**base,'data.generated_key':'other-key'})) is None
        assert db.automation_suggestions.find_one(access.query(minor,{**base,'data.generated_key':'today:care_summary'}))['id']=='safe'
        assert access.project(minor,[r for r in rows if r['barn_id']=='barn-a'])==[safe]
    finally:
        client.drop_database(name);client.close()


@pytest.mark.parametrize('extra',[{'invoice':{'total':999}},{'financial_context':'unknown'}])
def test_unclassified_top_level_saved_payload_is_hidden_before_counts(extra):
    row=suggestion('unknown','care_summary',**extra)
    r,_=call('/feature-modules',role='trainer',rows={'automation_suggestions':[row]})
    assert next(x for x in r.json() if x['key']=='ai-automation')['record_count']==0
    r,_=call('/feature-modules/ai-automation',role='trainer',rows={'automation_suggestions':[row]})
    assert r.status_code==200 and r.json()['records']==[]


def test_non_scalar_suggestion_type_is_refused_before_write():
    data=suggestion('care','care_summary')['data'];data['suggestion_type']={'invoice':'private'}
    r,db=call('/feature-modules/ai-automation/records',age='minor_13_to_17',method='POST',body={'data':data})
    assert r.status_code==403 and not db.writes


@pytest.fixture(autouse=True)
def _native_report_cursor_protocol(monkeypatch):
    from report_cursor_fixture import install
    install(monkeypatch, fixture.Cursor)
