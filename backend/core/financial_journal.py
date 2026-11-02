"""Invoice allocations in exact minor units, with an append-only evidence trail.

These writers record issuer-reviewed external payments, credits and refunds.
They never manufacture a processor settlement or trigger a money movement.
"""
import hashlib
import json
from copy import deepcopy
from datetime import date, datetime, timezone
from fastapi import HTTPException
from core import invoice_financial_commands as commands

VERSION = 'invoice-allocation-ledger-v1'
MAX_CENTS = 9007199254740991
KINDS = {'external_payment', 'credit', 'external_refund', 'payment_returned', 'returned_fee', 'returned_fee_payment', 'waive_returned_fee',
         'discount', 'reversal'}
# FF-34-R001 slice B (lead, 1 Nov 2026). A waiver or write-off needs an approver over a threshold
# (BPF-PERM-009); thresholds and the second approver are FF-34-R002, not built, so both are
# refused until it lands (the lead logs this for the founder with R002).
AWAITING_SECOND_APPROVER = {'waiver', 'write_off'}
AWAITING_SECOND_APPROVER_DETAIL = ('A waiver or write-off needs a second approver over a threshold (FF-34-R002), '
                                   'which is not available yet. Nothing was recorded.')
# A discount reduces what is owed, never all of it and never past this share of the issued amount
# in total: a whole-balance discount is a write-off by another name and waits for R002 too (lead,
# 1 Nov). The one place this limit is set.
DISCOUNT_MAX_SHARE_BPS = 5000
DISCOUNT_LIMIT_DETAIL = ('A discount cannot settle the whole balance or exceed half of the issued amount in total; '
                         'that is a write-off, which needs a second approver (FF-34-R002).')
# Processor-confirmed entries moved real money and are corrected through the processor, never reversed.
PROCESSOR_BASIS = 'verified_processor_terminal_event'
REFUND_KINDS = {'external_refund', 'processor_refund', 'payment_returned'}
PAYMENT_EVIDENCE_CONFLICT = 'Payment evidence must identify one unique payment.'
ALLOCATABLE_STATUSES = {"open", "overdue", "paid", "refunded", "partially_refunded"}

# FF-34-R001: what each adjustment type records, and what happens to money, said before it is
# confirmed. None of these moves money: each records reviewed evidence of money that moved
# outside EquineSync, or a bookkeeping decision. (A processor refund, which does move money,
# has its own previewed path: core/financial_processor_refunds.py.)
EFFECTS = {
    'external_payment': ('Records a payment the payer made outside EquineSync.',
                         'EquineSync moves no money. The payment already happened outside EquineSync.'),
    'credit': ('Applies a credit, reducing what the payer owes. It is not cash received.',
               'EquineSync moves no money. This is a bookkeeping credit.'),
    'external_refund': ('Records a refund paid back outside EquineSync, against one recorded payment.',
                        'EquineSync moves no money. The refund already happened outside EquineSync.'),
    'payment_returned': ('Records that one recorded payment was returned unpaid, so it is owed again.',
                         'EquineSync moves no money. This records a return that already happened.'),
    'returned_fee': ('Adds the returned-payment fee to what the payer owes.',
                     'EquineSync moves no money. The fee is added to the balance.'),
    'returned_fee_payment': ('Records payment of the returned-payment fee made outside EquineSync.',
                             'EquineSync moves no money. The payment already happened outside EquineSync.'),
    'waive_returned_fee': ('Waives the returned-payment fee. It is not recorded as cash received.',
                           'EquineSync moves no money. This is a bookkeeping waiver.'),
    'discount': ('Reduces what the payer owes as a discount. It is not cash received.',
                 'EquineSync moves no money. This is a bookkeeping discount.'),
    'reversal': ('Undoes one entry recorded in error, as if it had not been recorded. The original stays in the history.',
                 'EquineSync moves no money. This is a bookkeeping correction.'),
}


