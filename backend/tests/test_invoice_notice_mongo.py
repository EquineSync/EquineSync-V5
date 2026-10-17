"""Fresh per-test loopback Mongo namespaces; actual registered routes and uniqueness.
Synthetic auth dependency and mail boundary only; no normal-user/provider claim.
"""
import asyncio
import pytest
from copy import deepcopy
from motor.motor_asyncio import AsyncIOMotorCollection
import routes.billing as billing
from tests.test_trainer_billing_authority import scenario


async def prepare(c,db,actors,holder,monkeypatch):
    await db.users.update_one({'id':'payer'},{'$set':{'role':'horse_owner'}})
    actors['payer']['role']='horse_owner';holder['actor']=actors['facility']
    calls=[]
    async def resolve(*a,**k):return {'deliveries':[{'user_id':'payer','address':'synthetic@example.invalid'}],'held':[]}
    async def email(*a,**k):calls.append('email');return {'status':'sent','id':'synthetic-provider-1','dev':False}
    monkeypatch.setattr(billing,'resolve_delivery_recipients',resolve);monkeypatch.setattr(billing,'mailer_send',email)
    result=await c.post('/api/invoices',json={'request_id':'new-notice-command','owner_id':'payer','items':[{'description':'Synthetic board','amount':25}],
        'status':'draft','issue_date':'2026-10-16','due_date':'2026-11-02'})
    assert result.status_code==200,result.text
    return result.json(),calls


def test_simultaneous_same_send_and_inbox_repair_have_one_effect(monkeypatch):
    async def run(c,db,actors,holder):
        invoice,calls=await prepare(c,db,actors,holder,monkeypatch)
        original=AsyncIOMotorCollection.insert_one; fail={'inbox':True}
        async def insert(self,doc,*a,**k):
            if self.full_name==db.notifications.full_name and fail['inbox']:raise TimeoutError('before insert')
            return await original(self,doc,*a,**k)
        monkeypatch.setattr(AsyncIOMotorCollection,'insert_one',insert)
        url='/api/invoices/'+invoice['id'];cmd={'request_id':'one-send'}
        sends=await asyncio.gather(*(c.post(url+'/send',json=cmd) for _ in range(4)))
        assert all(r.status_code in {200,409} for r in sends),[r.text for r in sends]
        completed=next(r.json() for r in sends if r.status_code==200)
        assert calls==['email'] and await db.notifications.count_documents({})==0
        assert completed['delivery']['in_app']['status']=='unknown'
        fail['inbox']=False
        repairs=await asyncio.gather(*(c.post(url+'/notifications/inbox/reconcile',json=cmd) for _ in range(4)))
        assert all(r.status_code==200 for r in repairs),[r.text for r in repairs]
        assert len({r.json()['delivery']['in_app']['notification_id'] for r in repairs})==1
        assert await db.notifications.count_documents({})==1 and calls==['email']
        assert (await c.post(url+'/send',json=cmd)).json()==completed
        holder['actor']={**actors['facility'],'role':'groom'}
        assert (await c.post(url+'/notifications/inbox/reconcile',json=cmd)).status_code==403
        holder['actor']={**actors['facility'],'barn_id':'foreign'}
        assert (await c.post(url+'/notifications/inbox/reconcile',json=cmd)).status_code==404
        assert await db.notifications.count_documents({})==1 and calls==['email']
    asyncio.run(scenario(run,monkeypatch))


def test_invoice_reassignment_between_repair_read_and_lock_is_fenced(monkeypatch):
    async def run(c,db,actors,holder):
        invoice,calls=await prepare(c,db,actors,holder,monkeypatch)
        original_insert=AsyncIOMotorCollection.insert_one;fail={'inbox':True}
        async def insert(self,doc,*a,**k):
            if self.full_name==db.notifications.full_name and fail['inbox']:raise TimeoutError('before insert')
            return await original_insert(self,doc,*a,**k)
        monkeypatch.setattr(AsyncIOMotorCollection,'insert_one',insert)
        url='/api/invoices/'+invoice['id'];cmd={'request_id':'reassignment'}
        assert (await c.post(url+'/send',json=cmd)).status_code==200
        fail['inbox']=False
        original_update=AsyncIOMotorCollection.update_one;changed={'done':False}
        async def update(self,query,update,*a,**k):
            if (self.full_name==db.invoices.full_name and 'notice_repair_revision' in update.get('$inc',{}) and not changed['done']):
                changed['done']=True
                await original_update(self,{'id':invoice['id']},{'$set':{'owner_id':'guardian'}})
            return await original_update(self,query,update,*a,**k)
        monkeypatch.setattr(AsyncIOMotorCollection,'update_one',update)
        denied=await c.post(url+'/notifications/inbox/reconcile',json=cmd)
        assert denied.status_code==409,denied.text
        assert await db.notifications.count_documents({})==0 and calls==['email']
        current=await db.invoices.find_one({'id':invoice['id']})
        assert current['owner_id']=='guardian' and current['last_delivery']['in_app']['status']=='unknown'
    asyncio.run(scenario(run,monkeypatch))


