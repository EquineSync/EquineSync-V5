"""Real standalone-Mongo private bytes/custody protocol; no external providers."""
import asyncio,base64,hashlib,json,os
from uuid import uuid4
from datetime import datetime,timedelta,timezone
import httpx,pytest
from privileged_session_support import proven_verdict  # P01-D: fabricated platform users carry the verdict
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from motor.motor_asyncio import AsyncIOMotorClient
from fastapi import FastAPI
from routes.input_recovery import build_router
from routes.recovery_custody_operations import build_router as custody_router
from test_input_recovery import config,encrypted,_require_local_test_mongo
from core.recovery_attachments import aad


def cipher(opened,attachment,part,plain):
    nonce=os.urandom(12);key=base64.b64decode(opened['key_b64'])
    return {'nonce_b64':base64.b64encode(nonce).decode(),'ciphertext_b64':base64.b64encode(AESGCM(key).encrypt(nonce,plain,aad(opened['draft_id'],attachment,part))).decode()}

async def setup_file(c,adapter='message_composer',subject=None,content=b'%PDF private original file',source=None):
    r=await c.post('/api/recovery-drafts/open',json={'adapter':adapter,'subject_id':subject,'source_version':source});assert r.status_code==200,r.text
    opened=r.json();attachment=str(uuid4());path=f"/api/recovery-drafts/{opened['draft_id']}/attachments/{attachment}"
    metadata={'name':'private-original.pdf','type':'application/pdf','size':len(content),'sha256':hashlib.sha256(content).hexdigest(),'chunks':1}
    manifest=cipher(opened,attachment,'manifest',json.dumps(metadata).encode());chunk=cipher(opened,attachment,'0',content)
    assert (await c.put(path,json=manifest)).status_code==200
    assert (await c.put(path+'/chunks/0',json=chunk)).status_code==200
    assert (await c.post(path+'/complete')).status_code==200
    return opened,attachment,path,manifest,chunk

def scenario(fn):
    uri=os.environ.get('INPUT_RECOVERY_TEST_MONGO_URL')
    if not uri:pytest.skip('Set isolated loopback Mongo for private custody tests')
    _require_local_test_mongo(uri)
    async def run():
        mongo=AsyncIOMotorClient(uri,directConnection=True);db=mongo['es_private_files_'+uuid4().hex];actor={'id':'author','barn_id':'barn','role':'barn_manager'}
        app=FastAPI();app.include_router(build_router(db=db,get_current_user=lambda:actor),prefix='/api');app.include_router(custody_router(db=db,get_current_user=lambda:actor),prefix='/api')
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:await fn(c,db,actor)
        finally:await mongo.drop_database(db.name);mongo.close()
    asyncio.run(run())


def test_private_bytes_encrypted_exact_retry_restore_current_scope_and_export():
    async def run(c,db,actor):
        opened,attachment,path,manifest,chunk=await setup_file(c)
        assert (await c.put(path,json=manifest)).json()['replayed']
        assert (await c.put(path+'/chunks/0',json=chunk)).status_code==200
        assert await db.private_recovery_attachment_chunks.count_documents({})==1
        assert (await c.put(path+'/chunks/0',json=cipher(opened,attachment,'0',b'x'*len(b'%PDF private original file')))).status_code==409
        rows=await db.private_recovery_attachments.find().to_list(10)
        assert 'private-original.pdf' not in str(rows) and '%PDF private' not in str(rows)
        restored=await c.get(path+'/export');assert restored.content==b'%PDF private original file'
        assert restored.headers['cache-control']=='no-store, private'
        actor['id']='founder';actor['platform_role']='super_admin';actor['_privileged_session']=proven_verdict();assert (await c.get(path+'/export')).status_code==404
        actor['id']='author';actor['barn_id']='other';assert (await c.get(path+'/export')).status_code==404
        actor['barn_id']='barn';actor['account_status']='suspended';assert (await c.get(path+'/export')).status_code==403
    scenario(run)


