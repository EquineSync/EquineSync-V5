"""Local real-Mongo provider recovery: no external sends or storage calls."""
from uuid import uuid4
from unittest.mock import AsyncMock
from test_private_attachments_custody import scenario,setup_file,config
from test_input_recovery import encrypted
from core.editor_commands import identity
from routes import provider_documents,provider_client_requests,provider_care_reminders,provider_messaging

async def world(c,db,actor,monkeypatch):
    actor.update(role='service_provider',full_name='Test provider',email='provider@example.com',provider_type='farrier')
    await db.users.insert_many([dict(actor),{'id':'owner','barn_id':'horse-barn','role':'horse_owner','full_name':'Test owner','email':'owner@example.com','date_of_birth':'1980-01-01'}])
    await db.horses.insert_one({'id':'horse','barn_id':'horse-barn','owner_id':'owner','name':'Valencia','status':'active'})
    await db.horse_provider_assignments.insert_one({'id':'grant','horse_id':'horse','barn_id':'horse-barn','provider_user_id':'author','category':'farrier','status':'active'})
    await db.subscriptions.insert_one({'owner_user_id':'author','barn_id':'barn','plan_tier_code':'service_provider_premium','status':'active'})
    for module in (provider_documents,provider_client_requests,provider_care_reminders,provider_messaging):
        c._transport.app.include_router(module.build_router(db=db,get_current_user=lambda:actor,**({'new_id':lambda:str(uuid4())} if module is provider_messaging else {})),prefix='/api')
    monkeypatch.setattr(provider_client_requests,'mailer_send',AsyncMock(return_value={'status':'sent'}))
    monkeypatch.setattr(provider_client_requests.audit,'record',AsyncMock())

async def command(c,adapter,action,data,request='provider-request'):
    base=(await c.get('/api/editor-sources/'+adapter,params={'subject_id':'provider-dashboard'})).json()['source_version']
    return await c.post('/api/editor-commands/'+adapter+'/'+action,json={'request_id':request,'base_version':base,'context':{'subject_id':'provider-dashboard','source_version':'everyday-editor:v1'},'data':data})

async def lose_receipt(c,db,actor,adapter,action,request='provider-request'):
    await db.registered_editor_command_receipts.update_one(identity(actor,adapter,action,request),{'$set':{'state':'pending'},'$unset':{'result':''}})
    return await c.get('/api/editor-commands/'+adapter+'/'+action+'/'+request)

def test_provider_document_original_bytes_and_cross_barn_owner_receipt(monkeypatch):
    async def run(c,db,actor):
        await world(c,db,actor,monkeypatch)
        opened,attachment,path,_,_=await setup_file(c,'provider_document_editor','provider-dashboard',source='everyday-editor:v1')
        payload={'form':{'horse_id':'horse','kind':'farrier_report','title':'Trim notes'},'baseVersion':'new','pendingCreate':None}
        assert (await c.put('/api/recovery-drafts/'+opened['draft_id'],json=encrypted(opened,payload))).status_code==200
        response=await command(c,'provider_document_editor','attach',{'horse_id':'horse','kind':'farrier_report','title':'Trim notes','private_draft_id':opened['draft_id'],'private_attachment_id':attachment})
        assert response.status_code==200,response.text
        docid=response.json()['result']['id']
        assert (await lose_receipt(c,db,actor,'provider_document_editor','attach')).json()['state']=='completed'
        assert await db.provider_documents.count_documents({})==1
        assert (await c.get('/api/service-provider/documents/'+docid+'/download')).content==b'%PDF private original file'
        assert (await c.delete(path)).status_code==409
        await db.horse_provider_assignments.update_one({'id':'grant'},{'$set':{'status':'revoked'}})
        assert (await c.get('/api/service-provider/documents/'+docid+'/download')).status_code==404
        # Add forms PR 4: the revoked horse no longer locks the editor's draft (asked only of a new name); the document
        # itself stays unreadable to the provider, as above.
        assert (await c.get('/api/recovery-drafts/'+opened['draft_id'])).status_code==200
        actor.update(id='owner',role='horse_owner',barn_id='horse-barn')
        assert (await c.get('/api/horses/horse/provider-documents/'+docid+'/download')).content==b'%PDF private original file'
    scenario(run)

