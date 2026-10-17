"""Private billing preparation input; restoration grants no approval."""
from fastapi import HTTPException
from core.ai_invoice_drafts import Bridge, Prepare, Review, Confirm, Scope, ReviewLine, current_actor, SCHEMA
FIELDS = {'preparationId', 'scope', 'sourceSelection', 'edits', 'selected', 'pendingConfirmation', 'issueDate', 'dueDate'}


def invalid():
    raise HTTPException(422, {'code': 'recovery_schema_invalid', 'message': 'Invalid private billing preparation input.'})


def validate(payload):
    if not isinstance(payload, dict) or set(payload) - FIELDS:
        invalid()
    # Raw unfinished date/rate fields must remain recoverable. Full domain
    # validation happens only on an explicit review/submission.
    scope = payload.get('scope') or {}
    if not isinstance(scope, dict) or set(scope) - set(Scope.model_fields):
        invalid()
    edits = payload.get('edits') or {}
    if not isinstance(edits, dict) or len(edits) > 20:
        invalid()
    for edit in edits.values():
        if not isinstance(edit, dict) or set(edit) - set(ReviewLine.model_fields):
            invalid()
    for key in ('sourceSelection', 'selected'):
        values = payload.get(key) or []
        if not isinstance(values, list) or len(values) > 20 or not all(isinstance(v, str) and len(v) <= 100 for v in values):
            invalid()
    pending = payload.get('pendingConfirmation')
    if pending is not None:
        if not isinstance(pending, dict) or set(pending) != {'action', 'body'}:
            invalid()
        model = {'prepare': Prepare, 'review': Review, 'confirm': Confirm}.get(pending['action'])
        if model is None:
            invalid()
        try:
            model.model_validate(pending['body'])
        except (ValueError, TypeError):
            invalid()


async def authorize(db, user, context):
    if context.get('source_version') != SCHEMA:
        invalid()
    await current_actor(db, user)
    if context.get('record_id') not in {'new', None}:
        await Bridge(db).load(user, context['record_id'])
