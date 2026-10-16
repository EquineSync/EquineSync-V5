"""Private-file and Founder custody review. No disposal execution endpoint."""
from typing import Literal
from uuid import UUID
from urllib.parse import quote
from fastapi import APIRouter,Depends,Response
from pydantic import BaseModel,ConfigDict,Field
from core.permissions import require_platform_role, require_capability
from core import recovery_custody_operations as custody

class Strict(BaseModel):model_config=ConfigDict(extra='forbid')
class Branch(Strict):
    device_id:str=Field(min_length=6,max_length=128,pattern=r'^[A-Za-z0-9_.:-]+$')
    branch_id:str=Field(min_length=6,max_length=128,pattern=r'^[A-Za-z0-9_.:-]+$')
    revision:int=Field(ge=0,le=2**53-2,strict=True)
    write_id:str=Field(min_length=6,max_length=128,pattern=r'^[A-Za-z0-9_.:-]+$')
    state:Literal['retained','acknowledged','discarded']
class Proposal(Strict):draft_ids:list[UUID]=Field(min_length=1,max_length=100)
class ExportPage(Strict):after:UUID|None=None
class ExportCode(Strict):recovery_code:str=Field(min_length=40,max_length=100,pattern=r'^[A-Za-z0-9_-]+$')
class ExportFiles(ExportCode):after:UUID|None=None
class Evidence(Strict):
    evidence_reference:str=Field(min_length=5,max_length=500)
    evidence_sha256:str=Field(pattern=r'^[0-9a-f]{64}$')
    draft_fingerprint:str=Field(pattern=r'^[0-9a-f]{64}$')
    review_type:Literal['devices','backups']

class BackupEvidence(Strict):
    backup_id:str=Field(min_length=6,max_length=128,pattern=r'^[A-Za-z0-9_.:-]+$')
    draft_ids:list[UUID]=Field(min_length=1,max_length=100)
    evidence_reference:str=Field(min_length=5,max_length=500)
    evidence_sha256:str=Field(pattern=r'^[0-9a-f]{64}$')
    ciphertext_included:bool
    wrapped_keys_included:bool
    wrapping_key_ids:list[str]=Field(min_length=1,max_length=20)


def private(response):response.headers['Cache-Control']='no-store, private';response.headers['Pragma']='no-cache'