def test_provider_schedule_preflight_and_reconcile_never_duplicates(monkeypatch):
    async def run(c,db,actor):
        await world(c,db,actor,monkeypatch)
        data={'horse_id':'horse','kind':'farrier','interval_days':42,'last_service_date':'2026-10-14'}
        result=await command(c,'provider_reminder_editor','create',data);assert result.status_code==200,result.text
        assert (await lose_receipt(c,db,actor,'provider_reminder_editor','create')).json()['state']=='completed'
        duplicate=await command(c,'provider_reminder_editor','create',data,'duplicate-request');assert duplicate.status_code==409,duplicate.text
        assert await db.registered_editor_command_receipts.count_documents({'request_id':'duplicate-request'})==0
        assert await db.provider_care_schedules.count_documents({})==1
        await db.subscriptions.update_many({}, {'$set':{'status':'cancelled'}})
        assert (await c.get('/api/editor-commands/provider_reminder_editor/create/provider-request')).status_code==403
    scenario(run)

def test_client_request_mail_result_recovered_without_send_replay(monkeypatch):
    async def run(c,db,actor):
        await world(c,db,actor,monkeypatch)
        response=await command(c,'provider_client_editor','create',{'email':'new-owner@example.com','message':'Please review this request.'})
        assert response.status_code==200,response.text
        assert set(response.json()['result'])=={'id','status'}   # P2: no mail result for a client request
        # The stored receipt outlives the view: it must not hold the mail result either, so nothing that later reads
        # receipts without receipt_view could hand it back.
        stored=lambda:db.registered_editor_command_receipts.find_one(identity(actor,'provider_client_editor','create','provider-request'))
        assert 'mail_status' not in (await stored())['result']
        await provider_client_requests.drain_deliveries()   # the mail goes after the answer
        sent=provider_client_requests.mailer_send.await_count
        assert sent==1
        recovered=await lose_receipt(c,db,actor,'provider_client_editor','create');assert recovered.status_code==200,recovered.text
        assert recovered.json()['state']=='completed' and provider_client_requests.mailer_send.await_count==sent
        replayed=await stored()   # the receipt reconciled from the request row, as stored
        assert replayed['state']=='completed' and 'mail_status' not in replayed['result'],replayed['result']
        assert await db.provider_client_requests.count_documents({})==1
        duplicate=await command(c,'provider_client_editor','create',{'email':'new-owner@example.com'},'duplicate-request')
        assert duplicate.status_code==409 and await db.registered_editor_command_receipts.count_documents({'request_id':'duplicate-request'})==0
    scenario(run)

def test_a_receipt_stored_before_p2_no_longer_serves_the_mail_result(monkeypatch):
    """Receipts are kept: one completed before P2 still holds mail_status ("not_sent" for a held minor). Reading it
    back, or repeating the command, serves the result without it."""
    async def run(c,db,actor):
        await world(c,db,actor,monkeypatch)
        base=(await c.get('/api/editor-sources/provider_client_editor',params={'subject_id':'provider-dashboard'})).json()['source_version']
        body={'request_id':'provider-request','base_version':base,
              'context':{'subject_id':'provider-dashboard','source_version':'everyday-editor:v1'},
              'data':{'email':'owner@example.com'}}
        assert (await c.post('/api/editor-commands/provider_client_editor/create',json=body)).status_code==200
        await provider_client_requests.drain_deliveries()
        receipt=identity(actor,'provider_client_editor','create','provider-request')
        seeded=await db.registered_editor_command_receipts.update_one(receipt,{'$set':{'result.mail_status':'not_sent'}})
        assert seeded.modified_count==1
        read=await c.get('/api/editor-commands/provider_client_editor/create/provider-request')
        assert read.status_code==200 and read.json()['state']=='completed',read.text
        assert 'mail_status' not in read.json()['result'] and read.json()['result']['id'],read.text
        again=await c.post('/api/editor-commands/provider_client_editor/create',json=body)   # the same command again
        assert again.status_code==200 and again.json()['state']=='completed',again.text
        assert 'mail_status' not in again.json()['result'] and again.json()['result']['id'],again.text
    scenario(run)

def test_client_request_editor_source_reads_the_same_for_every_address(monkeypatch):
    """P2: the review list and the source version come from the provider's view, so they show no account, name or
    delivery result, the duplicate refusal is the same, and an address signing up later changes neither."""
    async def run(c,db,actor):
        await world(c,db,actor,monkeypatch)
        source=lambda:c.get('/api/editor-sources/provider_client_editor',params={'subject_id':'provider-dashboard','review':True})
        for n,email in enumerate(('owner@example.com','later@example.com')):
            assert (await command(c,'provider_client_editor','create',{'email':email},f'client-request-{n}')).status_code==200
        await provider_client_requests.drain_deliveries()
        before=(await source()).json()
        values=[item['values'] for item in before['review']]
        assert all(set(v)<={'id','owner_email','status','created_at','expires_at'} for v in values),values
        assert [v['status'] for v in values]==['pending','pending']
        refused=[await command(c,'provider_client_editor','create',{'email':e},f'duplicate-request-{n}') for n,e in enumerate(('owner@example.com','later@example.com'))]
        assert [r.status_code for r in refused]==[409,409] and refused[0].json()==refused[1].json()
        later={'id':'later','email':'later@example.com','full_name':'Lee Later','role':'horse_owner','email_verified':True}
        await db.users.insert_one(dict(later))
        from core import provider_client_requests as pcr
        assert await pcr.attach_pending_requests(db,later)==1
        assert (await source()).json()==before
    scenario(run)

