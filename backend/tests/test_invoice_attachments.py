"""Real local Mongo + current billing/recovery routes; external transport forbidden."""
import asyncio
import hashlib
import json
import os
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4
import httpx
from invoice_aging_client import ReviewedInvoiceAsyncClient
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient
from core import invoice_attachments as attachments
from routes.billing import build_router as billing_router
from routes.input_recovery import build_router as recovery_router
from test_input_recovery import config, encrypted, _require_local_test_mongo
from test_private_attachments_custody import cipher, setup_file

MANAGER={'id':'manager','barn_id':'barn','role':'barn_manager','minor_status':'adult'}
OWNER={'id':'owner','barn_id':'barn','role':'horse_owner','minor_status':'adult','full_name':'Current Adult Payer'}
CONTENT=b'%PDF synthetic invoice attachment'


def scenario(monkeypatch, fn):
    uri=os.environ.get('INPUT_RECOVERY_TEST_MONGO_URL')
    if not uri:pytest.skip('Needs isolated loopback Mongo')
    _require_local_test_mongo(uri)
    monkeypatch.setattr('routes.billing.audit.record',AsyncMock())
    notices=AsyncMock(return_value={'emails':[], 'in_app':{'status':'created'}, 'email':{'status':'disabled'}})
    monkeypatch.setattr('routes.billing.notify_owner_barn_invoice',notices)
    async def run():
        mongo=AsyncIOMotorClient(uri,directConnection=True);db=mongo['es_invoice_attachments_'+uuid4().hex];actor=dict(MANAGER)
        await db.users.insert_many([dict(MANAGER),dict(OWNER)])
        await db.barns.insert_one({'id':'barn','name':'Synthetic Barn'})
        app=FastAPI();app.include_router(recovery_router(db=db,get_current_user=lambda:actor),prefix='/api')
        app.include_router(billing_router(db=db,get_current_user=lambda:actor,list_collection=None,clean=lambda d:{k:v for k,v in d.items() if k!='_id'},new_id=lambda:uuid4().hex),prefix='/api')
        try:
            async with ReviewedInvoiceAsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:await fn(c,db,actor,notices)
        finally:await mongo.drop_database(db.name);mongo.close()
    asyncio.run(run())


def body(opened,attachment,**changes):
    return {'request_id':'create_'+uuid4().hex,'owner_id':'owner','status':'draft','issue_date':'2026-10-15','due_date':'2026-11-01',
            'items':[{'description':'Board','quantity':1,'unit_amount':100}],
            'attachment_refs':[{'private_draft_id':opened['draft_id'],'private_attachment_id':attachment}],**changes}


async def create(c):
    opened,attachment,path,manifest,chunk=await setup_file(c,'invoice_composer',content=CONTENT)
    payload=body(opened,attachment);r=await c.post('/api/invoices',json=payload);assert r.status_code==200,r.text
    return r.json(),opened,attachment,path,payload


def test_ready_private_bytes_save_draft_explicit_review_send_and_current_payer_read(monkeypatch):
    async def run(c,db,actor,notices):
        invoice,opened,attachment,path,payload=await create(c);inv=invoice['id'];file=invoice['attachments'][0]
        assert set(file)=={'id','name','type','size','sha256'}
        assert file['sha256']==hashlib.sha256(CONTENT).hexdigest()
        assert 'private_draft_id' not in str(invoice) and 'key_b64' not in str(invoice)
        assert notices.await_count==0
        url=f'/api/invoices/{inv}/attachments/{file["id"]}'
        assert (await c.get(url)).content==CONTENT
        assert (await c.delete(path)).status_code==409
        private=await c.get('/api/recovery-drafts/'+opened['draft_id']+'/attachments')
        assert private.json()['items'][0]['consumed'] is True
        # Acknowledging the raw composer must retain its official attachment.
        completed=encrypted(opened,{'_recovery_completed':True})
        assert (await c.put('/api/recovery-drafts/'+opened['draft_id'],json=completed)).status_code==200
        assert (await c.post('/api/invoices',json=payload)).json()['id']==inv
        actor.clear();actor.update(OWNER)
        assert (await c.get(url)).status_code==404
        assert (await c.get('/api/billing/my-invoices')).json()==[]
        actor.clear();actor.update(MANAGER)
        assert (await c.post(f'/api/invoices/{inv}/send',json={'request_id':'missing_review'})).status_code==422
        assert await db.invoice_send_attempts.count_documents({})==0
        review=(await c.get(f'/api/invoices/{inv}/attachment-review')).json()
        assert review['payer']=={'id':'owner','display_name':'Current Adult Payer'}
        command={'request_id':'send_reviewed_once','attachment_review_hash':review['attachment_review_hash']}
        sent=await c.post(f'/api/invoices/{inv}/send',json=command);assert sent.status_code==200,sent.text
        assert (await c.post(f'/api/invoices/{inv}/send',json=command)).status_code==200
        assert notices.await_count==1
        actor.clear();actor.update(OWNER)
        response=await c.get(url);assert response.content==CONTENT
        assert response.headers['cache-control']=='no-store, private' and response.headers['x-content-type-options']=='nosniff'
        assert (await c.get(path+'/export')).status_code==404
        rows=(await c.get('/api/billing/my-invoices')).json();assert rows[0]['attachments']==invoice['attachments']
    scenario(monkeypatch,run)