def reject_duplicate_payment_reference(invoice, reference):
    """Reject a known duplicate before claiming a new editor command.

    This is a preflight only. The allocation ledger and invoice CAS still
    enforce uniqueness if another writer changes the invoice after review.
    """
    entries = (invoice.get('financial_ledger') or {}).get('entries', [])
    # A reversed payment no longer holds its evidence, as in position(): it may be recorded again, corrected.
    try: reversed_ids = _reversed(entries)
    except ValueError: reversed_ids = set()  # position() refuses the ledger itself
    if any(entry.get('kind') in {'external_payment', 'processor_payment'} and entry.get('id') not in reversed_ids
           and entry.get('evidence_reference') == reference for entry in entries):
        raise HTTPException(409, PAYMENT_EVIDENCE_CONFLICT)


def external_payment_metadata(body, *, required=False):
    """Business evidence dates are not the time EquineSync recorded the entry."""
    method, received = body.get('payment_method'), body.get('received_date')
    if method is None and received is None and not required:
        return {}  # Preserve historical records and their original request hashes.
    if body.get('kind') != 'external_payment' or method not in {'cash', 'check', 'external'}:
        raise HTTPException(422, 'Choose cash, check or externally received payment')
    try:
        parsed = date.fromisoformat(received) if isinstance(received, str) else None
        if parsed is None or parsed.isoformat() != received: raise ValueError()
    except ValueError:
        raise HTTPException(422, 'Enter the actual date received as a valid calendar date') from None
    return {'payment_method': method, 'received_date': received}


