"""Fixed financial editor actions bound to their existing domain endpoints.

The registry is code-owned, never a URL or method supplied by a client.
Existing typed bodies and route dependencies remain in effect.
"""
import inspect
from contextvars import ContextVar

EXPECTED_SOURCE = ContextVar("finance_expected_source", default=None)
CURRENT_COMMAND = ContextVar("finance_current_command", default=None)

def stamp_creation(row):
    proof = CURRENT_COMMAND.get()
    if proof: row["editor_proofs"] = [dict(proof)]
    return row

def proven_update(update, *, outcome_state=None):
    proof = CURRENT_COMMAND.get()
    if not proof: return update
    marker = dict(proof)
    if outcome_state is not None:
        marker["outcome_state"] = outcome_state
    return {**update, "$push": {**update.get("$push", {}), "editor_proofs": marker}}

def assert_source_record(collection, row):
    expected = EXPECTED_SOURCE.get()
    if expected is None or collection not in expected: return
    rows = expected[collection]
    rows = rows if isinstance(rows, list) else [rows]
    key = "id" if row.get("id") else "provider_user_id"
    prior = next((item for item in rows if item and item.get(key) == row.get(key)), None)
    if prior is None or any(prior.get(field) != value for field, value in row.items() if field != "_id"):
        raise HTTPException(409, "The source changed after review. Retain your input and review the current record.")

from typing import Optional
from fastapi import Depends, HTTPException
from pydantic import ConfigDict, Field, create_model
from core import recovery_finance as recovery
from core.declared_routes import declared_route, endpoint_parameters
from core.editor_commands import register_editor_command, version
from core.tenancy import barn_filter

SOURCES = {
    'trainer_legacy_binding': [('trainer_billing_programs', {}), ('trainer_billing_agreements', {}), ('trainer_billing_action_grants', {})],
    'trainer_financial_operations': [('trainer_billing_programs', {}), ('trainer_billing_agreements', {}), ('trainer_billing_action_grants', {}), ('trainer_invoice_schedules', {}), ('trainer_invoice_drafts', {})],
    'financial_reconciliation': [('invoices', {})],
    'financial_disclosure': [('invoices', {}), ('financial_disclosure_grants', {})],
    'finance_catalog': [('invoice_quick_items', {})],
    'finance_recurring': [('recurring_charges', {}), ('horses', {}), ('invoice_quick_items', {}), ('barns', ':barn')],
    'trainer_package': [('trainer_packages', 'trainer_user_id')],
    'trainer_package_refund': [('trainer_package_purchases', 'trainer_user_id')],
    'billing_revoke': [('billing_responsibilities', {})],
    'lesson_completion': [('lessons', {})],
    'lesson_action': [('lessons', {})], 'training_action': [('training', {})],
    'safety_stop_lift': [('safety_stops', {})], 'rider_financial_identity': [('riders', {})],
    'provider_finance': [('provider_invoices', 'provider_user_id'), ('provider_recurring_invoices', 'provider_user_id'), ('provider_branding', 'provider_user_id')],
}