@pytest.mark.parametrize('actor_change,code',[({'id':'unrelated','role':'horse_owner'},404),({'barn_id':'other'},404),({'minor_status':'minor_13_to_17'},403),({'role':'rider','id':'rider'},404),({'account_status':'suspended'},403)])
def test_official_download_denies_wrong_authority_before_source_bytes(monkeypatch,actor_change,code):
    async def run(c,db,actor,notices):
        invoice,*_=await create(c);actor.update(actor_change)
        trap=AsyncMock(side_effect=AssertionError('must deny before bytes'));monkeypatch.setattr(attachments,'bound_file',trap)
        r=await c.get(f'/api/invoices/{invoice["id"]}/attachments/{invoice["attachments"][0]["id"]}')
        assert r.status_code==code,r.text;assert trap.await_count==0
    scenario(monkeypatch,run)


def test_wrong_private_adapter_author_and_cross_context_never_create_claim_or_invoice(monkeypatch):
    async def run(c,db,actor,notices):
        opened,attachment,*_=await setup_file(c,'message_composer',content=CONTENT)
        r=await c.post('/api/invoices',json=body(opened,attachment));assert r.status_code==403
        # Same persisted bytes marked as an AI source cannot become a bill attachment.
        await db.private_input_recovery.update_one({'draft_id':opened['draft_id']},{'$set':{'adapter':'ai_review','subject_id':'private-ai'}})
        r=await c.post('/api/invoices',json=body(opened,attachment));assert r.status_code in (403,404)
        opened,attachment,*_=await setup_file(c,'invoice_composer',content=CONTENT)
        actor['id']='other_manager'
        assert (await c.post('/api/invoices',json=body(opened,attachment))).status_code==404
        assert await db.invoices.count_documents({})==0 and await db.invoice_create_receipts.count_documents({})==0
    scenario(monkeypatch,run)


def test_interrupted_file_retries_same_chunks_and_requires_current_context(monkeypatch):
    async def run(c,db,actor,notices):
        opened=(await c.post('/api/recovery-drafts/open',json={'adapter':'invoice_composer'})).json();aid=str(uuid4());path=f'/api/recovery-drafts/{opened["draft_id"]}/attachments/{aid}'
        meta={'name':'invoice.pdf','type':'application/pdf','size':len(CONTENT),'sha256':hashlib.sha256(CONTENT).hexdigest(),'chunks':1}
        manifest=cipher(opened,aid,'manifest',json.dumps(meta).encode());chunk=cipher(opened,aid,'0',CONTENT)
        assert (await c.put(path,json=manifest)).status_code==200
        payload=body(opened,aid)
        assert (await c.post('/api/invoices',json=payload)).status_code==409
        assert await db.invoice_create_receipts.count_documents({})==0
        actor['barn_id']='other';assert (await c.put(path+'/chunks/0',json=chunk)).status_code==404
        actor['barn_id']='barn'
        assert (await c.put(path,json=manifest)).json()['replayed'] is True
        assert (await c.put(path+'/chunks/0',json=chunk)).status_code==200
        assert (await c.put(path+'/chunks/0',json=chunk)).status_code==200
        assert (await c.post(path+'/complete')).status_code==200
        assert (await c.post('/api/invoices',json=payload)).status_code==200
        assert await db.private_recovery_attachment_chunks.count_documents({})==1
    scenario(monkeypatch,run)