def test_provider_message_current_recipient_and_original_inbox_only(monkeypatch):
    async def run(c,db,actor):
        await world(c,db,actor,monkeypatch)
        response=await command(c,'provider_message_editor','send',{'horse_id':'horse','to_user_id':'owner','subject':'Trim','body':'Completed today.'})
        assert response.status_code==200,response.text
        assert (await lose_receipt(c,db,actor,'provider_message_editor','send')).json()['state']=='completed'
        assert await db.messages.count_documents({'provider_message':True})==1
        row=await db.messages.find_one({'provider_message':True});assert row['barn_id']=='horse-barn' and row['to_user_id']=='owner'
        invalid=await command(c,'provider_message_editor','send',{'horse_id':'horse','to_user_id':'unrelated','subject':'Trim','body':'Completed.'},'invalid-request')
        assert invalid.status_code==403 and await db.registered_editor_command_receipts.count_documents({'request_id':'invalid-request'})==0
    scenario(run)

def test_confirmed_logo_receipt_repairs_exact_private_source_without_upload(monkeypatch):
    from fastapi import APIRouter,Depends
    from pydantic import BaseModel
    from core import finance_editor_commands as commands
    async def run(c,db,actor):
        await world(c,db,actor,monkeypatch)
        opened,attachment,path,_,_=await setup_file(c,'provider_finance','provider-invoices',source='everyday-editor:v1')
        await db.provider_branding.insert_one({'provider_user_id':'author','logo':{'status':'uploaded','storage_key':'private/logo','request_id':attachment,'confirm_request_id':'logo-confirm-request'}})
        router=APIRouter()
        class Confirm(BaseModel):storage_key:str
        @router.post('/logo-confirm')
        async def endpoint(body:Confirm,user=Depends(lambda:actor)):raise AssertionError('Receipt lookup must never repeat confirmation')
        commands._register_action(router,db,lambda:actor,'provider_finance','confirm_logo',router.routes[0])
        c._transport.app.include_router(router,prefix='/api')
        key=identity(actor,'provider_finance','confirm_logo','logo-confirm-request')
        await db.registered_editor_command_receipts.insert_one({**key,'state':'pending','context':{'adapter':'provider_finance','subject_id':'provider-invoices','source_version':'everyday-editor:v1'}})
        response=await c.get('/api/editor-commands/provider_finance/confirm_logo/logo-confirm-request');assert response.status_code==200,response.text
        assert response.json()['state']=='completed'
        item=await db.private_recovery_attachments.find_one({'attachment_id':attachment})
        assert len(item['dependencies'])==1 and item['dependencies'][0]['kind']=='provider_logo'
        assert (await c.delete(path)).status_code==409
    scenario(run)


def test_provider_source_review_keeps_current_horse_grants_and_safe_fields(monkeypatch):
    async def run(c,db,actor):
        await world(c,db,actor,monkeypatch)
        await db.provider_documents.insert_many([{'id':'mine','provider_user_id':'author','horse_id':'horse','title':'Visible title','kind':'farrier_report','status':'uploaded','storage_key':'secret-storage-key'},{'id':'lost','provider_user_id':'author','horse_id':'revoked-horse','title':'revoked-private-title'},{'id':'other','provider_user_id':'other','horse_id':'horse','title':'other-provider-private-title'}])
        result=await c.get('/api/editor-sources/provider_document_editor',params={'subject_id':'provider-dashboard','review':True})
        assert result.status_code==200,result.text
        assert [r['values']['id'] for r in result.json()['review']]==['mine']
        assert 'secret-storage-key' not in result.text and 'revoked-private-title' not in result.text and 'other-provider-private-title' not in result.text
        assert result.headers['cache-control']=='no-store'
        await db.subscriptions.update_many({}, {'$set':{'status':'cancelled'}})
        assert (await c.get('/api/editor-sources/provider_document_editor',params={'subject_id':'provider-dashboard','review':True})).status_code==403
    scenario(run)