# module -> (adapter, action, literal path, method). There is no arbitrary
# forwarding; unavailable endpoints fail registration, not silently succeed.
REGISTRY = {
    'trainer_legacy': [('trainer_legacy_binding', 'legacy_bind', '/billing/trainer-legacy/{invoice_id}/bind', 'POST')],
    'trainer_invoice': [('trainer_financial_operations', 'issue', '/billing/trainer-invoices', 'POST'), ('trainer_financial_operations', 'schedule', '/billing/trainer-invoice-schedules', 'POST'),
        ('trainer_financial_operations', 'draft', '/billing/trainer-invoice-drafts', 'POST'), ('trainer_financial_operations', 'issue_draft', '/billing/trainer-invoice-drafts/{draft_id}/issue', 'POST')],
    'trainer_grants': [('trainer_financial_operations', 'grant', '/billing/trainer-bindings/programs/{program_id}/grants', 'POST'), ('trainer_financial_operations', 'revoke_grant', '/billing/trainer-bindings/grants/{grant_id}/revoke', 'POST')],
    'reconciliation': [
        ('financial_reconciliation', 'adjust', '/invoices/{invoice_id}/financial-adjustments', 'POST'),
        ('financial_reconciliation', 'processor_refund', '/invoices/{invoice_id}/processor-ledger-refund', 'POST'),
        ('financial_reconciliation', 'reconcile_legacy', '/invoices/{invoice_id}/reconcile-legacy', 'POST'),
        ('financial_disclosure', 'grant', '/invoices/{invoice_id}/historical-disclosure', 'POST'),
        ('financial_disclosure', 'revoke', '/billing/historical-disclosures/{grant_id}/revoke', 'POST'),
    ],
    'billing': [
        ('finance_catalog', 'create', '/billing/catalog', 'POST'),
        ('finance_catalog', 'update', '/billing/catalog/{item_id}', 'PATCH'),
    ],
    'recurring': [
        ('finance_recurring', 'create', '/recurring-charges', 'POST'),
        ('finance_recurring', 'stop', '/recurring-charges/{rc_id}/deactivate', 'POST'),
        ('finance_recurring', 'board_move', '/billing/board-moves', 'POST'),
        ('finance_recurring', 'settings', '/billing/settings', 'PUT'),
        ('finance_recurring', 'generate', '/admin/recurring-charges/run', 'POST'),
    ],
    'packages': [
        ('trainer_package', 'create', '/trainer/packages', 'POST'),
        ('trainer_package_refund', 'refund', '/trainer/package-purchases/{purchase_id}/refund', 'POST'),
    ],
    'operations': [
        ('lesson_action', action, '/lessons/{lesson_id}/' + action, 'POST') for action in ('cancel', 'reschedule', 'substitute', 'safety-stop')
    ] + [('lesson_completion', action, '/lessons/{lesson_id}/' + action, 'POST') for action in ('complete','reopen')] + [('safety_stop_lift', 'lift', '/safety-stops/{stop_id}/lift', 'POST')]
      + [('training_action', action, '/training/{training_id}/' + action, 'POST') for action in ('cancel', 'substitute')],
    'care': [
        ('rider_financial_identity', action, '/riders/{rider_id}/' + action, 'PUT') for action in ('age', 'account')
    ],
    'responsibility': [('billing_revoke', 'revoke', '/billing/responsibilities/{assignment_id}/revoke', 'POST')],
    'provider': [
        ('provider_finance', 'create', '/service-provider/invoices', 'POST'),
        ('provider_finance', 'void', '/service-provider/invoices/{invoice_id}/void', 'POST'),
        ('provider_finance', 'refund', '/service-provider/invoices/{invoice_id}/refund', 'POST'),
        ('provider_finance', 'branding', '/service-provider/branding', 'PUT'),
        ('provider_finance', 'recurring', '/service-provider/recurring-invoices', 'POST'),
        ('provider_finance', 'pause', '/service-provider/recurring-invoices/{template_id}/pause', 'POST'),
        ('provider_finance', 'resume', '/service-provider/recurring-invoices/{template_id}/resume', 'POST'),
        ('provider_finance', 'delete_recurring', '/service-provider/recurring-invoices/{template_id}', 'DELETE'),
        ('provider_finance', 'delete_logo', '/service-provider/branding/logo', 'DELETE'),
        ('provider_finance', 'confirm_logo', '/service-provider/branding/logo/confirm', 'POST'),
    ],
}


async def source_records(db, user, context):
    await recovery.authorize(db, user, context)
    rows = {}
    for collection, scope in SOURCES[context['adapter']]:
        if scope == ':barn':
            from core.tenancy import resolve_barn_id
            rows[collection] = await db.barns.find_one({'id': resolve_barn_id(user)}, {'_id': 0, 'id': 1, 'billing_settings': 1})
            continue
        query = {scope: user['id']} if isinstance(scope, str) else dict(scope)
        if context['adapter'] in {'trainer_financial_operations', 'trainer_legacy_binding'}:
            query['id' if collection == 'trainer_billing_programs' else 'program_id'] = context['subject_id']
        if context.get('record_id'): query['invoice_id' if collection == 'financial_disclosure_grants' else 'id'] = context['record_id']
        scope = query if context['adapter'] in {'provider_finance', 'trainer_package', 'trainer_package_refund'} else barn_filter(user, query)
        rows[collection] = await db[collection].find(scope, {'_id': 0}).sort('id', 1).to_list(length=10001)
        if len(rows[collection])>10000: raise HTTPException(409, 'The source inventory requires a bounded review before editing.')
    return rows


async def source(db, user, context):
    return version(await source_records(db, user, context))


