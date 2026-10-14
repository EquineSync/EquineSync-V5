"""Exact legacy refund receipt recovery; no provider POST is replayed."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from fastapi import HTTPException
from core import invoice_financial_commands as commands, legacy_processor_refunds as refunds
from tests.test_trainer_billing_authority import scenario


def test_known_pending_refund_retrieved_once_and_atomic_ledger_recovers_cleanup(monkeypatch):
    async def run(client,db,actors,holder):
        row={'id':'legacy-invoice','barn_id':actors['facility']['barn_id'],'status':'paid','total':100,
             'currency':'USD','stripe_payment_intent_id':'pi_legacy','platform_fee_status':'collected'}
        await db.invoices.insert_one(deepcopy(row))
        claim=await commands.claim(db,row,actor_id=actors['facility']['id'],kind='processor_refund',details={
            'amount_cents':4000,'payment_intent':'pi_legacy','charge':None,'reason':'Reviewed refund',
            'initial_refunded_cents':0,'charged_cents':10000,'platform_fee_cents':500,
            'platform_fee_refunded_cents':0,'destination_account':'acct_exact'})
        await db[commands.COLLECTION].update_one({'_id':claim['id']},{'$set':{'provider_refund_id':'re_legacy'}})
        retrieve=Mock(return_value={'id':'re_legacy','status':'pending','amount':4000,'currency':'usd','payment_intent':'pi_legacy'})
        # The client deliberately has no create method: recovery may only look up the saved ID.
        provider=lambda:SimpleNamespace(v1=SimpleNamespace(refunds=SimpleNamespace(retrieve=retrieve)))
        current=await db.invoices.find_one({'id':row['id']})
        with pytest.raises(HTTPException):await refunds.reconcile(db,current,client=provider)
        assert not (await db.invoices.find_one({'id':row['id']})).get('refunds')
        retrieve.return_value['status']='succeeded'
        real_finish=commands.finish
        async def crash_after_domain(*args,**kwargs):raise RuntimeError('simulated cleanup interruption')
        monkeypatch.setattr(commands,'finish',crash_after_domain)
        with pytest.raises(RuntimeError):await refunds.reconcile(db,current,client=provider)
        saved=await db.invoices.find_one({'id':row['id']})
        assert saved['refunded_amount']==40 and len(saved['refunds'])==1 and saved['financial_command']
        assert saved['platform_fee_refunded_cents']==200
        monkeypatch.setattr(commands,'finish',real_finish)
        assert (await refunds.reconcile(db,saved,client=provider))['state']=='completed'
        final=await db.invoices.find_one({'id':row['id']})
        assert final['refunded_amount']==40 and len(final['refunds'])==1 and final['financial_command'] is None
        assert retrieve.call_args.args==('re_legacy',)
    asyncio.run(scenario(run,monkeypatch))


def test_wrong_legacy_refund_receipt_keeps_claim_without_changing_history(monkeypatch):
    async def run(client,db,actors,holder):
        row={'id':'legacy-wrong','barn_id':actors['facility']['barn_id'],'status':'paid','total':100,'currency':'USD'}
        await db.invoices.insert_one(deepcopy(row))
        claim=await commands.claim(db,row,actor_id=actors['facility']['id'],kind='processor_refund',details={
            'amount_cents':4000,'payment_intent':'pi_exact','initial_refunded_cents':0,'charged_cents':10000})
        await db[commands.COLLECTION].update_one({'_id':claim['id']},{'$set':{'provider_refund_id':'re_exact'}})
        retrieve=Mock(return_value={'id':'re_exact','status':'succeeded','amount':4000,'currency':'usd','payment_intent':'pi_other'})
        provider=lambda:SimpleNamespace(v1=SimpleNamespace(refunds=SimpleNamespace(retrieve=retrieve)))
        current=await db.invoices.find_one({'id':row['id']})
        with pytest.raises(HTTPException):await refunds.reconcile(db,current,client=provider)
        saved=await db.invoices.find_one({'id':row['id']})
        assert saved['status']=='paid' and saved['financial_command'] and not saved.get('refunds')
    asyncio.run(scenario(run,monkeypatch))
