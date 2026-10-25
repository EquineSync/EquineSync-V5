"""Provider authoring recovery follows live plan and explicit horse grants."""
from fastapi import HTTPException
from core.provider_access import is_provider_user,require_provider_horse_access
from core.provider_entitlements import require_provider_capability
FORM_FIELDS={'provider_client_editor':{'email','message'},'provider_reminder_editor':{'horse_id','kind','interval_days','last_service_date'},'provider_message_editor':{'horse_id','to_user_id','subject','body'},'provider_document_editor':{'horse_id','kind','title'}}
FIELDS={key:{'form','baseVersion','pendingCreate'} for key in FORM_FIELDS}
CAPABILITIES={'provider_client_editor':'client_invites','provider_reminder_editor':'care_reminders','provider_message_editor':'messaging','provider_document_editor':'document_uploads'}
ACTIONS={'provider_client_editor':{'create'},'provider_reminder_editor':{'create'},'provider_message_editor':{'send'},'provider_document_editor':{'attach'}}
async def authorize(db,user,context):
    adapter=context.get('adapter')
    if adapter not in FIELDS or context.get('subject_id')!='provider-dashboard' or context.get('record_id') or context.get('source_version')!='everyday-editor:v1' or not is_provider_user(user):raise HTTPException(403,'This provider editor is unavailable')
    await require_provider_capability(db,user,CAPABILITIES[adapter],resource_type='private_recovery')
async def validate_references(db,user,payload,adapter):
    form=payload.get('form') or {}
    if form.get('horse_id'):await require_provider_horse_access(db,user,form['horse_id'])
    if adapter=='provider_message_editor' and form.get('horse_id') and form.get('to_user_id'):
        from core.provider_messaging import recipients_for_horse
        recipients=await recipients_for_horse(db,user,form['horse_id'])
        if form['to_user_id'] not in recipients['recipient_ids']:raise HTTPException(403,'This recipient is no longer available for the selected horse')
def validate_payload(adapter,payload,context=None):
    from core.input_recovery import _object
    _object(payload,FIELDS[adapter]);_object(payload.get('form',{}),FORM_FIELDS[adapter])
    if payload.get('baseVersion') is not None and not isinstance(payload['baseVersion'],str):raise HTTPException(422,'Invalid source version')
    pending=payload.get('pendingCreate')
    if pending is not None:
        _object(pending,{'request_id','action','state'})
        if pending.get('action') not in ACTIONS[adapter] or pending.get('state') not in {'unknown','pending'} or not isinstance(pending.get('request_id'),str) or not 6<=len(pending['request_id'])<=128:raise HTTPException(422,'Invalid provider action reference')


# Dormant decision contract. Deliberately NOT added to FIELDS/FORM_FIELDS or
# authorize/validate_references dispatch until the shared whole-response API,
# current Identity/HLC facts and all three terminal writers are integrated.
ORIGINAL_SCOPE_ADAPTERS = frozenset({"provider_client_decision_editor"})


def validate_decision_payload(payload, context):
    from core.provider_client_decision_commands import validate_recovery_payload
    return validate_recovery_payload(payload, context)


async def authorize_decision_snapshot(view, *, adapter, reader_id, context, payload, now):
    from core.provider_client_decision_commands import authorize_recovery_snapshot
    return await authorize_recovery_snapshot(
        view, adapter=adapter, reader_id=reader_id, context=context, payload=payload, now=now)
