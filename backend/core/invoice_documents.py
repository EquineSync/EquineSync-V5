"""Read-only facility invoice PDFs and immutable, linked first-issue copies.

The private snapshot is inserted inside the owning issuance operation, before
its invoice write. Governed commands/periods claim first; legacy request-less
direct creates retain their existing non-idempotent contract. Only the invoice
write publishes the reference. An unlinked snapshot is never downloadable.
No provider, attachment, payment quote, or viewed-state operation occurs here.
"""
from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
from html import escape
import io
import json
import re

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import invoice_aging
from core.tenancy import find_barn_doc

VERSION = 'facility-invoice-document-v1'
COLLECTION = 'invoice_issued_documents'
REFERENCE = 'issued_document'
BINDING = ('id', 'barn_id', 'owner_id', 'payer_assignment_id', 'payer_assignment_version',
           'horse_id', 'rider_id', 'student_profile_id', 'billing_agreement_id')
BODY_FIELDS = ('invoice_number', 'issue_date', 'due_date', 'service_from', 'service_through',
               'subtotal', 'discount', 'tax_rate', 'tax_amount', 'total', 'notes')
LINE_FIELDS = ('description', 'label', 'quantity', 'unit_amount', 'amount', 'service_from', 'service_through')
# Preserve only provenance already recorded by the owning invoice workflow.
# No current catalogue lookup, invented price version, or private guard token.
PROVENANCE_FIELDS = ('source', 'recurring_charge_id', 'period_key', 'guardian_guard_policy_version',
                     'payer_change_revision', 'financial_revision')
# First-issue CAS protects everything from which the document was assembled.
SOURCE_FIELDS = tuple(dict.fromkeys((*BINDING, *BODY_FIELDS, *PROVENANCE_FIELDS, 'items', 'currency', 'aging_basis', REFERENCE)))


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def binding(invoice):
    return {key: invoice.get(key) for key in BINDING}


def body(invoice):
    result = {key: deepcopy(invoice.get(key)) for key in BODY_FIELDS}
    if 'tax_details' in invoice:
        result['tax_details'] = deepcopy(invoice['tax_details'])
    result['currency'] = invoice.get('currency', 'USD')
    lines = invoice.get('items', [])
    if not isinstance(lines, list) or any(not isinstance(line, dict) for line in lines):
        raise HTTPException(409, 'The saved invoice lines need review before a document can be produced')
    result['items'] = [{key: deepcopy(line.get(key)) for key in LINE_FIELDS} for line in lines]
    return result


async def names(db, invoice):
    barn = await find_barn_doc(db, invoice.get('barn_id'), {'_id': 0, 'name': 1}) or {}
    # The payer has already been checked by the owning route. Membership may
    # use the accepted responsibility model, so don't invent a home-barn test.
    payer = await db.users.find_one({'id': invoice.get('owner_id')}, {'_id': 0, 'full_name': 1}) or {}
    horse = await db.horses.find_one({'id': invoice.get('horse_id'), 'barn_id': invoice.get('barn_id')},
                                   {'_id': 0, 'name': 1}) if invoice.get('horse_id') else None
    return {'facility': barn.get('name'), 'payer': payer.get('full_name'), 'horse': (horse or {}).get('name')}


async def freeze(db, invoice, *, actor_id, command_id, tax_provenance=None):
    """Caller authorizes first issuance and publishes the ref with its invoice write."""
    if invoice.get('status') == 'draft' or not invoice_aging.facility(invoice):
        raise ValueError('Only facility first issuance can freeze a document')
    if REFERENCE in invoice:
        raise HTTPException(409, 'An existing issued document cannot be replaced')
    basis = deepcopy(invoice.get('aging_basis'))
    payload = {'version': VERSION, 'binding': binding(invoice), 'body': body(invoice),
               'names': await names(db, invoice), 'aging_basis': basis,
               'issued_at': (basis or {}).get('issued_at'), 'actor_id': actor_id, 'command_id': command_id}
    payload['recorded_provenance'] = {key: deepcopy(invoice[key]) for key in PROVENANCE_FIELDS if key in invoice}
    payload['recorded_provenance']['line_catalog_items'] = [line.get('catalog_item_id') for line in invoice.get('items', [])]
    if tax_provenance is not None:
        payload['tax_provenance'] = deepcopy(tax_provenance)
    fingerprint = digest(payload)
    key = 'invoice_document_' + fingerprint
    try:
        await db[COLLECTION].insert_one({'_id': key, **payload, 'sha256': fingerprint})
    except DuplicateKeyError:
        old = await db[COLLECTION].find_one({'_id': key}, {'_id': 0})
        if old != {**payload, 'sha256': fingerprint}:
            raise HTTPException(409, 'The original document needs reconciliation') from None
    return {'id': key, 'sha256': fingerprint, 'version': VERSION}