def test_stale_recipient_review_and_corrupt_file_stop_send_without_notification(monkeypatch):
    async def run(c,db,actor,notices):
        invoice,opened,aid,_,_=await create(c);inv=invoice['id'];review=(await c.get(f'/api/invoices/{inv}/attachment-review')).json()
        await db.users.insert_one({**OWNER,'id':'owner2'});await db.invoices.update_one({'id':inv},{'$set':{'owner_id':'owner2'}})
        cmd={'request_id':'review_old_recipient','attachment_review_hash':review['attachment_review_hash']}
        assert (await c.post(f'/api/invoices/{inv}/send',json=cmd)).status_code==422
        new=(await c.get(f'/api/invoices/{inv}/attachment-review')).json();assert new['payer']['id']=='owner2'
        await db.private_recovery_attachment_chunks.delete_one({'draft_id':opened['draft_id']})
        assert (await c.post(f'/api/invoices/{inv}/send',json={**cmd,'attachment_review_hash':new['attachment_review_hash']})).status_code==409
        assert await db.invoice_send_attempts.count_documents({})==0 and notices.await_count==0
        assert (await db.invoices.find_one({'id':inv}))['status']=='draft'
    scenario(monkeypatch,run)


def test_payer_revocation_during_byte_read_withholds_download(monkeypatch):
    async def run(c,db,actor,notices):
        invoice,*_=await create(c);inv=invoice['id'];await db.invoices.update_one({'id':inv},{'$set':{'status':'open','sent_at':'2026-10-15T00:00:00Z'}})
        original=attachments.bound_file
        async def delayed(*args):
            value=await original(*args);await db.invoices.update_one({'id':inv},{'$set':{'owner_id':'other'}});return value
        monkeypatch.setattr(attachments,'bound_file',delayed);actor.clear();actor.update(OWNER)
        assert (await c.get(f'/api/invoices/{inv}/attachments/{invoice["attachments"][0]["id"]}')).status_code==404
    scenario(monkeypatch,run)


def test_no_direct_open_publication_or_forged_metadata(monkeypatch):
    async def run(c,db,actor,notices):
        opened,aid,*_=await setup_file(c,'invoice_composer',content=CONTENT)
        assert (await c.post('/api/invoices',json=body(opened,aid,status='open'))).status_code==422
        forged=body(opened,aid);forged['attachment_refs'][0]['name']='injected'
        assert (await c.post('/api/invoices',json=forged)).status_code==422
        assert await db.invoices.count_documents({})==0 and notices.await_count==0
    scenario(monkeypatch,run)


def test_unknown_create_receipt_reconciles_exact_binding_and_draft_discard_retains_source(monkeypatch):
    async def run(c,db,actor,notices):
        opened,aid,path,*_=await setup_file(c,'invoice_composer',content=CONTENT)
        payload=body(opened,aid)
        monkeypatch.setattr('routes.billing.audit.record',AsyncMock(side_effect=RuntimeError('local lost acknowledgement')))
        with pytest.raises(RuntimeError,match='local lost acknowledgement'):
            await c.post('/api/invoices',json=payload)
        assert await db.invoices.count_documents({})==1
        receipt=await c.get('/api/invoices/create-receipts/'+payload['request_id']);assert receipt.status_code==200
        invoice=receipt.json()['invoice'];assert receipt.json()['state']=='complete'
        replay=await c.post('/api/invoices',json=payload);assert replay.status_code==200 and replay.json()['id']==invoice['id']
        assert await db.invoice_attachments.count_documents({})==1
        discarded=await c.delete('/api/recovery-drafts/'+opened['draft_id'],params={'expected_revision':0})
        assert discarded.status_code==200,discarded.text
        assert (await db.private_input_recovery.find_one({'draft_id':opened['draft_id']}))['state']=='discarded'
        assert (await c.get(f'/api/invoices/{invoice["id"]}/attachments/{invoice["attachments"][0]["id"]}')).content==CONTENT
        assert await db.private_recovery_attachment_chunks.count_documents({})==1 and notices.await_count==0
    scenario(monkeypatch,run)


def test_current_assigned_payer_revoked_permission_withholds_exact_file(monkeypatch):
    async def run(c,db,actor,notices):
        invoice,*_=await create(c);inv=invoice['id']
        await db.billing_responsibilities.insert_one({'id':'assignment','barn_id':'barn','status':'active','version':1,'accepted_version':1,
            'payer_user_id':'owner','issuer_kind':'facility','issuer_id':'barn','source_reference':'agreement','actions':['read_assigned','pay_assigned'],'effective_from':'2026-01-01'})
        await db.invoices.update_one({'id':inv},{'$set':{'payer_assignment_id':'assignment','payer_assignment_version':1,'billing_agreement_id':'agreement','status':'open','sent_at':'2026-10-15T00:00:00Z'}})
        actor.clear();actor.update(OWNER);url=f'/api/invoices/{inv}/attachments/{invoice["attachments"][0]["id"]}'
        assert (await c.get(url)).content==CONTENT
        await db.billing_responsibilities.update_one({'id':'assignment'},{'$set':{'status':'revoked','version':2}})
        assert (await c.get(url)).status_code==404
    scenario(monkeypatch,run)