def test_attachment_corruption_missing_chunk_and_unbound_cipher_fail_closed():
    async def run(c,db,actor):
        opened,attachment,path,manifest,chunk=await setup_file(c)
        different=str(uuid4())
        assert (await c.put(path.rsplit('/',1)[0]+'/'+different,json=manifest)).status_code==422
        await db.private_recovery_attachment_chunks.delete_one({'draft_id':opened['draft_id']})
        assert (await c.post(path+'/complete')).status_code==409
        assert (await c.get(path+'/export')).status_code==409
    scenario(run)


def test_message_attachment_receipt_identity_and_dependency_prevent_discard():
    async def run(c,db,actor):
        opened,attachment,path,_,_=await setup_file(c)
        first=await c.post(path+'/message-attachment');second=await c.post(path+'/message-attachment')
        assert first.status_code==200 and first.json()==second.json()
        assert await db.message_attachments.count_documents({})==1
        assert (await c.delete(path)).status_code==409
        await db.message_attachments.update_one({'id':first.json()['attachment_id']},{'$set':{'message_id':'sent'}})
        assert (await c.post(path+'/message-attachment')).status_code==409
    scenario(run)


def test_task_download_requires_actual_completion_not_pending_reference():
    async def run(c,db,actor):
        await db.tasks.insert_one({'id':'task','barn_id':'barn'})
        opened,attachment,path,_,_=await setup_file(c,'care_editor_task_evidence','task',source='everyday-editor:v1')
        reference=await c.post(path+'/reference',json={'purpose':'task_evidence','target_id':'task'});assert reference.status_code==200,reference.text
        url=reference.json()['document_url'];assert (await c.get(url)).status_code==404
        await db.task_completions.insert_one({'id':'completion','task_id':'task','barn_id':'barn','evidence_attachments':[reference.json()]})
        assert (await c.get(url)).content==b'%PDF private original file'
        actor['id']='staff-two';assert (await c.get(url)).status_code==200
        assert (await c.get(path+'/export')).status_code==404
        actor['barn_id']='other';assert (await c.get(url)).status_code==404
    scenario(run)


def test_branch_ack_is_exact_revision_and_unknown_devices_not_claimed_complete():
    async def run(c,db,actor):
        opened,attachment,path,_,_=await setup_file(c)
        body=encrypted(opened,{'form':{'subject':'message','body':'input'}})
        assert (await c.put('/api/recovery-drafts/'+opened['draft_id'],json=body)).status_code==200
        branch={'device_id':'device-one','branch_id':'branch-one','revision':1,'write_id':body['write_id'],'state':'acknowledged'}
        url='/api/recovery-drafts/'+opened['draft_id']+'/branches'
        assert (await c.post(url,json={**branch,'write_id':'different'})).status_code==409
        assert (await c.post(url,json=branch)).status_code==200
        assert (await c.post(url,json={**branch,'state':'discarded'})).status_code==409
        assert (await c.get(url)).json()['all_devices_accounted'] is False
    scenario(run)


def test_proposals_survive_restart_revalidation_finds_changes_and_never_deletes():
    async def run(c,db,actor):
        opened,attachment,path,_,_=await setup_file(c)
        actor['platform_role']='super_admin';actor['_privileged_session']=proven_verdict()
        prepared=await c.post('/api/admin/retention/recovery/proposals',json={'draft_ids':[opened['draft_id']]});assert prepared.status_code==200,prepared.text
        data=prepared.json();assert data['physical_deletion_authorized'] is False
        assert set(data['items'][0]['blockers'])>={'active_or_late_branch','all_device_review_required','backup_inventory_review_required','retained_private_source'}
        check='/api/admin/retention/recovery/proposals/'+data['proposal_id']+'/revalidate'
        assert (await c.post(check)).json()['unchanged'] is True
        await db.private_input_recovery.update_one({'draft_id':opened['draft_id']},{'$inc':{'revision':1}})
        assert (await c.post(check)).json()['unchanged'] is False
        assert await db.private_input_recovery.count_documents({})==1
        assert await db.private_recovery_attachment_chunks.count_documents({})==1
        actor.pop('platform_role');actor.pop('_privileged_session',None);assert (await c.get('/api/admin/retention/recovery/proposals')).status_code==403
    scenario(run)


