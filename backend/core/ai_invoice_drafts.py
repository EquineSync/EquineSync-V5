"""Private, evidence-bound AI assistance; only billing owns invoice creation.

Generation uses the existing AI job/usage receipt. Invoice adoption is explicit,
independently idempotent per source, and never resumes an uncertain effect.
"""
from copy import deepcopy
from datetime import date, datetime, timezone
import calendar
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from uuid import uuid4
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pymongo.errors import DuplicateKeyError
from core import billing_access, billing_age, billing_responsibility as br, trainer_billing_authority as tba
from core.ai_minor_names import barn_minor_names, horse_name_sent, redactor, shorten
from core.tenancy import barn_filter, resolve_barn_id

PROPOSALS = 'ai_invoice_draft_preparations'
COMMANDS = 'ai_invoice_draft_commands'
CLAIMS = 'ai_invoice_draft_source_claims'
SCHEMA = 'billing-ai-draft-bridge-v1'
SOURCE_COLLECTIONS = {'lesson': 'lessons', 'training': 'training', 'recurring_charge': 'recurring_charges'}
TERMINAL = {'completed', 'partial', 'rejected'}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, default=str).encode()).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def fail(code, message, status=409):
    raise HTTPException(status, {'code': code, 'message': message})


def source_unavailable(exc):
    return (exc.status_code == 404 and isinstance(exc.detail, dict)
            and exc.detail.get('code') == 'ai_invoice_source_unavailable')


def enabled():
    return os.getenv('AI_BILLING_DRAFTS_ENABLED', '').lower() in {'true', '1'}


def recovery_enabled():
    """FF-38-R004: existing preparations stay readable while generation is off.

    Generation off is not a security suspension; leaving this switch unset is.
    Recovery never enables prepare, review or confirm."""
    from core import ai_features
    return enabled() or ai_features.enabled(ai_features.BILLING_RECOVERY)


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Scope(Strict):
    owner_id: str = Field(min_length=1, max_length=100)
    horse_id: str | None = Field(None, max_length=100)
    rider_id: str | None = Field(None, max_length=100)
    student_profile_id: str | None = Field(None, max_length=100)
    payer_assignment_id: str | None = Field(None, max_length=100)
    payer_assignment_version: int | None = None
    billing_agreement_id: str | None = Field(None, max_length=160)
    service_from: str
    service_through: str

    @model_validator(mode='after')
    def dates(self):
        for v in (self.service_from, self.service_through):
            if date.fromisoformat(v).isoformat() != v:
                raise ValueError('Use YYYY-MM-DD service dates')
        if self.service_from > self.service_through:
            raise ValueError('Service period is reversed')
        if (date.fromisoformat(self.service_through) - date.fromisoformat(self.service_from)).days > 366:
            raise ValueError('Select at most one year')
        return self


class SourceRef(Strict):
    kind: Literal['lesson', 'training', 'recurring_charge']
    id: str = Field(min_length=1, max_length=100)
    version: str = Field(pattern=r'^[a-f0-9]{64}$')


