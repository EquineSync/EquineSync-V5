"""Real export routes, synthetic scoped records; no provider/app startup."""
import copy
import json
import io
import zipfile
import xml.etree.ElementTree as ET

import pytest

from test_report_exports import ADMIN, TRAINER, _client, _db, _native_report_cursor_protocol


@pytest.fixture(autouse=True)
def no_external_audit(monkeypatch):
    events=[]
    async def record(**kwargs):events.append(kwargs)
    monkeypatch.setattr('core.audit.record',record)
    return events


def partial_invoice():
    return {'id':'invoice-partial','barn_id':'barn-1','invoice_number':'SYNTHETIC-001','owner_id':'payer-one',
            'horse_id':'horse-one','status':'open','currency':'USD','total':695,'due_date':'2026-11-01',
            'financial_ledger':{'version':'invoice-allocation-ledger-v1','currency':'USD','issued_cents':69500,
                'entries':[{'id':'one','kind':'external_payment','currency':'USD','amount_cents':10000,'evidence_reference':'SYNTHETIC'}]},
            'editor_proofs':{'private':'must-not-export'},'legacy_program_binding':{'original':{'private':'must-not-export'}},
            'internal_note':'must-not-export','stripe_checkout_session_id':None}


def own_rows(response,title='Owner invoices'):
    return next(x['rows'] for x in response.json()['sections'] if x['title']==title)


@pytest.mark.parametrize('age',['minor_13_to_17','under_13','unknown'])
@pytest.mark.parametrize('fmt',['manifest','xlsx','pdf'])
def test_minor_or_unknown_manager_never_reads_finance_export(age,fmt):
    db=_db()
    def fail_read(*a,**kw):raise AssertionError('Forbidden invoice query')
    db.invoices.find=fail_read
    result=_client(db,{**ADMIN,'minor_status':age}).post('/api/reports/families/finance/export',json={'format':fmt})
    assert result.status_code==403
    assert 'total' not in result.text and 'owner-1' not in result.text


def test_minor_keeps_operational_export_but_financial_sources_are_absent():
    db=_db()
    def fail_read(*a,**kw):raise AssertionError('Forbidden finance query')
    db.provider_invoices.find=fail_read
    client=_client(db,{**ADMIN,'minor_status':'minor_13_to_17'})
    result=client.post('/api/reports/families/provider/export',json={'format':'manifest'})
    assert result.status_code==200
    assert result.json()['skipped_sources']==['provider_invoices']
    assert all(s['title']!='Provider invoices' for s in result.json()['sections'])
    families=client.get('/api/reports/families').json()['items']
    assert next(x for x in families if x['key']=='finance')['readable'] is False
    assert next(x for x in families if x['key']=='horse')['readable'] is True


@pytest.mark.parametrize('fmt',['xlsx','pdf'])
def test_custom_financial_file_denied_but_nonfinancial_file_kept(fmt):
    db=_db();client=_client(db,{**ADMIN,'minor_status':'unknown'})
    denied=client.post('/api/reports/export/file',json={'name':'Synthetic','module_keys':['expenses'],'format':fmt})
    assert denied.status_code==403
    allowed=client.post('/api/reports/export/file',json={'name':'Synthetic','module_keys':['health-reminders'],'format':fmt})
    assert allowed.status_code==200


def test_partial_balance_export_uses_current_projection_and_excludes_internal_evidence():
    db=_db();row=partial_invoice();db.invoices.rows=[row];before=copy.deepcopy(db.invoices.rows)
    result=_client(db,ADMIN).post('/api/reports/families/finance/export',json={'format':'manifest'})
    assert result.status_code==200,result.text
    exported=own_rows(result)[0]
    assert exported['issued_service_amount_cents']==69500
    assert exported['recorded_payment_cents']==10000
    assert exported['remaining_service_amount_cents']==59500
    assert exported['projection_state']=='payable' and exported['collection_hold']==''
    assert not ({'financial_ledger','editor_proofs','legacy_program_binding','internal_note','stripe_checkout_session_id','total'}&set(exported))
    # The dispute-timing flags feed the dashboard's totals only; an export's columns stay as they were (11 Nov).
    assert not ({'in_dispute','dispute_before_due'}&set(exported))
    assert 'must-not-export' not in result.text
    assert db.invoices.rows==before


@pytest.mark.parametrize('changes',[{'amount_remaining':12,'financial_ledger':None},{'currency':'EUR'},{'settlement_status':'processing'},{'due_date':'2026-02-30'}])
def test_uncertain_balance_stays_explicitly_held_never_zero_or_original(changes):
    db=_db();db.invoices.rows=[{**partial_invoice(),**changes}]
    r=_client(db,ADMIN).post('/api/reports/families/finance/export',json={'format':'manifest'})
    row=own_rows(r)[0]
    assert row['remaining_service_amount_cents']==''
    assert row['collection_hold']
    assert 'total' not in row


