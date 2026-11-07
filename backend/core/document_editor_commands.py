"""Explicit document commands with private-source byte identity and receipts."""
from pydantic import BaseModel,Field,ConfigDict
from core import horse_documents as docs
from core import recovery_documents as recovery
from core import document_editor_effects as effects
from core.editor_commands import register_editor_command,version
from core.input_recovery import fail,now
from core.recovery_attachments import manifest,decrypt,COLLECTION
from pymongo.errors import DuplicateKeyError
import json

async def record_audit(db,user,request,horse,result,action):
    from core import audit
    await audit.record(action='horse.document.'+action,user=user,request=request,barn_id=horse['barn_id'],resource_type='horse_document',resource_id=result['id'],metadata={'horse_id':horse['id']},_db=db)

class Attach(BaseModel):
    model_config=ConfigDict(extra='forbid')
    private_draft_id:str
    private_attachment_id:str
    kind:str
    title:str=''
    issued_at:str=''
    expires_at:str=''
    issuer:str=''
    certificate_job_id:str=''   # the AI draft whose typed vet's name this uses (routes/ai_assistant.answer_certificate_vet_name)
    supersedes_document_id:str=''
    correction_reason:str=''
    expiry:str=''   # FF-10-R007 slice 3: "unknown" in place of expires_at; refused as unknown while the lane is off
class RequestDocument(BaseModel):
    kind:str
    note:str=''
    due_date:str=''
class Reason(BaseModel):
    reason:str=Field(min_length=1,max_length=1000)
    document_id:str

CERTIFICATE_KINDS={'coggins':'coggins_eia','health_certificate':'cvi'}

async def typed_name_draft(db,user,body,identity):
    """The AI draft whose typed vet's name this document uses. One name, one document, and the certificate kind it was typed
    for: the box is the person's own, so clearing it drops the link."""
    if not body.certificate_job_id or not body.issuer.strip():return None
    job=await db.ai_draft_jobs.find_one({'id':body.certificate_job_id,'user_id':user['id'],'source_type':'care_evidence'},{'_id':0,'id':1,'barn_id':1,'source_id':1,'certificate_answer':1,'draft_result':1})
    answer=(job or {}).get('certificate_answer')
    if not answer:fail(409,'typed_name_unavailable',"That vet's name is no longer on your AI draft. Type it here.")
    if answer.get('filed_document_id') not in (None,identity):fail(409,'typed_name_used',"That vet's name is already on another document. Type it here if this certificate has the same vet.")
    certificate=((job.get('draft_result') or {}).get('care_evidence') or {}).get('certificate') or {}
    if CERTIFICATE_KINDS.get(certificate.get('type'))!=body.kind:fail(409,'typed_name_kind',"That vet's name came from another kind of certificate. Change the type back, or clear Issued by.")
    return job

async def spend_typed_name(db,job,identity):
    """Every answer on this certificate: a follow-up makes a new draft of the same source."""
    same={'source_id':job['source_id']} if job.get('source_id') else {'id':job['id']}
    await db.ai_draft_jobs.update_many({**same,'barn_id':job['barn_id'],'certificate_answer':{'$exists':True}},{'$set':{'certificate_answer.filed_document_id':identity}})

async def attach_preflight(db,user,context,body):
    horse,viewer=await docs.resolve_horse_for_reader(db,user,context['subject_id']);docs.require_uploader(viewer)
    private,key,item=await manifest(db,user,body.private_draft_id,body.private_attachment_id)
    if private['adapter']!='document_editor_upload' or private.get('subject_id')!=horse['id'] or item['state']!='ready':fail(409,'document_source_invalid','Preserve the complete file in this horse document editor first.')
    metadata=json.loads(decrypt(key,private['draft_id'],item['attachment_id'],'manifest',item['manifest']))
    docs.validate_upload('document',metadata['type'],metadata['size'])
    if body.kind not in docs.DOCUMENT_KINDS:fail(422,'document_kind','Choose a supported horse document kind.')
    docs._clean_date(body.issued_at or None,'issued_at');docs._clean_date(body.expires_at or None,'expires_at')
    from core import care_document_review
    care_document_review.refuse_unknown_field_when_off('expiry' in body.model_fields_set)
    care_document_review.upload_fields(body.issued_at,body.expires_at,body.expiry)
    if body.supersedes_document_id:
        prior=await docs._document_on_horse(db,horse,body.supersedes_document_id)
        if prior.get('kind')!=body.kind or prior.get('status') not in {docs.STATUS_UPLOADED,docs.STATUS_DECLINED} or not body.correction_reason.strip():fail(409,'document_correction','Review the current document and explain its correction.')
    return horse,viewer,private,item,metadata


