"""Provided service dates are not issue dates, billing cadence or charge authority."""
import asyncio
from datetime import date, timedelta
from copy import deepcopy
from unittest.mock import AsyncMock
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from routes.billing import InvoiceIn, LineItem, _compute_invoice
from tests.test_trainer_billing_authority import scenario
from tests.test_invoice_aging_issuance import setup

LEGACY_BODY = {'request_id':'legacy-service-0001','owner_id':'payer','items':[{'description':'Board','quantity':1,'unit_amount':25}],
               'status':'draft','issue_date':'2026-10-16','due_date':'2026-11-02'}
# Evaluated from the exact InvoiceIn/LineItem AST at e88eee37, before these fields.
LEGACY_HASH = '085eaf28cfd4ba74664a2d5b384f1abb64d1ae5f1e765d915a8b94e06b5dbaaf'
LEGACY_LINE_CASES = [
    ({}, LEGACY_HASH),
    ({'service_from':'2026-09-01'}, '48ab0513fc6af38e88c03df3fe92dba74d19e20b704cb9c47a99b32fad407166'),
    ({'service_from':None}, 'efc126ac526ba9d77f3678b5797034490fdcc3370e93a687adc27afc9ec469df'),
    ({'service_from':'','service_through':''}, '419979872bcf649cd083fd3559de24da62b2d0b71f54b44336b1b4e334d718c2'),
    ({'service_from':'2026-09-01','service_through':'2026-09-30'}, '7bd7ccbc005fdb24654bdf0f302830bffa6bc98c72984962d9f70761a6103e0a'),
]



@pytest.mark.parametrize('fields', [
    {'service_through':'2026-10-01'}, {'service_from':'2026-02-30'},
    {'service_from':'20261001'}, {'service_from':'2026-10-03','service_through':'2026-10-01'},
])
def test_invalid_provided_dates_are_rejected_at_invoice_and_line_boundary(fields):
    with pytest.raises(ValidationError): InvoiceIn(**LEGACY_BODY, **fields)
    with pytest.raises(ValidationError): LineItem(description='Board',amount=25,**fields)


def test_default_and_line_override_preserve_exact_separate_dates_without_amount_change():
    body=InvoiceIn(**{**LEGACY_BODY,'service_from':'2026-09-01','service_through':'2026-09-30','items':[
        {'description':'Board','quantity':1,'unit_amount':600},
        {'description':'Single service','quantity':1,'unit_amount':25,'service_from':'2026-10-01'}]})
    items,*money=_compute_invoice(body)
    assert [(r['service_from'],r['service_through'])for r in items]==[('2026-09-01','2026-09-30'),('2026-10-01','2026-10-01')]
    assert money[-1]==625 and body.issue_date=='2026-10-16' and body.due_date=='2026-11-02'


def test_unknown_coverage_and_legacy_request_fingerprint_are_preserved():
    from core import invoice_service_periods as periods
    from core.invoice_create_receipts import _hash
    body=InvoiceIn(**LEGACY_BODY)
    canonical=periods.canonical_request(body);canonical.pop('attachment_refs');canonical.pop('aging_basis_version')
    assert _hash(canonical)==LEGACY_HASH
    items,*_=_compute_invoice(body)
    assert not any('service_from'in line or 'service_through'in line for line in items)
    assert periods.public_periods({'period_key':'2026-10','issue_date':'2026-10-16','items':items})=={
        'status':'unknown','lines':[{'index':0,'status':'unknown'}]}


def test_canonical_request_distinguishes_supplied_tax_token_and_line_service_null():
    from core.invoice_service_periods import canonical_request

    omitted = canonical_request(InvoiceIn(**LEGACY_BODY))
    explicit_null = canonical_request(InvoiceIn(**LEGACY_BODY, tax_review_version=None, service_from=None))
    assert explicit_null == omitted
    assert "service_from" not in omitted and "service_from" not in omitted["items"][0]
    line = {**LEGACY_BODY["items"][0], "service_from": None}
    line_null = canonical_request(InvoiceIn(**{**LEGACY_BODY, "items": [line]}))
    assert line_null == {**omitted, "items": [{**omitted["items"][0], "service_from": None}]}
    token = "b" * 64
    supplied = canonical_request(InvoiceIn(**LEGACY_BODY, tax_review_version=token))
    assert {**omitted, "tax_review_version": token} == supplied


