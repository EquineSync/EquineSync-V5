"""Private raw inputs for explicit everyday operational editors."""
from fastapi import HTTPException
from core import barn_scope
from core.permissions import require_permission
from core.tenancy import resolve_barn_id, barn_filter

SOURCE_VERSION = 'everyday-editor:v1'
FORM_FIELDS = {
    'workspace_invite': {'full_name', 'email', 'role', 'message'},
    'workspace_invite_action': {'target_id'},
    'workspace_module': {'target_id', 'data'},
}
FIELDS = {adapter: {'form', 'baseVersion', 'pendingCreate'} for adapter in FORM_FIELDS}

async def authorize(db, user, context):
    if context.get('source_version') != SOURCE_VERSION: raise HTTPException(422, 'This editor requires its registered source version.')
    adapter, subject = context['adapter'], context.get('subject_id')
    if adapter in {'workspace_invite','workspace_invite_action'}:
        if subject != resolve_barn_id(user): raise HTTPException(403, 'The invitation belongs to another facility.')
        if user.get('role') != 'trainer': barn_scope.require_barn_management(user)
        if context.get('record_id'): raise HTTPException(422, 'Use the current invitation editor context.')
    elif adapter == 'workspace_module':
        from routes.backlog import MODULES
        if subject not in {'equipment', 'arena-schedule'}: raise HTTPException(422, 'This module editor is not registered.')
        require_permission(user, MODULES[subject]['write_permission'])
        if context.get('record_id'): raise HTTPException(422, 'Use the module action editor context.')
    else: raise HTTPException(422, 'Unknown workspace editor.')


def validate_payload(adapter, payload, context=None):
    from core.input_recovery import _object
    _object(payload, FIELDS[adapter])
    if 'form' in payload: _object(payload['form'], FORM_FIELDS[adapter])
    if payload.get('baseVersion') is not None and not isinstance(payload['baseVersion'], str): raise HTTPException(422,'Invalid source version.')
    if payload.get('pendingCreate') is not None:
        pending = payload['pendingCreate']; _object(pending, {'request_id','action','state'})
        if not isinstance(pending.get('request_id'), str) or not 6 <= len(pending['request_id']) <= 128 or pending.get('state') not in {'unknown','pending'}: raise HTTPException(422,'Invalid action reference.')
    if adapter == 'workspace_module':
        from routes.backlog import MODULES
        mod = MODULES.get((context or {}).get('subject_id'))
        if not mod: raise HTTPException(422,'Unknown module.')
        _object(payload.get('form',{}).get('data',{}), {f['key'] for f in mod['fields']})

async def invitation_source(db, user):
    query = barn_filter(user, {'invited_by_id': user['id']} if user.get('role') == 'trainer' else {})
    # R1(b): the sender receives a hash of these rows (source_version), so they hold only what the sender may see.
    from core.invitation_operations import RESPONSE_PROJECTION
    rows = await db.invites.find(query, RESPONSE_PROJECTION).sort('id', 1).to_list(10001)
    if len(rows) > 10000: raise HTTPException(409, 'The invitation review exceeds its safe bound. Ask support to review this facility.')
    # C47 silent hold: the hash covers each row as its sender reads it (core/invite_holds), never a held send.
    from core import invite_holds
    return [invite_holds.public_invite(row) for row in rows]