async def read(db, invoice):
    """Caller has checked current invoice access. This function performs no writes."""
    if invoice.get('status') == 'draft':
        if REFERENCE in invoice:
            raise HTTPException(409, 'This invoice document state needs reconciliation')
        return {'kind': 'draft', 'body': body(invoice), 'names': await names(db, invoice),
                'aging_basis': await invoice_aging.current_basis(db, invoice.get('barn_id')), 'issued_at': None}
    if REFERENCE not in invoice:
        # Mutable current names cannot stand in for unknown historical parties.
        return {'kind': 'legacy', 'body': body(invoice), 'names': {},
                'aging_basis': deepcopy(invoice.get('aging_basis')), 'issued_at': None}
    ref = invoice[REFERENCE]
    if not isinstance(ref, dict) or ref.get('version') != VERSION:
        raise HTTPException(409, 'The original invoice document is unavailable')
    saved = await db[COLLECTION].find_one({'_id': ref.get('id')}, {'_id': 0})
    if not saved:
        raise HTTPException(409, 'The original invoice document is unavailable')
    payload = {key: value for key, value in saved.items() if key != 'sha256'}
    try:
        fingerprint = digest(payload)
    except (TypeError, ValueError):
        raise HTTPException(409, 'The original invoice document needs reconciliation') from None
    if (saved.get('version') != VERSION or saved.get('binding') != binding(invoice)
            or fingerprint != ref.get('sha256') or saved.get('sha256') != ref.get('sha256')
            or ref.get('id') != 'invoice_document_' + saved['sha256']):
        raise HTTPException(409, 'The original invoice document needs reconciliation')
    return {'kind': 'issued', **{key: saved.get(key) for key in ('body', 'names', 'aging_basis', 'issued_at')},
            'sha256': saved['sha256']}


def text(value, fallback='Not recorded'):
    return escape(value) if isinstance(value, str) and value.strip() else fallback


def calendar(value):
    try:
        if isinstance(value, str) and date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    return 'Not recorded' if value is None or value == '' else 'Needs review'


def decimal(value, *, money=False):
    try:
        if isinstance(value, bool) or value is None:
            raise ValueError()
        number = Decimal(str(value))
        if not number.is_finite() or abs(number) > Decimal('90071992547409.91'):
            raise ValueError()
        if money and number != number.quantize(Decimal('.01')):
            raise ValueError()
        return format(number, ',.2f' if money else 'f')
    except (ValueError, InvalidOperation):
        return 'Not recorded' if value is None else 'Needs review'


def period(row, fallback=None):
    if row.get('service_from') in (None, '') and row.get('service_through') in (None, ''):
        return period(fallback) if fallback else 'Not recorded'
    start = calendar(row.get('service_from'))
    end = calendar(row.get('service_through') if row.get('service_through') not in (None, '') else row.get('service_from'))
    if start in {'Not recorded', 'Needs review'} or end in {'Not recorded', 'Needs review'} or start > end:
        return 'Needs review'
    return f'{start} through {end} (inclusive)'


def filename(invoice):
    reference = re.sub(r'[^A-Za-z0-9_-]', '_', str(invoice.get('invoice_number') or 'invoice'))[:80]
    return f'{reference}.pdf'