def register(router,db,get_current_user):
    async def preflight(body,user,context,base):await attach_preflight(db,user,context,body)
    async def attach(body,request,user,context,base,request_id):
        horse,viewer,private,item,metadata=await attach_preflight(db,user,context,body)
        identity=version([user['id'],horse['id'],'horse-document',request_id])
        typed_draft=await typed_name_draft(db,user,body,identity)
        dep={'kind':'horse_document','target_id':identity,'state':'accepted','policy':'official_record_controls'}
        await db[COLLECTION].update_one({'_id':item['_id']},{'$addToSet':{'dependencies':dep},'$set':{'dependency_inventory':'official_reference'}})
        row={'_id':identity,'id':identity,'barn_id':horse['barn_id'],'horse_id':horse['id'],'horse_name':horse.get('name'),
             'owner_user_id':horse.get('owner_id'),'kind':body.kind,'title':body.title.strip()[:160] or docs.KIND_LABELS[body.kind],
             'filename':metadata['name'],'mime_type':metadata['type'],'byte_size':metadata['size'],
             'issued_at':docs._clean_date(body.issued_at or None,'issued_at'),'expires_at':docs._clean_date(body.expires_at or None,'expires_at'),
             **docs.issuer_fields(body.issuer),'uploaded_by_user_id':user['id'],'uploaded_by_role':viewer,
             'uploaded_by_name':user.get('full_name'),'status':docs.STATUS_PENDING,'created_at':now(),'uploaded_at':None,
             'storage_provider':'protected_recovery','private_draft_id':private['draft_id'],'private_attachment_id':item['attachment_id'],
             'supersedes_document_id':body.supersedes_document_id or None,'correction_reason':body.correction_reason.strip() or None,
             'recovery_request_id':request_id}
        from core import care_document_review  # FF-10-R007 slice 3: awaiting review, when on
        row.update(care_document_review.upload_fields(body.issued_at,body.expires_at,body.expiry))
        await effects.prepare_attachment(db,user,horse,row,metadata['sha256'])
        try:await db[docs.COLLECTION].insert_one(row)
        except DuplicateKeyError:pass
        if typed_draft:await spend_typed_name(db,typed_draft,identity)
        persisted=await db[docs.COLLECTION].find_one({'id':identity})
        result=await effects.repair(db,docs.COLLECTION,persisted,effects.effect_id(user,'attach',request_id))
        await record_audit(db,user,request,horse,result,'uploaded')
        return result
    async def reconcile(user,context,receipt):
        identity=version([user['id'],context['subject_id'],'horse-document',receipt['request_id']])
        proof=await effects.reconcile(db,user,context['subject_id'],'attach',receipt['request_id'])
        if proof:return proof
        row=await db[docs.COLLECTION].find_one({'id':identity,'uploaded_by_user_id':user['id'],'status':docs.STATUS_UPLOADED})
        return {'state':'completed','result':{'id':identity,'status':row['status']}} if row else None
    register_editor_command(router,db=db,get_current_user=get_current_user,adapter='document_editor_upload',action='attach',model=Attach,authorize=recovery.authorize,execute=attach,preflight=preflight,reconcile=reconcile)
    async def ask_preflight(body,user,context,base):
        horse,viewer=await docs.resolve_horse_for_reader(db,user,context['subject_id'])
        await effects.validate_request(db,user,horse,viewer,body)
    async def ask(body,request,user,context,base,request_id):
        horse,viewer=await docs.resolve_horse_for_reader(db,user,context['subject_id'])
        result=await effects.request_document(db,user,horse,viewer,body,request_id)
        await record_audit(db,user,request,horse,result,'requested')
        return result
    async def reconcile_request(user,context,receipt):return await effects.reconcile(db,user,context['subject_id'],'request',receipt['request_id'])
    register_editor_command(router,db=db,get_current_user=get_current_user,adapter='document_editor_request',action='request',model=RequestDocument,authorize=recovery.authorize,execute=ask,preflight=ask_preflight,reconcile=reconcile_request)
    for action in ('decline','revoke','cancel'):
        def handlers(action):
            async def preflight(body,user,context,base):
                horse,viewer=await docs.resolve_horse_for_reader(db,user,context['subject_id'])
                await effects.reason_source(db,user,horse,viewer,body,action)
            async def execute(body,request,user,context,base,request_id):
                horse,viewer=await docs.resolve_horse_for_reader(db,user,context['subject_id'])
                result=await effects.decide(db,user,horse,viewer,body,action,request_id)
                await record_audit(db,user,request,horse,result,{'decline':'declined','revoke':'revoked','cancel':'request_cancelled'}[action])
                return result
            async def reconcile(user,context,receipt):return await effects.reconcile(db,user,context['subject_id'],action,receipt['request_id'])
            return preflight,execute,reconcile
        preflight,execute,reconcile=handlers(action)
        register_editor_command(router,db=db,get_current_user=get_current_user,adapter='document_editor_reason',action=action,model=Reason,authorize=recovery.authorize,execute=execute,preflight=preflight,reconcile=reconcile)

