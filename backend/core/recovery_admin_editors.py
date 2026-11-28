"""Private platform administration input, separate from facility roles."""
from fastapi import HTTPException
from core.permissions import require_platform_role
SOURCE_VERSION='everyday-editor:v1'
FORM_FIELDS={
 'admin_assist_editor':{'kind','targetId','reason','caseRef'},
 'admin_emergency_access_editor':{'barnId','reason','summary'},
 'admin_facility_editor':{'name','address','phone','contact_email','timezone','notes'},
 'admin_facility_status_editor':{'category','details'},
 'admin_support_editor':{'note','assignee'},
 'admin_user_action_editor':{'note'},
}
FIELDS={k:{'form','baseVersion','pendingCreate'} for k in FORM_FIELDS}
# Each adapter's own roles: its source, its receipts and, unless its command's row says otherwise, its commands.
ADAPTER_ROLES={'admin_emergency_access_editor':frozenset({'super_admin'}),'admin_facility_editor':frozenset({'super_admin','platform_admin'}),'admin_facility_status_editor':frozenset({'super_admin','platform_admin'}),'admin_support_editor':frozenset({'super_admin','platform_admin','support_admin'}),'admin_user_action_editor':frozenset({'super_admin','platform_admin','support_admin'}),'admin_assist_editor':frozenset({'super_admin','platform_admin','support_admin'})}
async def authorize(db,user,context,roles=None):
    """The adapter's gate and live-role recheck. ``roles`` narrows them for one command (FF-42-R001 H2: a command row
    the switch decides, from ``core.admin_editor_commands.command_roles``): only roles the adapter also allows count.
    Left out, the adapter's own roles apply."""
    adapter=context.get('adapter')
    if adapter not in FIELDS or context.get('source_version')!=SOURCE_VERSION:raise HTTPException(422,'Unknown administration editor.')
    roles=ADAPTER_ROLES[adapter] if roles is None else frozenset(roles)&ADAPTER_ROLES[adapter]
    require_platform_role(user,*roles)
    current=await db.users.find_one({'id':user['id']},{'platform_role':1,'disabled':1,'account_status':1,'status':1})
    if not current or current.get('platform_role') not in roles or current.get('disabled') or current.get('account_status') in {'suspended','deleted'} or current.get('status')=='deleted':raise HTTPException(403,'Current platform authority is required.')
    if adapter in {'admin_assist_editor','admin_emergency_access_editor'}:return
    await target(db,context)

async def target(db,context):
    adapter,subject=context['adapter'],context.get('subject_id')
    if adapter.startswith('admin_facility_'):collection,query='barns',{'id':subject}
    elif adapter=='admin_support_editor':
        from routes.admin_portal._helpers import _resolve_admin_ref
        collection,query='support_tickets',{'_id':_resolve_admin_ref('st',subject)}
    elif adapter=='admin_user_action_editor':collection,query='users',{'id':subject}
    else:raise HTTPException(422,'No administration target.')
    row=await db[collection].find_one(query)
    if not row:raise HTTPException(404,'The administration record is unavailable.')
    return collection,query,row

def validate_payload(adapter,payload,context=None):
    from core.input_recovery import _object
    _object(payload,FIELDS[adapter]);_object(payload.get('form',{}),FORM_FIELDS[adapter])
    if payload.get('pendingCreate') is not None:
        import re
        pending=payload['pendingCreate'];_object(pending,{'request_id','action','state'})
        actions={'admin_facility_editor':{'edit'},'admin_facility_status_editor':{'disable','reenable'},'admin_support_editor':{'notes','assign','status'},'admin_user_action_editor':{'approve','reject','request-info','suspend','reactivate'},'admin_assist_editor':set(),'admin_emergency_access_editor':set()}[adapter]
        if pending.get('action') not in actions or pending.get('state') not in {'sending','unknown','pending'} or not re.fullmatch(r'[A-Za-z0-9_-]{6,128}',pending.get('request_id','')):raise HTTPException(422,'Invalid administration command reference.')
        if context:
            record=context.get('record_id')
            expected=({'notes':'note','assign':'assignment','status':'status'}[pending['action']] if adapter=='admin_support_editor' else pending['action'] if adapter in {'admin_facility_status_editor','admin_user_action_editor'} else None)
            if record!=expected:raise HTTPException(422,'The command reference belongs to another administration editor.')