def register(router, db, get_current_user, module, declared_in=None):
    # Routes are found on the router that declares them (``declared_in`` when a
    # child router declares them), never on a parent that merely includes it:
    # FastAPI 0.137+ does not copy included routes into the parent.
    adapters = set()
    for adapter, action, path, method in REGISTRY[module]:
        try: route = declared_route(declared_in or router, path, method)
        except RuntimeError as error: raise ValueError(f'Missing registered financial action: {method} {path}') from error
        adapters.add(adapter)
        _register_action(router, db, get_current_user, adapter, action, route)
    for adapter in adapters:
        # Shared adapters (program issuance and grants) have one canonical
        # source endpoint in the assembled app, independent of router order.
        source_owner = next(name for name, entries in REGISTRY.items() if any(item[0] == adapter for item in entries))
        if module == source_owner:
            _register_source(router, db, get_current_user, adapter)


def _register_source(router, db, get_current_user, adapter):
    async def get_source(subject_id: str, record_id: Optional[str] = None, review: bool = False, user=Depends(get_current_user)):
        context = {'adapter': adapter, 'subject_id': subject_id, 'record_id': record_id, 'source_version': recovery.SOURCE_VERSION}
        records = await source_records(db, user, context)
        result = {'source_version': version(records)}
        if review:
            allowed = {'id','description','name','full_name','status','active','enabled','revision','version','owner_id','provider_user_id','trainer_user_id','program_id','agreement_id','agreement_version','grantee_user_id','actions','effective_from','effective_through','price_cents','cadence','currency','total','due_date','unit_amount','quantity','items','discount','tax_rate','day_of_month','due_days','start_date','end_date','payer_assignment_id','payer_assignment_version','pending_adjustments','completed','completed_at','cancelled','start_time','duration_minutes','trainer_id','rider_id','horse_id','account_user_id','minor_status','lesson_credits_total','lesson_credits_remaining','refunded_amount_cents','refunded_credits','settlement_status','amount_paid','paid_amount','credit_applied','amount_remaining','billing_settings','display_name','business_name','remittance_text','recipient_id','invoice_id','reason','reason_ended','source_reference','starts_on','due_day'}
            if adapter == 'lesson_completion':
                allowed = {'rider_name','horse_name','trainer_name','start_time','duration_min','completed','cancelled','substitution_state','status'}
            result['review'] = [{'label': collection.replace('_', ' '), 'values': {k:v for k,v in row.items() if k in allowed}} for collection, values in records.items() for row in (values if isinstance(values,list) else [values]) if row]
        return result
    router.add_api_route('/editor-sources/' + adapter, get_source, methods=['GET'])