def integer(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_CENTS:
        raise ValueError('Financial amounts must be exact nonnegative minor units.')
    return value


def position(row):
    ledger = row.get('financial_ledger')
    if not isinstance(ledger, dict) or ledger.get('version') != VERSION or ledger.get('currency') != str(row.get('currency', 'USD')).upper():
        raise ValueError('Allocation evidence is unavailable or uses another currency.')
    from core.billing_projection import cents
    issued = integer(ledger.get('issued_cents'))
    if issued != cents(row.get('total')): raise ValueError('Issued amount differs from allocation evidence.')
    paid, credit, discount, refunded, returned, fee, fee_waived, fee_paid = 0, 0, 0, 0, 0, 0, 0, 0
    entries, ids, references = ledger.get('entries'), set(), set()
    if not isinstance(entries, list): raise ValueError('Allocation entries are invalid.')
    payments, credit_notes, returns, fees_for_return = {}, set(), set(), set()
    surplus_payments = {e.get('id') for e in entries if isinstance(e, dict) and e.get('barn_credit') == 'surplus_payment'}
    reversed_ids = _reversed(entries)
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get('id') or entry['id'] in ids or entry.get('currency') != ledger['currency']:
            raise ValueError('Duplicate or invalid allocation evidence.')
        ids.add(entry['id'])
        value = integer(entry.get('amount_cents'))
        kind = entry.get('kind')
        if kind == 'reversal' or entry['id'] in reversed_ids:
            continue  # a reversal and the entry it undoes leave the position as if neither was recorded
        if kind in {'external_payment', 'processor_payment'}:
            if not entry.get('evidence_reference') or entry['evidence_reference'] in references:
                raise ValueError(PAYMENT_EVIDENCE_CONFLICT)
            references.add(entry['evidence_reference'])
            payments[entry['id']] = {'amount': value, 'returned': 0, 'refunded': 0}
            paid += value
        elif kind == 'credit':
            if entry.get('credit_note_id'):
                if entry['credit_note_id'] in credit_notes: raise ValueError('A credit note cannot be allocated twice.')
                credit_notes.add(entry['credit_note_id'])
            credit += value
        elif kind == 'discount':
            discount += value
            if discount * 10000 > issued * DISCOUNT_MAX_SHARE_BPS or issued - credit - discount - paid + returned <= 0:
                raise ValueError(DISCOUNT_LIMIT_DETAIL)
        elif kind in {'external_refund', 'processor_refund', 'payment_returned'}:
            # Only the barn credit clawback returns a surplus payment, after taking its credit back (B2).
            if entry.get('related_entry_id') in surplus_payments and not (
                    kind == 'payment_returned' and entry.get('barn_credit') == 'surplus_returned'):
                raise ValueError(BARN_CREDIT_PINNED)
            parent = payments.get(entry.get('related_entry_id'))
            if not parent or parent['returned'] + parent['refunded'] + value > parent['amount']:
                raise ValueError('Refund or return exceeds its exact original payment allocation.')
            if kind in {'external_refund', 'processor_refund'}: refunded += value; parent['refunded'] += value
            else: returned += value; parent['returned'] += value; returns.add(entry['id'])
        elif kind == 'returned_fee':
            if entry.get('links_return') and entry.get('related_entry_id') in returns:  # FU-FIN-03
                if entry['related_entry_id'] in fees_for_return: raise ValueError(RETURN_FEE_TWICE)
                fees_for_return.add(entry['related_entry_id'])
            fee += value
        elif kind == 'waive_returned_fee': fee_waived += value
        elif kind == 'returned_fee_payment': fee_paid += value
        else: raise ValueError('Unsupported allocation entry.')
        if credit + discount > issued or paid - returned + credit + discount > issued or fee_waived + fee_paid > fee:
            raise ValueError('Allocations exceed the issued obligation or available fee.')
        if max(paid, credit, refunded, returned, fee) > MAX_CENTS: raise ValueError('Allocation totals exceed supported exact amounts.')
    return {'issued_cents': issued, 'paid_cents': paid, 'credited_cents': credit, 'discounted_cents': discount,
            'refunded_cents': refunded, 'returned_cents': returned, 'reversed_count': len(reversed_ids),
            'remaining_service_cents': issued - credit - discount - paid + returned,
            'returned_fee_due_cents': fee - fee_waived - fee_paid, 'currency': ledger['currency'],
            'entry_count': len(entries)}


def _reversed(entries):
    """The ids of entries undone by a reversal, checked in order. A reversal undoes exactly one
    earlier entry recorded here from reviewed evidence, for its exact amount, once; never another
    reversal, never a processor-confirmed entry (real money: corrected through the processor), never
    a credit applied from a credit note (it stays with its note), never a payment a refund or
    return still stands against, and never a return its returned-payment fee still names (FU-FIN-03:
    reverse the fee first). Only a fee recorded with links_return names its return: an older fee is
    not linked even when it carries a related_entry_id (the form used to keep a stale one), stays due
    after its return is reversed until it is reversed or waived in its own step, and does not count as
    that return's fee. A linked fee that was waived or paid is reversed after its waiver or payment."""
    earlier, reversed_ids = {}, set()
    for entry in entries:
        if not isinstance(entry, dict): raise ValueError('Duplicate or invalid allocation evidence.')
        if entry.get('kind') == 'reversal':
            target = earlier.get(entry.get('related_entry_id'))
            if (not target or target.get('kind') in {'reversal', 'processor_payment', 'processor_refund'}
                    or target.get('payment_basis') == PROCESSOR_BASIS or target['id'] in reversed_ids
                    # A credit applied from a credit note stays with its note; releasing a note is not built.
                    or (target.get('kind') == 'credit' and target.get('credit_note_id'))
                    # Tied to the payer's barn credit (FF-34-R004); only the clawback undoes an application,
                    # giving its credit back to the wallet in the same step (B2).
                    or (target.get('barn_credit') in BARN_CREDIT_MARKS
                        and not (target['barn_credit'] == 'applied' and entry.get('barn_credit') == 'unapplied'))
                    or entry.get('amount_cents') != target.get('amount_cents')):
                raise ValueError('A reversal must undo one earlier recorded entry, for its exact amount, once.')
            reversed_ids.add(target['id'])
        if entry.get('id'): earlier[entry['id']] = entry
    for entry in entries:
        if (entry.get('kind') in REFUND_KINDS and entry.get('id') not in reversed_ids
                and entry.get('related_entry_id') in reversed_ids):
            raise ValueError('That entry has a refund or return recorded against it; reverse that first.')
        if (entry.get('kind') == 'returned_fee' and entry.get('links_return') and entry.get('id') not in reversed_ids
                and entry.get('related_entry_id') in reversed_ids
                and (earlier.get(entry['related_entry_id']) or {}).get('kind') == 'payment_returned'):
            raise ValueError(RETURN_HAS_FEE)
    return reversed_ids


def check_fee_link(ledger, body):
    """A returned-payment fee recorded from now on names the return it was charged for (FU-FIN-03), and
    a new manual fee is refused once the manual fees standing here equal the returns standing here (lead,
    2 Nov): a fee from before fees named their return is not linked, so without this count a second fee
    could be charged for the same return. A fee is recorded after its returned payment, never alone."""
    if body.get('kind') != 'returned_fee':
        return
    entries = [e for e in ledger.get('entries', []) if isinstance(e, dict)]
    try: undone = _reversed(entries)
    except ValueError as error: raise HTTPException(409, str(error)) from None
    # Fees and returns counted on the same basis: every entry the issuer recorded (as an adjustment or
    # in the historical reconciliation), never the processor's own fee, which stands for a return the
    # processor recorded without a returned-payment entry. A historical fee with no return entry behind
    # it takes a fee slot too; reverse it first if a later return needs its own fee.
    manual_fees = sum(1 for e in entries if e.get('kind') == 'returned_fee' and e.get('id') not in undone
                      and e.get('payment_basis') != PROCESSOR_BASIS)
    returns = sum(1 for e in entries if e.get('kind') == 'payment_returned' and e.get('id') not in undone
                  and e.get('payment_basis') != PROCESSOR_BASIS)
    if manual_fees >= returns:
        raise HTTPException(422, 'Each returned payment recorded here already has its fee. Record the returned payment first, '
                                 'or reverse a fee recorded in error')
    charged = {e.get('related_entry_id') for e in entries
               if e.get('kind') == 'returned_fee' and e.get('links_return') and e.get('id') not in undone}
    open_returns = {e['id'] for e in entries if e.get('kind') == 'payment_returned'
                    and e.get('id') not in undone and e.get('id') not in charged}
    linked = body.get('related_entry_id') or None
    if linked is None and open_returns:
        raise HTTPException(422, 'Choose the returned payment this fee is for')
    if linked is not None and linked not in open_returns:
        raise HTTPException(422, 'Choose a returned payment on this invoice that has no fee recorded yet')


def initialize(row):
    if row.get('financial_ledger'):
        position(row)
        return deepcopy(row['financial_ledger'])
    if row.get('status') not in {'open', 'overdue'} or any(row.get(k) is not None for k in ('amount_remaining', 'paid_amount', 'amount_paid', 'credit_applied', 'allocations', 'payment_allocations')):
        raise HTTPException(409, 'This legacy balance needs explicit source reconciliation before allocation.')
    if row.get('stripe_checkout_session_id') or row.get('stripe_payment_intent_id') or row.get('settlement_status') or row.get('refunded_amount'):
        raise HTTPException(409, 'Existing payment evidence must be reconciled before recording a new allocation.')
    from core.billing_projection import cents
    return {'version': VERSION, 'currency': str(row.get('currency', 'USD')).upper(), 'issued_cents': cents(row.get('total')), 'entries': []}


PREVIEW_CHANGED = 'The invoice changed after this adjustment was previewed. Review its effect again.'
RETURN_FEE_TWICE = 'That returned payment already has its returned-payment fee recorded.'
RETURN_HAS_FEE = 'That return has its returned-payment fee recorded against it; reverse the fee first.'
# FF-34-R004: a payment whose excess became barn credit, and a credit paid from barn credit. Neither is
# reversed or returned through the ordinary adjustment routes: only the barn credit clawback (B2) undoes
# an application ('unapplied') and returns a surplus payment ('surplus_returned'), taking the credit back
# in step. These marks are set only by the barn credit flow (the HTTP models forbid the field).
BARN_CREDIT_MARKS = ('surplus_payment', 'applied', 'unapplied', 'surplus_returned')
BARN_CREDIT_PINNED = "This entry is tied to the payer's barn credit; it cannot be reversed or returned here yet."


def preview_token(invoice, body):
    """Binds a confirmation to the preview it was shown (FF-34-R001): the exact invoice that was
    projected plus the entry's own inputs. Any change to either is a different token."""
    from core.editor_commands import version
    entry = {k: body.get(k) or None for k in ('kind', 'related_entry_id', 'credit_note_id')}
    entry['amount_cents'] = body.get('amount_cents')
    entry['evidence_reference'] = (str(body.get('evidence_reference') or '').strip() or None) if body.get('kind') == 'external_payment' else None
    return hashlib.sha256(json.dumps([version(invoice), entry], sort_keys=True).encode()).hexdigest()


def _balance_view(p):
    return {k: p[k] for k in ('remaining_service_cents', 'returned_fee_due_cents', 'paid_cents', 'credited_cents',
                              'refunded_cents', 'returned_cents')}


def preview(invoice, body):
    """What one adjustment would do, before it is confirmed (FF-34-R001): the invoice's exact
    position now and after the entry, under the same allocation rules the write enforces, its
    status change, and what happens to money. Writes nothing. The write re-checks everything
    (authority, credit-note ownership, the current invoice), so a preview is never a promise."""
    kind = body.get('kind')
    if kind in AWAITING_SECOND_APPROVER:
        raise HTTPException(409, AWAITING_SECOND_APPROVER_DETAIL)
    if kind not in KINDS:
        raise HTTPException(422, 'Choose one supported adjustment type')
    try: amount = integer(body.get('amount_cents'))
    except ValueError as error: raise HTTPException(422, str(error)) from None
    if amount <= 0:
        raise HTTPException(422, 'Enter an exact positive amount')
    if kind == 'returned_fee':
        from core.platform_service_fee import RETURNED_PAYMENT_FEE_CENTS
        if amount != RETURNED_PAYMENT_FEE_CENTS: raise HTTPException(422, 'Use the governed returned-payment fee amount')
    if body.get('credit_note_id') and kind != 'credit':
        raise HTTPException(422, 'Only a credit can use a credit note')
    if invoice.get('status') not in ALLOCATABLE_STATUSES:
        raise HTTPException(409, 'This invoice is not available for financial allocations')
    ledger = initialize(invoice)
    check_fee_link(ledger, body)
    try: before = position({**invoice, 'financial_ledger': ledger})
    except ValueError as error: raise HTTPException(409, str(error)) from None
    reference = str(body.get('evidence_reference') or '').strip() or 'preview-evidence-reference'
    entry = {'id': 'preview-entry', 'kind': kind, 'amount_cents': amount, 'currency': ledger['currency'],
             'evidence_reference': reference, 'related_entry_id': body.get('related_entry_id') or None}
    if kind == 'returned_fee' and entry['related_entry_id']: entry['links_return'] = True
    if body.get('credit_note_id'): entry['credit_note_id'] = body['credit_note_id']
    after_ledger = deepcopy(ledger); after_ledger['entries'].append(entry)
    try: after = position({**invoice, 'financial_ledger': after_ledger})
    except ValueError as error: raise HTTPException(409, str(error)) from None
    effect, money = EFFECTS[kind]
    return {'kind': kind, 'amount_cents': amount, 'currency': ledger['currency'], 'effect': effect,
            'external_funds': money, 'moves_money': False, 'preview_token': preview_token(invoice, body),
            'status_before': invoice.get('status'), 'status_after': 'paid' if after['remaining_service_cents'] == 0 else 'open',
            'before': _balance_view(before), 'after': _balance_view(after)}


async def record(db, user, invoice, body, *, authorize):
    from core.trainer_program_commands import invoice_authority_lock
    async with invoice_authority_lock(db, user, invoice, action="record", request_id=body["request_id"]):
        return await _record(db, user, invoice, body, authorize=authorize)


async def _record(db, user, invoice, body, *, authorize):
    """One invoice CAS appends one entry. Unknown claim failures stay held."""
    await authorize(invoice)
    from core.finance_editor_commands import assert_source_record
    assert_source_record("invoices", invoice)
    kind = body.get('kind')
    if kind in AWAITING_SECOND_APPROVER:
        raise HTTPException(409, AWAITING_SECOND_APPROVER_DETAIL)
    if kind not in KINDS or not body.get('confirmed'):
        raise HTTPException(422, 'Confirm one supported financial adjustment')
    try: amount = integer(body.get('amount_cents'))
    except ValueError as error: raise HTTPException(422, str(error)) from None
    if amount <= 0 or len(str(body.get('reason', '')).strip()) < 3 or not str(body.get('evidence_reference', '')).strip():
        raise HTTPException(422, 'Enter an amount, reason and exact source evidence reference')
    request_id = body['request_id']
    key = hashlib.sha256(f"{invoice['barn_id']}:{invoice['id']}:{user['id']}:{request_id}".encode()).hexdigest()
    content = {k: body.get(k) for k in ('kind', 'amount_cents', 'reason', 'evidence_reference', 'related_entry_id', 'credit_note_id')}
    metadata = external_payment_metadata(body)
    content.update(metadata)
    fingerprint = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
    existing_entry = next((e for e in (invoice.get('financial_ledger') or {}).get('entries', []) if e.get('id') == key), None)
    if existing_entry:
        if existing_entry.get('payload_hash') != fingerprint: raise HTTPException(409, 'This adjustment request contains different content')
        return {'state': 'completed', 'invoice_id': invoice['id'], 'entry_id': key}
    # Checked after the replay above: a completed request's own entry changes the invoice.
    if body.get('preview_token') is not None and body['preview_token'] != preview_token(invoice, body):
        raise HTTPException(409, PREVIEW_CHANGED)
    if kind == 'external_payment':
        metadata = external_payment_metadata(body, required=True)
    if invoice.get('financial_command'): raise HTTPException(409, commands.BUSY)
    if invoice.get("status") not in ALLOCATABLE_STATUSES:
        raise HTTPException(409, "This invoice is not available for financial allocations")
    if kind == 'returned_fee':
        from core.platform_service_fee import RETURNED_PAYMENT_FEE_CENTS
        if amount != RETURNED_PAYMENT_FEE_CENTS: raise HTTPException(422, 'Use the governed returned-payment fee amount')
    ledger = initialize(invoice)
    check_fee_link(ledger, body)
    entry = {'id': key, 'request_id': request_id, 'kind': kind, 'amount_cents': amount,
             'currency': ledger['currency'], 'reason': body['reason'], 'evidence_reference': body['evidence_reference'],
             'related_entry_id': body.get('related_entry_id'), 'payload_hash': fingerprint,
             'recorded_by': user['id'], 'recorded_by_name': user.get('full_name') or user.get('name'), 'recorded_at': datetime.now(timezone.utc).isoformat(),
             'payment_basis': 'issuer_reviewed_external_evidence', **metadata,
             **({'links_return': True} if kind == 'returned_fee' and body.get('related_entry_id') else {}),
             # FF-34-R004: set only by the barn credit flow (the HTTP models forbid these fields).
             **({'barn_credit': body['barn_credit']} if body.get('barn_credit') in BARN_CREDIT_MARKS else {}),
             **({'amount_received_cents': body['amount_received_cents']} if body.get('barn_credit') == 'surplus_payment' else {})}
    await bind_credit_note(db, invoice, entry, body.get('credit_note_id'))
    ledger['entries'].append(entry)
    try: projected = position({**invoice, 'financial_ledger': ledger})
    except ValueError as error: raise HTTPException(409, str(error)) from None
    command = await commands.claim(db, invoice, actor_id=user['id'], actor=user, kind='allocation', details={'request_id': request_id, 'entry_id': key})
    # A known authority denial occurs before any allocation effect.
    try: await authorize(invoice)
    except HTTPException:
        await commands.finish(db, invoice, command, state='rejected')
        raise
    from core import financial_evidence as evidence
    entry['evidence'] = evidence.envelope(invoice, action='invoice.' + kind, operation_id=key, user=user,
        links={'command_id':command['id'], 'entry_id':key, 'request_id':request_id}, amount_cents=amount,
        effective_at=metadata.get('received_date'), state='completed')
    status = 'paid' if projected['remaining_service_cents'] == 0 else 'open'
    result = await db.invoices.update_one({'id': invoice['id'], 'barn_id': invoice['barn_id'], 'financial_command.id': command['id']},
        {'$set': {'financial_ledger': ledger, 'status': status, 'financial_projection_version': VERSION, 'returned_payment_fee_due_cents': projected['returned_fee_due_cents']}} )
    if result.matched_count != 1: raise HTTPException(409, 'The allocation outcome requires receipt review; do not repeat it')
    await commands.finish(db, invoice, command)
    # A reversal is audited with what it undid and why (lead, 1 Nov).
    reversal = {'reverses_entry_id': body.get('related_entry_id'), 'reason': body['reason']} if kind == 'reversal' else {}
    await evidence.record_audit(db, invoice, action='invoice.' + kind, user=user,
        metadata={'command_id':command['id'], 'entry_id':key, 'request_id':request_id, **reversal})
    return {'state': 'completed', 'invoice_id': invoice['id'], 'entry_id': key}


async def receipt(db, user, invoice, request_id):
    entry = next((e for e in (invoice.get('financial_ledger') or {}).get('entries', []) if e.get('request_id') == request_id and e.get('recorded_by') == user['id']), None)
    if entry: return {'state': 'completed', 'invoice_id': invoice['id'], 'entry_id': entry['id']}
    # Only this journal's own claims: another command with the same request id (a barn credit give-back)
    # is not an adjustment still pending.
    claim = await db[commands.COLLECTION].find_one({'invoice_id': invoice['id'], 'barn_id': invoice['barn_id'], 'actor_id': user['id'], 'kind': 'allocation', 'details.request_id': request_id}, {'_id': 0})
    if not claim: raise HTTPException(404, 'Adjustment receipt not found')
    return {'state': 'rejected' if claim.get('state') == 'rejected' else 'pending', 'invoice_id': invoice['id']}


async def reconcile_legacy(db, user, invoice, body, *, authorize):
    from core.trainer_program_commands import invoice_authority_lock
    async with invoice_authority_lock(db, user, invoice, action="reconcile_legacy", request_id=body["request_id"]):
        return await _reconcile_legacy(db, user, invoice, body, authorize=authorize)


async def _reconcile_legacy(db, user, invoice, body, *, authorize):
    """Replace ambiguous legacy arithmetic only with a reviewed exact ledger.

    Original facts remain in the reconciliation snapshot. Pending provider
    attempts cannot be declared settled by this accounting action.
    """
    await authorize(invoice)
    from core.finance_editor_commands import assert_source_record
    assert_source_record('invoices', invoice)
    if invoice.get('financial_ledger'):
        saved = invoice['financial_ledger'].get('reconciliation', {})
        if saved.get('request_id') == body['request_id'] and saved.get('recorded_by') == user['id']:
            return {'id': invoice['id'], 'state': 'completed'}
        raise HTTPException(409, 'This invoice already has an allocation ledger; append a reviewed adjustment instead')
    if not body.get('confirmed') or len(body.get('reason', '').strip()) < 3:
        raise HTTPException(422, 'Review and confirm the complete historical source evidence')
    if invoice.get('status') not in {'open', 'overdue', 'paid', 'refunded', 'partially_refunded'}:
        raise HTTPException(409, 'This invoice cannot receive a historical allocation ledger')
    if invoice.get('financial_command') or invoice.get('payment_pending') or invoice.get('settlement_status') in {'processing', 'awaiting_authorization'}:
        raise HTTPException(409, 'A payment outcome is still unknown; reconcile its exact provider receipt first')
    if (invoice.get('stripe_checkout_session_id') or invoice.get('stripe_payment_intent_id')) and invoice.get('settlement_status') not in {'settled', 'returned'}:
        raise HTTPException(409, 'The existing processor attempt requires verified terminal evidence')
    from core.billing_projection import cents
    ledger = {'version': VERSION, 'currency': str(invoice.get('currency') or 'USD').upper(), 'issued_cents': cents(invoice['total']), 'entries': []}
    stamp = datetime.now(timezone.utc).isoformat()
    for entry in body.get('entries', []):
        metadata = external_payment_metadata(entry)
        saved = {**entry, 'currency': ledger['currency'], 'recorded_by': user['id'], 'recorded_at': stamp, 'request_id': body['request_id'], 'payment_basis': 'issuer_reviewed_historical_evidence', **metadata}
        await bind_credit_note(db, invoice, saved, entry.get('credit_note_id'))
        ledger['entries'].append(saved)
    try:
        result = position({**invoice, 'financial_ledger': ledger})
    except ValueError as error: raise HTTPException(422, str(error)) from None
    if invoice.get('status') in {'paid', 'refunded', 'partially_refunded'} and result['remaining_service_cents']:
        raise HTTPException(409, 'The reviewed allocations do not explain the historical paid status')
    # Where the legacy system recorded exact arithmetic, it must agree with the
    # entered evidence. A correction needs its own append-only adjustment.
    mappings = {'amount_paid': 'paid_cents', 'paid_amount': 'paid_cents', 'credit_applied': 'credited_cents', 'amount_remaining': 'remaining_service_cents', 'refunded_amount': 'refunded_cents'}
    for old, new in mappings.items():
        if invoice.get(old) is not None and cents(invoice[old]) != result[new]:
            raise HTTPException(409, f'The entered evidence does not reconcile {old.replace("_", " ")}')
    original = {key: deepcopy(invoice.get(key)) for key in commands.FIELDS if key not in {'financial_ledger', 'financial_command'}}
    ledger['reconciliation'] = {'request_id': body['request_id'], 'recorded_by': user['id'], 'recorded_at': stamp,
        'reason': body['reason'], 'evidence_reference': body['evidence_reference'], 'original': original}
    claim = await commands.claim(db, invoice, actor_id=user['id'], actor=user, kind='legacy_reconciliation', details={'request_id': body['request_id']})
    try: await authorize(invoice)
    except HTTPException:
        await commands.finish(db, invoice, claim, state='rejected')
        raise
    from core import financial_evidence as evidence
    ledger['reconciliation']['evidence'] = evidence.envelope(invoice, action='invoice.legacy_reconciliation',
        operation_id=claim['id'], user=user, links={'command_id':claim['id'],'request_id':body['request_id']}, state='completed')
    changed = await db.invoices.update_one({'id': invoice['id'], 'barn_id': invoice['barn_id'], 'financial_command.id': claim['id']},
        {'$set': {'financial_ledger': ledger, 'financial_projection_version': VERSION}})
    if changed.matched_count != 1: raise HTTPException(409, 'Check the reconciliation receipt before another action')
    await commands.finish(db, invoice, claim)
    await evidence.record_audit(db, invoice, action='invoice.legacy_reconciliation', user=user,
        metadata={'command_id':claim['id'], 'request_id':body['request_id']})
    return {'id': invoice['id'], 'state': 'completed'}



def credit_note_identity(note):
    keys = ('id', 'barn_id', 'owner_id', 'currency', 'total', 'status', 'credit_for_invoice_id')
    return hashlib.sha256(json.dumps({k: note.get(k) for k in keys}, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


async def bind_credit_note(db, invoice, entry, credit_note_id):
    if not credit_note_id: return
    note = await db.invoices.find_one({'id': credit_note_id, 'barn_id': invoice['barn_id'], 'credit_for_invoice_id': invoice['id'], 'status': 'credit'}, {'_id': 0})
    from core.billing_projection import cents
    if not note or entry['kind'] != 'credit' or note.get('owner_id') != invoice.get('owner_id') or str(note.get('currency') or 'USD').upper() != str(invoice.get('currency') or 'USD').upper() or cents(note.get('total'), signed=True) != -entry['amount_cents']:
        raise HTTPException(409, 'The credit note must match this exact payer, invoice, currency and credit amount')
    entry['credit_note_id'] = note['id']
    entry['credit_note_identity'] = credit_note_identity(note)