def test_original_send_completion_does_not_erase_a_completed_inbox_repair(monkeypatch):
    async def run(c,db,actors,holder):
        invoice,calls=await prepare(c,db,actors,holder,monkeypatch)
        original_insert=AsyncIOMotorCollection.insert_one;fail={'inbox':True}
        async def insert(self,doc,*a,**k):
            if self.full_name==db.notifications.full_name and fail['inbox']:raise TimeoutError('before insert')
            return await original_insert(self,doc,*a,**k)
        monkeypatch.setattr(AsyncIOMotorCollection,'insert_one',insert)
        original_finish=billing.invoice_notices.finish
        url='/api/invoices/'+invoice['id'];cmd={'request_id':'completion-race'}
        async def finish(*a,**k):
            original=await original_finish(*a,**k)
            fail['inbox']=False
            repair=await c.post(url+'/notifications/inbox/reconcile',json=cmd)
            assert repair.status_code==200,repair.text
            return original
        monkeypatch.setattr(billing.invoice_notices,'finish',finish)
        sent=await c.post(url+'/send',json=cmd)
        assert sent.status_code==200,sent.text
        assert sent.json()['delivery']['in_app']['status']=='unknown'
        current=await db.invoices.find_one({'id':invoice['id']})
        assert current['last_delivery']['in_app']['status']=='created'
        assert current['last_delivery']['email']['status']=='provider_accepted'
        assert calls==['email'] and await db.notifications.count_documents({})==1
        assert (await c.post(url+'/send',json=cmd)).json()==sent.json()
    asyncio.run(scenario(run,monkeypatch))


@pytest.mark.parametrize('payer_role', ['horse_owner', 'rider'])
def test_assigned_facility_repair_matches_send_issuer_authority(monkeypatch, payer_role):
    from tests.test_designated_adult_payers import scenario as assigned_scenario, accept, invoice as assigned_invoice
    async def run(c,db,actors,holder):
        await db.users.update_one({'id':'payer'},{'$set':{'role':payer_role}})
        actors['payer']['role']=payer_role
        assignment=await accept(c,actors,holder)
        holder['value']=actors['issuer'];calls=[]
        async def resolve(*a,**k):return {'deliveries':[{'user_id':'payer','address':'synthetic@example.invalid'}],'held':[]}
        async def email(*a,**k):calls.append('email');return {'status':'sent','id':'synthetic-assigned-acceptance','dev':False}
        monkeypatch.setattr(billing,'resolve_delivery_recipients',resolve);monkeypatch.setattr(billing,'mailer_send',email)
        made=await c.post('/api/invoices',json=assigned_invoice(assignment,status='draft',request_id='assignment-invoice-command'))
        assert made.status_code==200,made.text
        inv=made.json();url='/api/invoices/'+inv['id'];command={'request_id':'assigned-notice'}
        original=AsyncIOMotorCollection.insert_one;fail={'inbox':True}
        async def insert(self,doc,*a,**k):
            if self.full_name==db.notifications.full_name and fail['inbox']:raise TimeoutError('before insert')
            return await original(self,doc,*a,**k)
        monkeypatch.setattr(AsyncIOMotorCollection,'insert_one',insert)
        assert (await c.post(url+'/send',json=command)).status_code==200
        fail['inbox']=False
        before=await db.invoices.find_one({'id':inv['id']})
        before_attempt=await db.invoice_notice_attempts.find_one({'invoice_id':inv['id']})
        holder['value']=actors['trainer']
        denied=await c.post(url+'/notifications/inbox/reconcile',json=command)
        assert denied.status_code==403,denied.text
        assert await db.invoices.find_one({'id':inv['id']})==before
        assert await db.invoice_notice_attempts.find_one({'invoice_id':inv['id']})==before_attempt
        assert await db.notifications.count_documents({})==0 and calls==['email']
        holder['value']=actors['mixed']  # existing authorized barn manager
        result=await c.post(url+'/notifications/inbox/reconcile',json=command)
        assert result.status_code==200,result.text
        assert result.json()['delivery']['in_app']['status']=='created'
        assert await db.notifications.count_documents({})==1 and calls==['email']
    asyncio.run(assigned_scenario(run,monkeypatch))
