"""Document authoring contexts; current reader and command authority preserved."""
from fastapi import HTTPException
from core import horse_documents as hdocs
from core.permissions import require_permission
from core.tenancy import resolve_barn_id

FORM_FIELDS={
 'document_editor_upload':{'kind','title','issued_at','expires_at','issuer','certificate_job_id','supersedes_document_id','correction_reason'},
 'document_editor_request':{'kind','note','due_date'},
 'document_editor_reason':{'reason','action','document_id'},
 'document_editor_scan':{'document_type','horse_name','linked_module','notes'},
 # FF-10-R007 slice 3 (CARE_DOCUMENT_REVIEW_ENABLED): accepting a document, over the version read.
 'document_editor_review':{'document_id','uploaded_at','sha256'},
}
# The upload's "expiry: unknown", a draft field only while the review lane is on.
REVIEW_UPLOAD_FIELDS={'expiry'}
FIELDS={k:{'form','baseVersion','pendingCreate'} for k in FORM_FIELDS}
async def authorize(db,user,context):
    if context.get('source_version')!='everyday-editor:v1':raise HTTPException(422,'Unknown document recovery version')
    if context['adapter']=='document_editor_scan':
        require_permission(user,'integration:write')
        if context.get('subject_id')!=resolve_barn_id(user):raise HTTPException(404,'Document recovery unavailable')
        return
    horse,viewer=await hdocs.resolve_horse_for_reader(db,user,context.get('subject_id'),for_review=context['adapter']=='document_editor_review')
    if context['adapter']=='document_editor_upload':hdocs.require_uploader(viewer,user)
    elif context['adapter']=='document_editor_request':
        if viewer!=hdocs.VIEWER_FACILITY or not hdocs.has_capability(user,'health:write'):raise HTTPException(403,'Barn health staff only')
    elif context['adapter']=='document_editor_review':
        from core import care_document_review
        if not care_document_review.enabled():raise HTTPException(404,'Document recovery unavailable')
        if viewer!=hdocs.VIEWER_FACILITY or not await care_document_review.may_review(db,user,horse):raise HTTPException(403,'Barn health staff only')
    elif context['adapter']=='document_editor_reason':
        if viewer not in {hdocs.VIEWER_OWNER,hdocs.VIEWER_FACILITY} or (viewer==hdocs.VIEWER_FACILITY and not hdocs.has_capability(user,'health:write')):raise HTTPException(403,'Document action unavailable')

def validate_payload(adapter,payload,context=None):
    from core.input_recovery import _object
    _object(payload,FIELDS[adapter])
    if 'form' in payload:
        from core import care_document_review
        allowed=FORM_FIELDS[adapter]|(REVIEW_UPLOAD_FIELDS if adapter=='document_editor_upload' and care_document_review.enabled() else set())
        _object(payload['form'],allowed)
    if payload.get('pendingCreate') is not None:
        _object(payload['pendingCreate'],{'request_id','action','state'})
        allowed={'document_editor_upload':{'attach'},'document_editor_request':{'request'},'document_editor_reason':{'decline','revoke','cancel'},'document_editor_scan':{'attach'},'document_editor_review':{'accept'}}
        if payload['pendingCreate'].get('action') not in allowed[adapter]:raise HTTPException(422,'Unknown document command')
