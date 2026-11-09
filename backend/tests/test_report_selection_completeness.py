"""Controlled export selection, native artifacts and late authority; no real DB."""
import asyncio,copy,io,json,time,zipfile,os
from pathlib import Path
from datetime import datetime,timezone
import pytest
from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient
from core import report_selection as selection,report_exports as rx,provider_reports as pr
from routes.backlog import _matches_report_filters
from routes.report_exports import build_router

class Cursor:
    def __init__(self,rows,fail_at=None):self.rows=rows;self.fail_at=fail_at;self.closed=False;self.position=0
    def sort(self,value):self.sort_spec=value;return self
    def batch_size(self,value):self.batch=value;return self
    def max_time_ms(self,value):self.server_ms=value;return self
    def __aiter__(self):return self
    async def __anext__(self):
        if self.position==self.fail_at:raise RuntimeError('controlled read loss')
        if self.position>=len(self.rows):raise StopAsyncIteration
        value=self.rows[self.position];self.position+=1;return copy.deepcopy(value)
    async def close(self):self.closed=True
class Collection:
    def __init__(self,rows,fail_at=None):self.rows=rows;self.fail_at=fail_at
    def find(self,*args):self.cursor=Cursor(self.rows,self.fail_at);return self.cursor

def select(rows,predicate=lambda r:True,project=lambda r:r):
    coll=Collection(rows)
    result=asyncio.run(selection.select_records(coll,{},'name',predicate,project,until=selection.deadline()))
    assert coll.cursor.closed and coll.cursor.sort_spec==[('name',-1),('_id',-1)]
    assert coll.cursor.batch==256 and coll.cursor.server_ms==15000
    return result

def test_old_only_match_after_2000_nonmatches_and_excluded_rows_do_not_consume_cap():
    rows=[{'id':str(i),'category':'new'} for i in range(2000)]+[{'id':'old','category':'old','_id':'INTERNAL'}]
    selected,covered=select(rows,lambda r:_matches_report_filters(r,{'category':'old'}))
    assert selected==[{'id':'old','category':'old'}] and covered['exhaustive'] and covered['returned_rows']==1
    selected,covered=select([{'id':str(i),'allowed':False} for i in range(2001)]+[{'id':'permitted','allowed':True}],project=lambda batch:[r for r in batch if r['allowed']])
    assert [r['id'] for r in selected]==['permitted'] and covered['exhaustive']

@pytest.mark.parametrize('count,exhausted,state',[(0,True,'complete_for_selection'),(1999,True,'complete_for_selection'),(2000,True,'complete_for_selection'),(2001,False,'partial_due_to_source_cap'),(2300,False,'partial_due_to_source_cap')])
def test_cap_requires_exhaustion_or_2001st_authorized_match(count,exhausted,state):
    rows=[{'id':str(i)} for i in range(count)]
    selected,covered=select(rows)
    assert len(selected)==min(count,2000) and covered['state']==state and covered['exhaustive'] is exhausted
    assert covered['matching_rows']==(count if exhausted else 'at_least_2001')

@pytest.mark.parametrize('expected',[None,False,0,'0','None','ALPHA',[0],['0'],[False],['Alpha']])
def test_exact_legacy_raw_predicate_not_flattened_coercion(expected):
    rows=[{'id':'none','value':None,'data':{'value':'Alpha'}},{'id':'false','value':False},{'id':'zero','value':0},{'id':'string','value':'0'},{'id':'fallback','data':{'value':'Alpha'}},{'id':'missing'}]
    oracle=[r['id'] for r in rows if _matches_report_filters(r,{'value':expected})]
    actual,covered=select(rows,lambda r:_matches_report_filters(r,{'value':expected}))
    assert [r['id'] for r in actual]==oracle and covered['exhaustive']

def test_mixed_and_missing_sort_values_and_duplicate_application_ids_keep_cursor_stream():
    rows=[{'id':'same','name':None},{'id':'same','name':False},{'name':3},{'id':'same','name':'3'},{'id':'last'}]
    actual,covered=select(rows)
    assert actual==rows and covered['returned_rows']==5
    # This proves delegated cursor ordering and no application-ID dedup/keyset;
    # actual Mongo mixed-type ordering remains a separately admitted integration check.

