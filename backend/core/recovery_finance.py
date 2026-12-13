"""Private financial/lesson input: current authority is checked on every release.

Confirmation flags and provider credentials are never private form fields.
Recovery is input custody; every consequential command rechecks its own domain
authority, beneficiary, source version and payment readiness.
"""
from fastapi import HTTPException
from core import barn_scope, billing_access, billing_responsibility as br
from core.permissions import require_permission
from core.tenancy import barn_filter, resolve_barn_id

FORM_FIELDS = {
    'finance_catalog': {'draft', 'editing'},
    'finance_recurring': {'form', 'picked', 'move', 'open', 'moveOpen'},
    'trainer_package': {'name', 'description', 'proceeds', 'lesson_credits',
                        'expires', 'expires_after_days', 'at_expiry', 'refund_form'},  # FF-14-R006 credit expiry
    'trainer_package_refund': {'credits', 'reason'},
    'billing_revoke': {'reasons'},
    'lesson_completion': set(),
    'lesson_action': {'reason', 'substituteTrainerId', 'substituteRiderId', 'substituteHorseId', 'newStart', 'newDuration', 'stopSubject'},
    'safety_stop_lift': {'lifting', 'reason'},
    'training_action': {'reason', 'substituteTrainerId', 'substituteHorseId'},
    'rider_financial_identity': {'ageDraft', 'accountDraft'},
    'provider_finance': {'invoice', 'lines', 'payee', 'branding', 'recurring', 'actionFor', 'actionReason', 'refundCents', 'logoAttachment'},
    'financial_reconciliation': {'payment_method', 'received_date', 'kind', 'amount_cents', 'reason', 'evidence_reference', 'related_entry_id', 'credit_note_id', 'legacy_entries'},
    'trainer_financial_operations': {'program_id', 'agreement_id', 'agreement_version', 'service_from', 'service_through', 'due_date', 'grantee_user_id', 'actions', 'source_reference', 'effective_from', 'effective_through', 'grant_revision', 'reason', 'starts_on', 'due_day', 'enabled', 'schedule_revision', 'legacy_invoice_id', 'legacy_source_hash', 'legacy_source_reference', 'legacy_reason'},
    'trainer_legacy_binding': {'program_id', 'agreement_id', 'agreement_version', 'service_from', 'service_through', 'legacy_invoice_id', 'legacy_source_hash', 'legacy_source_reference', 'legacy_reason'},
    'financial_disclosure': {'invoice_id', 'recipient_id', 'source_reference', 'reason', 'effective_through'},
}
FIELDS = {name: {'form', 'baseVersion', 'pendingCreate'} for name in FORM_FIELDS}
SOURCE_VERSION = 'everyday-editor:v1'


def reject(message, status=422):
    raise HTTPException(status, {'code': 'finance_editor_context_invalid', 'message': message})