def test_closure_export_freezes_only_authorized_input_and_files_after_account_closes():
    async def run(c,db,actor):
        opened,attachment,path,_,_=await setup_file(c)
        assert (await c.put('/api/recovery-drafts/'+opened['draft_id'],json=encrypted(opened,{'form':{'subject':'before closure','body':'unsent'}}))).status_code==200
        prepared=await c.post('/api/account/private-closure-export',json={});assert prepared.status_code==200,prepared.text
        token=prepared.json()['recovery_code'];archive=await db.private_recovery_closure_exports.find_one({})
        assert token not in str(archive)
        actor['account_status']='deleted';await db.users.insert_one({**actor,'deleted_at':datetime.now(timezone.utc).isoformat()})
        assert (await c.get(path+'/export')).status_code==403
        result=await c.post('/api/account/private-closure-export/download',json={'recovery_code':token})
        assert result.status_code==200 and result.json()['drafts'][0]['input']['form']['subject']=='before closure'
        assert 'key_b64' not in result.text and 'wrapped_key' not in result.text
        file=await c.post(f"/api/account/private-closure-export/{opened['draft_id']}/{attachment}/download",json={'recovery_code':token});assert file.content==b'%PDF private original file'
        await db.users.update_one({'id':'author'},{'$set':{'deleted_at':(datetime.now(timezone.utc)-timedelta(days=31)).isoformat()}})
        assert (await c.post('/api/account/private-closure-export/download',json={'recovery_code':token})).status_code==410
        assert await db.private_recovery_closure_exports.count_documents({})==1
    scenario(run)


def test_official_consumption_requires_real_record_and_history_does_not_exhaust_active_files():
    async def run(c,db,actor):
        opened,attachment,path,_,_=await setup_file(c)
        await db.private_recovery_attachments.update_one({'draft_id':opened['draft_id']},{'$addToSet':{'dependencies':{'kind':'horse_document','target_id':'not-created','state':'accepted'}}})
        assert (await c.get(path.rsplit('/',1)[0])).json()['items'][0]['consumed'] is False
        original=await db.private_recovery_attachments.find_one({'draft_id':opened['draft_id']})
        for n in range(25):
            identity=str(uuid4());item={**original,'_id':opened['draft_id']+':'+identity,'attachment_id':identity,'dependencies':[{'kind':'message_attachment','target_id':str(n)}]}
            await db.private_recovery_attachments.insert_one(item)
            await db.message_attachments.insert_one({'id':str(n),'message_id':'sent','private_draft_id':opened['draft_id'],'private_attachment_id':identity})
        assert (await setup_file(c))[0]['draft_id']==opened['draft_id']
        listing=(await c.get(path.rsplit('/',1)[0])).json()['items'];assert len(listing)==27
    scenario(run)


