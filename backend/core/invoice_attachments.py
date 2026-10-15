"""Invoice-specific publication of verified private files.

The private encrypted source stays author-only. A saved invoice holds safe file
metadata; only a reviewed Send exposes its retained bytes through invoice access.
No public storage URL or private recovery key is returned to a recipient.
"""
import hashlib
import json
from fastapi import HTTPException
from core import recovery_attachments as files

COLLECTION = 'invoice_attachments'
TYPES = {'application/pdf', 'image/jpeg', 'image/png', 'image/webp', 'image/heic'}
PUBLIC_FIELDS = ('id', 'name', 'type', 'size', 'sha256')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


def review_hash(invoice):
    return digest({k: invoice.get(k) for k in ('id', 'barn_id', 'attachment_version', 'owner_id',
        'payer_assignment_id', 'payer_assignment_version', 'horse_id', 'rider_id', 'student_profile_id', 'billing_agreement_id')})


def public(item):
    return {k: item[k] for k in PUBLIC_FIELDS}


async def validate_selection(db, user, references):
    """Reject unfinished/foreign selections before claiming a creation command."""
    for ref in references:
        row, key, item = await files.manifest(db, user, ref['private_draft_id'], ref['private_attachment_id'])
        if row.get('adapter') != 'invoice_composer' or any(row.get(k) is not None for k in ('subject_id', 'record_id', 'source_version')):
            raise HTTPException(403, 'This private file is not an invoice attachment in the current facility.')
        if item.get('state') != 'ready':
            raise HTTPException(409, 'Preserve all attachment bytes before saving this invoice.')
        metadata, _ = await files.raw_file(db, ref['private_draft_id'], ref['private_attachment_id'])
        if metadata['type'] not in TYPES:
            raise HTTPException(422, 'Invoice attachments accept PDF or supported image files.')


async def prepare(db, user, invoice, references):
    """Retain ready exact-context sources before the durable invoice insert.

    Pending dependencies prevent discard after an ambiguous create. Only the
    actual invoice metadata permits official reads or marks the source consumed.
    """
    if not references:
        return
    if invoice.get('status') != 'draft':
        raise HTTPException(422, 'Save an invoice with attachments as a draft, then review and send it.')
    prepared = []
    for ref in references:
        draft_id, attachment_id = ref['private_draft_id'], ref['private_attachment_id']
        row, key, item = await files.manifest(db, user, draft_id, attachment_id)
        if row.get('adapter') != 'invoice_composer' or any(row.get(k) is not None for k in ('subject_id', 'record_id', 'source_version')) or row.get('barn_id') != invoice['barn_id']:
            raise HTTPException(403, 'This private file is not an invoice attachment in the current facility.')
        if item.get('state') != 'ready':
            raise HTTPException(409, 'Preserve all attachment bytes before saving this invoice.')
        metadata = json.loads(files.decrypt(key, draft_id, attachment_id, 'manifest', item['manifest']))
        if metadata['type'] not in TYPES:
            raise HTTPException(422, 'Invoice attachments accept PDF or supported image files.')
        ident = digest([invoice['id'], draft_id, attachment_id])
        value = {'_id': ident, 'id': ident, 'invoice_id': invoice['id'], 'barn_id': invoice['barn_id'],
                 'uploader_user_id': user['id'], 'private_draft_id': draft_id, 'private_attachment_id': attachment_id,
                 'name': metadata['name'], 'type': metadata['type'], 'size': metadata['size'], 'sha256': metadata['sha256']}
        dependency = {'kind': 'invoice_attachment', 'target_id': ident, 'state': 'pending', 'policy': 'official_record_controls'}
        claimed = await db[files.COLLECTION].update_one({'_id': item['_id'], 'state': 'ready'},
            {'$addToSet': {'dependencies': dependency}, '$set': {'dependency_inventory': 'official_reference'}})
        if claimed.matched_count != 1:
            raise HTTPException(409, 'Attachment custody changed. Review the current file before saving.')
        # Verify all retained bytes after the dependency makes them non-discardable.
        verified, _ = await files.raw_file(db, draft_id, attachment_id)
        if verified != metadata:
            raise HTTPException(409, 'The attachment changed before saving.')
        await db[COLLECTION].update_one({'_id': ident}, {'$setOnInsert': value}, upsert=True)
        stored = await db[COLLECTION].find_one({'_id': ident})
        if stored != value:
            raise HTTPException(409, 'The attachment binding differs from this invoice.')
        prepared.append(public(value))
    invoice['attachments'] = prepared
    invoice['attachment_version'] = digest(prepared)


async def bound_file(db, invoice, attachment_id):
    listed = next((a for a in invoice.get('attachments', []) if a.get('id') == attachment_id), None)
    if not listed:
        raise HTTPException(404, 'Invoice attachment not found')
    item = await db[COLLECTION].find_one({'_id': attachment_id, 'invoice_id': invoice['id'], 'barn_id': invoice['barn_id']})
    if not item or public(item) != listed or invoice.get('attachment_version') != digest(invoice['attachments']):
        raise HTTPException(409, 'Invoice attachment needs review. Contact the issuer.')
    metadata, raw = await files.raw_file(db, item['private_draft_id'], item['private_attachment_id'])
    if any(metadata[k] != listed[k] for k in ('name', 'type', 'size', 'sha256')):
        raise HTTPException(409, 'The retained attachment does not match the reviewed invoice.')
    return listed, raw


async def validate_send(db, invoice, supplied_hash):
    if not invoice.get('attachments'):
        return
    if supplied_hash != review_hash(invoice):
        raise HTTPException(422, {'code': 'invoice_attachment_review_required', 'message': 'Review the current attachments and payer before sending this invoice.'})
    for attachment in invoice['attachments']:
        await bound_file(db, invoice, attachment['id'])
