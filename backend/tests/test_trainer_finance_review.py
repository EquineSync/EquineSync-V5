import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock
from fastapi import HTTPException
import pytest
from core import trainer_billing_authority as tba, financial_journal as journal, financial_processor_refunds as refunds
from tests.test_trainer_billing_authority import scenario, accepted
from tests.test_trainer_invoice_operations import invoice_body
from tests.test_financial_processor_refunds import paid, body, provider


def test_invoice_receipt_releases_only_its_program_lock_after_notification_failure(monkeypatch):
    async def run(c,db,actors,holder):
        binding=await accepted(c,actors,holder)
        notify=AsyncMock(side_effect=RuntimeError('lost notification response'))
        monkeypatch.setattr('routes.billing.notify_owner_billing',notify)
        context={'subject_id':binding['program_id'],'record_id':None,'source_version':'everyday-editor:v1'}
        version=(await c.get('/api/editor-sources/trainer_financial_operations',params={'subject_id':binding['program_id']})).json()['source_version']
        command={'request_id':'issue-notice-fault','base_version':version,'context':context,'data':{'payload':invoice_body(binding)}}
        with pytest.raises(RuntimeError):await c.post('/api/editor-commands/trainer_financial_operations/issue',json=command)
        assert await db.invoices.count_documents({})==1
        assert (await db[tba.PROGRAMS].find_one({'id':binding['program_id']}))['authority_command']['request_id']=='issue-notice-fault'
        receipt=await c.get('/api/editor-commands/trainer_financial_operations/issue/issue-notice-fault')
        assert receipt.status_code==200 and receipt.json()['state']=='completed',receipt.text
        assert not (await db[tba.PROGRAMS].find_one({'id':binding['program_id']}))['authority_command']
        assert notify.await_count==1
        # Reconciliation cannot clear a different, subsequent command.
        other={'id':'other','actor_id':'trainer','request_id':'other-request','editor_adapter':'trainer_financial_operations','editor_action':'issue'}
        await db[tba.PROGRAMS].update_one({'id':binding['program_id']},{'$set':{'authority_command':other}})
        assert (await c.get('/api/editor-commands/trainer_financial_operations/issue/issue-notice-fault')).json()['state']=='completed'
        assert (await db[tba.PROGRAMS].find_one({'id':binding['program_id']}))['authority_command']==other
        await db[tba.PROGRAMS].update_one({'id':binding['program_id']},{'$set':{'authority_command':None}})
        monkeypatch.setattr('routes.billing.notify_owner_billing',AsyncMock(return_value={'inbox':True,'email':{'status':'disabled'}}))
        assert (await c.post('/api/billing/trainer-invoices',json=invoice_body(binding,request_id='next-month',service_from='2026-11-01',service_through='2026-11-30',due_date='2026-11-15'))).status_code==200
    asyncio.run(scenario(run,monkeypatch))


def test_revoked_terms_schedule_can_be_disabled_but_not_reactivated(monkeypatch):
    async def run(c,db,actors,holder):
        binding=await accepted(c,actors,holder)
        payload={'request_id':'schedule-review','program_id':binding['program_id'],'agreement_id':binding['agreement_id'],'agreement_version':1,'starts_on':'2026-10-01','due_day':15,'enabled':True,'expected_revision':None,'confirmed':True}
        assert (await c.post('/api/billing/trainer-invoice-schedules',json=payload)).status_code==200
        assert (await c.post('/api/billing/trainer-bindings/agreements/'+binding['agreement_id']+'/revoke',json={'revision':2,'reason':'End agreement','confirmed':True})).status_code==200
        disabled=await c.post('/api/billing/trainer-invoice-schedules',json={**payload,'enabled':False,'expected_revision':1})
        assert disabled.status_code==200 and disabled.json()['status']=='disabled',disabled.text
        assert (await c.post('/api/billing/trainer-invoice-schedules',json={**payload,'expected_revision':2})).status_code==409
        assert not (await db.trainer_invoice_schedules.find_one({}))['enabled']
    asyncio.run(scenario(run,monkeypatch))


@pytest.mark.parametrize('operation',['allocation','refund'])
def test_program_financial_effect_serializes_revocation_at_commit(monkeypatch,operation):
    async def run(c,db,actors,holder):
        binding=await accepted(c,actors,holder)
        grant=await c.post('/api/billing/trainer-bindings/programs/'+binding['program_id']+'/grants',json={'grantee_user_id':'groom','actions':['read_issuer','approve_adjustment','approve_refund'],'effective_from':'2020-01-01','source_reference':'Reviewed delegated authority','confirmed':True})
        assert grant.status_code==200,grant.text
        row=paid();row.update(issuer_kind='trainer_program',trainer_program_id=binding['program_id'],trainer_agreement_id=binding['agreement_id'],trainer_agreement_version=1)
        if operation=='allocation':row['status']='open';row['financial_ledger']['entries']=[]
        await db.invoices.insert_one(deepcopy(row))
        checks=[]
        async def authorize(current):
            await tba.require_action(db,actors['groom'],binding['program_id'],'approve_refund' if operation=='refund' else 'approve_adjustment')
            denied=await c.post('/api/billing/trainer-bindings/grants/'+grant.json()['id']+'/revoke',json={'revision':1,'reason':'Concurrent authority end','confirmed':True})
            checks.append(denied.status_code)
        if operation=='refund':
            client,create,_=provider();await refunds.refund(db,actors['groom'],row,body(),authorize=authorize,client=client);assert create.call_count==1
        else:await journal.record(db,actors['groom'],row,{'request_id':'credit-approved','kind':'credit','amount_cents':100,'reason':'Reviewed allowance','evidence_reference':'source-123','confirmed':True},authorize=authorize)
        assert checks==[409,409]
        assert (await c.post('/api/billing/trainer-bindings/grants/'+grant.json()['id']+'/revoke',json={'revision':1,'reason':'End after commit','confirmed':True})).status_code==200
        with pytest.raises(HTTPException):await tba.require_action(db,actors['groom'],binding['program_id'],'approve_adjustment')
    asyncio.run(scenario(run,monkeypatch))


def test_invoice_requires_exact_pricing_disclosure_accepted_with_the_version(monkeypatch):
    async def run(c,db,actors,holder):
        binding=await accepted(c,actors,holder)
        agreement=await db[tba.AGREEMENTS].find_one({'id':binding['agreement_id']})
        version=agreement['versions'][0]
        assert version['pricing_disclosure']['quote']['buyer_price_cents']==32100
        assert version['accepted_pricing_disclosure_hash']==version['pricing_disclosure']['hash']
        await db[tba.AGREEMENTS].update_one({'id':binding['agreement_id']},{'$unset':{'versions.0.accepted_pricing_disclosure_hash':''}})
        response=await c.post('/api/billing/trainer-invoices',json=invoice_body(binding))
        assert response.status_code==409 and await db.invoices.count_documents({})==0
        assert 'fee-inclusive' in response.text
    asyncio.run(scenario(run,monkeypatch))