def test_send_final_invoice_cas_fences_attachment_replacement(monkeypatch):
    async def run(c,db,actor,notices):
        invoice,*_=await create(c);inv=invoice['id'];review=(await c.get(f'/api/invoices/{inv}/attachment-review')).json()
        original=attachments.validate_send
        async def change(*args):
            await original(*args)
            await db.invoices.update_one({'id':inv},{'$set':{'attachment_version':'changed-before-send'}})
        monkeypatch.setattr(attachments,'validate_send',change)
        result=await c.post(f'/api/invoices/{inv}/send',json={'request_id':'send_changed_file','attachment_review_hash':review['attachment_review_hash']})
        assert result.status_code==409 and notices.await_count==0
        assert (await db.invoices.find_one({'id':inv}))['status']=='draft'
        assert (await db.invoice_send_attempts.find_one({}))['status']=='rejected'
    scenario(monkeypatch,run)


@pytest.mark.parametrize('subject_field', ['horse_id', 'rider_id', 'student_profile_id'])
def test_send_final_invoice_cas_fences_reviewed_subject_change_without_revision(monkeypatch, subject_field):
    async def run(c,db,actor,notices):
        invoice,*_=await create(c);inv=invoice['id']
        await db.invoices.update_one({'id':inv},{'$set':{subject_field:'reviewed_subject'}})
        review=(await c.get(f'/api/invoices/{inv}/attachment-review')).json()
        before=await db.invoices.find_one({'id':inv})
        original=attachments.validate_send
        async def change(*args):
            await original(*args)
            await db.invoices.update_one({'id':inv},{'$set':{subject_field:'changed_subject'}})
        monkeypatch.setattr(attachments,'validate_send',change)
        command={'request_id':'send_changed_subject','attachment_review_hash':review['attachment_review_hash']}
        result=await c.post(f'/api/invoices/{inv}/send',json=command)
        assert result.status_code==409,result.text
        assert result.json()['detail']['code']=='invoice_send_rejected'
        current=await db.invoices.find_one({'id':inv})
        assert current['status']=='draft' and not current.get('sent_at')
        assert current[subject_field]=='changed_subject'
        assert current.get('financial_revision')==before.get('financial_revision')
        assert (await db.invoice_send_attempts.find_one({}))['status']=='rejected'
        assert notices.await_count==0
        replay=await c.post(f'/api/invoices/{inv}/send',json=command)
        assert replay.status_code==409 and replay.json()==result.json()
        assert notices.await_count==0
        # An older stored rejection is equally definite; only this receipt
        # state may release the UI attempt, never processing/unknown results.
        await db.invoice_send_attempts.update_one({}, {'$set':{'detail':result.json()['detail']['message']}})
        assert (await c.post(f'/api/invoices/{inv}/send',json=command)).json()==result.json()
        monkeypatch.setattr(attachments,'validate_send',original)
        fresh=(await c.get(f'/api/invoices/{inv}/attachment-review')).json()
        assert fresh['attachment_review_hash']!=review['attachment_review_hash']
        accepted=await c.post(f'/api/invoices/{inv}/send',json={
            'request_id':'fresh_review_explicit_send','attachment_review_hash':fresh['attachment_review_hash']})
        assert accepted.status_code==200,accepted.text
        assert notices.await_count==1
    scenario(monkeypatch,run)


def test_raw_recovery_preserves_only_attachment_ids_and_exact_send_review_hash():
    from core.input_recovery import validate_payload
    refs=[{'private_draft_id':str(uuid4()),'private_attachment_id':str(uuid4())}]
    validate_payload('invoice_composer',{'form':{'attachment_refs':refs},'lines':[],'open':True,'pendingCreate':None})
    validate_payload('invoice_send_attempts',{'attempts':{'invoice':{'request_id':'stable','attachment_review_hash':'a'*64}}})
    from fastapi import HTTPException
    with pytest.raises(HTTPException):validate_payload('invoice_composer',{'form':{'attachment_refs':[{'private_draft_id':'id','private_attachment_id':'file','key_b64':'forbidden'}]}})
