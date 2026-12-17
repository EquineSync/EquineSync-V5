"""Prospective, minimized invoice evidence. Never reconstruct missing history.

The authoritative allocation/command owns its envelope. Auxiliary audit writes
are observational and cannot make an already applied financial action repeat.
"""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib

VERSION = 'invoice-evidence-v1'
AUTHORITY = ('barn_id', 'owner_id', 'payer_assignment_id', 'payer_assignment_version',
             'issuer_kind', 'issuer_id', 'issuer_payee_user_id', 'trainer_program_id',
             'trainer_agreement_id', 'trainer_agreement_version', 'guardian_guard_policy_version')
LINKS = ('operation_id', 'request_id', 'command_id', 'entry_id', 'adapter', 'action', 'provider_event_id',
         'checkout_session_id', 'payment_intent_id', 'refund_id')
RECORD = ('status', 'invoice_number', 'issue_date', 'due_date', 'service_from', 'service_through')
TIMES = ('source_at', 'effective_at', 'recorded_at')
PROVIDER = ('event_id', 'event_type', 'object_id', 'source_created', 'received_at',
            'authenticity', 'raw_sha256', 'parse_result')


def now():
    return datetime.now(timezone.utc).isoformat()


def select(row, fields):
    return {key: deepcopy(row[key]) for key in fields if key in row}


def actor_context(user):
    return {'id': user.get('id'), 'role': user.get('role')}


def envelope(invoice, *, action, operation_id, user=None, links=None, amount_cents=None,
             effective_at=None, source_at=None, provider=None, state='claimed'):
    from core.editor_commands import version
    from core.invoice_financial_commands import FIELDS
    from core.finance_editor_commands import CURRENT_COMMAND
    proof = CURRENT_COMMAND.get() or {}
    recorded = now()
    return {'version': VERSION, 'action': action, 'operation_id': operation_id,
            'invoice_id': invoice['id'], 'state': state, 'record': select(invoice, RECORD),
            'actor': actor_context(user) if user else None,
            'authority': {key: invoice.get(key) for key in AUTHORITY},
            'source': {'record_version': version({key: invoice.get(key) for key in FIELDS}),
                       'reviewed_base_version': proof.get('base_version'),
                       'editor_source_version': proof.get('source_version')},
            'links': select({**proof, **{key: value for key, value in (links or {}).items()
                                       if value is not None}}, LINKS),
            'amount_cents': amount_cents, 'currency': str(invoice.get('currency') or 'USD').upper(),
            'times': {'source_at': source_at, 'effective_at': effective_at, 'recorded_at': recorded},
            'provider': select(provider, PROVIDER) if provider else None}


def webhook_evidence(payload, event, *, verified):
    """Called only after signature verification or explicit development parsing."""
    obj = (event.get('data') or {}).get('object') or {}
    created = event.get('created')
    # Preserve the provider's exact timestamp; never replace it with receipt time.
    return {'event_id': event.get('id'), 'event_type': event.get('type'),
            'object_id': obj.get('id'), 'source_created': created if type(created) is int else None,
            'received_at': now(), 'authenticity': 'signature_verified' if verified else 'development_unsigned',
            'raw_sha256': hashlib.sha256(payload).hexdigest(), 'parse_result': 'parsed'}


def project_envelope(value):
    if not isinstance(value, dict) or value.get('version') != VERSION:
        return {'available': False, 'missing': ['historical_authority_and_source_context_not_recorded']}
    out = select(value, ('version', 'action', 'operation_id', 'invoice_id', 'state', 'amount_cents', 'currency'))
    out.update(available=True, record=select(value.get('record') or {}, RECORD), actor=select(value.get('actor') or {}, ('id', 'role')),
               authority=select(value.get('authority') or {}, AUTHORITY),
               source=select(value.get('source') or {}, ('record_version', 'reviewed_base_version', 'editor_source_version')),
               links=select(value.get('links') or {}, LINKS), times=select(value.get('times') or {}, TIMES),
               provider=select(value.get('provider') or {}, PROVIDER))
    out['missing'] = []
    if not out['actor'].get('role') and not out['provider']:
        out['missing'].append('actor_role_not_recorded')
    if not out['source'].get('reviewed_base_version'):
        out['missing'].append('registered_editor_base_version_not_recorded')
    return out