def test_document_attach_is_byte_bound_reconciles_lost_receipt_and_sharing_revokes(monkeypatch):
    from unittest.mock import AsyncMock
    from routes import horse_documents as routes
    from core.editor_commands import identity
    async def run(c,db,actor):
        actor['role']='horse_owner'
        await db.horses.insert_one({'id':'horse','barn_id':'barn','owner_id':'author','name':'Valencia'})
        await db.users.insert_one(dict(actor))
        c._transport.app.include_router(routes.build_router(db=db,get_current_user=lambda:actor),prefix='/api')
        monkeypatch.setattr(routes.audit,'record',AsyncMock())
        opened,attachment,path,_,_=await setup_file(c,'document_editor_upload','horse',source='everyday-editor:v1')
        body={'request_id':'attach-request','base_version':'new','context':{'subject_id':'horse','source_version':'everyday-editor:v1'},'data':{'kind':'coggins_eia','private_draft_id':opened['draft_id'],'private_attachment_id':attachment}}
        body['data']['issuer']=' Dr. Pell '
        certificate={'care_evidence':{'certificate':{'type':'coggins','veterinarian_name_clear':False}}}
        for key,user_id in (('job-1','author'),('job-2','author'),('job-other','someone')):await db.ai_draft_jobs.insert_one({'id':key,'user_id':user_id,'barn_id':'barn','source_id':'src','source_type':'care_evidence','draft_result':certificate,'certificate_answer':{'veterinarian_name':'Dr. Pell','typed_at':'2026-11-07T00:00:00+00:00'}})
        await db.ai_draft_jobs.insert_one({'id':'job-3','user_id':'author','barn_id':'barn','source_id':'src','source_type':'care_evidence','draft_result':certificate})   # a follow-up left unanswered
        unspent=lambda:db.ai_draft_jobs.count_documents({'certificate_filed':{'$exists':True}})
        # The link is advisory: a document always files, and spends the name only while the box holds it as saved.
        for request_id,link,issuer in (('edited','job-1','Dr. Bell'),('not-theirs','job-other','Dr. Pell')):
            filed=await c.post('/api/editor-commands/document_editor_upload/attach',json={**body,'request_id':request_id,'data':{**body['data'],'certificate_job_id':link,'issuer':issuer}})
            assert filed.status_code==200 and filed.json()['state']=='completed',filed.text
            assert await unspent()==0,request_id
        body['data'].update(certificate_job_id='job-1',kind='cvi')
        result=await c.post('/api/editor-commands/document_editor_upload/attach',json=body);assert result.status_code==200,result.text
        docid=result.json()['result']['id'];assert result.json()['state']=='completed'
        filed=await db.horse_documents.find_one({'id':docid});assert (filed['issuer'],filed['issuer_entry'])==('Dr. Pell','typed')
        assert filed['filed_owner_side_ids']==['author'] and filed['filed_name_withheld_later'] is False   # FD11: the owner side when filed
        spent={row['id']:row.get('certificate_filed') async for row in db.ai_draft_jobs.find({})}
        filed_as={'document_id':docid,'veterinarian_name':'Dr. Pell'}
        assert spent=={'job-1':filed_as,'job-2':filed_as,'job-3':filed_as,'job-other':None}   # the person's word on the kind stands over the model's
        again=await c.post('/api/editor-commands/document_editor_upload/attach',json={**body,'request_id':'another','data':{**body['data'],'certificate_job_id':'job-2'}})
        assert again.json()['state']=='completed',again.text
        assert {row['id']:row.get('certificate_filed') async for row in db.ai_draft_jobs.find({})}==spent
        assert (await c.get('/api/editor-commands/document_editor_upload/attach/attach-request')).json()['state']=='completed'
        assert (await c.get(f'/api/horses/horse/documents/{docid}/download')).content==b'%PDF private original file'
        key=identity(actor,'document_editor_upload','attach','attach-request')
        await db.registered_editor_command_receipts.update_one(key,{'$set':{'state':'pending'},'$unset':{'result':''}})
        assert (await c.get('/api/editor-commands/document_editor_upload/attach/attach-request')).json()['state']=='completed'
        assert await db.horse_documents.count_documents({'recovery_request_id':'attach-request'})==1   # the reconcile made no second
        share=await c.post(f'/api/horses/horse/documents/{docid}/share');assert share.status_code==200,share.text
        url=share.json()['url'];assert (await c.get(url)).content==b'%PDF private original file'
        # FF-31-R006: the link's use is audited, naming the link by a hash prefix and never by its token.
        used=[call.kwargs for call in routes.audit.record.await_args_list if call.kwargs.get('action')=='horse.document.shared_read']
        assert len(used)==1 and used[0]['user'] is None and used[0]['resource_id']==docid and used[0]['barn_id']=='barn'
        assert used[0]['metadata']['shared_by']==actor['id'] and len(used[0]['metadata']['link_id'])==16
        from core import audit as audit_core
        token=url.rsplit('/',1)[1]
        assert token.lower() not in str(audit_core.build_entry(**used[0])).lower()   # the whole stored row (emails are lowercased)
        assert url.rsplit('/',1)[1] not in str(await db.private_document_share_links.find().to_list(10))
        await db.horse_documents.update_one({'id':docid},{'$set':{'status':'revoked'}})
        assert (await c.get(url)).status_code in {404,409}
        # a refused read is not recorded as a use: the row is written only after every check passes
        assert sum(call.kwargs.get('action')=='horse.document.shared_read' for call in routes.audit.record.await_args_list)==1
        actor['id']='other';assert (await c.get(f'/api/horses/horse/documents/{docid}/download')).status_code==404
    scenario(run)

