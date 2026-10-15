"""Document authoring contexts; current reader and command authority preserved."""
from fastapi import HTTPException
from core import horse_documents as hdocs
from core.permissions import require_permission
from core.tenancy import resolve_barn_id

FORM_FIELDS={
 'document_editor_upload':{'kind','title','issued_at','expires_at','issuer','supersedes_document_id','correction_reason'},
 'document_editor_request':{'kind','note','due_date'},
 'document_editor_reason':{'reason','action','document_id'},
 'document_editor_scan':{'document_type','horse_name','linked_module','notes'},
}
FIELDS={k:{'form','baseVersion','pendingCreate'} for k in FORM_FIELDS}
async def authorize(db,user,context):
    if context.get('source_version')!='everyday-editor:v1':raise HTTPException(422,'Unknown document recovery version')
    if context['adapter']=='document_editor_scan':
        require_permission(user,'integration:write')
        if context.get('subject_id')!=resolve_barn_id(user):raise HTTPException(404,'Document recovery unavailable')
        return
    horse,viewer=await hdocs.resolve_horse_for_reader(db,user,context.get('subject_id'))
    if context['adapter']=='document_editor_upload':hdocs.require_uploader(viewer)
    elif context['adapter']=='document_editor_request':
        if viewer!=hdocs.VIEWER_FACILITY or not hdocs.has_capability(user,'health:write'):raise HTTPException(403,'Barn health staff only')
    elif context['adapter']=='document_editor_reason':
        if viewer not in {hdocs.VIEWER_OWNER,hdocs.VIEWER_FACILITY} or (viewer==hdocs.VIEWER_FACILITY and not hdocs.has_capability(user,'health:write')):raise HTTPException(403,'Document action unavailable')

def validate_payload(adapter,payload,context=None):
    from core.input_recovery import _object
    _object(payload,FIELDS[adapter])
    if 'form' in payload:_object(payload['form'],FORM_FIELDS[adapter])
    if payload.get('pendingCreate') is not None:
        _object(payload['pendingCreate'],{'request_id','action','state'})
        allowed={'document_editor_upload':{'attach'},'document_editor_request':{'request'},'document_editor_reason':{'decline','revoke','cancel'},'document_editor_scan':{'attach'}}
        if payload['pendingCreate'].get('action') not in allowed[adapter]:raise HTTPException(422,'Unknown document command')