@pytest.mark.parametrize("supplied", [False, True], ids=["omitted-and-null", "supplied-token"])
def test_creation_route_fingerprints_explicit_tax_token_without_rekeying_legacy_drafts(monkeypatch, supplied):
    from core.invoice_create_receipts import _hash

    async def run(c, db, actors, holder):
        await setup(db, actors, holder, monkeypatch)
        token = "b" * 64
        request = {**LEGACY_BODY, **({"tax_review_version": token} if supplied else {})}
        created = await c.post("/api/invoices", json=request)
        assert created.status_code == 200, created.text
        if supplied:
            canonical = InvoiceIn(**request).model_dump(
                mode="json", exclude={"request_id", "attachment_refs", "aging_basis_version", "service_from", "service_through"},
            )
            for line in canonical["items"]:
                del line["service_from"], line["service_through"]
            expected_hash = _hash(canonical)
            assert expected_hash != LEGACY_HASH
            replay = request
            changed = {**request, "tax_review_version": "c" * 64}
        else:
            expected_hash = LEGACY_HASH
            replay = {**request, "tax_review_version": None, "service_from": None}
            changed = {**request, "items": [{**request["items"][0], "service_from": None}]}
        receipt = await db.invoice_create_receipts.find_one({"request_id": request["request_id"]})
        invoice = await db.invoices.find_one({"id": created.json()["id"]})
        assert (receipt["payload_hash"], invoice["create_request_hash"]) == (expected_hash, expected_hash)
        retried = await c.post("/api/invoices", json=replay)
        assert retried.status_code == 200 and retried.json() == created.json(), retried.text
        conflict = await c.post("/api/invoices", json=changed)
        assert conflict.status_code == 409, conflict.text
        assert await db.invoices.count_documents({}) == await db.invoice_create_receipts.count_documents({}) == 1
        assert await db.invoice_create_receipts.find_one({"_id": receipt["_id"]}) == receipt
        assert await db.invoices.find_one({"_id": invoice["_id"]}) == invoice

    asyncio.run(scenario(run, monkeypatch, review_aging=False))


def test_raw_incomplete_service_dates_can_be_recovered_without_becoming_valid_invoice_data():
    from core.input_recovery import validate_payload
    raw={'form':{'service_from':'2026-10-','service_through':'2026-01-01'},'lines':[
        {'id':'line','description':'Board','quantity':'1','unit_amount':'25','service_through':'unfinished'}]}
    before=deepcopy(raw);validate_payload('invoice_composer',raw);assert raw==before
    with pytest.raises(ValidationError):InvoiceIn(**LEGACY_BODY,**raw['form'])


def test_save_replay_read_and_redated_send_keep_service_dates_immutable(monkeypatch):
    async def run(c,db,actors,holder):
        await setup(db,actors,holder,monkeypatch)
        request={**LEGACY_BODY,'request_id':'service-save-0001','service_from':'2026-09-01','service_through':'2026-09-30'}
        response=await c.post('/api/invoices',json=request);assert response.status_code==200,response.text
        saved=response.json();assert saved['service_from']=='2026-09-01'
        assert saved['items'][0]['service_through']=='2026-09-30'
        assert (await c.post('/api/invoices',json=request)).json()==saved
        assert (await c.post('/api/invoices',json={**request,'service_from':'2026-09-02'})).status_code==409
        basis=(await c.get('/api/billing/aging-basis')).json()
        sent=await c.post('/api/invoices/'+saved['id']+'/send',json={'request_id':'service-send-0001','issue_date':'2026-10-17','aging_basis_version':basis['basis_version']})
        assert sent.status_code==200,sent.text
        issued=await db.invoices.find_one({'id':saved['id']})
        assert issued['issue_date']=='2026-10-17' and issued['due_date']=='2026-11-02'
        assert issued['service_from']=='2026-09-01' and issued['items'][0]['service_through']=='2026-09-30'
        listed=(await c.get('/api/invoices')).json()[0];assert listed['items']==saved['items']
        holder['actor']={**actors['payer'],'role':'horse_owner'}
        mine=await c.get('/api/billing/my-invoices');assert mine.status_code==200,mine.text
        assert mine.json()[0]['service_from']=='2026-09-01'
        assert await db.invoices.count_documents({})==1
    asyncio.run(scenario(run,monkeypatch,review_aging=False))