class AttachScan(BaseModel):
    model_config=ConfigDict(extra='forbid')
    private_draft_id:str
    private_attachment_id:str
    document_type:str
    horse_name:str=''
    linked_module:str='document-scans'
    notes:str=''

def register_scan(router,db,get_current_user):
    async def preflight(body,user,context,base):
        private,key,item=await manifest(db,user,body.private_draft_id,body.private_attachment_id)
        if private['adapter']!='document_editor_scan' or private['subject_id']!=context['subject_id'] or item['state']!='ready':fail(409,'scan_source_invalid','Preserve all scan bytes before adding this record.')
        metadata=json.loads(decrypt(key,private['draft_id'],item['attachment_id'],'manifest',item['manifest']))
        docs.validate_upload('document',metadata['type'],metadata['size'])
    async def execute(body,request,user,context,base,request_id):
        await preflight(body,user,context,base)
        identity=version([user['id'],context['subject_id'],'scan',request_id]);stamp=now()
        row={'_id':identity,'id':identity,'barn_id':context['subject_id'],'created_by':user['id'],'updated_by':user['id'],
             'created_at':stamp,'updated_at':stamp,'data':{'document_type':body.document_type,'horse_name':body.horse_name,
             'file_url':f'/api/recovery-files/{body.private_draft_id}/{body.private_attachment_id}/document_scan/{identity}',
             'linked_module':body.linked_module,'notes':body.notes,'scan_status':'captured'},
             'private_draft_id':body.private_draft_id,'private_attachment_id':body.private_attachment_id,'recovery_request_id':request_id}
        await db[COLLECTION].update_one({'_id':f'{body.private_draft_id}:{body.private_attachment_id}'},{'$addToSet':{'dependencies':{'kind':'document_scan','target_id':identity,'state':'accepted','policy':'official_record_controls'}},'$set':{'dependency_inventory':'official_reference'}})
        await db.document_scan_jobs.update_one({'_id':identity},{'$setOnInsert':row},upsert=True)
        return {'id':identity,'status':'captured'}
    async def reconcile(user,context,receipt):
        identity=version([user['id'],context['subject_id'],'scan',receipt['request_id']]);row=await db.document_scan_jobs.find_one({'_id':identity,'created_by':user['id']})
        return {'state':'completed','result':{'id':identity,'status':'captured'}} if row else None
    register_editor_command(router,db=db,get_current_user=get_current_user,adapter='document_editor_scan',action='attach',model=AttachScan,authorize=recovery.authorize,execute=execute,preflight=preflight,reconcile=reconcile)