# Enrichment and authorization use the full invoice. Only the current payer's
# terms, readable document references and computed payment/status views leave
# personal invoice reads; management command history stays in storage.
PAYER_INVOICE_FIELDS = (
    'id', 'invoice_number', 'barn_id', 'owner_id', 'owner_name', 'horse_id', 'horse_name',
    'rider_id', 'rider_name', 'student_profile_id', 'payer_assignment_id', 'payer_assignment_version',
    'issue_date', 'due_date', 'service_from', 'service_through', 'items', 'subtotal', 'discount',
    'tax_rate', 'tax_amount', 'tax_details', 'total', 'currency', 'notes', 'status', 'created_by_role',
    'issued_document', 'attachments', 'sent_at', 'viewed_at', 'delivery_state', 'financial_projection',
    'aging_projection', 'payment_rail', 'settlement_status', 'paid_at', 'paid_via', 'refunded_amount',
    'amount_charged_cents', 'buyer_price_cents', 'platform_service_fee_cents', 'discount_cents',
    'returned_payment_fee_due_cents',
)


def payer_invoice(invoice):
    from core import invoice_attachments, invoice_documents
    row = select(invoice, PAYER_INVOICE_FIELDS)
    if invoice.get('created_by_role') == 'trainer' and invoice.get('created_by_user_id'):
        row['created_by_user_id'] = invoice['created_by_user_id']
    for key, fields in (('items', invoice_documents.LINE_FIELDS), ('attachments', invoice_attachments.PUBLIC_FIELDS)):
        if isinstance(row.get(key), list):
            row[key] = [select(item, fields) for item in row[key] if isinstance(item, dict)]
    if isinstance(row.get('issued_document'), dict):
        row['issued_document'] = select(row['issued_document'], ('id', 'sha256', 'version'))
    if isinstance(row.get('tax_details'), dict):
        from core.facility_invoice_tax import TERMS
        row['tax_details'] = select(row['tax_details'], (*TERMS, 'exemption_label', 'taxable_base_cents', 'tax_cents', 'total_cents'))
    return row


def public_invoice(invoice):
    """Keep new issuer-audit envelopes off ordinary payer/list responses."""
    row = deepcopy(invoice)
    for key in ('creation_evidence', 'view_evidence', 'payment_evidence'):
        row.pop(key, None)
    if row.get('tax_details'):
        # Reviewed tax amounts can travel with the invoice. Command and
        # safeguarding evidence are private to the issuing operation.
        for key in ('tax_provenance', 'create_request_hash', '_editor_command_proofs',
                    'guardian_guard_scope_reference', 'guardian_guard_state_token', 'guardian_guard_policy_version'):
            row.pop(key, None)
    ledger = row.get('financial_ledger')
    if isinstance(ledger, dict):
        for entry in ledger.get('entries') or []:
            if isinstance(entry, dict): entry.pop('evidence', None)
        if isinstance(ledger.get('reconciliation'), dict): ledger['reconciliation'].pop('evidence', None)
    return row


async def record_audit(db, invoice, *, action, user=None, outcome='success', metadata=None):
    # Even a replacement/mocked audit implementation must not retry the effect.
    try:
        from core import audit
        await audit.record(action=action, user=user, barn_id=invoice.get('barn_id'),
                           resource_type='invoice', resource_id=invoice['id'], outcome=outcome,
                           metadata=metadata or {}, _db=db)
    except Exception:
        pass


