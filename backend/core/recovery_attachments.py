"""Private attachment bytes; ciphertext only, author/current-scope key release.

Private uploads never create an official document or send a message. Immutable
chunk identities make interrupted mirror retries safe. No purge/TTL exists.
"""
import hashlib
import json
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag
from pymongo.errors import DuplicateKeyError
from core.input_recovery import RecoveryStore, configuration, _unwrap, unb64, canonical, fail, now
from core.recovery_disposition import require_current_policy

CHUNK_BYTES = 256 * 1024
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_FILES = 20
COLLECTION = 'private_recovery_attachments'


def aad(draft_id, attachment_id, part):
    return canonical({'draft_id': draft_id, 'attachment_id': attachment_id, 'part': part, 'format': 1})


async def owned(db, user, draft_id):
    _, keys, _ = configuration()
    row = await RecoveryStore(db)._owned(draft_id, user)
    require_current_policy(row)
    if row.get('adapter') == 'invoice_composer':
        from core.billing_access import STAFF_ROLES
        if user.get('role') not in STAFF_ROLES:
            fail(403, 'attachment_unavailable', 'Invoice draft-preparation permission does not include attachments.')
    # Includes editable references and current subject access before key use.
    await RecoveryStore(db)._response(row, user, keys)
    return row, _unwrap(row, keys)


def decrypt(key, draft_id, attachment_id, part, body):
    try:
        return AESGCM(key).decrypt(unb64(body['nonce_b64'], 12), unb64(body['ciphertext_b64']), aad(draft_id, attachment_id, part))
    except (InvalidTag, KeyError, TypeError):
        fail(422, 'attachment_invalid', 'The private attachment could not be verified.')