def test_closure_file_pagination_freezes_lifetime_history_and_does_not_revive_expired_code():
    async def run(c,db,actor):
        opened,attachment,path,manifest,chunk=await setup_file(c)
        template=await db.private_recovery_attachments.find_one({'draft_id':opened['draft_id']})
        meta={'name':'history.pdf','type':'application/pdf','size':4,'sha256':hashlib.sha256(b'test').hexdigest(),'chunks':1}
        copies=[]
        for _ in range(105):
            item=str(uuid4());copies.append({**template,'_id':opened['draft_id']+':'+item,'attachment_id':item,'manifest':cipher(opened,item,'manifest',json.dumps(meta).encode())})
        await db.private_recovery_attachments.insert_many(copies)
        exported=await c.get('/api/account/private-export');assert exported.status_code==200,exported.text
        first=exported.json()['drafts'][0];assert len(first['attachments'])==100 and first['attachments_next_after']
        page=await c.get('/api'+first['attachments_page_path'],params={'after':first['attachments_next_after']});assert len(page.json()['items'])==6
        prepared=await c.post('/api/account/private-closure-export',json={});assert prepared.status_code==200,prepared.text
        token=prepared.json()['recovery_code'];result=await c.post('/api/account/private-closure-export/download',json={'recovery_code':token})
        draft=result.json()['drafts'][0];assert len(draft['attachments'])==100 and draft['attachments_next_after']
        nextpage=await c.post('/api/account/private-closure-export/'+opened['draft_id']+'/attachments',json={'recovery_code':token,'after':draft['attachments_next_after']})
        assert len(nextpage.json()['items'])==6 and nextpage.json()['next_after'] is None
        assert (await c.post(f"/api/account/private-closure-export/{opened['draft_id']}/{attachment}/download",json={'recovery_code':token})).content==b'%PDF private original file'
        await db.private_recovery_closure_exports.update_many({}, {'$set':{'expires_before_closure_at':(datetime.now(timezone.utc)-timedelta(days=1)).isoformat()}})
        await db.users.insert_one({'id':'author','deleted_at':datetime.now(timezone.utc).isoformat()})
        assert (await c.post('/api/account/private-closure-export/download',json={'recovery_code':token})).status_code==410
    scenario(run)


def test_backup_evidence_requires_complete_current_key_pair_and_stays_a_review_blocker():
    async def run(c,db,actor):
        opened,attachment,path,_,_=await setup_file(c)
        actor['platform_role']='super_admin';actor['_privileged_session']=proven_verdict()
        row=await db.private_input_recovery.find_one({'draft_id':opened['draft_id']})
        key_id=row['wrapped_key']['key_id']
        body={'backup_id':'synthetic-backup-1','draft_ids':[opened['draft_id']],
              'evidence_reference':'synthetic local backup manifest','evidence_sha256':'a'*64,
              'ciphertext_included':True,'wrapped_keys_included':True,'wrapping_key_ids':[key_id]}
        url='/api/admin/retention/recovery/backups'
        assert (await c.post(url,json={**body,'wrapped_keys_included':False})).status_code==422
        assert (await c.post(url,json={**body,'wrapping_key_ids':['missing-key']})).status_code==409
        assert await db.private_recovery_backup_evidence.count_documents({})==0
        response=await c.post(url,json=body);assert response.status_code==200,response.text
        assert response.json()['verification']=='operator_supplied_evidence_not_live_restore_proof'
        assert response.json()['physical_deletion_authorized'] is False
        assert (await c.post(url,json=body)).status_code==200
        assert (await c.post(url,json={**body,'evidence_sha256':'b'*64})).status_code==409
        assert await db.private_recovery_backup_evidence.count_documents({})==1
        proposal=await c.post('/api/admin/retention/recovery/proposals',json={'draft_ids':[opened['draft_id']]})
        assert 'retained_backup_key_dependency' in proposal.json()['items'][0]['blockers']
        assert (await c.get(path+'/export')).content==b'%PDF private original file'
        actor.pop('platform_role');actor.pop('_privileged_session',None)
        assert (await c.post(url,json=body)).status_code==403
    scenario(run)


