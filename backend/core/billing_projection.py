"""Read-only invoice financial truth shared by list, summary and collection.

BIL-R035/036/039/062/068. The issued total is never rewritten. Existing
whole-invoice status is a bookkeeping fact, not proof of bank settlement.
Legacy partial balances, account credit notes and returned fees have no
allocation/collection contract in this runtime: expose an explicit hold,
never infer a residual or price the original total again. No provider calls.
"""
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation

from core import platform_service_fee as psf
from core.invoice_financial_commands import BUSY

VERSION = "invoice-financial-projection-v1"
MAX_CENTS = 9007199254740991


def cents(value, *, signed=False):
    """Reject rounded, non-finite, boolean and unsafe money representations."""
    try:
        if isinstance(value, bool):
            raise ValueError
        amount = Decimal(str(value)) * 100
        if not amount.is_finite() or amount != amount.to_integral_value() or abs(amount) > MAX_CENTS:
            raise ValueError
        if not signed and amount < 0:
            raise ValueError
        return int(amount)
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("The invoice amount needs issuer reconciliation.") from None


def _integer_cents(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_CENTS:
        raise ValueError("The payment amount needs issuer reconciliation.")
    return value


def project_invoice(row, *, linked_credit=False, duplicate=False):
    """Project an already-authorized row. This function never grants access."""
    currency = row.get("currency", "USD")
    currency = currency.upper() if isinstance(currency, str) else None
    trainer = row.get("created_by_role") == "trainer"
    result = {
        "version": VERSION, "invoice_id": row.get("id"),
        "issuer_kind": "trainer" if trainer else "facility",
        "issuer_id": row.get("created_by_user_id") if trainer else row.get("barn_id", "primary"),
        "currency": currency, "issued_amount_cents": None,
        "remaining_service_amount_cents": None, "quote": None,
        "state": "review_required", "collectable": False, "collection_hold": None,
        "payment_basis": "invoice_record", "settlement_status": row.get("settlement_status"),
        "recorded_refund_cents": None, "confirmed_refund_cents": None,
        "recorded_payment_cents": None, "recorded_credit_cents": None, "recorded_discount_cents": None,
        "recorded_return_cents": None,
        "returned_payment_fee_due_cents": None,
    }

    def hold(reason, state="review_required"):
        result.update(state=state, collection_hold=reason)
        return result

    if row.get("issuer_kind") == "trainer_program":
        result.update(issuer_kind="trainer_program", issuer_id=row.get("trainer_program_id"))
    if duplicate:
        return hold("Duplicate invoice identity needs issuer reconciliation.")
    if trainer and row.get("issuer_kind") != "trainer_program":
        return hold("This historical trainer invoice needs an explicit reviewed program and payee binding.")
    if trainer and not result["issuer_id"]:
        return hold("The invoice's training program needs issuer reconciliation.")
    if currency != "USD":
        return hold("This invoice currency is not supported for an authoritative payment quote.")
    try:
        result["issued_amount_cents"] = cents(row.get("total"), signed=row.get("status") == "credit")
    except ValueError as exc:
        return hold(str(exc))
    amount = result["issued_amount_cents"]
    status = row.get("status")
    if status == "draft":
        result["state"] = "draft"
        return result
    if status == "credit" or linked_credit:
        return hold("An account credit needs issuer allocation before another payment.")
    if status == "void":
        result.update(state="history", remaining_service_amount_cents=0, payment_basis="void_record")
        return result
    if row.get("financial_ledger"):
        if status not in {"open", "overdue", "paid", "refunded", "partially_refunded"}:
            return hold("The invoice status needs issuer reconciliation.")
        from core.financial_journal import position
        try:
            balance = position(row)
            result.update(remaining_service_amount_cents=balance['remaining_service_cents'],
                          recorded_payment_cents=balance['paid_cents'],
                          recorded_credit_cents=balance['credited_cents'],
                          recorded_discount_cents=balance['discounted_cents'],  # FF-34-R001 slice B
                          recorded_return_cents=balance['returned_cents'],
                          recorded_refund_cents=balance['refunded_cents'],
                          returned_payment_fee_due_cents=balance['returned_fee_due_cents'],
                          payment_basis="issuer_reviewed_allocation_ledger")
            if row.get('financial_command'):
                return hold(BUSY, 'pending_confirmation')
            if row.get('settlement_status') in {'processing', 'awaiting_authorization'} or row.get('payment_pending'):
                return hold('Payment confirmation is pending; do not pay again.', 'pending_settlement')
            returned_attempt = any(item.get('session_id') == row.get('stripe_checkout_session_id') and item.get('state') == 'returned' for item in row['financial_ledger'].get('terminal_attempts', []))
            if balance['returned_fee_due_cents'] or (row.get('settlement_status') == 'returned' and not returned_attempt):
                return hold('Returned-payment fees require separate reviewed collection.', 'returned_payment')
            if row.get('stripe_checkout_session_id') and not returned_attempt and status not in {'paid', 'refunded', 'partially_refunded'}:
                return hold('A payment attempt needs confirmation before another payment.', 'pending_confirmation')
            amount = balance['remaining_service_cents']
            due = date.fromisoformat(row.get('due_date'))
            if due.isoformat() != row['due_date']: raise ValueError('Review the due date.')
            if row.get('issuer_kind') == 'trainer_program' and amount:
                from core.trainer_billing_authority import pricing_disclosure
                if row.get('accepted_pricing_disclosure') != pricing_disclosure(result['issued_amount_cents'], currency):
                    return hold('The accepted trainer service amount and fee-inclusive price require source review before payment.')
            fee_surface = psf.SURFACE_TRAINER_AGREEMENT_INVOICES if row.get('issuer_kind') == 'trainer_program' else psf.SURFACE_BARN_INVOICES
            quote = psf.pricing(fee_surface, amount) if amount else None
            if quote:
                for key, value in quote.items():
                    if key.endswith('_cents'): _integer_cents(value)
            result.update(state='payable' if amount else 'history', quote=quote, collectable=bool(amount))
            return result
        except (ValueError, TypeError) as exc:
            return hold(str(exc) or 'Allocation evidence needs reconciliation.')
    if row.get("issuer_kind") == "trainer_program":
        return hold("The trainer invoice needs its exact accepted agreement and allocation record reconciled.")
    if any(k in row for k in ("amount_remaining", "paid_amount", "amount_paid", "credit_applied", "allocations", "payment_allocations")):
        return hold("Partial payment or credit allocation needs an authoritative remaining balance.")
    if row.get("financial_command"):
        return hold(BUSY, "pending_confirmation")
    if row.get("settlement_status") in {"processing", "awaiting_authorization"} or row.get("payment_pending"):
        return hold("Payment confirmation is pending; do not pay again.", "pending_settlement")
    if row.get("settlement_status") == "returned" or row.get("returned_payment_fee_due_cents"):
        try:
            if "returned_payment_fee_due_cents" in row:
                result["returned_payment_fee_due_cents"] = _integer_cents(row["returned_payment_fee_due_cents"])
        except ValueError as exc:
            return hold(str(exc))
        return hold("The returned payment and any fee need issuer reconciliation before another payment.", "returned_payment")
    if row.get("settlement_status") not in {None, "settled"}:
        return hold("The payment settlement state needs issuer reconciliation.")
    # A created Checkout session is not payment proof. Card authorizations
    # also need a terminal result before another attempt is offered.
    if status in {"open", "overdue"} and (row.get("stripe_checkout_session_id") or row.get("stripe_payment_intent_id")):
        return hold("A payment attempt needs confirmation before another payment.", "pending_confirmation")
    try:
        recorded_refund = cents(row.get("refunded_amount") or 0)
        refund_limit = _integer_cents(row["amount_charged_cents"]) if row.get("paid_via") == "stripe_connect" and row.get("amount_charged_cents") is not None else amount
        if recorded_refund > refund_limit:
            raise ValueError("Refund records exceed the issued amount and need issuer reconciliation.")
        result["recorded_refund_cents"] = recorded_refund
        refunds = row.get("refunds") or []
        if not isinstance(refunds, list):
            raise ValueError("Refund records need issuer reconciliation.")
        seen, confirmed = set(), 0
        for refund in refunds:
            if not isinstance(refund, dict) or not refund.get("id") or refund["id"] in seen:
                raise ValueError("Duplicate or incomplete refund evidence needs issuer reconciliation.")
            seen.add(refund["id"])
            if str(refund.get("currency", "")).upper() != currency:
                raise ValueError("Refund currency needs issuer reconciliation.")
            if refund.get("status") != "succeeded":
                return hold("Refund confirmation is pending or unsuccessful; the issuer must reconcile it.", "refund_review")
            confirmed += cents(refund.get("amount"))
        if refunds and confirmed != recorded_refund:
            raise ValueError("Refund evidence and the recorded refund total disagree.")
        result["confirmed_refund_cents"] = confirmed if refunds else None
    except ValueError as exc:
        return hold(str(exc))
    if status in {"paid", "void", "refunded", "partially_refunded"}:
        result.update(state="history", remaining_service_amount_cents=0,
                      payment_basis="processor_record" if row.get("paid_via") == "stripe_connect" else "bookkeeping_record")
        return result
    if status not in {"open", "overdue"}:
        return hold("The invoice status needs issuer reconciliation.")
    if recorded_refund:
        return hold("An open invoice with a recorded refund needs issuer reconciliation.")
    try:
        due = date.fromisoformat(row.get("due_date"))
        if due.isoformat() != row["due_date"]:
            raise ValueError
    except (ValueError, TypeError):
        return hold("The invoice due date needs correction by its issuer.")
    quote = psf.pricing(psf.SURFACE_BARN_INVOICES, amount) if amount else None
    if quote:
        try:
            for key, value in quote.items():
                if key.endswith("_cents"):
                    _integer_cents(value)
        except ValueError:
            return hold("The payment quote exceeds the supported exact amount and needs issuer reconciliation.")
    result.update(state="payable" if amount else "zero_balance", remaining_service_amount_cents=amount,
                  collectable=bool(amount), quote=quote)
    return result


def project_rows(rows, *, linked_credit_ids=()):
    """Stable IDs must not count twice. Missing historical IDs stay isolated."""
    counts = Counter((r.get("barn_id", "primary"), r["id"]) for r in rows if r.get("id"))
    from core.financial_evidence import public_invoice
    return [{**public_invoice(row), "financial_projection": project_invoice(
        row, linked_credit=(row.get("barn_id", "primary"), row.get("id")) in linked_credit_ids,
        duplicate=bool(row.get("id") and counts[(row.get("barn_id", "primary"), row["id"])] > 1),
    )} for row in rows]


async def enrich_invoices(db, rows, *, now=None, report_day=None):
    """Load only linked credit evidence for already-scoped invoices.

    Do not return credit parties/amounts; a linked adjustment that no longer
    has payer disclosure authority can still make collection unsafe.
    """
    groups = {}
    linked = set()
    for row in rows:
        if row.get("id"):
            groups.setdefault(row.get("barn_id", "primary"), set()).add(row["id"])
    for barn_id, ids in groups.items():
        credits = await db.invoices.find({"barn_id": barn_id, "credit_for_invoice_id": {"$in": sorted(ids)}, "status": "credit"},
                                         {"_id": 0}).to_list(length=None)
        from core.financial_journal import credit_note_identity
        for credit in credits:
            target = next((row for row in rows if row.get('id') == credit['credit_for_invoice_id'] and row.get('barn_id', 'primary') == barn_id), {})
            # A note-backed credit is never reversed (financial_journal._reversed), so every one counts.
            exact = [entry for entry in (target.get('financial_ledger') or {}).get('entries', []) if entry.get('kind') == 'credit' and entry.get('credit_note_id') == credit.get('id') and entry.get('credit_note_identity') == credit_note_identity(credit)]
            if len(exact) != 1: linked.add((barn_id, credit['credit_for_invoice_id']))
    from core.invoice_aging import enrich
    enriched = await enrich(db, project_rows(rows, linked_credit_ids=linked), now=now, report_day=report_day)
    # FF-34-R005 C2: an open dispute's amount is set aside from overdue (BPF-REQ-053); both sides see it.
    # Founder, 9 Nov: a dispute raised on or before the due date never reads overdue, so screens also get when it
    # was raised and whether that was before the due date, on the issuer's own day.
    from core.invoice_disputes import dispute_holds, opened_before_due
    holds = await dispute_holds(db, [row["id"] for row in enriched if row.get("id")])
    for row in enriched:
        hold = holds.get(row.get("id"))
        if hold and hold["cents"]:
            zone = (row.get("aging_projection") or {}).get("issuer_timezone")
            row["financial_projection"] = {**row["financial_projection"], "in_dispute": True,
                                           "disputed_amount_cents": hold["cents"], "dispute_opened_at": hold["opened_at"],
                                           "dispute_before_due": opened_before_due(hold["opened_at"], row.get("due_date"), zone)}
    return enriched


def project_provider_invoice(row):
    """Provider issuer and payer screens share the exact same hold/quote."""
    out = {'version': VERSION, 'invoice_id': row.get('id'), 'issuer_kind': 'provider', 'issuer_id': row.get('provider_user_id'),
           'currency': str(row.get('currency') or 'USD').upper(), 'issued_amount_cents': None, 'remaining_service_amount_cents': None,
           'collectable': False, 'quote': None, 'state': 'review_required', 'collection_hold': None,
           'settlement_status': row.get('settlement_status'), 'recorded_refund_cents': None}
    def hold(reason, state='review_required'):
        out.update(collection_hold=reason,state=state);return out
    try:
        total=cents(row.get('total'));refunded=_integer_cents(row.get('refunded_amount_cents') or 0)
        charged=_integer_cents(row.get('amount_charged_cents',total))
        if refunded>charged: raise ValueError('Refunds exceed the recorded payment.')
        out.update(issued_amount_cents=total,recorded_refund_cents=refunded)
    except ValueError as error: return hold(str(error))
    if out['currency']!='USD':return hold('This payment currency needs issuer review.')
    if row.get('financial_effect'):return hold('A financial action needs confirmation before another action.','pending_confirmation')
    if row.get('settlement_status') in {'processing','awaiting_authorization'}:return hold('Payment confirmation is pending; do not pay again.','pending_settlement')
    if row.get('settlement_status')=='returned' or row.get('returned_payment_fee_due_cents'):return hold('The returned payment and fee require issuer reconciliation.','returned_payment')
    if row.get('status') in {'paid','refunded','void'}:
        out.update(state='history',remaining_service_amount_cents=0);return out
    if row.get('status')=='draft':out['state']='draft';return out
    if row.get('status') not in {'open','overdue'}:return hold('The invoice status needs review.')
    if row.get('stripe_checkout_session_id') or row.get('stripe_payment_intent_id'):return hold('A prior payment attempt needs confirmation.','pending_confirmation')
    if refunded or any(key in row for key in ('paid_amount','amount_paid','amount_remaining','allocations')):return hold('Existing payment or allocation evidence needs reconciliation.')
    out.update(state='payable' if total else 'history',collectable=bool(total),remaining_service_amount_cents=total,quote=psf.pricing(psf.SURFACE_PROVIDER_INVOICES,total) if total else None)
    return out


def project_package_purchase(row):
    out={'version':VERSION,'purchase_id':row.get('id'),'state':row.get('status'),'settlement_status':row.get('settlement_status'),
         'amount_cents':row.get('amount_cents'),'recorded_refund_cents':row.get('refunded_amount_cents') or 0,'available_credits':None,'hold':None}
    try:
        total=_integer_cents(row.get('lesson_credits_total'));remaining=_integer_cents(row.get('lesson_credits_remaining'));refunded=_integer_cents(row.get('refunded_credits') or 0)
        expired_out=_integer_cents(row.get('forfeited_credits') or 0)+_integer_cents(row.get('refund_due_credits') or 0)  # FF-14-R006
        if remaining+refunded+expired_out>total:raise ValueError('Lesson credit balances need reconciliation.')
        if row.get('financial_effect'):raise ValueError('A financial action needs confirmation before credits can change.')
        if row.get('settlement_status') in {'processing','awaiting_authorization','returned'}:raise ValueError('Package settlement is not confirmed.')
        if row.get('status') not in {'active','depleted','refunded'}:raise ValueError('The package is not active.')
        out['available_credits']=remaining
    except ValueError as error:out['hold']=str(error)
    return out