@pytest.mark.parametrize('fields,expected_hash', LEGACY_LINE_CASES)
def test_a_saved_prechange_creation_receipt_is_replayed_without_duplicate(monkeypatch,fields,expected_hash):
    async def run(c,db,actors,holder):
        from core.invoice_create_receipts import _identity
        await setup(db,actors,holder,monkeypatch)
        request={**LEGACY_BODY,'items':[{**LEGACY_BODY['items'][0],**fields}]}
        key,identity=_identity(actors['facility'],LEGACY_BODY['request_id'])
        await db.invoice_create_receipts.insert_one({'_id':key,**identity,'payload_hash':expected_hash,'state':'complete','invoice_id':'legacy-invoice'})
        await db.invoices.insert_one({'_id':key,'id':'legacy-invoice','barn_id':'barn','created_by_user_id':'facility','create_request_hash':expected_hash,
            'owner_id':'payer','status':'draft','items':[{'description':'Board','amount':25,**fields}],'total':25,'issue_date':'2026-10-16','due_date':'2026-11-02'})
        replay=await c.post('/api/invoices',json=request)
        assert replay.status_code==200 and replay.json()['id']=='legacy-invoice',replay.text
        assert 'service_from'not in replay.json() and await db.invoices.count_documents({})==1
        assert replay.json()['items'][0]=={'description':'Board','amount':25,**fields}
    asyncio.run(scenario(run,monkeypatch,review_aging=False))


async def responsibility(db, actors, *, key='assignment', payer='payer', start=None, end=None):
    today=date.today()
    row={'id':key,'barn_id':'barn','issuer_kind':'facility','issuer_id':'barn','payer_user_id':payer,
        'rider_id':'rider','status':'active','version':1,'accepted_version':1,'actions':['read_assigned','pay_assigned'],
        'source_reference':'source-'+key,'effective_from':start or(today-timedelta(days=10)).isoformat(),
        'effective_through':end or(today+timedelta(days=10)).isoformat()}
    await db.billing_responsibilities.insert_one(row);return row


def test_full_actual_service_range_drives_designated_payer_validation_not_issue_date(monkeypatch):
    async def run(c,db,actors,holder):
        await setup(db,actors,holder,monkeypatch);await responsibility(db,actors)
        today=date.today();body={**LEGACY_BODY,'request_id':'period-payer-0001','payer_assignment_id':'assignment','payer_assignment_version':1,
            'rider_id':'rider','billing_agreement_id':'source-assignment','issue_date':(today+timedelta(days=60)).isoformat(),
            'service_from':today.isoformat(),'service_through':(today+timedelta(days=11)).isoformat()}
        refused=await c.post('/api/invoices',json=body);assert refused.status_code==409,refused.text
        assert await db.invoices.count_documents({})==await db.invoice_create_receipts.count_documents({})==0
        body['service_through']=(today+timedelta(days=5)).isoformat()
        accepted=await c.post('/api/invoices',json=body);assert accepted.status_code==200,accepted.text
        # An explicit line outside the range cannot hide behind the header.
        body={**body,'request_id':'period-payer-0002','items':[{'description':'Other date','amount':25,'service_from':(today-timedelta(days=11)).isoformat()}]}
        rejected=await c.post('/api/invoices',json=body);assert rejected.status_code==409,rejected.text
        assert await db.invoices.count_documents({})==1
    asyncio.run(scenario(run,monkeypatch,review_aging=False))