class Prepare(Strict):
    request_id: str = Field(min_length=12, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    scope: Scope
    sources: list[SourceRef] = Field(min_length=1, max_length=20)


class ReviewLine(Strict):
    id: str = Field(min_length=1, max_length=100)
    source_version: str = Field(pattern=r'^[a-f0-9]{64}$')
    disposition: Literal['reviewed', 'rejected', 'deferred', 'unresolved', 'included']
    description: str = Field(default='', max_length=500)
    quantity: str = Field(default='', max_length=30)
    unit: str = Field(default='', max_length=40)
    unit_amount: str = Field(default='', max_length=30)
    rate_source_reference: str = Field(default='', max_length=500)
    review_note: str = Field(default='', max_length=1000)
    catalog_item_id: str | None = Field(None, max_length=100)
    billability_confirmed: bool = False


class Review(Strict):
    request_id: str = Field(min_length=12, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    expected_version: str = Field(pattern=r'^[a-f0-9]{64}$')
    lines: list[ReviewLine] = Field(min_length=1, max_length=20)


class Confirm(Strict):
    request_id: str = Field(min_length=12, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    expected_version: str = Field(pattern=r'^[a-f0-9]{64}$')
    units: dict[str, str] = Field(min_length=1, max_length=20)
    confirm_unsent_drafts: Literal[True]
    issue_date: str
    due_date: str | None = None

    @model_validator(mode='after')
    def dates(self):
        for v in (self.issue_date, self.due_date):
            if v is not None and date.fromisoformat(v).isoformat() != v:
                raise ValueError('Use YYYY-MM-DD invoice dates')
        return self


def amount_fields(line):
    try:
        q, p = Decimal(line['quantity']), Decimal(line['unit_amount'])
        if not q.is_finite() or not p.is_finite() or q <= 0 or p < 0 or q > 1000000 or p > 1000000:
            raise ValueError()
    except (InvalidOperation, ValueError, TypeError, KeyError):
        fail('ai_invoice_line_unresolved', 'Review a positive quantity and a nonnegative agreed rate.', 422)
    if not all(str(line.get(k) or '').strip() for k in ('description', 'unit', 'rate_source_reference')) or line.get('billability_confirmed') is not True:
        fail('ai_invoice_line_unresolved', 'Confirm billability, description, unit and the agreed-rate source.', 422)
    fields = {'description': line['description'].strip(), 'quantity': str(q), 'unit_amount': str(p), 'unit': line['unit'].strip()}
    # Use the invoice owner's exact money contract before any source claim.
    # This rejects, for example, a fractional-cent line rather than holding an
    # otherwise fixable input after the adoption reservation is durable.
    from routes.billing import LineItem, _normalize_line
    _normalize_line(LineItem(**fields))
    return fields


def stamp(row):
    row['version'] = digest({k: v for k, v in row.items() if k not in {'version', '_id'}})
    return row


def source_key(user, scope, kind, source_id):
    # A performed service cannot be billed again by widening the selected range.
    period = [scope['service_from'], scope['service_through']] if kind == 'recurring_charge' else None
    return digest([resolve_barn_id(user), kind, source_id, period])


async def current_actor(db, user, *, require_activation=True, recovery=False):
    from core.ai_workflows import current_actor as fresh_actor
    actor = await fresh_actor(db, user)
    br.require_issuer(actor)
    if not await billing_age.eligible(db, actor):
        fail('ai_invoice_age_eligibility_required', 'Current adult billing eligibility is required.', 403)
    if require_activation and not (recovery_enabled() if recovery else enabled()):
        fail('ai_invoice_lane_unavailable', 'AI invoice preparation is not activated. Manual Billing remains available.', 403)
    return actor


async def claim_recurring_period(db, user, body, invoice_id):
    """The normal Billing writer reserves the native recurring period once.

    This shares the materializer/payer-change fence. A claim whose invoice
    outcome is unknown stays held; neither owner silently releases it.
    """
    if body.status != 'draft' or len(body.items) != 1 or not body.request_id:
        fail('ai_invoice_recurring_owner_required', 'A single reviewed unsent draft is required.')
    line = body.items[0].model_dump()
    scope = Scope(**{k: body.model_dump().get(k) for k in Scope.model_fields}).model_dump()
    if line.get('source_kind') != 'recurring_charge':
        fail('ai_invoice_recurring_owner_required', 'The recurring source binding is required.')
    key = source_key(user, scope, 'recurring_charge', line.get('source_record_id'))
    claim = await db[CLAIMS].find_one({'_id': key, 'barn_id': resolve_barn_id(user),
        'proposal_id': line.get('ai_preparation_id'), 'invoice_request_id': body.request_id})
    if not claim or key != line.get('ai_invoice_source_key'):
        fail('ai_invoice_recurring_owner_required', 'The source adoption receipt is unavailable.')
    evidence, source = await Bridge(db).evidence(user, scope, 'recurring_charge', line.get('source_record_id'), include_source=True)
    if evidence['version'] != line.get('source_version') or set(evidence['flags']) - {'adoption_already_claimed'}:
        fail('ai_invoice_evidence_changed', 'The recurring period changed before draft creation.')
    period = scope['service_from'][:7]
    # Include native revision/items/period fences and every observed source
    # field. Known absent authority fields are fenced as absent too.
    fields = set(source) | {'owner_id', 'payer_assignment_id', 'payer_assignment_version', 'billing_agreement_id',
        'horse_id', 'rider_id', 'student_profile_id', 'items', 'active', 'updated_at', 'pending_adjustments',
        'last_run_period', 'payer_change_revision', 'payer_period_overrides', 'issuer_kind', 'trainer_program_id',
        'trainer_agreement_id', 'trainer_agreement_version', 'discount', 'tax_rate', 'cadence', 'start_date', 'end_date'}
    query = barn_filter(user, {'id': source['id'], **{k: source[k] if k in source else {'$exists': False} for k in fields},
        f'payer_period_locks.{period}': {'$exists': False}})
    result = await db.recurring_charges.update_one(query, {'$set': {f'payer_period_locks.{period}': {
        'invoice_id': invoice_id, 'invoice_request_id': body.request_id, 'kind': 'ai_invoice_draft', 'claimed_at': now()}}})
    if result.matched_count == 0:
        fail('ai_invoice_recurring_period_held', 'The recurring period changed or another billing outcome needs reconciliation.')
    if result.matched_count != 1:
        fail('ai_invoice_recurring_period_unknown', 'The recurring period claim needs reconciliation.', 503)
    return {'recurring_charge_id': source['id'], 'period_key': period, 'source': 'recurring'}


BOARD = 'Board, '


def label_sent(evidence, clean, moved=frozenset()):
    """A service's label as it may be sent. A board move sets up a charge described as "Board, <the horse's name>"
    (routes/recurring_charges.py), so the name in it follows horse_name_sent, as it was on that day. The charge is known
    by its id "board-…", or by a move's own record that names it (``moved``, board_move_charges): a move made before
    such ids gave its charge a plain id. A move into a horse's existing charge names that charge too, so a "Board, …"
    label on it is read the same way. Any other label is typed text."""
    label = evidence['label']
    if evidence['kind'] == 'recurring_charge' and label.startswith(BOARD) and (
            evidence['id'].startswith('board-') or evidence['id'] in moved):
        return BOARD + horse_name_sent(label.removeprefix(BOARD), clean)
    return clean(label, None)


async def board_move_charges(db, actor, evidence):
    """The ids of selected charges that a board move in this barn names as its ``recurring_charge_id``, read once for the
    charges whose id does not say so and whose label is in a board move's form. If the read fails, so does the draft."""
    ids = sorted({e['id'] for e in evidence if e['kind'] == 'recurring_charge' and e['label'].startswith(BOARD)
                  and not e['id'].startswith('board-')})
    if not ids:
        return frozenset()
    rows = await db.board_moves.find(barn_filter(actor, {'recurring_charge_id': {'$in': ids}}),
                                     {'_id': 0, 'recurring_charge_id': 1}).to_list(None)
    return frozenset(row.get('recurring_charge_id') for row in rows) & set(ids)


class Bridge:
    def __init__(self, db, create_job=None, create_invoice=None):
        self.db, self.create_job, self.create_invoice = db, create_job, create_invoice

    async def authorize(self, user, scope, *, recovery=False):
        actor = await current_actor(self.db, user, recovery=recovery)
        if str(scope.get('billing_agreement_id') or '').startswith('tba_'):
            fail('ai_invoice_program_adapter_unavailable', 'Trainer program drafts require their separate invoice owner.')
        if scope.get('payer_assignment_id'):
            assignment = await br.resolve_assignment(self.db, actor, scope, service_date=scope['service_from'])
        else:
            if scope.get('payer_assignment_version') is not None or scope.get('rider_id') or scope.get('student_profile_id'):
                fail('ai_invoice_payer_binding_required', 'Select the exact accepted payer responsibility for this subject.')
            payer = await br.require_adult(self.db, actor, scope['owner_id'])
            if payer.get('role') not in billing_access.PAYER_ROLES:
                fail('ai_invoice_payer_binding_required', 'Select the exact accepted payer responsibility.')
            if scope.get('horse_id') and not await self.db.horses.find_one(barn_filter(actor, {'id': scope['horse_id'], 'owner_id': scope['owner_id']})):
                fail('ai_invoice_subject_unavailable', 'The selected subject is unavailable.', 404)
            assignment = None
        return actor, assignment

    async def evidence(self, user, scope, kind, record_id, *, include_source=False, recovery=False):
        actor, assignment = await self.authorize(user, scope, recovery=recovery)
        row = await self.db[SOURCE_COLLECTIONS[kind]].find_one(barn_filter(actor, {'id': record_id}), {'_id': 0})
        if not row:
            fail('ai_invoice_source_unavailable', 'A selected service is unavailable.', 404)
        source_row = deepcopy(row)
        if kind == 'recurring_charge':
            from core.billing_payer_changes import period_binding
            row = period_binding(row, scope['service_from'][:7])
            matches = row.get('owner_id') == scope['owner_id'] and (row.get('horse_id') or None) == (scope.get('horse_id') or None)
            day = scope['service_from']
        else:
            matches = any(scope.get(k) and row.get(k) == scope[k] for k in ('horse_id', 'rider_id', 'student_profile_id'))
            # Never bridge mismatched additional subjects using only one match.
            matches = matches and all(not row.get(k) or row.get(k) == scope.get(k) for k in ('horse_id', 'rider_id', 'student_profile_id'))
            day = str(row.get('start_time') if kind == 'lesson' else row.get('date') or '')[:10]
        if not matches or not scope['service_from'] <= day <= scope['service_through']:
            fail('ai_invoice_source_unavailable', 'A selected service is outside this payer or period.', 404)
        key = source_key(actor, scope, kind, record_id)
        prior = await self.db.invoices.find_one(barn_filter(actor, {'items.ai_invoice_source_key': key}), {'id': 1, 'status': 1})
        flags = []
        if tba.program_bound(source_row) or str(source_row.get('billing_agreement_id') or '').startswith('tba_') or tba.program_bound(row) or str(row.get('billing_agreement_id') or '').startswith('tba_'):
            flags.append('trainer_payee_adapter_required')
        if prior:
            flags.append('previously_billed')
        if row.get('cancelled') or row.get('status') in {'cancelled', 'deleted', 'inactive'} or row.get('active') is False:
            flags.append('source_inactive')
        if row.get('package_allocated') or row.get('package_purchase_id') or row.get('package_credit_purchase_id') or row.get('package_allocation_state') in {'allocated', 'consumed', 'completed'}:
            flags.append('included_service')
        if row.get('package_allocation_state') == 'held':
            flags.append('included_service_unresolved')
        if kind == 'recurring_charge':
            from routes.recurring_charges import _eligible_for_period
            start = date.fromisoformat(scope['service_from'])
            if not _eligible_for_period(row, start.year, start.month):
                flags.append('recurring_period_ineligible')
            if any(row.get(k) is not None and row.get(k) != scope.get(k) for k in ('payer_assignment_id', 'payer_assignment_version', 'billing_agreement_id')):
                flags.append('source_payer_binding_mismatch')
            if scope['service_from'][:7] in (source_row.get('payer_period_locks') or {}):
                flags.append('recurring_period_outcome_held')
            horse = await self.db.horses.find_one(barn_filter(actor, {'id': scope.get('horse_id')})) if scope.get('horse_id') else None
            if horse and horse.get('board_move_command'):
                flags.append('board_move_confirmation_pending')
            if row.get('discount') or row.get('tax_rate') or row.get('pending_adjustments'):
                flags.append('configured_adjustments_require_manual_workflow')
            last = date(start.year, start.month, calendar.monthrange(start.year, start.month)[1]).isoformat()
            if start.day != 1 or scope['service_through'] != last:
                flags.append('partial_period_requires_manual_workflow')
            historical = await self.db.invoices.find_one(barn_filter(actor, {
                'recurring_charge_id': record_id, 'period_key': scope['service_from'][:7]}), {'id': 1, 'status': 1})
            if historical and not prior:
                prior = historical
                flags.append('previously_billed')
        claim = await self.db[CLAIMS].find_one({'_id': key})
        if claim:
            flags.append('adoption_already_claimed')
        result = {
            'kind': kind, 'id': record_id, 'key': key,
            'version': digest({'record': source_row, 'applied': row, 'assignment': assignment, 'scope': scope, 'prior': prior}),
            'service_date': day, 'service_through': scope['service_through'] if kind == 'recurring_charge' else day,
            'label': shorten(str(row.get('description') or row.get('name') or ('Lesson' if kind == 'lesson' else 'Horse training' if kind == 'training' else 'Configured charge')), 500),
            'status': row.get('status') or ('completed' if row.get('completed') else 'recorded'),
            'flags': flags, 'rate_status': 'requires_agreed_rate_review',
            'configured_lines': [{k: i.get(k) for k in ('description', 'quantity', 'unit_amount', 'catalog_item_id')} for i in (row.get('items') or [])[:20]] if kind == 'recurring_charge' else [],
            'payer_id': scope['owner_id'], 'issuer_id': resolve_barn_id(actor),
        }
        if 'trainer_payee_adapter_required' in flags:
            result.update(label='Trainer program service', configured_lines=[])
        return (result, source_row) if include_source else result

    async def context(self, user, body):
        scope = body.model_dump()
        actor, _ = await self.authorize(user, scope)
        sources = []
        for kind, collection in SOURCE_COLLECTIONS.items():
            if kind == 'recurring_charge':
                query = {'$or': [{'owner_id': scope['owner_id']}, {f"payer_period_overrides.{scope['service_from'][:7]}.binding.owner_id": scope['owner_id']}], 'horse_id': scope.get('horse_id')}
            else:
                subjects = [{k: scope[k]} for k in ('horse_id', 'rider_id', 'student_profile_id') if scope.get(k)]
                if not subjects:
                    continue
                field = 'start_time' if kind == 'lesson' else 'date'
                query = {'$or': subjects, field: {'$gte': scope['service_from'], '$lte': scope['service_through'] + '~'}}
            rows = await self.db[collection].find(barn_filter(actor, query), {'id': 1}).limit(201).to_list(201)
            if len(rows) > 200:
                fail('ai_invoice_scope_too_large', 'Narrow the client and period before preparing drafts.', 422)
            for row in rows:
                try:
                    sources.append(await self.evidence(actor, scope, kind, row['id']))
                except HTTPException as exc:
                    if exc.status_code != 404:
                        raise
        return {'sources': sources, 'issuer_kind': 'facility', 'issuer_id': resolve_barn_id(actor), 'scope': scope}

    async def list_owned(self, user, *, recovery=False):
        """Read-only navigation summaries, filtered by current issuer/payer access."""
        actor = await current_actor(self.db, user, recovery=recovery)
        rows = await self.db[PROPOSALS].find({
            'barn_id': resolve_barn_id(actor), 'user_id': actor['id'],
        }).sort('updated_at', -1).limit(50).to_list(50)
        result = []
        for row in rows:
            try:
                await self.authorize(actor, row['scope'], recovery=recovery)
            except HTTPException as exc:
                if exc.status_code in {403, 404, 409}:
                    continue
                raise
            result.append({
                'id': row['id'], 'state': row['state'],
                'service_from': row['scope']['service_from'],
                'service_through': row['scope']['service_through'],
                'updated_at': row.get('updated_at'),
                'unit_count': len(row.get('units') or []),
                'completed_count': sum(u.get('state') == 'completed' for u in (row.get('units') or [])),
            })
        return {'preparations': result}

    async def load(self, user, proposal_id, *, recovery=False):
        # Mutators keep the activation-required default; only reads opt in.
        actor = await current_actor(self.db, user, recovery=recovery)
        row = await self.db[PROPOSALS].find_one({'_id': proposal_id, 'barn_id': resolve_barn_id(actor), 'user_id': actor['id']})
        if not row:
            fail('ai_invoice_preparation_unavailable', 'Private preparation not found.', 404)
        await self.authorize(actor, row['scope'], recovery=recovery)
        return actor, row

    def project(self, row):
        return {k: deepcopy(v) for k, v in row.items() if k not in {'_id', 'request_body', 'generation_body'}}

    async def refresh_generation(self, row):
        from routes.ai_assistant import _output_version
        job_key = 'ai_create_' + hashlib.sha256(json.dumps([row['barn_id'], row['user_id'], row['generation_key']], separators=(',', ':')).encode()).hexdigest()
        job = await self.db.ai_draft_jobs.find_one({'_id': job_key, 'barn_id': row['barn_id'], 'user_id': row['user_id']})
        if job and job.get('create_request_sha256') != digest({k:v for k,v in row['generation_body'].items() if k != 'idempotency_key'}):
            fail('ai_invoice_generation_binding_changed', 'The private generation binding is unavailable.')
        if job and job.get('status') == 'draft_ready' and not row.get('job_id'):
            result = (job.get('draft_result') or {}).get('draft') or job.get('draft_result') or {}
            suggestions = result.get('draft_billing_lines') or []
            if not isinstance(suggestions, list):
                suggestions = []
            units = []
            for evidence in row['evidence']:
                suggestion = next((s for s in suggestions if isinstance(s, dict) and s.get('source_key') == evidence['key']), {})
                unit = {'id': evidence['key'], 'evidence': evidence, 'state': 'unreviewed',
                        'suggestion': {'description': str(suggestion.get('description') or evidence['label'])[:500], 'questions': [str(q)[:500] for q in (suggestion.get('questions') if isinstance(suggestion.get('questions'), list) else [])[:10]]},
                        'review': None, 'reviewed_version': None}
                units.append(stamp(unit))
            changes = {'job_id': job['id'], 'job_output_version': _output_version(job), 'units': units, 'state': 'unconfirmed', 'generation_status': 'draft_ready'}
            new = stamp({**row, **changes})
            await self.db[PROPOSALS].update_one({'_id': row['_id'], 'version': row['version']}, {'$set': {k:v for k,v in new.items() if k != '_id'}})
            return await self.db[PROPOSALS].find_one({'_id': row['_id']})
        if job:
            return {**row, 'generation_status': job.get('status'), 'generation_error': job.get('error_code')}
        return row

    async def prepare(self, user, body, request):
        actor, _ = await self.authorize(user, body.scope.model_dump())
        identity = 'ai_bill_' + digest([resolve_barn_id(actor), actor['id'], body.request_id])
        prior = await self.db[PROPOSALS].find_one({'_id': identity})
        raw = body.model_dump()
        if prior:
            if prior['request_hash'] != digest(raw):
                fail('ai_invoice_request_conflict', 'This request contains different selected context.')
            return {'preparation': self.project(await self.refresh_generation(prior))}
        evidence = []
        for ref in body.sources:
            e = await self.evidence(actor, raw['scope'], ref.kind, ref.id)
            if e['version'] != ref.version:
                fail('ai_invoice_evidence_changed', 'Selected service evidence changed. Refresh it before preparing.')
            evidence.append(e)
        if len({e['key'] for e in evidence}) != len(evidence):
            fail('ai_invoice_duplicate_selection', 'Select each service once.', 422)
        from routes.ai_assistant import DraftJobCreateIn
        generation_key = 'billing_' + digest(identity)[:64]
        clean = redactor(await barn_minor_names(self.db, actor))
        moved = await board_move_charges(self.db, actor, evidence)
        model_context = {'issuer_kind': 'facility', 'period': [body.scope.service_from, body.scope.service_through],
            'sources': [{'source_key': e['key'], 'description': label_sent(e, clean, moved), 'service_date': e['service_date'],
                         'service_through': e['service_through'], 'status': e['status'], 'flags': e['flags']} for e in evidence]}
        source_text = json.dumps(model_context, separators=(',', ':'))
        if len(source_text) > 16000:
            fail('ai_invoice_scope_too_large', 'Select fewer services for this preparation.', 422)
        generation = DraftJobCreateIn(source_type='billing_context', idempotency_key=generation_key,
            requested_output='billing_invoice_preparation', prompt='Suggest a short factual service description and questions for each selected source_key. Never decide billability, rates, payment or debt.',
            source_text=source_text)

        row = stamp({'_id': identity, 'id': identity, 'barn_id': resolve_barn_id(actor), 'user_id': actor['id'],
            'request_hash': digest(raw), 'request_body': raw, 'scope': raw['scope'], 'evidence': evidence,
            'state': 'preparing', 'units': [], 'created_at': now(), 'generation_key': generation_key, 'generation_body': generation.model_dump()})
        try:
            await self.db[PROPOSALS].insert_one(row)
        except DuplicateKeyError:
            return await self.prepare(actor, body, request)
        # No automatic replay after this claim, including a crash before dispatch.
        if self.create_job is None:
            fail('ai_invoice_generation_unavailable', 'Generation is unavailable; keep this preparation for reconciliation.', 503)
        await self.create_job(generation, request, actor, billing_context={'preparation_id': identity})
        return {'preparation': self.project(await self.refresh_generation(row))}

    async def read(self, user, proposal_id, *, recovery=False):
        # refresh_generation only adopts the bound retained job into unreviewed
        # units; it never calls create_job, so it is allowed in recovery.
        actor, row = await self.load(user, proposal_id, recovery=recovery)
        public = self.project(await self.refresh_generation(row))
        for unit in public.get('units', []):
            if unit['state'] in {'completed', 'pending', 'outcome_unknown'}:
                continue
            try:
                unit['current_evidence'] = await self.evidence(actor, row['scope'], unit['evidence']['kind'], unit['evidence']['id'], recovery=recovery)
                unit['evidence_changed'] = unit['current_evidence']['version'] != unit['evidence']['version']
            except HTTPException as exc:
                if not source_unavailable(exc):
                    raise  # Current actor, payer and subject authorization still applies.
                unit['current_evidence'] = None
                unit['evidence_changed'] = True
        return {'preparation': public}

    async def pre_effect_evidence(self, actor, scope, kind, record_id):
        # Source removal/reassignment is a known validation refusal before any
        # adoption claim. Preserve authorization failures and storage uncertainty.
        try:
            return await self.evidence(actor, scope, kind, record_id)
        except HTTPException as exc:
            if not source_unavailable(exc):
                raise
            fail('ai_invoice_evidence_changed', 'Selected service evidence is no longer available in this payer or period. Review current evidence.')

    async def verify_generation(self, row):
        from routes.ai_assistant import _output_version
        job = await self.db.ai_draft_jobs.find_one({'id': row.get('job_id'), 'barn_id': row['barn_id'], 'user_id': row['user_id']})
        if not job or job.get('status') != 'draft_ready' or _output_version(job) != row.get('job_output_version'):
            fail('ai_invoice_output_changed', 'The generated suggestion changed or is unavailable. Prepare and review a current version.')

    async def command_capacity(self, proposal_id):
        if await self.db[COMMANDS].count_documents({'proposal_id': proposal_id}) >= 200:
            fail('ai_invoice_command_limit', 'This preparation reached its command limit; existing receipts remain available.', 429)

    async def review(self, user, proposal_id, body):
        actor, row = await self.load(user, proposal_id)
        key = proposal_id + ':' + body.request_id
        if await self.db[COMMANDS].find_one({'_id': key}) or body.request_id in (row.get('review_receipts') or {}):
            return await self.command(user, proposal_id, body.request_id, body.model_dump())
        await self.command_capacity(proposal_id)
        receipt = {'_id': key, 'proposal_id': proposal_id, 'request_id': body.request_id, 'action': 'review', 'state': 'pending',
                   'request_hash': digest(body.model_dump()), 'created_at': now()}
        try:
            await self.db[COMMANDS].insert_one(receipt)
        except DuplicateKeyError:
            return await self.command(user, proposal_id, body.request_id, body.model_dump())
        try:
            return await self._review_effect(actor, row, body)
        except HTTPException as exc:
            # Validation or an acknowledged unmatched proposal CAS proves this
            # worker did not adopt the review. Unknown write errors are not here.
            if exc.status_code not in {409, 422}:
                raise
            await self.db[COMMANDS].update_one({'_id': key, 'state': 'pending'}, {'$set': {
                'state': 'rejected', 'reason': exc.detail.get('code') if isinstance(exc.detail, dict) else 'review_required'}})
            return await self.command(user, proposal_id, body.request_id, body.model_dump())

    async def _review_effect(self, actor, row, body):
        proposal_id = row['id']
        await self.verify_generation(row)
        if row['version'] != body.expected_version or row['state'] == 'preparing':
            fail('ai_invoice_version_changed', 'Refresh this preparation and review the current version.')
        by_id = {u['id']: u for u in row['units']}
        if len({l.id for l in body.lines}) != len(body.lines):
            fail('ai_invoice_duplicate_selection', 'Review each unit once.', 422)
        for line in body.lines:
            u = by_id.get(line.id)
            if not u or u['state'] in {'pending', 'completed', 'outcome_unknown'}:
                fail('ai_invoice_unit_held', 'This unit cannot be changed. Check its receipt.')
            e = await self.pre_effect_evidence(actor, row['scope'], u['evidence']['kind'], u['evidence']['id'])
            if e['version'] != line.source_version:
                fail('ai_invoice_evidence_changed', 'Service, payer, rate or prior billing changed. Review the current evidence.')
            values = line.model_dump()
            catalog = None
            if line.catalog_item_id:
                catalog = await self.db.invoice_quick_items.find_one(barn_filter(actor, {'id': line.catalog_item_id, 'active': {'$ne': False}}), {'_id': 0})
                if not catalog:
                    fail('ai_invoice_rate_unavailable', 'The selected rate source is unavailable.')
            if line.disposition == 'reviewed':
                amount_fields(values)
                if e['flags']:
                    fail('ai_invoice_line_unresolved', 'Included, inactive or previously claimed services cannot be adopted.', 422)
            u.update(evidence=e, review=values, catalog_hash=digest(catalog), state=line.disposition, reviewed_at=now(), reviewed_by=actor['id'])
            stamp(u); u['reviewed_version'] = u['version']
        new = stamp({**row, 'units': list(by_id.values()), 'updated_at': now()})
        # Receipt and proposal are one atomic document update, not two writes.
        history = dict(row.get('review_receipts') or {})
        if len(history) >= 100:
            fail('ai_invoice_review_limit', 'This preparation reached its review limit; retain it for reference.', 422)
        history[body.request_id] = {'request_id': body.request_id, 'action': 'review', 'state': 'completed', 'request_hash': digest(body.model_dump())}
        new['review_receipts'] = history
        stamp(new)
        changed = await self.db[PROPOSALS].update_one({'_id': proposal_id, 'version': body.expected_version}, {'$set': {k:v for k,v in new.items() if k != '_id'}})
        if changed.matched_count not in {0, 1}:
            fail('ai_invoice_review_unknown', 'The review needs receipt reconciliation.', 503)
        if changed.matched_count == 0:
            fail('ai_invoice_version_changed', 'This preparation changed. Refresh before review.')
        return {'preparation': self.project(new), 'command': history[body.request_id]}

    async def command(self, user, proposal_id, request_id, expected_body=None, *, recovery=False):
        actor, row = await self.load(user, proposal_id, recovery=recovery)
        receipt = (row.get('review_receipts') or {}).get(request_id)
        if not receipt:
            receipt = await self.db[COMMANDS].find_one({'_id': proposal_id + ':' + request_id})
        if not receipt:
            fail('ai_invoice_receipt_missing', 'No command receipt is available; keep the original request.', 404)
        if expected_body is not None and receipt['request_hash'] != digest(expected_body):
            fail('ai_invoice_request_conflict', 'This request was used for different reviewed details.')
        if receipt.get('action') == 'confirm':
            from core.invoice_create_receipts import lookup_receipt
            for unit_id, result in (receipt.get('outcomes') or {}).items():
                if result['state'] == 'completed':
                    # Repair only the known outcome projection after a prior
                    # publication interruption; never resume owner effects.
                    await self.publish_outcome(proposal_id, receipt['_id'], result)
                    continue
                if result['state'] not in {'pending', 'outcome_unknown'}:
                    continue
                try:
                    found = await lookup_receipt(self.db, actor, result['invoice_request_id'])
                except HTTPException as exc:
                    if exc.status_code != 404:
                        raise
                    continue  # Absence is not proof that a concurrent owner stopped.
                if found['state'] == 'complete':
                    await self.publish_outcome(proposal_id, receipt['_id'], {
                        **result, 'state': 'completed', 'invoice_id': found['invoice']['id'], 'invoice_number': found['invoice'].get('invoice_number')})
            receipt = await self.db[COMMANDS].find_one({'_id': receipt['_id']})
        values = list((receipt.get('outcomes') or {}).values())
        state = receipt.get('state')
        if receipt.get('action') == 'confirm' and state != 'rejected':
            state = 'completed' if values and all(o['state'] == 'completed' for o in values) else 'partial' if values and all(o['state'] in {'completed', 'failed'} for o in values) else 'pending'
        public = {k: v for k, v in receipt.items() if k not in {'_id', 'body', 'outcomes'}}
        public.update(state=state, outcomes=values)
        row = await self.db[PROPOSALS].find_one({'_id': proposal_id})
        return {'preparation': self.project(row), 'command': public}

    async def reconcile(self, user, proposal_id):
        """FF-38-R004: check every held confirm receipt of one preparation.

        Uses the server's retained command receipts, so it works after the
        browser lost its pending request. It repairs local projections from the
        invoice owner's receipts only; it creates nothing, releases no claim and
        keeps an absent receipt held."""
        actor, _ = await self.load(user, proposal_id, recovery=True)
        commands = await self.db[COMMANDS].find(
            {'proposal_id': proposal_id, 'action': 'confirm'}).limit(200).to_list(200)
        checked = []
        for receipt in commands:
            if any(o.get('state') in {'pending', 'outcome_unknown'} for o in (receipt.get('outcomes') or {}).values()):
                try:
                    result = await self.command(actor, proposal_id, receipt['request_id'], recovery=True)
                except HTTPException as exc:
                    # Authority loss still stops the whole check. A storage or
                    # owner-lookup failure leaves this receipt held and unchecked.
                    if exc.status_code < 500:
                        raise
                    checked.append({'request_id': receipt['request_id'], 'action': 'confirm', 'state': 'check_failed'})
                    continue
                checked.append(result['command'])
        public = await self.read(actor, proposal_id, recovery=True)
        return {**public, 'checked_commands': checked}

    async def publish_outcome(self, proposal_id, command_id, result):
        unit_id = result['unit_id']
        # Concurrent receipt reads may discover completion while this worker is
        # still returning. Neither an exception nor a stale snapshot downgrades it.
        await self.db[COMMANDS].update_one(
            {'_id': command_id, f'outcomes.{unit_id}.state': {'$ne': 'completed'}},
            {'$set': {f'outcomes.{unit_id}': deepcopy(result)}})
        current = await self.db[COMMANDS].find_one({'_id': command_id})
        outcome = current['outcomes'][unit_id]
        await self.db[PROPOSALS].update_one(
            {'_id': proposal_id, 'units': {'$elemMatch': {'id': unit_id, 'state': {'$ne': 'completed'}}}},
            {'$set': {'units.$.state': outcome['state'], 'units.$.outcome': deepcopy(outcome),
                      'version': digest(['outcome_revision', command_id, unit_id, uuid4().hex])}})

    async def confirm(self, user, proposal_id, body, request):
        try:
            return await self._confirm_effect(user, proposal_id, body, request)
        except HTTPException as exc:
            if exc.status_code not in {409, 422}:
                raise
            # Inserting a durable rejection serializes against another worker's
            # claim. Never change an existing pending receipt into a rejection.
            await self.load(user, proposal_id)
            try:
                await self.command_capacity(proposal_id)
                await self.db[COMMANDS].insert_one({'_id': proposal_id + ':' + body.request_id, 'proposal_id': proposal_id,
                    'request_id': body.request_id, 'action': 'confirm', 'state': 'rejected',
                    'request_hash': digest(body.model_dump()), 'outcomes': {}, 'created_at': now(),
                    'reason': exc.detail.get('code') if isinstance(exc.detail, dict) else 'review_required'})
            except DuplicateKeyError:
                pass
            return await self.command(user, proposal_id, body.request_id, body.model_dump())

    async def _confirm_effect(self, user, proposal_id, body, request):
        actor, row = await self.load(user, proposal_id)
        key = proposal_id + ':' + body.request_id
        if await self.db[COMMANDS].find_one({'_id': key}):
            return await self.command(actor, proposal_id, body.request_id, body.model_dump())
        await self.verify_generation(row)
        if row['version'] != body.expected_version:
            fail('ai_invoice_version_changed', 'The reviewed selection changed. Review again.')
        units = {u['id']: u for u in row['units']}
        selected = []
        for unit_id, version in body.units.items():
            u = units.get(unit_id)
            if not u or u['state'] != 'reviewed' or u['reviewed_version'] != version:
                fail('ai_invoice_selection_unreviewed', 'Confirm only the exact reviewed eligible units.')
            e = await self.pre_effect_evidence(actor, row['scope'], u['evidence']['kind'], u['evidence']['id'])
            catalog = await self.db.invoice_quick_items.find_one(barn_filter(actor, {'id': u['review']['catalog_item_id']}), {'_id': 0}) if u['review'].get('catalog_item_id') else None
            if e['version'] != u['evidence']['version'] or e['flags'] or digest(catalog) != u['catalog_hash']:
                fail('ai_invoice_evidence_changed', 'Selected evidence, rate, payer or prior billing changed. Review again.')
            amount_fields(u['review']); selected.append(u)
        outcomes = {u['id']: {'unit_id': u['id'], 'state': 'pending', 'invoice_request_id': 'ai_invoice_' + u['id']} for u in selected}
        await self.command_capacity(proposal_id)
        receipt = {'_id': key, 'proposal_id': proposal_id, 'request_id': body.request_id, 'action': 'confirm', 'request_hash': digest(body.model_dump()), 'body': body.model_dump(), 'state': 'pending', 'outcomes': outcomes, 'created_at': now()}
        try:
            await self.db[COMMANDS].insert_one(receipt)
        except DuplicateKeyError:
            return await self.command(actor, proposal_id, body.request_id, body.model_dump())
        # Only this command may transition these exact reviewed units to pending.
        new = deepcopy(row)
        for u in new['units']:
            if u['id'] in body.units:
                u['state'] = 'pending'
        stamp(new)
        changed = await self.db[PROPOSALS].update_one({'_id': proposal_id, 'version': body.expected_version}, {'$set': {k:v for k,v in new.items() if k != '_id'}})
        if changed.matched_count not in {0, 1}:
            fail('ai_invoice_claim_unknown', 'The selection claim needs receipt reconciliation.', 503)
        if changed.matched_count == 0:
            for result in outcomes.values():
                result.update(state='failed', reason='selection_changed_before_claim')
            await self.db[COMMANDS].update_one({'_id': key}, {'$set': {'state': 'rejected', 'outcomes': outcomes}})
            return await self.command(actor, proposal_id, body.request_id, body.model_dump())
        for u in selected:
            outcome = outcomes[u['id']]
            claimed = False
            try:
                actor, _ = await self.authorize(user, row['scope'])
                e = await self.evidence(actor, row['scope'], u['evidence']['kind'], u['evidence']['id'])
                catalog = await self.db.invoice_quick_items.find_one(barn_filter(actor, {'id': u['review']['catalog_item_id']}), {'_id': 0}) if u['review'].get('catalog_item_id') else None
                if e['version'] != u['evidence']['version'] or e['flags'] or digest(catalog) != u['catalog_hash']:
                    fail('ai_invoice_evidence_changed', 'Evidence changed before adoption.')
                await self.db[CLAIMS].insert_one({'_id': u['id'], 'barn_id': resolve_barn_id(actor), 'proposal_id': proposal_id, 'command_id': key, 'invoice_request_id': outcome['invoice_request_id'], 'created_at': now()})
                claimed = True
                from routes.billing import InvoiceIn
                line = {**amount_fields(u['review']), 'service_from': e['service_date'], 'service_through': e['service_through'],
                    'ai_invoice_source_key': u['id'], 'ai_preparation_id': proposal_id, 'ai_job_id': row['job_id'], 'ai_output_version': row['job_output_version'],
                    'source_kind': e['kind'], 'source_record_id': e['id'], 'source_version': e['version'],
                    'rate_source_reference': u['review']['rate_source_reference'], 'reviewed_unit_version': u['reviewed_version'], 'rate_basis': 'issuer_reviewed_source'}
                raw = {**row['scope'], 'request_id': outcome['invoice_request_id'], 'status': 'draft', 'items': [line], 'issue_date': body.issue_date, 'due_date': body.due_date}
                invoice = await self.create_invoice(InvoiceIn(**raw), request, actor)
                outcome.update(state='completed', invoice_id=invoice['id'], invoice_number=invoice.get('invoice_number'))
            except DuplicateKeyError:
                outcome.update(state='outcome_unknown' if claimed else 'failed', reason='owner_receipt_required' if claimed else 'source_already_claimed')
            except HTTPException:
                outcome.update(state='outcome_unknown' if claimed else 'failed', reason='owner_receipt_required' if claimed else 'current_review_required')
            except Exception:
                outcome.update(state='outcome_unknown', reason='owner_receipt_required')
            # If receipt publication fails, stop. Do not proceed with other units.
            await self.publish_outcome(proposal_id, key, outcome)
        return await self.command(actor, proposal_id, body.request_id, body.model_dump())
