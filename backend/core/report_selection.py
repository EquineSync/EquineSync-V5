"""Bounded, read-only report selection and release context.

Internal cursor traversal preserves the 2,000 authorized-output cap. It grants
no new role, filter, source or provider authority and promises no snapshot.
"""
from __future__ import annotations
import asyncio
import hashlib
import inspect
import json
import math
import re
import time
from datetime import datetime, timezone
from fastapi import HTTPException
from fastapi.security import HTTPBearer

CAP = 2000
BATCH = 256
SCAN_LIMIT = 100000
SERVER_MS = 15000
READ_SECONDS = 30
CONTEXT_VERSION = 'report-context-v1'
VISIBLE_CRITERIA = frozenset({'status', 'category', 'type', 'start_date', 'end_date'})


def utc():return datetime.now(timezone.utc).isoformat()
def deadline():return time.monotonic() + READ_SECONDS

def unavailable():return HTTPException(409, 'Report coverage could not be established. Narrow the selection or try again under current access.')

async def bounded(awaitable, until):
    left = until - time.monotonic()
    if left <= 0:
        if inspect.iscoroutine(awaitable):awaitable.close()
        raise unavailable()
    try:return await asyncio.wait_for(awaitable, left)
    except (asyncio.TimeoutError, TimeoutError):raise unavailable() from None


def coverage(count, exhausted):
    return {'returned_rows': min(count, CAP), 'row_cap': CAP,
            'exhaustive': bool(exhausted),
            'state': 'complete_for_selection' if exhausted else 'partial_due_to_source_cap',
            'matching_rows': count if exhausted else 'at_least_2001'}


async def select_records(collection, query, sort_field, predicate, project, *, until):
    """Native Mongo ordering handles mixed/missing values and equal sort ties.

    project receives only raw predicate matches in bounded batches and applies
    existing authorized projections/exclusions BEFORE output rows are counted.
    No raw _id is passed to project or returned. Exhaustion is observed, never
    inferred from batch length/equality. Errors/ceilings return no ready result.
    """
    cursor = collection.find(query).sort([(sort_field, -1), ('_id', -1)]).batch_size(BATCH).max_time_ms(SERVER_MS)
    selected = []; pending = []; scanned = 0
    async def flush():
        nonlocal pending
        rows = project(pending)
        if inspect.isawaitable(rows):rows = await bounded(rows, until)
        pending = []
        for row in rows:
            if row is None:continue
            if len(selected) == CAP:return True
            selected.append(row)
        return False
    try:
        iterator = cursor.__aiter__()
        while True:
            try:raw = await bounded(iterator.__anext__(), until)
            except StopAsyncIteration:
                if pending and await flush():return selected, coverage(CAP + 1, False)
                return selected, coverage(len(selected), True)
            scanned += 1
            if scanned > SCAN_LIMIT:raise unavailable()
            record = {k:v for k,v in raw.items() if k != '_id'}
            if predicate(record):pending.append(record)
            if len(pending) == min(BATCH, CAP + 1 - len(selected)) and await flush():return selected, coverage(CAP + 1, False)
    except HTTPException:raise
    except Exception:raise unavailable() from None
    finally:
        try:await asyncio.wait_for(cursor.close(), 1.0)
        except Exception:raise unavailable() from None


def safe_criteria(filters):
    """Describe supported criteria without reflecting arbitrary body dictionaries.

    Selection still uses the original raw predicate. Redaction changes only its
    description, never the selected rows. Unknown/private/nested values withheld.
    """
    visible = {}; withheld = 0
    for key, value in (filters or {}).items():
        values = value if isinstance(value, list) else [value]
        if (key in VISIBLE_CRITERIA and len(values) <= 20
                and all(v is None or type(v) in (bool, int, float, str) for v in values)
                and all(len(str(v)) <= 120 for v in values)
                and all(not isinstance(v, float) or math.isfinite(v) for v in values)
                and (key not in {'start_date', 'end_date'} or all(isinstance(v, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', v) for v in values))):
            visible[key] = value
        else:withheld += 1
    return {'visible': visible, 'withheld_filter_count': withheld,
            'withheld_description': 'Private or unsupported filter descriptions withheld.' if withheld else None}


def context(filters, sources, skipped, *, started_at, completed_at, generated_at, effective_filters=None):
    partial = any(s['coverage']['state'] != 'complete_for_selection' for s in sources)
    return {'version': CONTEXT_VERSION, 'criteria': safe_criteria(filters if effective_filters is None else effective_filters),
            'requested_criteria': safe_criteria(filters),
            'read_started_at_utc': started_at, 'read_completed_at_utc': completed_at,
            'generated_at_utc': generated_at, 'as_of': 'Not applied; no atomic snapshot',
            'timezone_basis': 'Source date rules below; generation timestamps are UTC',
            'coverage_state': 'partial_due_to_source_cap' if partial else 'complete_for_selection',
            'sources': sources, 'skipped_sources': list(skipped),
            'totals_basis': 'Subtotal of exported rows; not a full-period or full-business total' if partial else 'Authorized exported selection only',
            'cell_text_limit': 2000, 'pdf_cell_text': 'Business cells may be shortened with an ellipsis; selection context is wrapped in full.'}


def source_context(key, label, result, *, date_field=None, filters=None):
    selected = filters or {}
    dates = {}
    if date_field:
        for date_key in ('start_date','end_date'):
            raw = str(selected.get(date_key) or '')
            dates[date_key] = raw[:10] if re.fullmatch(r'\d{4}-\d{2}-\d{2}', raw[:10]) else ('Boundary description withheld' if raw else '')
    return {'source_key': key, 'label': label, 'coverage': result,
            'date_basis': {'field': date_field, 'rule': 'Inclusive lexical first ten characters; no timezone conversion' if date_field else 'No date range applied', **dates}}


def actor_stamp(user):
    return (user.get('id'), user.get('barn_id'), user.get('role'), user.get('minor_status'),
            tuple(sorted(user.get('delegated_capabilities') or [])))


async def current_actor(getter, request, initial, *, until, db):
    # Server injects core.auth.get_current_user: the actual bearer/session,
    # account, membership and current delegations are re-read, uncached.
    # Parameterless factory callbacks remain usable by isolated router tests.
    parameters = inspect.signature(getter).parameters
    if 'creds' in parameters and 'request' in parameters:
        creds = await HTTPBearer(auto_error=False)(request)
        fresh = await bounded(getter(creds=creds, request=request), until)
    else:fresh = await bounded(getter(), until)
    from core.tenancy import make_require_active_facility
    await bounded(make_require_active_facility(db, getter)(user=fresh), until)
    if actor_stamp(fresh) != actor_stamp(initial):raise HTTPException(403, 'Report access changed. Reopen under your current account and facility.')
    return fresh


def scope_stamp(rows):
    # Private compare-only digest. Neither row bodies nor this digest is exported.
    return hashlib.sha256(json.dumps(sorted(rows, key=lambda r: json.dumps(r, sort_keys=True, default=str)), sort_keys=True, default=str).encode()).hexdigest()