def html(document, invoice):
    data, labels, kind = document['body'], document.get('names') or {}, document['kind']
    heading = {'draft': 'DRAFT — NOT ISSUED', 'issued': 'ISSUED INVOICE', 'legacy': 'LEGACY INVOICE COPY'}[kind]
    caveat = {'draft': 'Draft invoice. Not issued or payable. Party details and timezone reflect current records.',
              'issued': 'Original invoice details recorded at first issue. Later payments, credits and delivery updates are shown in Billing.',
              'legacy': 'The original issued copy is unavailable. This document shows the invoice details on record. Original party names and first issue time cannot be verified.'}[kind]
    basis = document.get('aging_basis') or {}
    zone = basis.get('issuer_timezone')
    zone = text(zone) if invoice_aging.valid_zone(zone) else 'Unavailable — no timezone assumed'
    zone_source = 'Current facility setting' if kind == 'draft' else 'Recorded issuance basis' if basis.get('issued_at') else 'Issuance basis unavailable'
    currency = data.get('currency')
    currency = currency.upper() if isinstance(currency, str) and re.fullmatch('[A-Za-z]{3}', currency) else 'Currency unavailable'
    rows = ''.join(f'<div class="line"><p><b>{index + 1}. {text(line.get("description") or line.get("label"))}</b><br/>'
                   f'Quantity: {decimal(line.get("quantity"))} · Unit rate: {decimal(line.get("unit_amount"), money=True)} {currency}'
                   f' · Line amount: {decimal(line.get("amount"), money=True)} {currency}<br/>'
                   f'<small>Service: {period(line, data)}</small></p></div>' for index, line in enumerate(data['items']))
    totals = ''.join(f'<tr><th>{label}</th><td>{decimal(data.get(key), money=True)}</td></tr>' for key, label in
                     [('subtotal', 'Subtotal'), ('discount', 'Discount'), ('tax_amount', 'Tax'),
                      ('total', 'Draft total' if kind == 'draft' else 'Original invoice total')])
    details = data.get('tax_details')
    tax_summary = ''
    if details:
        tax_summary = (f'<h3>Issued tax details</h3><p>{text(details.get("jurisdiction_label"))} '
                       f'({text(details.get("jurisdiction_code"))}) · {text(details.get("category_label"))} '
                       f'({text(details.get("category_code"))})<br/>Treatment: {text(details.get("treatment"))}'
                       f' · Taxable base: {decimal(Decimal(details["taxable_base_cents"]) / 100, money=True)} {currency}</p>')
        if details.get('exemption_label'):
            tax_summary += f'<p>{text(details["exemption_label"])}</p>'
    elif kind != 'draft':
        tax_summary = '<p>Tax details were not recorded</p>'
    state = str(invoice.get('status') or '').lower()
    state = state if state in {'draft', 'open', 'overdue', 'paid', 'void', 'refunded', 'credit'} else 'Needs review'
    return f'''<html><body><h1>Facility invoice</h1><h2>{text(data.get('invoice_number'), 'Reference unavailable')}</h2>
      <p class="badge">{heading}</p><p>{caveat}</p>
      <p><b>Facility:</b> {text(labels.get('facility'), 'Original name unavailable' if kind == 'legacy' else 'Name unavailable')}<br/>
      <b>Payer:</b> {text(labels.get('payer'), 'Original name unavailable' if kind == 'legacy' else 'Name unavailable')}<br/>
      <b>Horse:</b> {text(labels.get('horse'))}</p>
      <p><b>Invoice date:</b> {calendar(data.get('issue_date'))}<br/><b>Due date:</b> {calendar(data.get('due_date'))}<br/>
      <b>Service period:</b> {period(data)}<br/><b>Issuer timezone:</b> {zone} ({zone_source})<br/>
      <b>First issued at (UTC):</b> {text(document.get('issued_at'), 'Not issued' if kind == 'draft' else 'Not verified')}<br/>
      <b>Current recorded state:</b> {escape(state)}</p>
      <p>Calendar dates above retain their written day in every viewer timezone. Currency: {currency}.</p>
      <h3>Invoice lines</h3>{rows}
      <table class="totals">{totals}<tr><th>Tax rate (%)</th><td>{decimal(data.get('tax_rate'))}</td></tr></table>
      {tax_summary}<h3>Invoice notes</h3><p class="notes">{text(data.get('notes'))}</p>
      <p class="notice">This document is not proof of payment, delivery or settlement. The original total is not a current payment quote. Open Billing for current balances, corrections, credits and payment history.</p>
      </body></html>'''


def pdf(document, invoice):
    import pymupdf
    content = html(document, invoice)
    if len(content.encode()) > 4_000_000:
        raise HTTPException(409, 'This invoice is too large for the document renderer; contact facility staff')
    style = '''body { font-family: sans-serif; font-size: 10pt; line-height: 1.3; color: #182824; }
      h1 { font-size: 24pt; margin: 6pt 0; } h2 { font-size: 16pt; margin: 6pt 0; } h3 { font-size: 12pt; margin: 8pt 0; }
      .badge { font-weight: bold; border: 1pt solid #777; padding: 8pt; }
      table { width: 100%; border-collapse: collapse; margin: 12pt 0; }
      th,td { text-align: left; padding: 5pt; vertical-align: top; border-bottom: .4pt solid #ccc; }
      .line { border-bottom: .4pt solid #ccc; page-break-inside: avoid; }
      .totals th { width: 75%; } small { font-size: 8pt; } .notice { border-top: 1pt solid #999; padding-top: 10pt; }
      p { margin: 8pt 0; } .notes { white-space: pre-wrap; }'''
    story = pymupdf.Story(html=content, user_css=style)
    output = io.BytesIO()
    writer = pymupdf.DocumentWriter(output)
    page = pymupdf.paper_rect('a4')
    try:
        for _ in range(200):
            device = writer.begin_page(page)
            more, _ = story.place(page + (36, 36, -36, -36))
            story.draw(device)
            writer.end_page()
            if not more:
                break
        else:
            raise HTTPException(409, 'The entire invoice could not fit in a bounded document')
    finally:
        writer.close()
    with pymupdf.open(stream=output.getvalue(), filetype='pdf') as result:
        reference = filename(document['body'])[:-4]
        for index, sheet in enumerate(result):
            sheet.insert_text((36, sheet.rect.height - 18),
                              f'Facility invoice | {reference} | Page {index + 1} of {len(result)}',
                              fontsize=8, color=(.3, .3, .3))
        return result.tobytes(garbage=3, deflate=True)