def _register_action(router, db, get_current_user, adapter, action, route):
    params = inspect.signature(route.endpoint).parameters
    # A returned dependency cannot be bypassed by manually invoking the endpoint.
    # Current registered routes have only the user dependency; fail closed if
    # a future endpoint adds another injected argument. Decorator gates remain
    # dependencies of the registered POST and receipt GET.
    shape = endpoint_parameters(route)
    unsupported = [name for name in shape.dependencies if name != 'user']
    if unsupported: raise ValueError(f'Unsupported injected finance dependencies: {unsupported}')
    path_names = shape.path
    body_name, body_type = shape.body or (None, dict)
    model = create_model('Finance_' + adapter + '_' + action, __config__=ConfigDict(extra='forbid'),
                         target_id=(Optional[str], Field(default=None, max_length=128)), payload=(body_type, ...))
    async def authorize(database, user, context):
        await recovery.authorize(database, user, context)
    async def preflight(parsed, user, context, base_version):
        if bool(path_names) != bool(parsed.target_id): raise HTTPException(422, 'This action requires its exact target')
        if adapter in {'trainer_financial_operations', 'trainer_legacy_binding'}:
            if action in {'issue', 'schedule', 'legacy_bind', 'draft', 'issue_draft'} and parsed.payload.program_id != context['subject_id']: raise HTTPException(409, 'The selected program changed')
            if action == 'grant' and parsed.target_id != context['subject_id']: raise HTTPException(409, 'The selected program changed')
        if adapter == 'financial_disclosure' and action == 'revoke':
            if not await db.financial_disclosure_grants.find_one(barn_filter(user, {'id': parsed.target_id, 'invoice_id': context['record_id']}), {'_id': 0, 'id': 1}): raise HTTPException(409, 'The disclosure does not belong to this invoice')
        elif context.get('record_id') and parsed.target_id != context['record_id']: raise HTTPException(409, 'The action target differs from the editor')
        if adapter == 'financial_reconciliation':
            # Reject missing/invalid evidence before a new outer command becomes pending.
            # Completed historical commands are replayed before this preflight.
            from core.financial_journal import external_payment_metadata
            if action == 'adjust':
                external_payment_metadata(parsed.payload.model_dump(mode='json'), required=parsed.payload.kind == 'external_payment')
            elif action == 'reconcile_legacy':
                for entry in parsed.payload.entries:
                    external_payment_metadata(entry.model_dump(mode='json'))
        if adapter == 'lesson_completion' and parsed.payload.model_dump(exclude_none=True):
            raise HTTPException(422,'Review this delivery action without additional fields.')
        expected = await source_records(db, user, context)
        if base_version != version(expected):
            raise HTTPException(409, 'The source changed. Retain your input and review the current record before submitting.')
        if adapter == 'trainer_financial_operations' and action in {'draft', 'issue_draft'}:
            from core import trainer_invoice_drafts
            if action == 'draft':
                await trainer_invoice_drafts.current_terms(db, user, parsed.payload.model_dump(mode='json'), action='draft_invoice')
            else:
                await trainer_invoice_drafts.selected(db, user, parsed.target_id, parsed.payload.model_dump(mode='json'))
        if adapter == 'financial_reconciliation' and action == 'adjust' and parsed.payload.kind == 'external_payment':
            from core.financial_journal import reject_duplicate_payment_reference
            for invoice in expected.get('invoices', []):
                if invoice['id'] == parsed.target_id:
                    reject_duplicate_payment_reference(invoice, parsed.payload.evidence_reference)
        if adapter == 'lesson_action' and action == 'reschedule':
            # A refused time is a rejected command, never one left pending (core/lesson_reschedule_guard.py).
            from core import lesson_reschedule_guard
            selected = next((row for row in expected.get('lessons', []) if row.get('id') == parsed.target_id), None)
            # Only for a lesson this user may move: another trainer's lesson is the route's 404, never a conflict answer.
            if selected and not (selected.get('cancelled') or selected.get('completed') or selected.get('status') == 'cancelled') \
                    and await lesson_reschedule_guard.in_scope(router, user, selected['id']):
                await lesson_reschedule_guard.check(router, user, selected, parsed.payload.start_time,
                                                    parsed.payload.duration_min or selected.get('duration_min'))
        if adapter == 'lesson_action' and action == 'substitute':
            # A refused substitution is a rejected command, never one left pending (core/lesson_substitution_guard.py).
            from core import lesson_substitution_guard
            selected = next((row for row in expected.get('lessons', []) if row.get('id') == parsed.target_id), None)
            # Only for a lesson this user may change: another trainer's lesson is the route's 404, never a refusal.
            if selected and await lesson_substitution_guard.in_scope(router, user, selected['id']):
                await lesson_substitution_guard.check(router, user, selected, parsed.payload)
        from core import lesson_reach
        if adapter == 'training_action' and action == 'substitute' and lesson_reach.asked(user):
            # #1780: a horse out of a delegate's reach is a rejected command too, never one left pending
            # (core/lesson_substitution_guard.py). Asked only of a delegate with the switch on (whose scope is the whole
            # barn), so everyone else's command is as before; the session's own checks stay the route's.
            from core import lesson_substitution_guard
            selected = next((row for row in expected.get('training', []) if row.get('id') == parsed.target_id), None)
            if selected:
                await lesson_substitution_guard.check_training_reach(router, user, selected, parsed.payload)
        if adapter == 'lesson_completion' and action == 'complete':
            from core import lesson_coverage_safety as coverage
            selected = next((row for row in expected.get('lessons', []) if row.get('id') == parsed.target_id), None)
            if selected:
                condition = await coverage.status(db,user,selected)
                if condition: raise HTTPException(409,condition)
        object.__setattr__(parsed, '_source_records', expected)
    async def execute(parsed, request, user, context, base_version, request_id):
        kwargs = {name: parsed.target_id for name in path_names}
        if body_name:
            body = parsed.payload
            if hasattr(body, 'request_id'): body.request_id = request_id
            kwargs[body_name] = body
        if 'request' in params: kwargs['request'] = request
        if 'user' in params: kwargs['user'] = user
        request.state.editor_request_id = request_id
        proof_token = CURRENT_COMMAND.set({"request_id": request_id, "actor_id": user["id"], "adapter": adapter, "action": action,
            "base_version": base_version, "source_version": context.get("source_version")})
        token = EXPECTED_SOURCE.set(parsed._source_records)
        try:
            result = await route.endpoint(**kwargs)
        except Exception as error:
            from core.invoice_financial_commands import InvoiceClaimNotAcquired
            from core.editor_commands import ManualPaymentNotApplied
            from core.tenancy import resolve_barn_id
            if (isinstance(error, InvoiceClaimNotAcquired)
                    and adapter == 'financial_reconciliation' and action == 'adjust'
                    and parsed.payload.kind == 'external_payment'):
                expected = {'actor_id': user['id'], 'barn_id': resolve_barn_id(user),
                            'invoice_id': parsed.target_id, 'request_id': request_id,
                            'kind': 'allocation', 'matched_count': 0}
                if all(error.proof.get(key) == value for key, value in expected.items()) and error.proof.get('claim_id'):
                    raise ManualPaymentNotApplied(error.proof) from error
            raise
        finally:
            EXPECTED_SOURCE.reset(token)
            CURRENT_COMMAND.reset(proof_token)
        if adapter=='provider_finance' and action=='confirm_logo':
            from core.recovery_attachments import bind_current_provider_logo
            await bind_current_provider_logo(db,user,request_id)
        # Full sensitive responses are displayed only through the normal
        # authorized read path; the private command receipt holds an ack.
        if not isinstance(result, dict): result = {'ok': True}
        # safety_stop_warnings: which of a moved lesson's horse and rider has a stop (founder Q4), never the stop's reason.
        return {'ok': True, **{k: result[k] for k in ('id', 'status', 'state', 'count', 'generated_count', 'held_count', 'conflict_warnings', 'overlaps', 'safety_stop_warnings') if k in result}}
    async def reconcile(user, context, claim):
        request_id = claim.get('request_id')
        async def completed(result):
            if adapter in {'trainer_financial_operations', 'trainer_legacy_binding'}:
                from core.trainer_program_commands import release_proven
                await release_proven(db, user, context['subject_id'], request_id, editor_action=action, editor_adapter=adapter)
            return {'state': 'completed', 'result': result}
        if adapter=='provider_finance' and action=='confirm_logo':
            from core.recovery_attachments import bind_current_provider_logo
            await bind_current_provider_logo(db,user,request_id)
        if adapter == 'lesson_action' and action == 'reschedule':
            from core.lesson_time_review import PENDING_REVIEW
            # A later command may have applied or replaced this proposal. Recover the
            # original command outcome from its own atomically recorded lesson proof.
            marker = {'$elemMatch': {'request_id': request_id, 'actor_id': user['id'],
                                     'adapter': adapter, 'action': action}}
            lesson = await db.lessons.find_one(barn_filter(user, {
                'id': context['record_id'], 'editor_proofs': marker}),
                {'_id': 0, 'id': 1, 'editor_proofs': marker})
            if not lesson:
                return None
            result = {'ok': True, 'id': lesson['id']}
            if lesson['editor_proofs'][0].get('outcome_state') == PENDING_REVIEW:
                result['state'] = PENDING_REVIEW
            return await completed(result)
        if adapter == 'lesson_completion':
            # An inserted outer receipt or a lone lesson proof is not enough.
            # The exact domain event and any exact allocation/restore evidence
            # must establish the transactional application. History may have
            # advanced since; this ack never projects a stale current balance.
            proof={'request_id':request_id,'actor_id':user['id'],'adapter':adapter,'action':action}
            lesson=await db.lessons.find_one(barn_filter(user,{'id':context['record_id'],
                'editor_proofs':{'$elemMatch':proof}}),{'_id':0,'id':1})
            if not lesson: return None
            event_query=barn_filter(user,{'record_id':lesson['id'],'collection':'lessons',
                'event_type':'lesson.completed' if action=='complete' else 'lesson.reopened',
                **{'editor_proof.'+key:value for key,value in proof.items()}})
            events=await db.lesson_training_events.find(event_query,{'_id':0}).to_list(2)
            if len(events)!=1: return None
            metadata=events[0].get('metadata') or {}
            purchase_id=metadata.get('trainer_package_purchase_id')
            if purchase_id:
                purchase=await db.trainer_package_purchases.find_one(barn_filter(user,{'id':purchase_id,
                    'rider_id':metadata.get('rider_id'),'trainer_user_id':metadata.get('trainer_id')}),{'_id':0})
                allocation_id=metadata.get('package_credit_event_id')
                history=(purchase or {}).get('lesson_credit_events')
                if not isinstance(history,list): return None
                exact=[row for row in history if isinstance(row,dict) and row.get('id')==allocation_id
                    and row.get('lesson_id')==lesson['id'] and row.get('completed_at')==metadata.get('completed_at')
                    and type(row.get('restored')) is bool]
                if len(exact)!=1 or (action=='reopen' and exact[0]['restored'] is not True): return None
            return await completed({'ok':True,'id':lesson['id']})
        for collection, scope in SOURCES[adapter]:
            if collection == 'barns': query = {'id': user.get('barn_id') or 'primary'}
            elif isinstance(scope, str): query = {scope: user['id']}
            else: query = barn_filter(user, {})
            query['editor_proofs'] = {'$elemMatch': {'request_id': request_id, 'actor_id': user['id'], 'adapter': adapter, 'action': action}}
            proven = await db[collection].find_one(query, {'_id': 0, 'id': 1})
            if proven:
                if adapter == 'finance_recurring' and action == 'create' and collection == 'recurring_charges':
                    await db.horses.update_one(barn_filter(user, {'board_move_command.id': request_id, 'board_move_command.actor_id': user['id'], 'board_move_command.kind': 'create_charge', 'board_move_command.recurring_charge_id': proven['id']}), {'$set': {'board_move_command': None}})
                return await completed({'ok': True, **({'id': proven['id']} if proven.get('id') else {})})
        if adapter in {'trainer_financial_operations', 'trainer_legacy_binding'} and action == 'legacy_bind':
            row = await db.invoices.find_one(barn_filter(user, {'trainer_program_id': context['subject_id'], 'legacy_program_binding.request_id': request_id, 'legacy_program_binding.reviewed_by': user['id']}), {'_id': 0, 'id': 1})
            if row: return await completed({'ok': True, 'id': row['id']})
        if adapter in {'trainer_financial_operations', 'trainer_legacy_binding'} and action in {'grant', 'revoke_grant'}:
            query = {'program_id': context['subject_id'], 'grantor_user_id': user['id']}
            query['$or'] = [{'request_id': request_id}, {'history.request_id': request_id}] if action == 'grant' else [{'revoke_request_id': request_id}, {'history.revoke_request_id': request_id}]
            row = await db.trainer_billing_action_grants.find_one(barn_filter(user, query), {'_id': 0, 'id': 1, 'status': 1})
            if row: return await completed({'ok': True, 'id': row['id'], 'status': row['status']})
        if adapter in {'trainer_financial_operations', 'trainer_legacy_binding'} and action == 'schedule':
            row = await db.trainer_invoice_schedules.find_one(barn_filter(user, {'program_id': context['subject_id'], 'request_id': request_id, 'activated_by': user['id']}), {'_id': 0, 'id': 1})
            if row: return await completed({'ok': True, 'id': row['id']})
        if adapter in {'trainer_financial_operations', 'trainer_legacy_binding'} and action in {'issue', 'issue_draft'}:
            query = {'trainer_program_id': context['subject_id'], 'request_id': request_id, 'issued_by_user_id': user['id']}
            if action == 'issue_draft':
                query['editor_proofs'] = {'$elemMatch': {'request_id': request_id, 'actor_id': user['id'], 'adapter': adapter, 'action': action}}
            row = await db.invoices.find_one(barn_filter(user, query), {'_id': 0, 'id': 1, 'status': 1})
            if row: return await completed({'ok': True, 'id': row['id'], 'status': row['status']})
        if adapter == 'finance_recurring' and action == 'board_move':
            horse = await db.horses.find_one(barn_filter(user, {'board_move_command.id': request_id, 'board_move_command.actor_id': user['id']}), {'_id': 0})
            intent = (horse or {}).get('board_move_command', {}).get('intent')
            if intent and horse.get('board_item_id') == intent['to_item_id'] and horse.get('board_since') == intent['effective_date']:
                charge = await db.recurring_charges.find_one(barn_filter(user, {'id': intent['recurring_charge_id'], 'last_board_move_id': request_id}), {'_id': 0, 'id': 1})
                if charge:
                    if not await db.board_moves.find_one(barn_filter(user, {'id': request_id})):
                        await db.board_moves.update_one({'_id': request_id}, {'$setOnInsert': {**intent, 'reconciled_from_domain_proof': True, 'delivery': {'state': 'unknown'}}}, upsert=True)
                    await db.horses.update_one(barn_filter(user, {'id': horse['id'], 'board_move_command.id': request_id, 'board_move_command.actor_id': user['id']}), {'$set': {'board_move_command': None}})
                    return await completed({'ok': True, 'id': request_id})
        if adapter == 'provider_finance' and action == 'confirm_logo':
            row = await db.provider_branding.find_one({'provider_user_id': user['id'], 'logo.status': 'uploaded', 'logo.confirm_request_id': request_id}, {'_id': 0, 'provider_user_id': 1})
            if row: return {'state': 'completed', 'result': {'ok': True, 'status': 'uploaded'}}
        if adapter == 'financial_reconciliation':
            if action == 'processor_refund':
                from core import financial_processor_refunds as refunds
                from routes.billing import stripe_client
                current_invoice = await db.invoices.find_one(barn_filter(user, {'id': context['record_id']}), {'_id': 0})
                if current_invoice:
                    recovered = await refunds.reconcile(db, user, current_invoice, request_id, client=stripe_client)
                    if recovered: return {'state': 'completed', 'result': {'ok': True, 'id': context['record_id']}}
                    # FF-34-R002: a refund kept for a second approver is this request's outcome.
                    from core import refund_approval
                    kept = await refund_approval.receipt(db, user, context['record_id'], request_id)
                    if kept: return {'state': 'completed', 'result': {'ok': True, 'id': context['record_id'],
                                                                     'state': 'awaiting_second_approval', 'approval': kept}}
            row = await db.invoices.find_one(barn_filter(user, {'id': context['record_id'], '$or':[{'financial_ledger.entries': {'$elemMatch': {'request_id': request_id, 'recorded_by': user['id']}}},{'financial_ledger.reconciliation.request_id':request_id,'financial_ledger.reconciliation.recorded_by':user['id']}]}), {'_id': 0, 'id': 1, 'trainer_program_id': 1})
            if row:
                from core import invoice_financial_commands as invoice_commands
                pending = await db[invoice_commands.COLLECTION].find_one({'invoice_id': row['id'], 'barn_id': user.get('barn_id') or 'primary', 'actor_id': user['id'], 'details.request_id': request_id})
                if pending and pending.get('kind') in {'allocation', 'legacy_reconciliation', 'ledger_processor_refund'}:
                    await invoice_commands.finish(db, row | {'barn_id': user.get('barn_id') or 'primary'}, pending)
                if row.get('trainer_program_id'):
                    from core.trainer_program_commands import release_proven
                    await release_proven(db, user, row['trainer_program_id'], request_id)
                return {'state': 'completed', 'result': {'ok': True, 'id': row['id']}}
        if adapter == 'financial_disclosure':
            row = await db.financial_disclosure_grants.find_one(barn_filter(user, {'invoice_id': context['record_id'], 'request_id': request_id, 'issuer_user_id': user['id']}), {'_id': 0, 'id': 1, 'status': 1})
            if row: return await completed({'ok': True, 'id': row['id'], 'status': row['status']})
        collection = 'trainer_package_purchases' if adapter == 'trainer_package_refund' else 'provider_invoices' if adapter == 'provider_finance' and action in {'refund', 'void'} else None
        if not collection: return None
        owner = 'trainer_user_id' if collection == 'trainer_package_purchases' else 'provider_user_id'
        # #1768: a trainer-package refund command is settled only by its own purchase's effect. Its record_id is
        # that purchase: the screens send it, and recovery_finance.authorize refuses the command without it. The
        # provider-invoice commands carry no invoice id yet (one editor per page), so they keep today's match.
        scope = {'id': context['record_id']} if collection == 'trainer_package_purchases' else {}
        row = await db[collection].find_one({owner: user['id'], **scope, 'financial_effects': {'$elemMatch': {'request_id': request_id, 'actor_id': user['id'], 'kind': action, 'state': 'completed'}}}, {'_id': 0, 'id': 1, 'status': 1})
        if row: return {'state': 'completed', 'result': {'ok': True, 'id': row['id'], 'status': row.get('status')}}
        return None
    register_editor_command(router, db=db, get_current_user=get_current_user, adapter=adapter, action=action, model=model,
        authorize=authorize, execute=execute, preflight=preflight, project_result=lambda result: result, dependencies=route.dependencies, reconcile=reconcile)
