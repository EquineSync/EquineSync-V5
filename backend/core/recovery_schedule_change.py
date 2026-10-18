"""Encrypted raw scheduling input; recovery never restores human confirmation."""
from fastapi import HTTPException
from core.schedule_change_proposals import SCHEMA, Confirm, authorize as current_authority
from core.tenancy import resolve_barn_id
FIELDS = {'schedule_change_review': {'form', 'pendingConfirmation'}}
FORM_FIELDS = {}


def invalid():
    raise HTTPException(422, 'Invalid private schedule proposal input.')


def validate_payload(adapter, payload, context=None):
    form = payload.get('form', {})
    if not isinstance(form, dict) or set(form) - {'job_id', 'lesson_id', 'candidate_index', 'proposed_date', 'proposed_time', 'duration_min', 'arena_name', 'reason'}: invalid()
    if any(not isinstance(v, str) or len(v) > (2000 if k == 'reason' else 100) for k, v in form.items()): invalid()
    pending = payload.get('pendingConfirmation')
    if pending is not None:
        if not isinstance(pending, dict) or set(pending) != {'body'}: invalid()
        try: Confirm.model_validate(pending['body'])
        except (ValueError, TypeError): invalid()


async def authorize(db, user, context):
    actor, _ = await current_authority(db, user)
    if context.get('source_version') != SCHEMA or context.get('subject_id') != resolve_barn_id(actor) or context.get('record_id') != 'new': invalid()