def test_document_projection_repairs_request_notice_and_decision_without_repeat(monkeypatch):
    from routes import horse_documents as routes
    from fastapi import HTTPException
    async def run(c,db,actor):
        await db.horses.insert_one({'id':'horse','barn_id':'barn','owner_id':'owner','name':'Valencia'})
        await db.users.insert_many([dict(actor),{'id':'owner','barn_id':'barn','role':'horse_owner'}])
        c._transport.app.include_router(routes.build_router(db=db,get_current_user=lambda:actor),prefix='/api')
        def body(action,data):return {'request_id':'document-'+action,'base_version':'new','context':{'subject_id':'horse','source_version':'everyday-editor:v1'},'data':data}
        cls=type(db.notifications);original=cls.update_one
        async def outage(collection,*args,**kwargs):
            if collection.name=='notifications':raise HTTPException(503,'Synthetic inbox unavailable')
            return await original(collection,*args,**kwargs)
        monkeypatch.setattr(cls,'update_one',outage)
        response=await c.post('/api/editor-commands/document_editor_request/request',json=body('request',{'kind':'coggins_eia','note':'Please provide the current result'}));assert response.status_code==503,response.text
        assert await db.horse_document_requests.count_documents({})==1
        monkeypatch.setattr(cls,'update_one',original)
        receipt=await c.get('/api/editor-commands/document_editor_request/request/document-request');assert receipt.json()['state']=='completed',receipt.text
        assert await db.notifications.count_documents({'event_type':'document.requested'})==1
        assert (await c.get('/api/editor-commands/document_editor_request/request/document-request')).json()['state']=='completed'
        assert await db.notifications.count_documents({})==1
        request=await db.horse_document_requests.find_one({})
        response=await c.post('/api/editor-commands/document_editor_reason/cancel',json=body('cancel',{'document_id':request['id'],'reason':'No longer needed'}));assert response.status_code==200,response.text
        from core.editor_commands import identity
        await db.registered_editor_command_receipts.update_one(identity(actor,'document_editor_reason','cancel','document-cancel'),{'$set':{'state':'pending'},'$unset':{'result':''}})
        assert (await c.get('/api/editor-commands/document_editor_reason/cancel/document-cancel')).json()['state']=='completed'
        assert (await db.horse_document_requests.find_one({}))['status']=='cancelled'
        listing=await c.get('/api/horses/horse/document-requests');assert listing.status_code==200,listing.text
        assert 'document_editor_effects' not in listing.text
    scenario(run)


def test_document_attach_repairs_partial_fulfillment_and_never_retires_newer_source(monkeypatch):
    from routes import horse_documents as routes
    from fastapi import HTTPException
    async def run(c,db,actor):
        actor.update(role='horse_owner',full_name='Owner')
        await db.horses.insert_one({'id':'horse','barn_id':'barn','owner_id':'author','name':'Valencia'})
        await db.users.insert_many([dict(actor),{'id':'manager','barn_id':'barn','role':'barn_manager'}])
        await db.horse_documents.insert_one({'id':'old','horse_id':'horse','barn_id':'barn','kind':'coggins_eia','status':'uploaded'})
        await db.horse_document_requests.insert_one({'id':'request','horse_id':'horse','barn_id':'barn','kind':'coggins_eia','status':'open'})
        c._transport.app.include_router(routes.build_router(db=db,get_current_user=lambda:actor),prefix='/api')
        opened,attachment,_,_,_=await setup_file(c,'document_editor_upload','horse',source='everyday-editor:v1')
        body={'request_id':'partial-attach','base_version':'new','context':{'subject_id':'horse','source_version':'everyday-editor:v1'},'data':{'kind':'coggins_eia','private_draft_id':opened['draft_id'],'private_attachment_id':attachment,'supersedes_document_id':'old','correction_reason':'Renewed result'}}
        cls=type(db.notifications);original=cls.update_one
        async def outage(collection,*args,**kwargs):
            if collection.name=='notifications':raise HTTPException(503,'Synthetic inbox unavailable')
            return await original(collection,*args,**kwargs)
        monkeypatch.setattr(cls,'update_one',outage)
        response=await c.post('/api/editor-commands/document_editor_upload/attach',json=body);assert response.status_code==503,response.text
        assert (await db.horse_documents.find_one({'id':'old'}))['status']=='superseded'
        assert (await db.horse_document_requests.find_one({'id':'request'}))['status']=='fulfilled'
        pending=await db.horse_documents.find_one({'recovery_request_id':'partial-attach'});assert pending['status']=='upload_pending'
        monkeypatch.setattr(cls,'update_one',original)
        receipt=await c.get('/api/editor-commands/document_editor_upload/attach/partial-attach');assert receipt.json()['state']=='completed',receipt.text
        assert (await db.horse_documents.find_one({'id':pending['id']}))['status']=='uploaded'
        assert await db.notifications.count_documents({'event_type':'document.request_fulfilled'})==1
        assert (await c.get('/api/editor-commands/document_editor_upload/attach/partial-attach')).json()['state']=='completed'
        assert await db.notifications.count_documents({})==1
    scenario(run)