@pytest.mark.parametrize('mode',['read','scan','deadline'])
def test_incomplete_reads_never_claim_complete(mode,monkeypatch):
    coll=Collection([{'id':str(i)} for i in range(5)],fail_at=2 if mode=='read' else None)
    if mode=='scan':monkeypatch.setattr(selection,'SCAN_LIMIT',2)
    until=time.monotonic()-1 if mode=='deadline' else selection.deadline()
    with pytest.raises(HTTPException) as error:asyncio.run(selection.select_records(coll,{},'id',lambda r:True,lambda r:r,until=until))
    assert error.value.status_code==409 and coll.cursor.closed


def context(partial=False,filters=None):
    return selection.context(filters or {'category':'hay'},[selection.source_context('inventory','Inventory',selection.coverage(2001 if partial else 1,not partial))],[],started_at='2026-01-01T00:00:00+00:00',completed_at='2026-01-01T00:00:01+00:00',generated_at='2026-01-01T00:00:02+00:00')

def test_unknown_nested_filter_values_are_not_reflected_but_predicate_still_applies():
    filters={'category':'hay','password':'FORBIDDEN','detail':{'secret':'FORBIDDEN'}}
    ctx=context(filters=filters)
    assert ctx['criteria']['visible']=={'category':'hay'} and ctx['criteria']['withheld_filter_count']==2
    assert 'FORBIDDEN' not in json.dumps(ctx)
    assert _matches_report_filters({'category':'hay','password':'different','detail':filters['detail']},filters) is False


