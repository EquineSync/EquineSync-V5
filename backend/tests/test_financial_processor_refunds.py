import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest
from fastapi import HTTPException
from core import financial_journal as journal, financial_processor_refunds as refunds
from tests.test_financial_allocation_and_disclosure import invoice
from tests.test_trainer_billing_authority import scenario


def paid():
    row=invoice(status='paid',settlement_status='settled')
    row['financial_ledger']={'version':journal.VERSION,'currency':'USD','issued_cents':10000,'entries':[{'id':'p1','kind':'processor_payment','amount_cents':10000,'currency':'USD','evidence_reference':'pi_exact','charged_cents':10500,'destination_account':'acct_barn','payment_basis':'verified_processor_terminal_event'}]}
    return row


def body(**changes):
    return {'request_id':'refund-one','payment_entry_id':'p1','amount_cents':5250,'reason':'Reviewed requested partial refund','confirmed':True,**changes}


def provider(status='succeeded'):
    create=Mock(return_value={'id':'re_exact','status':status,'currency':'usd','payment_intent':'pi_exact','amount':5250})
    retrieve=Mock(return_value={'id':'re_exact','status':'succeeded','currency':'usd','payment_intent':'pi_exact','amount':5250})
    return lambda:SimpleNamespace(v1=SimpleNamespace(refunds=SimpleNamespace(create=create,retrieve=retrieve))),create,retrieve


def test_proportional_refund_exact_and_pending_retrieval_never_creates_twice(monkeypatch):
    async def run(c,db,actors,holder):
        row=paid();await db.invoices.insert_one(deepcopy(row))
        client,create,retrieve=provider('pending')
        with pytest.raises(HTTPException):await refunds.refund(db,actors['facility'],row,body(),authorize=AsyncMock(),client=client)
        pending=await db.invoices.find_one({'id':'invoice'},{'_id':0})
        assert pending['financial_command'] and len(pending['financial_ledger']['entries'])==1
        await refunds.reconcile(db,actors['facility'],pending,'refund-one',client=client)
        saved=await db.invoices.find_one({'id':'invoice'},{'_id':0})
        assert not saved['financial_command']
        assert create.call_count==retrieve.call_count==1
        assert create.call_args.kwargs['params']['reverse_transfer'] and create.call_args.kwargs['params']['refund_application_fee']
        entry=saved['financial_ledger']['entries'][-1]
        assert entry['amount_cents']==5000 and entry['charged_refund_cents']==5250 and entry['fee_refund_cents']==250
        assert journal.position(saved)['remaining_service_cents']==0
        assert refunds.quote(saved,'p1',5250)['service_refund_cents']==5000
        with pytest.raises(HTTPException):refunds.quote(saved,'p1',5251)
    asyncio.run(scenario(run,monkeypatch))


def test_refund_race_and_mismatching_provider_result_stay_held(monkeypatch):
    async def run(c,db,actors,holder):
        row=paid();await db.invoices.insert_one(deepcopy(row))
        client,create,_=provider();create.return_value['amount']=1
        results=await asyncio.gather(*[refunds.refund(db,actors['facility'],row,body(),authorize=AsyncMock(),client=client) for _ in range(2)],return_exceptions=True)
        assert all(isinstance(result,HTTPException) for result in results) and create.call_count==1
        saved=await db.invoices.find_one({'id':'invoice'})
        assert saved['financial_command'] and len(saved['financial_ledger']['entries'])==1
    asyncio.run(scenario(run,monkeypatch))