@pytest.mark.parametrize('action,status',[('decline','uploaded'),('revoke','declined')])
def test_document_decision_notice_outage_recovers_once(monkeypatch,action,status):
    from routes import horse_documents as routes
    from fastapi import HTTPException
    async def run(c,db,actor):
        await db.horses.insert_one({'id':'horse','barn_id':'barn','owner_id':'owner','name':'Valencia'})
        await db.horse_documents.insert_one({'id':'document','horse_id':'horse','barn_id':'barn','kind':'coggins_eia','status':status})
        c._transport.app.include_router(routes.build_router(db=db,get_current_user=lambda:actor),prefix='/api')
        cls=type(db.notifications);original=cls.update_one
        async def outage(collection,*args,**kwargs):
            if collection.name=='notifications':raise HTTPException(503,'Synthetic inbox unavailable')
            return await original(collection,*args,**kwargs)
        monkeypatch.setattr(cls,'update_one',outage)
        body={'request_id':'decision-'+action,'base_version':'new','context':{'subject_id':'horse','source_version':'everyday-editor:v1'},'data':{'document_id':'document','reason':'Current certificate must be replaced'}}
        response=await c.post('/api/editor-commands/document_editor_reason/'+action,json=body);assert response.status_code==503,response.text
        changed=await db.horse_documents.find_one({'id':'document'});assert changed['status']=={'decline':'declined','revoke':'revoked'}[action]
        monkeypatch.setattr(cls,'update_one',original)
        path='/api/editor-commands/document_editor_reason/'+action+'/decision-'+action
        assert (await c.get(path)).json()['state']=='completed'
        assert (await c.get(path)).json()['state']=='completed'
        assert await db.notifications.count_documents({'event_id':'document'})==1
    scenario(run)


def test_attachment_phase_cas_preserves_concurrently_changed_correction_source(monkeypatch):
    from routes import horse_documents as routes
    async def run(c,db,actor):
        actor['role']='horse_owner'
        await db.horses.insert_one({'id':'horse','barn_id':'barn','owner_id':'author'})
        await db.horse_documents.insert_one({'id':'old','horse_id':'horse','barn_id':'barn','kind':'coggins_eia','status':'uploaded'})
        c._transport.app.include_router(routes.build_router(db=db,get_current_user=lambda:actor),prefix='/api')
        opened,attachment,_,_,_=await setup_file(c,'document_editor_upload','horse',source='everyday-editor:v1')
        cls=type(db.horse_documents);original=cls.update_one;armed=True
        async def change_source(collection,query,update,**kwargs):
            nonlocal armed
            if armed and collection.name=='horse_documents' and update.get('$set',{}).get('status')=='superseded':
                armed=False;await original(collection,{'id':'old'},{'$set':{'issuer':'Newer source issuer'}})
            return await original(collection,query,update,**kwargs)
        monkeypatch.setattr(cls,'update_one',change_source)
        body={'request_id':'correction-race','base_version':'new','context':{'subject_id':'horse','source_version':'everyday-editor:v1'},'data':{'kind':'coggins_eia','private_draft_id':opened['draft_id'],'private_attachment_id':attachment,'supersedes_document_id':'old','correction_reason':'Renewed result'}}
        result=await c.post('/api/editor-commands/document_editor_upload/attach',json=body);assert result.status_code==409,result.text
        assert (await db.horse_documents.find_one({'id':'old'}))['status']=='uploaded'
        assert (await c.get('/api/editor-commands/document_editor_upload/attach/correction-race')).status_code==409
        assert (await db.horse_documents.find_one({'recovery_request_id':'correction-race'}))['status']=='upload_pending'
        assert await db.notifications.count_documents({})==0
    scenario(run)