async def authorize(db, user, context):
    if context.get('source_version') != SOURCE_VERSION:
        reject('Reopen this editor in its current version.')
    if not user.get('id'):
        reject('Sign in to recover this input.', 403)
    # Read current membership; a stale client role is never enough to release
    # billing notes, a minor identity edit, or a provider invoice draft.
    if context.get('adapter') == 'provider_finance':
        member = await db.users.find_one({'id': user['id']}, {'_id': 0})
        if not member or member.get('disabled') or member.get('status') in {'disabled', 'suspended', 'deleted'} or member.get('account_status') in {'disabled', 'suspended', 'deleted'}:
            reject('This provider account is unavailable.', 403)
    else:
        member = await br.member_in_context(db, user, user['id'])
    if member.get('role') != user.get('role'):
        reject('Your current role changed; reopen this editor.', 409)
    adapter = context.get('adapter')
    subject = context.get('subject_id')
    record = context.get('record_id')
    if adapter in {'lesson_action', 'lesson_completion', 'training_action'}:
        require_permission(user, 'training:write')
        collection = 'lessons' if adapter in {'lesson_action','lesson_completion'} else 'training'
        from core import lesson_reach  # call time: harnesses stub core modules
        found = await db[collection].find_one(barn_filter(user, {'id': record}),
                                              {'_id': 0, 'id': 1, **{field: 1 for field in lesson_reach.HORSE_FIELDS}}) if record else None
        if not found:
            reject('The lesson or training session is unavailable.', 404)
        # #1780: the delegator's reach too, for every horse the lesson or session names: its source, command, receipt
        # and private draft. A horse a substitution would add is asked in the command's preflight
        # (core/lesson_substitution_guard.py), for a lesson and a training session alike.
        await lesson_reach.require(db, user, found)
        if adapter == 'lesson_completion':
            if subject != record:
                reject('This completion belongs to its exact lesson.', 409)
            row = await db.lessons.find_one(barn_filter(user, {'id': record}), {'_id':0})
            if user.get('role') == 'trainer':
                from core.barn_grants import cover_grantor_ids
                trainers = [user['id']] + await cover_grantor_ids(db,user)
                if not row or (row.get('trainer_id') not in trainers and row.get('trainer_user_id') not in trainers):
                    reject('The lesson is unavailable for this trainer.', 404)
    elif adapter == 'safety_stop_lift':
        barn_scope.require_barn_management(user)
    elif adapter == 'rider_financial_identity':
        from core.rider_access import RIDER_MANAGE_ROLES
        if user.get('role') not in RIDER_MANAGE_ROLES: reject('Rider management authority is required.', 403)
    elif adapter.startswith('trainer_package'):
        billing_access.require_not_minor(user)
        if user.get('role') != 'trainer': reject('Your trainer account is required.', 403)
        if adapter == 'trainer_package_refund':
            if not record or not await db.trainer_package_purchases.find_one(barn_filter(user, {'id': record, 'trainer_user_id': user['id']}), {'_id': 0, 'id': 1}):
                reject('The package purchase is unavailable.', 404)
    elif adapter == 'provider_finance':
        from core.provider_access import is_provider_user
        if not is_provider_user(user): reject('Service provider account required.', 403)
    elif adapter in {'finance_recurring', 'billing_revoke'}:
        br.require_issuer(user)
    elif adapter in {'trainer_financial_operations', 'trainer_legacy_binding'}:
        from core.trainer_billing_authority import current_actor
        await current_actor(db, user)
        from core.trainer_billing_authority import require_action
        await require_action(db, user, subject, 'read_issuer')
        if user.get('role') not in {'trainer', 'barn_owner', 'barn_manager', 'groom', 'staff', 'working_student'}:
            reject('Current program operating authority is required.', 403)
    elif adapter in {'finance_catalog', 'financial_reconciliation', 'financial_disclosure'}:
        billing_access.require_not_minor(user)
        if user.get('role') not in billing_access.STAFF_ROLES: reject('Current billing authority is required.', 403)
    else:
        reject('This financial editor is not registered.')
    if not subject or not isinstance(subject, str) or len(subject) > 200:
        reject('A registered editor subject is required.')
    if adapter not in {'lesson_action', 'lesson_completion', 'training_action', 'trainer_package_refund', 'financial_reconciliation', 'financial_disclosure'} and record is not None:
        reject('This editor uses a facility-bound workspace.')
    if adapter in {'financial_reconciliation', 'financial_disclosure'}:
        from core.financial_disclosure import require_issuer
        row = await db.invoices.find_one(barn_filter(user, {'id': record}), {'_id': 0})
        if not row: reject('Invoice unavailable.', 404)
        from core import trainer_billing_authority as tba
        if adapter == "financial_reconciliation" and tba.program_bound(row): await tba.require_action(db, user, row["trainer_program_id"], "read_issuer")
        else: await require_issuer(db, user, row)


def validate_payload(adapter, payload, context=None):
    if not isinstance(payload.get('form'), dict) or set(payload['form']) - FORM_FIELDS[adapter]:
        reject('This draft contains unregistered form fields.')
    if not isinstance(payload.get('baseVersion'), (str, type(None))):
        reject('Invalid source version.')
    pending = payload.get('pendingCreate')
    if pending is not None:
        if not isinstance(pending, dict) or set(pending) - {'request_id', 'action', 'state'}:
            reject('Invalid command reference.')
        if not isinstance(pending.get('request_id'), str) or not 8 <= len(pending['request_id']) <= 128:
            reject('Invalid command request identity.')
        if pending.get('state') not in {None, 'pending', 'unknown'} or not isinstance(pending.get('action'), str):
            reject('Invalid command state.')