async def put_manifest(db, user, draft_id, attachment_id, body):
    row, key = await owned(db, user, draft_id)
    try:
        data = json.loads(decrypt(key, draft_id, attachment_id, 'manifest', body))
        if set(data) != {'name', 'type', 'size', 'sha256', 'chunks'} or not isinstance(data['name'], str) or not 1 <= len(data['name']) <= 240:
            raise ValueError
        if not isinstance(data['type'], str) or len(data['type']) > 120 or not isinstance(data['size'], int) or not 0 <= data['size'] <= MAX_FILE_BYTES:
            raise ValueError
        if data['chunks'] != max(1, (data['size'] + CHUNK_BYTES - 1) // CHUNK_BYTES) or len(data['sha256']) != 64 or any(c not in '0123456789abcdef' for c in data['sha256']):
            raise ValueError
    except (ValueError, TypeError, UnicodeDecodeError, KeyError):
        fail(422, 'attachment_invalid', 'Private file metadata is invalid or exceeds 20 MiB.')
    identity = f'{draft_id}:{attachment_id}'
    encrypted = {k: body[k] for k in ('nonce_b64', 'ciphertext_b64')}
    old = await db[COLLECTION].find_one({'_id': identity})
    if old:
        if old['manifest'] != encrypted:
            fail(409, 'attachment_conflict', 'A different private file already uses this identity.')
        return {'attachment_id': attachment_id, 'state': old['state'], 'replayed': True}
    # Historical official attachments must not exhaust the active selection limit.
    active=0
    async for retained in db[COLLECTION].find({'draft_id':draft_id,'state':{'$ne':'discarded'}}):
        if not await consumed_by_official_record(db,retained):active+=1
        if active>=MAX_FILES:fail(409,'attachment_limit','Review the 20 active private files before adding another.')
    value = {'_id': identity, 'draft_id': draft_id, 'attachment_id': attachment_id,
             'user_id': row['user_id'], 'barn_id': row['barn_id'], 'state': 'staging', 'manifest': encrypted,
             'chunk_count': data['chunks'], 'byte_size': data['size'], 'created_at': now(), 'retention_policy_id': row['retention_policy_id'],
             'dependencies': [], 'dependency_inventory': 'private_only'}
    try:
        await db[COLLECTION].insert_one(value)
    except DuplicateKeyError:
        old = await db[COLLECTION].find_one({'_id': identity})
        if not old or old['manifest'] != encrypted:
            fail(409, 'attachment_conflict', 'The private file changed while being preserved.')
    return {'attachment_id': attachment_id, 'state': 'staging', 'replayed': False}


async def manifest(db, user, draft_id, attachment_id):
    row, key = await owned(db, user, draft_id)
    item = await db[COLLECTION].find_one({'_id': f'{draft_id}:{attachment_id}'})
    if not item:
        fail(404, 'attachment_unavailable', 'This private attachment is unavailable.')
    return row, key, item


async def put_chunk(db, user, draft_id, attachment_id, index, body):
    _, key, item = await manifest(db, user, draft_id, attachment_id)
    if item['state'] not in {'staging', 'ready'} or not 0 <= index < item['chunk_count']:
        fail(409, 'attachment_state', 'This private attachment is not writable.')
    plain = decrypt(key, draft_id, attachment_id, str(index), body)
    expected = min(CHUNK_BYTES, max(0, item['byte_size'] - index * CHUNK_BYTES))
    if len(plain) != expected:
        fail(422, 'attachment_chunk_invalid', 'Private attachment chunk size does not match.')
    identity = f'{draft_id}:{attachment_id}:{index}'
    encrypted = {k: body[k] for k in ('nonce_b64', 'ciphertext_b64')}
    try:
        await db.private_recovery_attachment_chunks.insert_one({'_id': identity, 'draft_id': draft_id,
            'attachment_id': attachment_id, 'index': index, **encrypted})
    except DuplicateKeyError:
        old = await db.private_recovery_attachment_chunks.find_one({'_id': identity})
        if not old or any(old[k] != encrypted[k] for k in encrypted):
            fail(409, 'attachment_conflict', 'A different chunk already uses this private file identity.')
    return {'attachment_id': attachment_id, 'index': index, 'preserved': True}


async def finish(db, user, draft_id, attachment_id):
    _, key, item = await manifest(db, user, draft_id, attachment_id)
    if item['state'] not in {'staging', 'ready'}:
        fail(409, 'attachment_state', 'This private attachment is not available for completion.')
    metadata = json.loads(decrypt(key, draft_id, attachment_id, 'manifest', item['manifest']))
    digest = hashlib.sha256()
    for index in range(item['chunk_count']):
        chunk = await db.private_recovery_attachment_chunks.find_one({'_id': f'{draft_id}:{attachment_id}:{index}'})
        if not chunk:
            fail(409, 'attachment_incomplete', 'Some private file bytes are still waiting to be preserved.')
        digest.update(decrypt(key, draft_id, attachment_id, str(index), chunk))
    if digest.hexdigest() != metadata['sha256']:
        fail(409, 'attachment_hash_mismatch', 'The private file does not match its original checksum.')
    await db[COLLECTION].update_one({'_id': item['_id'], 'state': {'$in': ['staging', 'ready']}}, {'$set': {'state': 'ready', 'verified_at': now()}})
    return {'attachment_id': attachment_id, 'state': 'ready', 'verified': True}


async def consumed_by_official_record(db,row):
    # A proposed dependency protects retention but is not a successful command.
    binding={'private_draft_id':row['draft_id'],'private_attachment_id':row['attachment_id']}
    for dep in row.get('dependencies',[]):
        kind=dep.get('kind');target=dep.get('target_id')
        if kind=='message_attachment' and await db.message_attachments.find_one({'id':target,'message_id':{'$nin':[None,'']},**binding}):return True
        if kind=='horse_document' and await db.horse_documents.find_one({'id':target,'status':{'$in':['uploaded','declined','revoked','archived']},**binding}):return True
        if kind=='provider_document' and await db.provider_documents.find_one({'id':target,'status':'uploaded',**binding}):return True
        if kind=='document_scan' and await db.document_scan_jobs.find_one({'id':target,**binding}):return True
        if kind=='task_evidence' and await db.task_completions.find_one({'task_id':target,'evidence_attachments':{'$elemMatch':binding}}):return True
        if kind=='invoice_attachment':
            bound=await db.invoice_attachments.find_one({'_id':target,**binding})
            if bound and await db.invoices.find_one({'id':bound['invoice_id'],'barn_id':row['barn_id'],'attachments.id':target}):return True
        if kind=='provider_logo':
            branding=await db.provider_branding.find_one({'provider_user_id':target})
            logo=(branding or {}).get('logo') or {}
            if logo.get('status')=='uploaded' and hashlib.sha256(logo.get('storage_key','').encode()).hexdigest()==dep.get('source_key_sha256'):return True
    return False


async def list_files(db, user, draft_id, after=None):
    await owned(db, user, draft_id)
    query={'draft_id':draft_id}
    if after:query['attachment_id']={'$gt':after}
    rows = await db[COLLECTION].find(query).sort('attachment_id',1).to_list(101)
    items=[]
    for row in rows[:100]:
        consumed=await consumed_by_official_record(db,row)
        items.append({k:row.get(k) for k in ('attachment_id','manifest','chunk_count','state')}|{'consumed':consumed})
    return {'items':items,'next_after':rows[99]['attachment_id'] if len(rows)>100 else None}


async def get_chunk(db, user, draft_id, attachment_id, index):
    _, _, item = await manifest(db, user, draft_id, attachment_id)
    if item['state'] not in {'staging', 'ready'}:
        fail(409, 'attachment_state', 'This private attachment is unavailable.')
    row = await db.private_recovery_attachment_chunks.find_one({'_id': f'{draft_id}:{attachment_id}:{index}'})
    if not row:
        fail(404, 'attachment_chunk_unavailable', 'Private file bytes are not available yet.')
    return {k: row[k] for k in ('nonce_b64', 'ciphertext_b64')}


async def discard(db, user, draft_id, attachment_id):
    _, _, item = await manifest(db, user, draft_id, attachment_id)
    # An accepted/shared object cannot inherit a private draft's disposition.
    if item.get('dependencies') or item.get('upload_state') == 'pending':
        fail(409, 'attachment_dependency', 'Reconcile the attached or submitted source before discarding it.')
    result=await db[COLLECTION].update_one({'_id': item['_id'], 'dependencies': [], 'upload_state': {'$ne': 'pending'}}, {'$set': {'state': 'discarded', 'discarded_at': now()}})
    if not result.matched_count:fail(409,'attachment_dependency','The file changed while removal was being reviewed. Refresh its status.')
    return {'attachment_id': attachment_id, 'discarded': True, 'physical_deletion': False}


async def prepare_reference(db,user,draft_id,attachment_id,purpose,target_id):
    row,key,item=await manifest(db,user,draft_id,attachment_id)
    if purpose=='provider_logo':
        if row['adapter']!='provider_finance' or target_id!=user['id'] or row.get('subject_id')!='provider-invoices':
            fail(403,'attachment_target_denied','This private file cannot be bound to another provider.')
        branding=await db.provider_branding.find_one({'provider_user_id':user['id']})
        logo=(branding or {}).get('logo') or {}
        if logo.get('status')!='uploaded' or not logo.get('storage_key') or logo.get('request_id')!=attachment_id or item['state']!='ready':
            fail(409,'provider_logo_unconfirmed','Confirm the provider logo before recording its source dependency.')
        dependency={'kind':'provider_logo','target_id':user['id'],'source_key_sha256':hashlib.sha256(logo['storage_key'].encode()).hexdigest(),'state':'accepted','policy':'official_record_controls'}
        await db[COLLECTION].update_one({'_id':item['_id']},{'$addToSet':{'dependencies':dependency},'$set':{'dependency_inventory':'official_reference'}})
        return {'attachment_id':attachment_id,'dependency_recorded':True,'physical_deletion':False}
    allowed={'task_evidence':{'care_editor_task_evidence'},'message':{'message_composer'}}
    if row['adapter'] not in allowed.get(purpose,set()) or (purpose=='task_evidence' and row.get('subject_id')!=target_id):
        fail(403,'attachment_target_denied','This private file is not authorized for that target.')
    if item['state']!='ready':fail(409,'attachment_incomplete','Preserve all private file bytes before attaching them.')
    metadata=json.loads(decrypt(key,draft_id,attachment_id,'manifest',item['manifest']))
    # Current supported evidence/content types, never arbitrary executable files.
    if metadata['type'] not in {'application/pdf','image/jpeg','image/png','image/webp','image/heic'}:
        fail(422,'attachment_type','This file type is not supported as evidence.')
    dep={'kind':purpose,'target_id':target_id,'state':'pending','policy':'official_record_controls'}
    await db[COLLECTION].update_one({'_id':item['_id'],'state':'ready'},{'$addToSet':{'dependencies':dep},'$set':{'dependency_inventory':'official_reference'}})
    return {'private_draft_id':draft_id,'private_attachment_id':attachment_id,'label':metadata['name'],
            'type':'private_file','metadata':{'mime_type':metadata['type'],'byte_size':metadata['size'],'sha256':metadata['sha256']},
            'document_url':f'/api/recovery-files/{draft_id}/{attachment_id}/{purpose}/{target_id}'}


async def validate_task_references(db,user,task_id,references):
    """Call before task mutation; only matching author's verified bytes accepted."""
    for reference in references:
        if not reference.get('private_attachment_id'):continue
        expected=await prepare_reference(db,user,reference.get('private_draft_id'),reference['private_attachment_id'],'task_evidence',task_id)
        if any(reference.get(k)!=expected[k] for k in ('private_draft_id','private_attachment_id','document_url','metadata')):
            fail(409,'attachment_reference_changed','The task attachment does not match its preserved file.')


async def accept_task_references(db,user,task_id,completion_id,references):
    """Bind to durable completion. Crash-safe repeats preserve same dependency."""
    for ref in references:
        if not ref.get('private_attachment_id'):continue
        identity=f"{ref['private_draft_id']}:{ref['private_attachment_id']}"
        await db[COLLECTION].update_one({'_id':identity,'user_id':user['id']},{'$addToSet':{'dependencies':{
            'kind':'task_evidence','target_id':task_id,'completion_id':completion_id,'state':'accepted','policy':'official_record_controls'}}})


async def read_task_file(db,user,draft_id,attachment_id,task_id):
    from core import barn_scope
    from core.tenancy import resolve_barn_id
    barn_scope.require_barn_staff(user)
    if user.get('disabled') or user.get('account_status') in {'deleted','suspended','disabled'}:fail(403,'file_denied','File unavailable.')
    task=await db.tasks.find_one({'id':task_id,'barn_id':resolve_barn_id(user)})
    if not task:fail(404,'file_unavailable','File unavailable.')
    # The actual official completion is authority, including crash after its
    # insert but before the optional custody receipt; a pending reference alone
    # never exposes bytes to other people.
    completed=await db.task_completions.find_one({'task_id':task_id,'barn_id':resolve_barn_id(user),
        'evidence_attachments':{'$elemMatch':{'private_draft_id':draft_id,'private_attachment_id':attachment_id}}})
    if not completed:fail(404,'file_unavailable','File unavailable.')
    return await raw_file(db,draft_id,attachment_id)


async def raw_file(db,draft_id,attachment_id):
    _,keys,_=configuration()
    row=await db.private_input_recovery.find_one({'draft_id':draft_id})
    item=await db[COLLECTION].find_one({'_id':f'{draft_id}:{attachment_id}'})
    if not row or not item or item['state']!='ready':fail(404,'file_unavailable','File unavailable.')
    require_current_policy(row);key=_unwrap(row,keys)
    metadata=json.loads(decrypt(key,draft_id,attachment_id,'manifest',item['manifest']))
    pieces=[];digest=hashlib.sha256()
    for index in range(item['chunk_count']):
        chunk=await db.private_recovery_attachment_chunks.find_one({'_id':f'{draft_id}:{attachment_id}:{index}'})
        if not chunk:fail(409,'attachment_incomplete','Some retained bytes are unavailable.')
        value=decrypt(key,draft_id,attachment_id,str(index),chunk);pieces.append(value);digest.update(value)
    if digest.hexdigest()!=metadata['sha256']:fail(409,'attachment_hash_mismatch','Retained file checksum did not match.')
    return metadata,b''.join(pieces)


async def prepare_message_attachment(db,user,draft_id,attachment_id):
    row,key,item=await manifest(db,user,draft_id,attachment_id)
    if row['adapter'] not in {'message_composer','participant_reply'}:fail(403,'attachment_target_denied','This file is not a message attachment.')
    if item['state']!='ready':fail(409,'attachment_incomplete','Preserve all attachment bytes before sending.')
    metadata=json.loads(decrypt(key,draft_id,attachment_id,'manifest',item['manifest']))
    if metadata['type'] not in {'application/pdf','image/jpeg','image/png'}:fail(422,'attachment_type','Messages accept PDF, JPEG or PNG files.')
    identity=hashlib.sha256(f'{draft_id}:{attachment_id}:message'.encode()).hexdigest()
    dependency={'kind':'message_attachment','target_id':identity,'state':'pending','policy':'official_record_controls'}
    await db[COLLECTION].update_one({'_id':item['_id']},{'$addToSet':{'dependencies':dependency},'$set':{'dependency_inventory':'official_reference'}})
    value={'_id':identity,'id':identity,'barn_id':row['barn_id'],'uploader_user_id':user['id'],
           'filename':metadata['name'],'mime_type':metadata['type'],'byte_size':metadata['size'],'sha256':metadata['sha256'],
           'private_draft_id':draft_id,'private_attachment_id':attachment_id,'storage_provider':'protected_recovery',
           'status':'uploaded','message_id':None,'created_at':now()}
    if row['adapter']=='participant_reply':
        value.update(inbox_root_id=row['subject_id'],inbox_parent_id=row['record_id'],inbox_context_version=row['source_version'])
    from core import attachment_scan
    value.update(attachment_scan.new_file_fields(value['created_at']))   # FF-31-R002 PR B: pending its scan
    await db.message_attachments.update_one({'_id':identity},{'$setOnInsert':value},upsert=True)
    existing=await db.message_attachments.find_one({'_id':identity})
    if existing.get('message_id'):fail(409,'attachment_already_sent','This attachment already belongs to a sent message. Check that message before sending again.')
    return {'attachment_id':identity,'state':'ready','bytes_verified':True}


async def bind_current_provider_logo(db,user,command_id):
    """A confirmed upload receipt cannot finish before its original source binds.

    The upload intent carries the preserved attachment ID; lost responses repair
    only this metadata dependency, never PUT bytes or reconfirm the provider.
    """
    branding=await db.provider_branding.find_one({'provider_user_id':user['id'],'logo.status':'uploaded','logo.confirm_request_id':command_id})
    if not branding:return False
    attachment_id=(branding.get('logo') or {}).get('request_id')
    if not attachment_id:return False # legacy uploads did not preserve a source
    from core.tenancy import resolve_barn_id
    source=await db.private_recovery_attachments.find_one({'attachment_id':attachment_id,'user_id':user['id'],'barn_id':resolve_barn_id(user)})
    row=await db.private_input_recovery.find_one({'draft_id':(source or {}).get('draft_id'),'user_id':user['id'],'barn_id':resolve_barn_id(user),'adapter':'provider_finance','subject_id':'provider-invoices','record_id':None,'source_version':'everyday-editor:v1'})
    if not row:fail(409,'provider_logo_source_missing','The original logo source is unavailable; retain this receipt for review.')
    await prepare_reference(db,user,row['draft_id'],attachment_id,'provider_logo',user['id'])
    return True


async def prepare_turnout_references(db, user, task_id, references):
    """Existing validation first; capture exact custody rows for domain CAS.

    Preparing the existing pending retention dependency does not accept an
    official attachment. The domain transaction owns final acceptance.
    """
    await validate_task_references(db, user, task_id, references)
    prepared, seen = [], set()
    for ref in references:
        if not ref.get('private_attachment_id'): continue
        identity = f"{ref['private_draft_id']}:{ref['private_attachment_id']}"
        if identity in seen: continue
        seen.add(identity)
        draft = await db.private_input_recovery.find_one({'draft_id': ref['private_draft_id'], 'user_id': user['id'], 'barn_id': resolve_turnout_barn(user), 'state': 'active'})
        item = await db[COLLECTION].find_one({'_id': f"{ref['private_draft_id']}:{ref['private_attachment_id']}"})
        if not draft or not item or item.get('state') != 'ready':
            fail(409, 'attachment_source_changed', 'The attachment source changed. Keep the original task input.')
        prepared.append({'draft': draft, 'attachment': item})
    return prepared


def resolve_turnout_barn(user):
    from core.tenancy import resolve_barn_id
    return resolve_barn_id(user)


async def apply_turnout_references(db, user, task_id, completion_id, prepared, session, *, accept=True):
    """Fence both current draft grant and file custody inside one transaction."""
    from core.care_editor_commands import snapshot_filter
    touched = set()
    for pair in prepared:
        draft, item = pair['draft'], pair['attachment']
        draft_query = {'_id': draft['_id'], 'user_id': user['id'], 'barn_id': resolve_turnout_barn(user), 'state': 'active'}
        touch = {'$addToSet': {'turnout_completion_ids': completion_id}}
        if draft['_id'] not in touched:
            changed = await db.private_input_recovery.update_one(snapshot_filter(draft_query, draft, touch), touch, session=session)
            if changed.matched_count != 1:
                fail(409, 'attachment_source_changed', 'The private evidence grant changed before the task was recorded.')
            touched.add(draft['_id'])
        updates = {'$set': {'dependency_inventory': 'official_reference'}}
        if accept:
            updates['$addToSet'] = {'dependencies': {'kind': 'task_evidence', 'target_id': task_id, 'completion_id': completion_id, 'state': 'accepted', 'policy': 'official_record_controls'}}
        changed = await db[COLLECTION].update_one(snapshot_filter({'_id': item['_id'], 'user_id': user['id'], 'state': 'ready'}, item, updates), updates, session=session)
        if changed.matched_count != 1:
            fail(409, 'attachment_source_changed', 'The file custody source changed before the task was recorded.')