def test_native_context_is_shared_business_count_separate_and_nested_secrets_absent_everywhere():
    import pymupdf
    ctx=context(True,{'category':'hay','token':'FORBIDDEN'})
    sheet=rx.sheet_from_records('Inventory',[{'id':'one','name':'=HYPERLINK("synthetic")','zero':0,'false':False,'missing':None,'nested':{'allowed':0,'api_key':'FORBIDDEN'},'values':[{'ok':False,'password':'FORBIDDEN'}],'_id':'FORBIDDEN'}])
    manifest=rx.manifest('Synthetic',[sheet],family='inventory',context=ctx)
    assert manifest['context']==ctx and manifest['row_count']==1 and len(manifest['sections'])==1
    content=rx.write_xlsx([sheet],title='Synthetic',context=ctx)
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        parts=[archive.read(name) for name in archive.namelist()]
        whole=b'\n'.join(parts)
        assert b'FORBIDDEN' not in whole and b'<f>' not in whole
        assert b'partial_due_to_source_cap' in whole and b'at_least_2001' in whole
        assert b'Report context' in whole and b'Subtotal of exported rows' in whole
        assert b'<v>0</v>' in whole and b'no' in whole and b'=HYPERLINK' in whole
    long_sheet=rx.Sheet('Rows',['id'],[[str(i)] for i in range(150)])
    pdf=rx.write_pdf('Synthetic',[sheet,long_sheet],context=ctx)
    with pymupdf.open(stream=pdf,filetype='pdf') as document:
        text='\n'.join(page.get_text() for page in document)
        assert 'partial_due_to_source_cap' in text and 'Subtotal of exported rows' in text and 'Read window UTC' in text
        assert all('Coverage:' in page.get_text() for page in document)
        all_parts=text+json.dumps(document.metadata)+''.join(document.xref_object(n) for n in range(1,document.xref_length()))
        assert 'FORBIDDEN' not in all_parts and not any(list(page.annots() or []) for page in document)
        evidence=os.environ.get('REPORT_NATIVE_EVIDENCE_DIR')
        if evidence:
            folder=Path(evidence);folder.mkdir(mode=0o700,exist_ok=False)
            (folder/'Synthetic_Export.xlsx').write_bytes(content)
            (folder/'Synthetic_Export.pdf').write_bytes(pdf)
            (folder/'Synthetic_Export.manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
            for index,page in enumerate(document):page.get_pixmap(matrix=pymupdf.Matrix(1,1)).save(str(folder/f'Page_{index+1}.png'))

@pytest.fixture
def routed(monkeypatch):
    from test_provider_kyc_eligibility import _DB,_Cursor
    from report_cursor_fixture import install
    install(monkeypatch,_Cursor)
    db=_DB();db.barns.rows.append({'id':'barn-1','status':'active','name':'Synthetic'})
    db.inventory.rows.append({'id':'i','barn_id':'barn-1','name':'Hay'})
    current={'id':'manager','role':'barn_manager','barn_id':'barn-1','minor_status':'adult'};seen=[];audits=[]
    async def getter(creds=None,request=None):
        seen.append((creds,request));return dict(current)
    async def record(**kw):audits.append(kw)
    monkeypatch.setattr('core.audit.record',record)
    app=FastAPI();app.include_router(build_router(db=db,get_current_user=getter),prefix='/api')
    return TestClient(app,raise_server_exceptions=False),current,seen,audits

@pytest.mark.parametrize('stage',['render','audit','facility'])
def test_late_current_authority_change_releases_no_content_or_old_count(routed,monkeypatch,stage):
    client,current,seen,audits=routed
    if stage=='render':
        original=rx.write_xlsx
        def render(*a,**kw):
            result=original(*a,**kw);current['role']='horse_owner';return result
        monkeypatch.setattr(rx,'write_xlsx',render)
    elif stage=='audit':
        async def audit(**kw):audits.append(kw);current['role']='horse_owner'
        monkeypatch.setattr('core.audit.record',audit)
    else:
        from core import tenancy
        def factory(db,getter):
            async def gate(user):raise HTTPException(403,'Facility unavailable')
            return gate
        monkeypatch.setattr(tenancy,'make_require_active_facility',factory)
    response=client.post('/api/reports/families/inventory/export',json={'format':'xlsx'},headers={'Authorization':'Bearer synthetic-control'})
    assert response.status_code==403 and 'x-equinesync-row-count' not in response.headers and not response.content.startswith(b'PK')
    assert any(item[0] is not None for item in seen)
    if stage!='audit':assert audits==[]


def test_native_failure_has_no_generated_success_audit(routed,monkeypatch):
    client,current,seen,audits=routed
    def fail(*args,**kwargs):raise ValueError('controlled generator failure')
    monkeypatch.setattr(rx,'write_xlsx',fail)
    assert client.post('/api/reports/families/inventory/export',json={'format':'xlsx'}).status_code==500
    assert audits==[]


def test_nested_provider_boundary_is_withheld_without_changing_actual_lexical_filter():
    context_row=selection.source_context('care','Care',selection.coverage(0,True),date_field='date',filters={'start_date':{'token':'FORBIDDEN'}})
    assert 'FORBIDDEN' not in json.dumps(context_row)
    assert context_row['date_basis']['start_date']=='Boundary description withheld'
    assert pr._in_range('2026-01-01',str({'token':'FORBIDDEN'}),None) is False


def test_manifest_serialization_failure_has_no_generated_success(routed,monkeypatch):
    client,current,seen,audits=routed
    monkeypatch.setattr(rx,'manifest',lambda *a,**kw:{'invalid':object()})  # a non-finite number now reads as null (core/response_numbers)
    assert client.post('/api/reports/families/inventory/export',json={'format':'manifest'}).status_code==500
    assert audits==[]



def test_internal_mongo_key_remains_unavailable_to_legacy_filter_predicate():
    rows=[{'id':'one','_id':'INTERNAL'}]
    result,_=select(rows,lambda raw:_matches_report_filters(raw,{'_id':'INTERNAL'}))
    assert result==[]
    result,_=select(rows,lambda raw:_matches_report_filters(raw,{'_id':None}))
    assert result==[{'id':'one'}]



def test_matching_stream_stops_at_the_2001st_authorized_match():
    coll=Collection([{'id':str(i)} for i in range(2500)])
    rows,covered=asyncio.run(selection.select_records(coll,{},'id',lambda r:True,lambda r:r,until=selection.deadline()))
    assert len(rows)==2000 and covered['state']=='partial_due_to_source_cap'
    assert coll.cursor.position==2001 and coll.cursor.closed


@pytest.mark.parametrize('filters',[{}, {'start_date':'2026-01-01','end_date':'2026-12-31'}])
@pytest.mark.parametrize('source,date_field',[
    ('provider_invoices','created_at'),('provider_visit_notes','visit_date'),
    ('vet_records','date'),('farrier_history','date'),('horses',None),
    ('horse_provider_assignments','last_service_date'),
])
def test_provider_source_context_keeps_identity_with_and_without_date_boundaries(source,date_field,filters):
    expected=selection.coverage(1,True)
    result=selection.source_context(source,'Synthetic source',expected,date_field=date_field,filters=filters)
    assert result['source_key']==source
    assert result['coverage']==expected and result['date_basis']['field']==date_field
    if date_field:
        assert result['date_basis']['start_date']==filters.get('start_date','')
        assert result['date_basis']['end_date']==filters.get('end_date','')
    else:assert set(result['date_basis'])=={'field','rule'}
