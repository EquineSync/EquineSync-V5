"""Cross-feature checks on the exact combined candidate; isolated synthetic DB and in-process routes."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from core import financial_journal as journal, invoice_aging
from core.editor_commands import COLLECTION
from tests.test_invoice_aging_issuance import setup
from tests.test_financial_allocation_and_disclosure import invoice
from tests.test_manual_payment_editor_rejection import command, ENDPOINT
from tests.test_trainer_billing_authority import scenario

async def issued(c, db, actors, holder, monkeypatch):
    await setup(db, actors, holder, monkeypatch)
    await db.invoices.insert_one(invoice(status='draft', total=695, issue_date='2026-10-16', due_date='2026-10-17'))
    basis=(await c.get('/api/billing/aging-basis')).json()
    request={'request_id':'combined-issue-once','aging_basis_version':basis['basis_version']}
    sent=await c.post('/api/invoices/invoice/send',json=request)
    assert sent.status_code==200,sent.text
    row=await db.invoices.find_one({'id':'invoice'})
    return deepcopy(row['aging_basis']),request,sent.json()

def test_issued_timezone_survives_manual_payment_and_both_receipt_replays(monkeypatch):
    async def run(c,db,actors,holder):
        frozen,send_request,sent=await issued(c,db,actors,holder,monkeypatch)
        await db.barns.update_one({'id':'barn'},{'$set':{'timezone':'Asia/Tokyo'}})
        payment=await command(c,'combined-payment-one',amount_cents=10000)
        result=await c.post(ENDPOINT,json=payment)
        assert result.status_code==200 and result.json()['state']=='completed'
        after=await db.invoices.find_one({'id':'invoice'})
        assert after['aging_basis']==frozen and len(after['financial_ledger']['entries'])==1
        assert journal.position(after)['remaining_service_cents']==59500
        assert (await c.post(ENDPOINT,json=payment)).json()==result.json()
        assert (await c.post('/api/invoices/invoice/send',json=send_request)).json()==sent
        assert await db.invoices.find_one({'id':'invoice'})==after
        assert await db.invoice_send_attempts.count_documents({})==1
        assert await db.invoice_financial_commands.count_documents({})==1
        listed=(await c.get('/api/invoices')).json()[0]
        assert listed['aging_projection']['issuer_timezone']=='America/Chicago'
        assert listed['aging_projection']['basis']=='issuance_snapshot'
    asyncio.run(scenario(run,monkeypatch,review_aging=False))

def test_losing_payment_preserves_timezone_and_requires_new_source_review(monkeypatch):
    async def run(c,db,actors,holder):
        frozen,_,_=await issued(c,db,actors,holder,monkeypatch)
        first=await command(c,'combined-race-one',amount_cents=10000)
        second=deepcopy(first);second['request_id']='combined-race-two'
        original=journal.commands.claim;both=asyncio.Event();arrived=0
        async def synchronized(*args,**kwargs):
            nonlocal arrived
            arrived+=1
            if arrived==2:both.set()
            await asyncio.wait_for(both.wait(),5)
            return await original(*args,**kwargs)
        monkeypatch.setattr(journal.commands,'claim',synchronized)
        replies=await asyncio.gather(c.post(ENDPOINT,json=first),c.post(ENDPOINT,json=second))
        assert [r.status_code for r in replies]==[200,200]
        assert sorted(r.json()['state'] for r in replies)==['completed','rejected']
        loser=second if replies[0].json()['state']=='completed' else first
        row=await db.invoices.find_one({'id':'invoice'})
        assert row['aging_basis']==frozen and len(row['financial_ledger']['entries'])==1
        rejection=(await c.get(ENDPOINT+'/'+loser['request_id'])).json()
        assert rejection['rejection_code']=='invoice_claim_not_acquired' and rejection['requires_source_review'] is True
        assert (await c.post(ENDPOINT,json=loser)).json()==rejection
        assert await db.invoices.find_one({'id':'invoice'})==row
        stale=deepcopy(loser);stale['request_id']='combined-stale-new-request';stale['data']['payload']['evidence_reference']='a-different-payment'
        assert (await c.post(ENDPOINT,json=stale)).json()['detail']['code']=='editor_command_rejected'
        assert await db[COLLECTION].count_documents({'request_id':stale['request_id']})==0
        monkeypatch.setattr(journal.commands,'claim',original)
        refreshed=await command(c,'combined-fresh-review',amount_cents=5000,evidence_reference='a-different-payment')
        assert refreshed['base_version']!=first['base_version']
        assert (await c.post(ENDPOINT,json=refreshed)).json()['state']=='completed'
        saved=await db.invoices.find_one({'id':'invoice'})
        assert saved['aging_basis']==frozen and len(saved['financial_ledger']['entries'])==2
        assert journal.position(saved)['remaining_service_cents']==54500
    asyncio.run(scenario(run,monkeypatch,review_aging=False))

def test_aging_day_changes_do_not_mutate_raw_invoice_or_financial_editor_version(monkeypatch):
    async def run(c,db,actors,holder):
        await issued(c,db,actors,holder,monkeypatch)
        params={'subject_id':'invoice','record_id':'invoice'}
        raw=await db.invoices.find_one({'id':'invoice'})
        version=(await c.get('/api/editor-sources/financial_reconciliation',params=params)).json()['source_version']
        class Clock(datetime):
            instant=datetime(2026,10,18,0,30,tzinfo=timezone.utc)
            @classmethod
            def now(cls,tz=None):return cls.instant if tz is None else cls.instant.astimezone(tz)
        monkeypatch.setattr(invoice_aging,'datetime',Clock)
        first=(await c.get('/api/invoices')).json()[0]
        Clock.instant=datetime(2026,10,18,6,30,tzinfo=timezone.utc)
        second=(await c.get('/api/invoices')).json()[0]
        assert first['aging_projection']['state']=='due'
        assert second['aging_projection']['state']=='past_due'
        assert first['financial_projection']==second['financial_projection']
        assert await db.invoices.find_one({'id':'invoice'})==raw
        assert (await c.get('/api/editor-sources/financial_reconciliation',params=params)).json()['source_version']==version
    asyncio.run(scenario(run,monkeypatch,review_aging=False))
