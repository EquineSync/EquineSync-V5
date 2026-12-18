"""Private raw preferences/request inputs; consent and OTP are never snapshots."""
from fastapi import HTTPException
from core import barn_scope
from core.billing_workspace import is_personal_row
from core.permissions import can,require,require_platform_role
from core.tenancy import resolve_barn_id
FORM_FIELDS={
 'notification_preferences':{'inbox_enabled','email_enabled','push_enabled','digest_enabled','inbox_rules','email_rules'},
 'notification_barn_clock':{'timezone','quiet_hours_enabled','quiet_hours_start','quiet_hours_end'},
 'paperwork_renewal':{'paperwork_renewal_days'},
 'notification_sms_proof':{'phone_number'},
 'service_request_editor':{'horse_id','type','details','arena_name','requested_date','requested_time','rental_duration'},
 'service_decision_notice':{'target_id','reason'},'service_decision_portal':{'target_id','reason'},
}
FIELDS={key:{'form','baseVersion','pendingCreate'} for key in FORM_FIELDS}
ACTIONS={'notification_preferences':{'save'},'notification_barn_clock':{'save'},'notification_sms_proof':{'send'},'service_request_editor':{'create','create_owner_request'},'service_decision_notice':{'approve','decline'},'service_decision_portal':{'approve','decline'}}
ACTIONS['paperwork_renewal']={'save'}

async def require_paperwork_renewal(db, user):
    require(user, 'barn:manage')
    barn_id = resolve_barn_id(user)
    row = await db.barns.find_one({'id': barn_id}, {'billing_scope': 1, 'account_type': 1})
    if is_personal_row({**(row or {}), 'id': barn_id}):
        raise HTTPException(403, 'Paperwork renewal is available in a facility.')


async def authorize(db,user,context):
    adapter=context.get('adapter')
    if adapter not in FIELDS or context.get('source_version')!='everyday-editor:v1' or context.get('subject_id')!=resolve_barn_id(user) or context.get('record_id'):raise HTTPException(403,'This editor context is not available.')
    if adapter=='notification_barn_clock':barn_scope.require_barn_management(user)
    if adapter=='paperwork_renewal':await require_paperwork_renewal(db,user)
    if adapter=='notification_sms_proof':require_platform_role(user,'super_admin','platform_admin')
    # Either decision admits the editor's source, drafts and receipts; each command asks for its own action in its
    # preflight, before it looks or claims (core/service_editor_commands). Before, decline was asked whichever action
    # was sent, so an approve-only holder could not approve here.
    if adapter.startswith('service_decision_') and not (can(user,'service_request:approve') or can(user,'service_request:decline')):require(user,'service_request:decline')

def validate_payload(adapter,payload,context=None):
    from core.input_recovery import _object
    _object(payload,FIELDS[adapter]);form=payload.get('form',{});_object(form,FORM_FIELDS[adapter])
    if payload.get('baseVersion') is not None and not isinstance(payload['baseVersion'],str):raise HTTPException(422,'Invalid source version')
    pending=payload.get('pendingCreate')
    if pending is not None:
        _object(pending,{'request_id','action','state'})
        if pending.get('action') not in ACTIONS[adapter] or pending.get('state') not in {'unknown','pending'} or not isinstance(pending.get('request_id'),str) or not 6<=len(pending['request_id'])<=128:raise HTTPException(422,'Invalid notification command reference')
