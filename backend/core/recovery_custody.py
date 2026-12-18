"""Author-controlled private recovery catalogue, export and soft-delete restore.

No administrator/guardian private-content bypass; no purge or provider action.
An authenticated discard receipt identifies only a known server revision.
Unknown/offline/conflicting browser copies remain separately preserved.
"""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.input_recovery import (RecoveryStore, configuration, authorize, validate_subject_fields, _unwrap, fail,
                                 own_input)
from core.recovery_disposition import require_current_policy, _date, lifecycle_metadata
from core.retention import SOFT_DELETE_RECOVERY_DAYS
from core.tenancy import resolve_barn_id


def restore_until(row):
    if row.get('state') != 'discarded':
        return None
    stamp = _date(row.get('discarded_at'))
    return stamp + timedelta(days=SOFT_DELETE_RECOVERY_DAYS) if stamp else None


def restore_allowed(row):
    until = restore_until(row)
    return row.get('state') == 'discarded' and until is not None and datetime.now(timezone.utc) < until


async def catalogue(db, user, *, state='active', after=None):
    configuration()
    query = {'user_id': user['id'], 'barn_id': resolve_barn_id(user), 'state': state, 'snapshot': {'$ne': None}}
    if state == 'active':
        query['lifecycle.kind'] = {'$ne': 'completion_marker'}
    if after:
        query['draft_id'] = {'$gt': after}
    # Page the scanned rows, not just authorized entries, to avoid both
    # unbounded scans and claiming the first permitted prefix is the whole list.
    rows = await db.private_input_recovery.find(query).sort('draft_id', 1).to_list(51)
    items = []
    for row in rows[:50]:
        try:
            access = await authorize(db, user, row, allow_historical_ai=True)
            require_current_policy(row)
        except (HTTPException, ValueError):
            continue
        until = restore_until(row)
        historical = bool((access or {}).get('historical'))
        items.append({k: row.get(k) for k in ('draft_id', 'adapter', 'subject_id', 'record_id', 'state', 'revision', 'updated_at', 'discarded_at')} |
                     {'restore_until': until.isoformat() if until else None,
                      'can_restore': restore_allowed(row) and not historical,
                      'can_export': row.get('state') == 'active' or restore_allowed(row),
                      **({'historical': historical, 'read_only': True, 'unconfirmed': True,
                          'source_version': row.get('source_version'),
                          'current_source_version': (access or {}).get('current_source_version')} if row['adapter'] == 'ai_review' else {})})
    return {'items': items, 'next_after': rows[49]['draft_id'] if len(rows) > 50 else None,
            'scope': 'Current author and facility; unavailable contexts are withheld.'}


async def exportable_row(db, user, draft_id):
    """Read-only custody access. Never used to reopen an editable draft/key."""
    _, keys, _ = configuration()
    store = RecoveryStore(db)
    row = await db.private_input_recovery.find_one({'draft_id': draft_id, 'user_id': user['id'],
                                                  'barn_id': resolve_barn_id(user)})
    if not row:
        fail(404, 'recovery_not_found', 'This private recovery draft is unavailable.')
    access = await authorize(db, user, row, allow_historical_ai=True)
    require_current_policy(row)
    if row.get('state') != 'active' and not restore_allowed(row):
        fail(409, 'recovery_export_window_closed', 'This private draft is outside its available recovery window.')
    key = _unwrap(row, keys)
    payload = store._decrypt_snapshot(row, key)
    await validate_subject_fields(db, user, row, payload)
    # Add forms (the lead on #1700, 18 Dec 2026): once a reference a barn-wide draft names is lost, an export carries
    # only its person's own fields (core/input_recovery.own_input).
    payload = await own_input(db, user, row, payload)
    return row, key, payload, access or {}