def build_router(*,db,get_current_user):
    router=APIRouter(tags=['recovery-custody'])
    @router.post('/recovery-drafts/{draft_id}/branches')
    async def branch(draft_id:UUID,body:Branch,response:Response,user=Depends(get_current_user)):
        private(response);return await custody.record_branch(db,user,str(draft_id),body.model_dump())
    @router.get('/recovery-drafts/{draft_id}/branches')
    async def branches(draft_id:UUID,response:Response,user=Depends(get_current_user)):
        private(response);return await custody.branch_inventory(db,user,str(draft_id))
    @router.get('/recovery-files/{draft_id}/{attachment_id}/task_evidence/{task_id}')
    async def task_file(draft_id:UUID,attachment_id:UUID,task_id:str,user=Depends(get_current_user)):
        from core.recovery_attachments import read_task_file
        meta,content=await read_task_file(db,user,str(draft_id),str(attachment_id),task_id)
        return Response(content,media_type=meta['type'] or 'application/octet-stream',headers={'Cache-Control':'no-store, private','Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['name'])})
    @router.get('/recovery-files/{draft_id}/{attachment_id}/document_scan/{scan_id}', dependencies=[Depends(require_capability('integration:read', get_current_user))])
    async def scan_file(draft_id:UUID,attachment_id:UUID,scan_id:str,user=Depends(get_current_user)):
        from core.permissions import require_permission
        from core.tenancy import resolve_barn_id
        from core.input_recovery import fail
        from core.recovery_attachments import raw_file
        require_permission(user,'integration:read')
        row=await db.document_scan_jobs.find_one({'id':scan_id,'barn_id':resolve_barn_id(user),'private_draft_id':str(draft_id),'private_attachment_id':str(attachment_id),'archived_at':{'$exists':False}})
        if not row:fail(404,'scan_unavailable','Scan unavailable.')
        meta,content=await raw_file(db,str(draft_id),str(attachment_id))
        return Response(content,media_type=meta['type'],headers={'Cache-Control':'no-store, private','Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['name'])})
    @router.get('/account/private-export')
    async def author_export(response:Response,after:UUID|None=None,user=Depends(get_current_user)):
        private(response);return await custody.export_page(db,user,str(after) if after else None)
    @router.get('/account/private-export/{draft_id}/attachments')
    async def export_files(draft_id:UUID,response:Response,after:UUID|None=None,user=Depends(get_current_user)):
        private(response);return await custody.export_attachments_page(db,user,str(draft_id),str(after) if after else None)
    @router.post('/account/private-closure-export')
    async def closure_prepare(body:ExportPage,response:Response,user=Depends(get_current_user)):
        private(response);return await custody.prepare_closure_export(db,user,str(body.after) if body.after else None)
    @router.post('/account/private-closure-export/download')
    async def closure_download(body:ExportCode,response:Response):
        private(response);return await custody.read_closure_export(db,body.recovery_code)
    @router.post('/account/private-closure-export/{draft_id}/attachments')
    async def closure_files(draft_id:UUID,body:ExportFiles,response:Response):
        private(response);return await custody.closure_attachment_page(db,body.recovery_code,str(draft_id),str(body.after) if body.after else None)
    @router.post('/account/private-closure-export/{draft_id}/{attachment_id}/download')
    async def closure_file(draft_id:UUID,attachment_id:UUID,body:ExportCode):
        meta,content=await custody.read_closure_attachment(db,body.recovery_code,str(draft_id),str(attachment_id))
        return Response(content,media_type=meta['type'] or 'application/octet-stream',headers={'Cache-Control':'no-store, private','Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['name'])})
    @router.get('/admin/retention/recovery/proposals')
    async def proposals(response:Response,user=Depends(get_current_user)):
        require_platform_role(user,'super_admin');private(response)
        rows=await db.private_recovery_disposal_proposals.find().sort('created_at',-1).to_list(100)
        return {'items':[custody.public_proposal(r) for r in rows],'physical_deletion_available':False}
    @router.post('/admin/retention/recovery/proposals')
    async def propose(body:Proposal,response:Response,user=Depends(get_current_user)):
        require_platform_role(user,'super_admin');private(response)
        return await custody.create_proposal(db,user,[str(x) for x in body.draft_ids])
    @router.post('/admin/retention/recovery/proposals/{proposal_id}/revalidate')
    async def revalidate(proposal_id:UUID,response:Response,user=Depends(get_current_user)):
        require_platform_role(user,'super_admin');private(response);return await custody.revalidate_proposal(db,str(proposal_id))
    @router.post('/admin/retention/recovery/backups')
    async def backup(body:BackupEvidence,response:Response,user=Depends(get_current_user)):
        require_platform_role(user,'super_admin');private(response)
        from core.input_recovery import fail,now
        if not body.ciphertext_included or not body.wrapped_keys_included:fail(422,'backup_pair_incomplete','The backup evidence must account for both ciphertext and its wrapped keys.')
        pairs=[]
        for draft_id in body.draft_ids:
            row=await db.private_input_recovery.find_one({'draft_id':str(draft_id)})
            key_id=((row or {}).get('wrapped_key') or {}).get('key_id')
            if not row or not key_id or key_id not in body.wrapping_key_ids:fail(409,'backup_key_inventory_incomplete','Review every current wrapping key dependency before recording this backup.')
            pairs.append({'draft_id':str(draft_id),'draft_fingerprint':custody.fingerprint(row),'wrapping_key_id':key_id})
        value={**body.model_dump(mode='json'),'_id':body.backup_id,'pairs':pairs,'state':'retained','recorded_by':user['id'],'recorded_at':now(),'verification':'operator_supplied_evidence_not_live_restore_proof'}
        previous=await db.private_recovery_backup_evidence.find_one({'_id':body.backup_id})
        if previous:
            if any(previous.get(key)!=value[key] for key in ('pairs','evidence_reference','evidence_sha256')):fail(409,'backup_evidence_conflict','This backup reference already has different evidence.')
        else:await db.private_recovery_backup_evidence.insert_one(value)
        return {'recorded':True,'backup_id':body.backup_id,'physical_deletion_authorized':False,'verification':value['verification']}
    @router.post('/admin/retention/recovery/{draft_id}/evidence')
    async def evidence(draft_id:UUID,body:Evidence,response:Response,user=Depends(get_current_user)):
        require_platform_role(user,'super_admin');private(response)
        from core.input_recovery import fail,now
        row=await db.private_input_recovery.find_one({'draft_id':str(draft_id)})
        if not row or custody.fingerprint(row)!=body.draft_fingerprint:fail(409,'custody_source_changed','Review the current draft inventory before recording evidence.')
        collection='private_recovery_device_reviews' if body.review_type=='devices' else 'private_recovery_backup_reviews'
        data={'draft_id':str(draft_id),**body.model_dump(),'status':'reviewed','reviewed_by':user['id'],'reviewed_at':now()}
        await db[collection].update_one({'draft_id':str(draft_id),'draft_fingerprint':body.draft_fingerprint},{'$set':data},upsert=True)
        return {'recorded':True,'physical_deletion_authorized':False}
    from core.document_editor_commands import register_scan
    register_scan(router,db,get_current_user)
    return router
