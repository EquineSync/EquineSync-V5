"""Explicit facility calendar aging, separate from financial/payment truth.

Legacy rows use the current configured facility basis with disclosed provenance;
reads never backfill issued records. Independent issuers do not borrow this zone.
"""
from datetime import date, datetime, timezone
import hashlib
import json
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from core.tenancy import find_barn_doc

VERSION = 'facility-invoice-aging-v1'


def _version(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def facility(row):
    return row.get('created_by_role') != 'trainer' and row.get('issuer_kind') not in {'trainer', 'trainer_program', 'provider'}


def valid_zone(value):
    if not isinstance(value, str) or not value or value.strip() != value:
        return False
    try:
        ZoneInfo(value)
        return True
    except (ZoneInfoNotFoundError, ValueError):
        return False


def setting_basis(barn_id, settings):
    configured = settings.get('timezone') if isinstance(settings, dict) else None
    ready = bool(barn_id) and valid_zone(configured)
    source = {'version': VERSION, 'barn_id': barn_id, 'configured_timezone': configured if isinstance(configured, str) else None}
    return {'version': VERSION, 'basis': 'current_facility_setting', 'barn_id': barn_id,
            'basis_version': _version(source), 'issuer_timezone': configured if ready else None,
            'status': 'ready' if ready else 'unavailable',
            'reason': None if ready else 'The facility timezone is unavailable. The due date and payment balance are unchanged.',
            'source': 'facility_profile_timezone', 'source_confirmation': 'configured_setting_not_historical_agreement'}


async def current_basis(db, barn_id):
    try:
        settings = await find_barn_doc(db, barn_id, {'_id': 0, 'timezone': 1})
    except Exception:
        # A failed lookup must not silently invent a zone. It is also not a
        # stable setting that an issuer may acknowledge for first issuance.
        raise HTTPException(503, 'The facility timezone could not be checked. Retry before issuing the invoice.') from None
    return setting_basis(barn_id, settings)


async def reviewed_basis(db, barn_id, supplied_version):
    basis = await current_basis(db, barn_id)
    if not supplied_version or supplied_version != basis['basis_version']:
        raise HTTPException(409, {'code': 'invoice_aging_basis_changed',
                                 'message': 'Review the current facility timezone before issuing this invoice.'})
    return basis


def snapshot(basis, *, actor_id, now=None):
    # These are the explicitly reviewed terms at the command preflight. Later
    # facility-setting changes cannot change the terms of this issuance.
    return {**basis, 'issuance_mode': 'reviewed_manual_issuance', 'confirmed_by_user_id': actor_id,
            'issued_at': (now or datetime.now(timezone.utc)).isoformat()}


def materializer_snapshot(basis, *, actor_id, now=None):
    """Existing materialization uses configured terms, not invented review."""
    return {**basis, 'issuance_mode': 'materializer_configured_setting',
            'recorded_by_user_id': actor_id,
            'issued_at': (now or datetime.now(timezone.utc)).isoformat()}


def _due_day(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
        return parsed if parsed.isoformat() == value else None
    except ValueError:
        return None


def project(row, current=None, *, now=None, report_day=None):
    now = now or datetime.now(timezone.utc)
    result = {'version': VERSION, 'basis': 'unavailable', 'basis_version': None,
              'issuer_timezone': None, 'due_date': row.get('due_date'),
              'as_of_instant': now.astimezone(timezone.utc).isoformat() if now.tzinfo is not None else None, 'as_of_date': None,
              'clock_basis': 'explicit_report_calendar_date' if report_day is not None else 'server_instant',
              'state': 'unavailable', 'reason': None, 'recorded_status': row.get('status')}
    if row.get('status') not in {'open', 'overdue'}:
        return {**result, 'state': 'not_applicable'}
    if not facility(row):
        return {**result, 'reason': 'This independent issuer has no reviewed timezone basis in this facility workflow.'}
    frozen = row.get('aging_basis')
    chosen = frozen if 'aging_basis' in row else current
    if not isinstance(chosen, dict) or chosen.get('version') != VERSION or chosen.get('barn_id') != row.get('barn_id'):
        return {**result, 'reason': 'The issuer timezone basis is unavailable.'}
    if frozen is not None and (not frozen.get('issued_at') or not (
            frozen.get('issuance_mode') == 'reviewed_manual_issuance' and frozen.get('confirmed_by_user_id')
            or frozen.get('issuance_mode') == 'materializer_configured_setting' and frozen.get('recorded_by_user_id'))):
        return {**result, 'reason': 'The issuance timezone provenance needs review.'}
    result.update(basis='issuance_snapshot' if 'aging_basis' in row else 'legacy_current_facility_setting',
                  basis_version=chosen.get('basis_version'), issuer_timezone=chosen.get('issuer_timezone'),
                  issuance_mode=chosen.get('issuance_mode'))
    if chosen.get('status') != 'ready' or not valid_zone(chosen.get('issuer_timezone')):
        return {**result, 'reason': chosen.get('reason') or 'The issuer timezone is unavailable.'}
    due = _due_day(row.get('due_date'))
    if due is None:
        return {**result, 'reason': 'The intended due calendar day needs issuer review.'}
    if now.tzinfo is None:
        return {**result, 'reason': 'The current instant is unavailable.'}
    day = report_day if isinstance(report_day, date) and not isinstance(report_day, datetime) else now.astimezone(ZoneInfo(chosen['issuer_timezone'])).date()
    result.update(as_of_date=day.isoformat(), state='past_due' if due < day else 'due' if due == day else 'current')
    return result


async def enrich(db, rows, *, now=None, report_day=None):
    now = now or datetime.now(timezone.utc)
    bases = {}
    for row in rows:
        barn_id = row.get('barn_id')
        if facility(row) and 'aging_basis' not in row and barn_id not in bases:
            try:
                bases[barn_id] = await current_basis(db, barn_id)
            except HTTPException:
                bases[barn_id] = None
    return [{**row, 'aging_projection': project(row, bases.get(row.get('barn_id')), now=now, report_day=report_day)} for row in rows]


def aging_bases(rows):
    values = {}
    for row in rows:
        p = row.get('aging_projection') or {}
        item = {key: p.get(key) for key in ('basis', 'issuer_timezone', 'basis_version', 'as_of_date')}
        values[_version(item)] = item
    return list(values.values())


def for_report(projection, day):
    """An explicitly selected report day never pretends to be live now."""
    p = dict(projection or {})
    if day is None or p.get('version') != VERSION:
        return p
    p.update(clock_basis='explicit_report_calendar_date', as_of_date=day.isoformat())
    if p.get('state') in {'current', 'due', 'past_due'}:
        due = _due_day(p.get('due_date'))
        if due is None or not valid_zone(p.get('issuer_timezone')):
            p.update(state='unavailable', reason='The report aging basis needs review.')
        else:
            p['state'] = 'past_due' if due < day else 'due' if due == day else 'current'
    return p