def test_prospective_payer_change_cannot_move_pre_effective_service_hidden_by_later_issue(monkeypatch):
    async def run(c,db,actors,holder):
        from core import billing_payer_changes as changes
        await setup(db,actors,holder,monkeypatch)
        source=await responsibility(db,actors);target=await responsibility(db,actors,key='replacement',payer='guardian')
        today=date.today();row={'id':'service-change','barn_id':'barn','status':'draft','rider_id':'rider',**changes.binding(source),
            'issue_date':(today+timedelta(days=5)).isoformat(),'items':[{'description':'Covered work','amount':25,'service_from':(today-timedelta(days=1)).isoformat(),'service_through':today.isoformat()}]}
        await db.invoices.insert_one(row)
        with pytest.raises(HTTPException)as err:await changes.snapshot(db,actors['facility'],{'kind':'draft_invoice','id':row['id']},source,target,today.isoformat())
        assert err.value.status_code==409
        assert (await db.invoices.find_one({'id':row['id']}))['owner_id']=='payer'
    asyncio.run(scenario(run,monkeypatch,review_aging=False))


def test_materializer_preserves_explicit_line_dates_without_inventing_coverage_from_month(monkeypatch):
    async def run(c,db,actors,holder):
        await setup(db,actors,holder,monkeypatch)
        monkeypatch.setattr('routes.recurring_charges.notify_owner_barn_invoice',AsyncMock(return_value={'state':'not_requested'}))
        body={'owner_id':'payer','description':'Monthly statement','start_date':'2026-01-01','day_of_month':1,'due_days':14,'cadence':'monthly',
            'items':[{'description':'Actual service','quantity':1,'unit_amount':25,'service_from':'2026-10-15'},
                     {'description':'Unspecified coverage','quantity':1,'unit_amount':25}]}
        made=await c.post('/api/recurring-charges',json=body);assert made.status_code==200,made.text
        run=await c.post('/api/admin/recurring-charges/run',json={'period':'2026-11'});assert run.status_code==200,run.text
        saved=await db.invoices.find_one({'source':'recurring'});assert saved
        assert saved['period_key']=='2026-11' and saved['items'][0]['service_from']=='2026-10-15'
        assert saved['items'][0]['service_through']=='2026-10-15' and 'service_from'not in saved['items'][1]
        assert 'service_from'not in saved
        await c.post('/api/admin/recurring-charges/run',json={'period':'2026-11'})
        assert await db.invoices.count_documents({})==1
    asyncio.run(scenario(run,monkeypatch,review_aging=False))


def test_service_source_changed_during_send_is_not_issued_or_notified(monkeypatch):
    async def run(c,db,actors,holder):
        await setup(db,actors,holder,monkeypatch)
        body={**LEGACY_BODY,'request_id':'period-cas-create','service_from':'2026-09-01'}
        saved=(await c.post('/api/invoices',json=body)).json()
        basis=(await c.get('/api/billing/aging-basis')).json()['basis_version']
        reached,release=asyncio.Event(),asyncio.Event()
        collection_type=type(db.invoices);original=collection_type.update_one
        async def gate(collection,query,update,*args,**kwargs):
            if collection.name=='invoices' and update.get('$set',{}).get('sent_at'):
                reached.set();await release.wait()
            return await original(collection,query,update,*args,**kwargs)
        monkeypatch.setattr(collection_type,'update_one',gate)
        task=asyncio.create_task(c.post('/api/invoices/'+saved['id']+'/send',json={'request_id':'period-cas-send','aging_basis_version':basis}))
        await asyncio.wait_for(reached.wait(),5)
        await db.invoices.update_one({'id':saved['id']},{'$set':{'items.0.service_from':'2026-08-01'}})
        release.set();response=await task
        assert response.status_code==409,response.text
        actual=await db.invoices.find_one({'id':saved['id']})
        assert actual['status']=='draft' and not actual['sent_at']
        assert await db.notifications.count_documents({})==0
        from routes.billing import notify_owner_barn_invoice
        notify_owner_barn_invoice.assert_not_awaited()
        # The rejected exact command remains a rejection; no retry side effect.
        assert (await c.post('/api/invoices/'+saved['id']+'/send',json={'request_id':'period-cas-send','aging_basis_version':basis})).status_code==409
    asyncio.run(scenario(run,monkeypatch,review_aging=False))