async def project(db, invoice):
    """The caller must authorize this exact current invoice before and after reads.

    No receipt handlers run here: some recover receipts or contact providers.
    Joins use only persisted rows bound to this invoice, never an actor-wide dump.
    """
    scope = {'invoice_id': invoice['id'], 'barn_id': invoice.get('barn_id')}
    commands = await db.invoice_financial_commands.find(scope).to_list(length=501)
    sends = await db.invoice_send_attempts.find(scope).to_list(length=501)
    editors = await db.registered_editor_command_receipts.find({
        'barn_id': invoice.get('barn_id'), 'context.record_id': invoice['id'],
        'adapter': {'$in': ['financial_reconciliation', 'financial_disclosure']},
        'state': {'$ne': 'withdrawn'}   # closed by its sender before it arrived: it never reached this invoice
    }).to_list(length=501)
    entries = (invoice.get('financial_ledger') or {}).get('entries') or []
    # Provider metadata alone is untrusted linkage. Join only session IDs held
    # by this invoice's actual financial claims/allocations, then resource ID.
    sessions = {r.get('session_id') for r in commands if r.get('session_id')}
    for row in entries:
        session = (row.get('evidence') or {}).get('links', {}).get('checkout_session_id')
        if session: sessions.add(session)
    for key in ('stripe_checkout_session_id', 'last_expired_checkout_session_id'):
        if invoice.get(key): sessions.add(invoice[key])
    events = await db.barn_invoice_billing_events.find({
        'resource_id': invoice['id'], 'object_id': {'$in': sorted(sessions)}
    }).to_list(length=501) if sessions else []
    audits = await db.audit_log.find({'barn_id': invoice.get('barn_id'), 'resource_type': 'invoice',
                                      'resource_id': invoice['id']}).sort('ts', 1).to_list(length=501)
    return {'invoice_id': invoice['id'], 'evidence_version': VERSION,
            'historical_notice': 'Missing historical evidence was not reconstructed from current roles or provider state.',
            'limited': any(len(rows) > 500 for rows in (commands, sends, editors, events, audits, entries)),
            'allocations': [{**select(row, ('id', 'kind', 'amount_cents', 'currency', 'recorded_at', 'received_date', 'payment_basis', 'related_entry_id', 'charged_cents', 'charged_refund_cents', 'fee_refund_cents')),
                             'evidence': project_envelope(row.get('evidence'))} for row in entries[:500]],
            'commands': [{**select(row, ('id', 'kind', 'state', 'started_at', 'updated_at', 'session_id')),
                          'evidence': project_envelope(row.get('evidence'))} for row in commands[:500]],
            'registered_commands': [{**select(row, ('request_id', 'adapter', 'action', 'state', 'base_version', 'started_at', 'completed_at')),
                                     'actor': select(row.get('execution_actor') or {}, ('id', 'role')),
                                     'context': select(row.get('context') or {}, ('subject_id', 'record_id', 'source_version')),
                                     'historical_actor_unavailable': not bool(row.get('execution_actor'))} for row in editors[:500]],
            'sends': [{**select(row, ('request_id', 'status', 'created_at', 'completed_at')),
                       'evidence': project_envelope(row.get('evidence')),
                       'delivery': {key:select(((row.get('response') or {}).get('delivery') or {}).get(key) or {}, ('status',)) for key in ('email','in_app')}} for row in sends[:500]],
            'creation': project_envelope(invoice.get('creation_evidence')),
            'first_view': project_envelope(invoice.get('view_evidence')),
            'latest_processor_outcome': project_envelope(invoice.get('payment_evidence')),
            'legacy_reconciliation': project_envelope((invoice.get('financial_ledger') or {}).get('reconciliation', {}).get('evidence')),
            'provider_events': [{**select(row, ('id', 'type', 'object_id', 'processing_status', 'summary', 'resource_id', 'received_at', 'processed_at', 'retry_count', 'delivery_count', 'last_delivery_matches_first')),
                                 'first_delivery': select(row.get('first_delivery') or {}, PROVIDER),
                                 'last_delivery': select(row.get('last_delivery') or {}, PROVIDER),
                                 'historical_integrity_unavailable': not bool(row.get('first_delivery'))} for row in events[:500]],
            'audit_events': [{**select(row, ('id', 'ts', 'actor_user_id', 'actor_role', 'action', 'outcome', 'status_code')),
                              'links': select(row.get('metadata') or {}, LINKS),
                              'recorded_details': select(row.get('metadata') or {}, ('amount', 'status', 'line_item_count', 'invoice_number'))} for row in audits[:500]]}