def export_content(row, key, payload, access=None):
    """Project raw input and retained AI originals without executable choices."""
    value = {'input': payload}
    if row['adapter'] != 'ai_review':
        return value
    import json
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.exceptions import InvalidTag
    from core.ai_historical_recovery import source_aad
    from core.input_recovery import unb64
    envelope = row.get('ai_original_output')
    original = None
    if envelope:
        try:
            original = json.loads(AESGCM(key).decrypt(unb64(envelope['nonce_b64'], 12),
                unb64(envelope['ciphertext_b64']), source_aad(row)))
        except (KeyError, InvalidTag, ValueError, TypeError, UnicodeDecodeError):
            fail(422, 'recovery_invalid', 'The historical source could not be verified.')
    return {'input': {name: payload.get(name) for name in ('reviewNote', 'candidateEdits')},
            'historical': bool((access or {}).get('historical')), 'read_only': True, 'unconfirmed': True,
            'current_source_version': (access or {}).get('current_source_version'),
            'original_output': original, 'original_output_available': original is not None}


async def export_draft(db, user, draft_id):
    row, key, payload, access = await exportable_row(db, user, draft_id)
    # Explicit author export contains their raw draft only, not recoverable
    # keys, provider secrets, signatures, audit records or other authors' data.
    return {'format': 'equinesync-private-draft-v1', 'draft_id': row['draft_id'], 'adapter': row['adapter'],
            'source_version': row.get('source_version'), 'exported_at': datetime.now(timezone.utc).isoformat(),
            'official_action': False, **export_content(row, key, payload, access)}


async def restore_draft(db, user, draft_id, expected_revision):
    _, keys, _ = configuration()
    store = RecoveryStore(db)
    row = await store._owned(draft_id, user, active=False)
    require_current_policy(row)
    if row.get('state') == 'active' and row.get('restored_from_revision') == expected_revision:
        return {'draft_id': draft_id, 'restored': True, 'revision': row['revision']}
    if not restore_allowed(row):
        fail(409, 'recovery_restore_window_closed', 'This draft is not within the 30-day discarded-draft recovery window.')
    payload = store._decrypt_snapshot(row, _unwrap(row, keys))
    await validate_subject_fields(db, user, row, payload)
    update = {'$set': {'state': 'active', 'restored_from_revision': expected_revision,
                       'restored_at': datetime.now(timezone.utc).isoformat()}, '$inc': {'revision': 1}}
    if 'held_save_cleared' in row:
        # #1888 (the fresh review of 1b928830, finding 2): a held save cleared by core/input_recovery.held_save, restored,
        # is the held save again: its command unresolved as its input says, and nothing on it says it was cleared.
        update['$set']['lifecycle.unresolved_command'] = lifecycle_metadata(payload)['unresolved_command']
        update['$unset'] = {'held_save_cleared': '', 'lifecycle.outcome': ''}
    try:
        result = await db.private_input_recovery.find_one_and_update(
            {'_id': row['_id'], 'state': 'discarded', 'revision': expected_revision,
             'retention_policy_id': row['retention_policy_id'], 'discarded_at': row['discarded_at']},
            update, return_document=ReturnDocument.AFTER)
    except DuplicateKeyError:
        fail(409, 'recovery_active_copy_exists', 'Another active draft exists for this editor. Export and review the discarded copy; restoring it will not overwrite current work.')
    if result is None:
        fail(409, 'recovery_conflict', 'This draft changed. Refresh the list before restoring it.')
    return {'draft_id': draft_id, 'restored': True, 'revision': result['revision']}


async def disposition_receipts(db, user, draft_ids):
    configuration()
    receipts = []
    for row in await db.private_input_recovery.find({'draft_id': {'$in': draft_ids}, 'user_id': user['id'],
                                                    'barn_id': resolve_barn_id(user), 'state': 'discarded'}).to_list(100):
        try:
            await authorize(db, user, row)
            require_current_policy(row)
        except (HTTPException, ValueError):
            continue
        receipts.append(RecoveryStore.discard_receipt(row))
    # Missing, revoked, another author or active rows convey no erasure proof.
    return {'receipts': receipts, 'scope': 'known_discarded_server_revisions_only'}