@pytest.mark.parametrize('legacy_period', [{'service_from':'invalid'}, {'service_from':'2026-10-01','service_through':False}])
def test_invalid_recorded_draft_period_cannot_send_but_issued_read_authority_is_unchanged(monkeypatch,legacy_period):
    async def run(c,db,actors,holder):
        from core import billing_responsibility as br
        await setup(db,actors,holder,monkeypatch);assignment=await responsibility(db,actors)
        body={**LEGACY_BODY,'request_id':'invalid-legacy-service'}
        saved=(await c.post('/api/invoices',json=body)).json()
        await db.invoices.update_one({'id':saved['id']},{'$set':{'items.0.'+key:value for key,value in legacy_period.items()}})
        basis=(await c.get('/api/billing/aging-basis')).json()['basis_version']
        refused=await c.post('/api/invoices/'+saved['id']+'/send',json={'request_id':'invalid-service-send','aging_basis_version':basis})
        assert refused.status_code==422,refused.text
        assert await db.invoice_send_attempts.count_documents({})==0
        from core.billing_payer_changes import binding
        historical={'status':'open','barn_id':'barn','rider_id':'rider',**binding(assignment),
                    'items':[{'service_from':'invalid'}]}
        # Reading/paying uses current existing assignment checks, not a newly
        # inferred issue/service period or a new malformed-history payment hold.
        result=await br.resolve_assignment(db,actors['payer'],historical,action='read_assigned')
        assert result['id']==assignment['id']
    asyncio.run(scenario(run,monkeypatch,review_aging=False))


def test_report_and_manual_export_preserve_calendar_metadata_without_private_line_details():
    import json
    from tests.test_backlog_financial_boundary import call,invoice
    raw=invoice(issue_date='2026-10-16',service_from='2026-09-01',service_through='2026-09-30',period_key='2026-11',
        items=[{'description':'PRIVATE_LINE_DESCRIPTION','amount':600,'private':'PRIVATE_LINE_DATA'},
               {'description':'PRIVATE_OVERRIDE','amount':95,'service_from':'2026-10-01','service_through':'2026-10-01'}])
    response,_=call('/integrations/quickbooks/export',method='POST',body={},rows={'invoices':[raw,invoice('foreign',barn_id='elsewhere')]})
    assert response.status_code==200,response.text
    data=response.json();assert data['row_count']==1
    row=data['rows'][0]
    assert row['transaction_date']=='2026-10-16' and row['billing_period']=='2026-11'
    assert (row['service_from'],row['service_through'])==('2026-09-01','2026-09-30')
    assert json.loads(row['service_periods'])=={'status':'known','lines':[
        {'index':0,'status':'known','service_from':'2026-09-01','service_through':'2026-09-30'},
        {'index':1,'status':'known','service_from':'2026-10-01','service_through':'2026-10-01'}]}
    assert all(key in data['columns']for key in ['service_from','service_through','billing_period','service_periods'])
    assert row['amount']=='695.00' and row['remaining_service_amount_cents']==59500
    assert 'PRIVATE_'not in response.text and 'elsewhere'not in response.text


def test_unknown_lines_keep_legacy_effective_date_fallback_without_relabelling_it_service():
    from core import invoice_service_periods as periods
    invoice={'items':[{'service_from':'2026-09-01','service_through':'2026-09-30'},{}]}
    assert periods.authority_dates(invoice,'2026-10-16')==['2026-09-01','2026-09-30','2026-10-16']
    assert periods.public_periods(invoice)['status']=='partial'
    assert periods.public_periods({'items':[{'service_from':'PRIVATE_BAD'}]})=={'status':'invalid','lines':[]}