def test_unallocated_linked_credit_holds_current_export():
    db=_db();db.invoices.rows=[partial_invoice(),{'id':'credit','barn_id':'barn-1','status':'credit','total':-5,'credit_for_invoice_id':'invoice-partial'}]
    r=_client(db,ADMIN).post('/api/reports/families/finance/export',json={'format':'manifest'})
    row=next(x for x in own_rows(r) if x['id']=='invoice-partial')
    assert row['remaining_service_amount_cents']=='' and row['collection_hold']


def test_foreign_archived_and_program_invoices_never_enter_facility_export():
    db=_db();base=partial_invoice();db.invoices.rows=[base,{**base,'id':'foreign','barn_id':'barn-2'},
       {**base,'id':'program','issuer_kind':'trainer_program','trainer_program_id':'different-authority'},
       {**base,'id':'archived','archived_at':'2026-01-01'}]
    client=_client(db,ADMIN)
    result=client.post('/api/reports/families/finance/export',json={'format':'manifest'})
    assert [x['id'] for x in own_rows(result)]==['invoice-partial']
    forbidden=client.post('/api/reports/families/finance/export',json={'format':'manifest','filters':{'id':'foreign','barn_id':'barn-2'}})
    assert own_rows(forbidden)==[]
    assert 'different-authority' not in result.text and 'foreign' not in result.text


def test_xlsx_rows_carry_identical_authoritative_cents_and_hold_fields():
    db=_db();db.invoices.rows=[partial_invoice()];client=_client(db,ADMIN)
    manifest=own_rows(client.post('/api/reports/families/finance/export',json={'format':'manifest'}))[0]
    file=client.post('/api/reports/families/finance/export',json={'format':'xlsx'})
    # SpreadsheetML omits blank cells; align by cell reference, not position.
    with zipfile.ZipFile(io.BytesIO(file.content)) as archive:
        root=ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
    ns={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    def cells(element):
        result={}
        for c in element:
            key=''.join(x for x in c.attrib['r'] if x.isalpha())
            t=c.find('m:is/m:t',ns);v=c.find('m:v',ns)
            result[key]=(t.text or '') if t is not None else (v.text or '') if v is not None else ''
        return result
    table=root.find('m:sheetData',ns);headers=cells(table[0]);values=cells(table[1])
    row={title:values.get(column,'') for column,title in headers.items()}
    for key in ['issued_service_amount_cents','remaining_service_amount_cents','recorded_payment_cents']:
        assert int(row[key])==manifest[key]
    assert row['projection_state']=='payable'


def test_provider_invoice_uses_own_projection_without_private_effect_metadata():
    db=_db();db.provider_invoices.rows=[{'id':'provider-one','barn_id':'barn-1','provider_user_id':'provider',
        'total':100,'currency':'USD','status':'open','settlement_status':'processing',
        'financial_effect':{'private':'must-not-export'},'editor_proofs':{'private':'must-not-export'}}]
    r=_client(db,ADMIN).post('/api/reports/families/provider/export',json={'format':'manifest'})
    row=own_rows(r,'Provider invoices')[0]
    assert row['issued_service_amount_cents']==10000 and row['remaining_service_amount_cents']=='' and row['collection_hold']
    assert 'must-not-export' not in r.text


def test_reporting_only_trainer_does_not_gain_financial_export():
    db=_db();result=_client(db,TRAINER).post('/api/reports/families/finance/export',json={'format':'manifest'})
    assert result.status_code==403


@pytest.mark.parametrize('barn_id',[None,'','   '])
def test_financial_reports_never_fall_back_to_default_facility(barn_id):
    db=_db()
    def fail_read(*args,**kwargs):raise AssertionError('No active facility: do not read finance')
    db.invoices.find=fail_read;db.expenses.find=fail_read
    client=_client(db,{**ADMIN,'barn_id':barn_id})
    assert client.post('/api/reports/families/finance/export',json={'format':'manifest'}).status_code==403
    assert client.post('/api/reports/export/file',json={'name':'Synthetic','module_keys':['expenses'],'format':'xlsx'}).status_code==403
    families=client.get('/api/reports/families').json()['items']
    assert next(x for x in families if x['key']=='finance')['readable'] is False


def test_duplicate_invoice_identity_is_held_without_exposing_evidence():
    db=_db();db.invoices.rows=[partial_invoice(),partial_invoice()]
    rows=own_rows(_client(db,ADMIN).post('/api/reports/families/finance/export',json={'format':'manifest'}))
    assert len(rows)==2
    assert all(x['remaining_service_amount_cents']=='' and 'Duplicate invoice' in x['collection_hold'] for x in rows)
    assert all('financial_ledger' not in x for x in rows)
