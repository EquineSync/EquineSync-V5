"""Raw care proposal input only. Restoring it never restores approval."""
from fastapi import HTTPException
from core.ai_care_checklists import SCHEMA, Prepare, Review, Checklists, current_care_actor


def invalid():
    raise HTTPException(422, {'code': 'recovery_schema_invalid', 'message': 'Invalid private care proposal input.'})


def validate(adapter, payload):
    def text(value, maximum):
        return value is None or isinstance(value, str) and len(value) <= maximum
    if adapter == 'ai_care_intake':
        if not all(text(payload.get(k), n) for k, n in {'sourceVersion': 64, 'photoVersion': 64,
                'photoJobId': 100, 'suppliedDetails': 3000, 'jobId': 100}.items()): invalid()
        ids = payload.get('sourceIds', [])
        if not isinstance(ids, list) or len(ids) > 8 or not all(isinstance(v, str) and len(v) <= 100 for v in ids): invalid()
        pending, model = payload.get('pendingCreate'), Prepare
    else:
        values = payload.get('clarifications', {})
        if not isinstance(values, dict) or len(values) > 5 or not all(isinstance(k, str) and len(k) <= 100 and isinstance(v, str) and len(v) <= 2000 for k, v in values.items()): invalid()
        pending, model = payload.get('pendingConfirmation'), Review
    if pending is not None:
        if not isinstance(pending, dict) or set(pending) != {'body'}: invalid()
        try: model.model_validate(pending['body'])
        except (ValueError, TypeError): invalid()


async def authorize(db, user, context):
    if context.get('source_version') != SCHEMA: invalid()
    horse = context.get('subject_id')
    await current_care_actor(db, user, horse)
    if context['adapter'] == 'ai_care_intake':
        if context.get('record_id') != 'new': invalid()
    else:
        await Checklists(db).load(user, horse, context.get('record_id'))