def test_recurring_update_validates_dates_and_old_malformed_period_is_held_before_materialization(monkeypatch):
    async def run(c,db,actors,holder):
        await setup(db,actors,holder,monkeypatch)
        monkeypatch.setattr('routes.recurring_charges.notify_owner_barn_invoice',AsyncMock(return_value={'state':'not_requested'}))
        body={'owner_id':'payer','description':'Monthly statement','start_date':'2026-01-01','day_of_month':1,'due_days':14,
              'items':[{'description':'Service','amount':25}]}
        made=await c.post('/api/recurring-charges',json=body);assert made.status_code==200,made.text
        key=made.json()['id']
        invalid=await c.patch('/api/recurring-charges/'+key,json={'items':[{'description':'Service','amount':25,'service_through':'2026-10-01'}]})
        assert invalid.status_code==422,invalid.text
        revised=await c.patch('/api/recurring-charges/'+key,json={'items':[{'description':'Service','amount':25,'service_from':'2026-09-30'}]})
        assert revised.status_code==200,revised.text
        assert revised.json()['items'][0]['service_through']=='2026-09-30'
        await db.recurring_charges.update_one({'id':key},{'$set':{'items.0.service_through':'2026-09-01'}})
        run=await c.post('/api/admin/recurring-charges/run',json={'period':'2026-11'});assert run.status_code==200,run.text
        assert run.json()['generated_count']==0 and 'service_dates_need_review'in str(run.json())
        assert await db.invoices.count_documents({})==0
        row=await db.recurring_charges.find_one({'id':key})
        assert not row.get('payer_period_locks') and not row.get('last_run_period')
        from routes.recurring_charges import notify_owner_barn_invoice
        notify_owner_barn_invoice.assert_not_awaited()
    asyncio.run(scenario(run,monkeypatch,review_aging=False))


def test_catalogue_linked_invalid_legacy_period_is_held_without_aborting_other_charges(monkeypatch):
    async def run(c,db,actors,holder):
        await setup(db,actors,holder,monkeypatch)
        monkeypatch.setattr('routes.recurring_charges.notify_owner_barn_invoice',AsyncMock(return_value={'state':'not_requested'}))
        catalog=await c.post('/api/invoices/quick-items',json={'description':'Synthetic service','unit_amount':25,'category':'service'})
        assert catalog.status_code==200,catalog.text
        line={'description':'Synthetic service','quantity':1,'unit_amount':25,'catalog_item_id':catalog.json()['id'],'service_from':'2026-10-01'}
        body={'owner_id':'payer','description':'Monthly statement','start_date':'2026-01-01','day_of_month':1,'items':[line]}
        first=await c.post('/api/recurring-charges',json=body);assert first.status_code==200,first.text
        second=await c.post('/api/recurring-charges',json=body);assert second.status_code==200,second.text
        invalid,valid=first.json()['id'],second.json()['id']
        await db.recurring_charges.update_one({'id':invalid},{'$set':{'items.0.service_through':'2026-09-01'}})
        # An application exception must not prevent the independent valid
        # charge from materializing; the invalid charge never claims a period.
        response=await c.post('/api/admin/recurring-charges/run',json={'period':'2026-11'})
        assert response.status_code==200,response.text
        assert response.json()['generated_count']==1 and 'service_dates_need_review'in str(response.json())
        assert await db.invoices.count_documents({})==1
        invoice=await db.invoices.find_one({'recurring_charge_id':valid})
        assert invoice['items'][0]['service_from']==invoice['items'][0]['service_through']=='2026-10-01'
        bad=await db.recurring_charges.find_one({'id':invalid})
        assert not bad.get('payer_period_locks') and not bad.get('last_run_period')
        from routes.recurring_charges import notify_owner_barn_invoice
        assert notify_owner_barn_invoice.await_count==1
    asyncio.run(scenario(run,monkeypatch,review_aging=False))


@pytest.mark.parametrize('end',[False,0,[],{}])
def test_falsey_non_date_legacy_end_never_becomes_a_single_day(end):
    from core import invoice_service_periods as periods
    with pytest.raises(ValueError):
        periods.period({'service_from':'2026-10-01','service_through':end})
