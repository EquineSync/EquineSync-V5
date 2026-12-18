"""Restart-safe, content-free recovery custody review. Never executes disposal.

A proposal is a concrete manifest plus immutable fingerprints. Unknown branch,
source, hold or backup evidence blocks readiness; an approved classification is
not a physical deletion permission. Author export remains distinct from admin.
"""
import hashlib
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from core.input_recovery import RecoveryStore, configuration, canonical, fail, now, _unwrap
from core.input_recovery import BARN_SUPPLIED, a_reference_is_lost
from core.recovery_disposition import active_holds, require_current_policy, _date
from core.retention import SOFT_DELETE_RECOVERY_DAYS, hold_for
from core.tenancy import resolve_barn_id


def fingerprint(value):
    return hashlib.sha256(canonical(value)).hexdigest()


async def record_branch(db, user, draft_id, body):
    configuration()
    row = await RecoveryStore(db)._owned(draft_id, user, active=False)
    require_current_policy(row)
    snapshot = row.get('snapshot') or {}
    matches = body['revision'] == snapshot.get('revision') and body['write_id'] == (row.get('last_write') or {}).get('write_id')
    if body['state'] in {'acknowledged', 'discarded'} and not matches:
        fail(409, 'branch_unverified', 'Only an exact known server snapshot can be acknowledged.')
    if body['state'] == 'discarded' and row.get('state') != 'discarded':
        fail(409, 'branch_unverified', 'A private draft must have an authenticated discard before device removal is acknowledged.')
    identity = fingerprint([draft_id,body['device_id'],body['branch_id']])
    value = {'draft_id':draft_id,'user_id':user['id'],'barn_id':row['barn_id'],**body,'last_seen_at':now()}
    # Retain a history entry for changed branches, so a later stale writer cannot
    # erase evidence that a newer unknown revision was present on that device.
    history_id = fingerprint([identity,body['revision'],body['write_id'],body['state']])
    await db.private_recovery_branch_events.update_one({'_id':history_id},{'$setOnInsert':value},upsert=True)
    await db.private_recovery_branches.update_one({'_id':identity},{'$set':value},upsert=True)
    return {'recorded':True,'branch_id':body['branch_id'],'all_devices_accounted':False}


async def branch_inventory(db, user, draft_id):
    configuration();await RecoveryStore(db)._owned(draft_id,user,active=False)
    rows=await db.private_recovery_branches.find({'draft_id':draft_id},{'_id':0,'user_id':0,'barn_id':0}).to_list(1001)
    return {'items':rows[:1000],'truncated':len(rows)>1000,'all_devices_accounted':False,
            'note':'Only reported devices are known. Offline or unavailable devices cannot be remotely certified erased.'}


async def source_inventory(db, draft_id):
    rows=await db.private_recovery_attachments.find({'draft_id':draft_id}).to_list(101)
    result=[]
    for row in rows[:100]:
        result.append({'attachment_id':row['attachment_id'],'state':row['state'],'chunk_count':row['chunk_count'],
                       'dependencies':row.get('dependencies',[]),'dependency_inventory':row.get('dependency_inventory','unknown'),
                       'upload_state':row.get('upload_state'),'discarded_at':row.get('discarded_at'),
                       'fingerprint':fingerprint(row)})
    return {'items':result,'truncated':len(rows)>100}


async def review_draft(db, row, holds):
    reasons=[]; stamp=datetime.now(timezone.utc)
    if hold_for({**row,'id':row['draft_id']},'private_input_recovery',holds):reasons.append('legal_hold')
    try:require_current_policy(row)
    except (ValueError,HTTPException):reasons.append('policy_migration')
    if row.get('state')!='discarded':reasons.append('active_or_late_branch')
    discarded=_date(row.get('discarded_at'))
    if not discarded or discarded+timedelta(days=SOFT_DELETE_RECOVERY_DAYS)>stamp:reasons.append('soft_delete_window')
    lifecycle=row.get('lifecycle') or {}
    if lifecycle.get('unresolved_command'):reasons.append('unresolved_command')
    from core.recovery_source_dependencies import source_graph
    source_dependencies=await source_graph(db,row['draft_id'])
    if lifecycle.get('has_source_dependency') and not source_dependencies['items']:reasons.append('legacy_source_inventory_requires_author_reconnect')
    if source_dependencies['truncated']:reasons.append('source_graph_truncated')
    for dependency in source_dependencies['items']:
        if not dependency['source_present'] or dependency['official_records'] or dependency['jobs']:reasons.append('shared_or_unresolved_ai_source')
        if any(peer.get('state')!='discarded' for peer in dependency['private_references']):reasons.append('active_private_source_reference')
    branches=await db.private_recovery_branches.find({'draft_id':row['draft_id']}).to_list(1001)
    events=await db.private_recovery_branch_events.find({'draft_id':row['draft_id']}).to_list(5001)
    if len(branches)>1000 or len(events)>5000:reasons.append('branch_inventory_truncated')
    if any(b.get('state')!='discarded' for b in branches):reasons.append('retained_device_branch')
    # Device-completeness evidence is explicit and revision-bound, never inferred.
    closure=await db.private_recovery_device_reviews.find_one({'draft_id':row['draft_id'],'draft_fingerprint':fingerprint(row),'status':'reviewed'})
    if not closure:reasons.append('all_device_review_required')
    sources=await source_inventory(db,row['draft_id'])
    if sources['truncated']:reasons.append('source_inventory_truncated')
    for item in sources['items']:
        if item['dependencies'] or item['upload_state']=='pending' or item['dependency_inventory']!='private_only':reasons.append('shared_or_unresolved_source')
        source_discard=_date(item.get('discarded_at'))
        if item['state']!='discarded' or not source_discard or source_discard+timedelta(days=SOFT_DELETE_RECOVERY_DAYS)>stamp:reasons.append('retained_private_source')
    backup=await db.private_recovery_backup_evidence.find({'draft_ids':row['draft_id'],'state':'retained'}).to_list(101)
    if backup:reasons.append('retained_backup_key_dependency')
    closure_exports=await db.private_recovery_closure_exports.find({'draft_ids':row['draft_id'],'state':{'$in':['retained','preparing','failed']}}).to_list(101)
    if closure_exports:reasons.append('closure_export_key_dependency')
    if len(backup)>100:reasons.append('backup_inventory_truncated')
    coverage=await db.private_recovery_backup_reviews.find_one({'draft_id':row['draft_id'],'draft_fingerprint':fingerprint(row),'status':'reviewed'})
    if not coverage:reasons.append('backup_inventory_review_required')
    wrapped=row.get('wrapped_key');snapshot=row.get('snapshot')
    if snapshot and not wrapped:reasons.append('ciphertext_key_pair_incomplete')
    return {'draft_id':row['draft_id'],'revision':row.get('revision'),'state':row.get('state'),
            'draft_fingerprint':fingerprint(row),'branches_fingerprint':fingerprint(branches),'branch_events_fingerprint':fingerprint(events),
            'sources':sources,'source_dependencies':source_dependencies,'backup_fingerprint':fingerprint(backup),'wrapping_key_id':(wrapped or {}).get('key_id'),
            'pair':{'snapshot_present':snapshot is not None,'wrapped_key_present':bool(wrapped)},
            'blockers':sorted(set(reasons)),'eligible_for_separate_disposal_review':not reasons}


async def create_proposal(db,user,draft_ids):
    configuration(); holds=await active_holds(db);items=[]
    for draft_id in sorted(set(draft_ids)):
        row=await db.private_input_recovery.find_one({'draft_id':draft_id})
        if row:items.append(await review_draft(db,row,holds))
        else:items.append({'draft_id':draft_id,'blockers':['draft_unavailable']})
    proposal={'_id':str(uuid4()),'created_at':now(),'created_by':user['id'],'state':'prepared',
              'items':items,'holds_fingerprint':fingerprint(holds),'physical_deletion_authorized':False,
              'ciphertext_key_atomic_pair_required':True,'master_key_retirement_authorized':False}
    proposal['manifest_sha256']=fingerprint(proposal)
    await db.private_recovery_disposal_proposals.insert_one(proposal)
    return public_proposal(proposal)


def public_proposal(row):return {k:v for k,v in row.items() if k!='_id'}|{'proposal_id':row['_id']}


async def revalidate_proposal(db,proposal_id):
    row=await db.private_recovery_disposal_proposals.find_one({'_id':proposal_id})
    if not row:fail(404,'proposal_missing','Custody proposal not found.')
    holds=await active_holds(db); changes=[]
    if fingerprint(holds)!=row['holds_fingerprint']:changes.append('legal_hold_inventory_changed')
    for previous in row['items']:
        draft=await db.private_input_recovery.find_one({'draft_id':previous['draft_id']})
        if not draft or fingerprint(await review_draft(db,draft,holds))!=fingerprint(previous):changes.append(previous['draft_id'])
    result={'validated_at':now(),'changed':changes,'unchanged':not changes,'physical_deletion_authorized':False}
    await db.private_recovery_disposal_proposals.update_one({'_id':proposal_id},{'$set':{'last_validation':result}})
    return result


async def export_page(db,user,after=None):
    configuration()
    query={'user_id':user['id'],'barn_id':resolve_barn_id(user)}
    if after:query['draft_id']={'$gt':after}
    rows=await db.private_input_recovery.find(query).sort('draft_id',1).to_list(21)
    from core.recovery_custody import export_draft
    drafts=[];withheld=0
    for row in rows[:20]:
        try:
            data=await export_draft(db,user,row['draft_id'])
            files=await export_attachments_page(db,user,row['draft_id'])
            data.update({'attachments':files['items'],'attachments_next_after':files['next_after'],'attachments_page_path':f"/account/private-export/{row['draft_id']}/attachments"});drafts.append(data)
        except HTTPException as exc:
            if exc.status_code in {403,404,409}:withheld+=1
            else:raise
    return {'format':'equinesync-private-account-export-v1','drafts':drafts,'withheld':withheld,
            'next_after':rows[19]['draft_id'] if len(rows)>20 else None,'official_action':False,
            'scope':'Current author and facility, reauthorized at export. Attachment downloads are separate.'}


async def export_attachments_page(db,user,draft_id,after=None):
    from core.recovery_attachments import decrypt,COLLECTION
    from core.recovery_custody import exportable_row
    row,key,_,_=await exportable_row(db,user,draft_id)
    query={'draft_id':draft_id,'state':{'$in':['ready','staging']}}
    if after:query['attachment_id']={'$gt':after}
    rows=await db[COLLECTION].find(query).sort('attachment_id',1).to_list(101)
    items=[]
    for item in rows[:100]:
        metadata=__import__('json').loads(decrypt(key,draft_id,item['attachment_id'],'manifest',item['manifest']))
        items.append({'attachment_id':item['attachment_id'],'metadata':metadata,'state':item['state'],'download_path':f"/recovery-drafts/{draft_id}/attachments/{item['attachment_id']}/export"})
    return {'items':items,'next_after':rows[99]['attachment_id'] if len(rows)>100 else None}


async def prepare_closure_export(db,user,after=None):
    """Freeze authorized inputs and independently paged immutable file manifests.

    Individual manifests avoid Mongo's document-size limit for lifetime file
    history. Preparing/failed archives retain key dependencies but never release
    a capability. No private bytes, signatures or credentials enter metadata.
    """
    import secrets
    from core.recovery_custody import exportable_row, export_content
    configuration();page=await export_page(db,user,after)
    token=secrets.token_urlsafe(48);archive_id=str(uuid4());frozen=[]
    value={'_id':archive_id,'user_id':user['id'],'barn_id':resolve_barn_id(user),'token_hash':hashlib.sha256(token.encode()).hexdigest(),
           'created_at':now(),'expires_before_closure_at':(datetime.now(timezone.utc)+timedelta(days=30)).isoformat(),
           'frozen':[],'next_after':page['next_after'],'withheld':page['withheld'],'state':'preparing',
           'key_dependencies':[],'draft_ids':[x['draft_id'] for x in page['drafts']]}
    await db.private_recovery_closure_exports.insert_one(value)
    try:
        for item in page['drafts']:
            row,key,payload,access=await exportable_row(db,user,item['draft_id'])
            export_content(row,key,payload,access)  # Verify retained ciphertext before publishing a code.
            await db.private_recovery_closure_exports.update_one({'_id':archive_id},{'$addToSet':{'key_dependencies':row['wrapped_key']['key_id']}})
            count=0
            async for attachment in db.private_recovery_attachments.find({'draft_id':row['draft_id'],'state':{'$in':['ready','staging']}}):
                await db.private_recovery_closure_files.insert_one({'_id':archive_id+':'+row['draft_id']+':'+attachment['attachment_id'],'archive_id':archive_id,'draft_id':row['draft_id'],'attachment_id':attachment['attachment_id'],'source':attachment})
                count+=1
            # Recheck current author/facility authority after collecting files.
            await exportable_row(db,user,row['draft_id'])
            # Add forms (the lead on #1700, 18 Dec 2026): a draft whose reference is lost at preparation is read back
            # with only its person's own fields, as the export page shows it (core/input_recovery.own_input).
            own_only=row['adapter'] in BARN_SUPPLIED and await a_reference_is_lost(db,user,row,payload)
            frozen.append({'row':row,'access_at_freeze':access,'attachments_paginated':True,'attachment_count':count,
                           'own_input_only':own_only})
        await db.private_recovery_closure_exports.update_one({'_id':archive_id,'state':'preparing'},{'$set':{'frozen':frozen,'state':'retained'}})
    except Exception:
        await db.private_recovery_closure_exports.update_one({'_id':archive_id},{'$set':{'state':'failed'}})
        raise
    return {'archive_id':archive_id,'recovery_code':token,'draft_count':len(frozen),'withheld':page['withheld'],
            'next_after':page['next_after'],'export_window_days':30,'scope':'This author and facility; frozen at preparation. Save the recovery code privately before closing your account.'}


async def closure_archive(db,token):
    configuration()
    row=await db.private_recovery_closure_exports.find_one({'token_hash':hashlib.sha256(token.encode()).hexdigest()})
    if not row or row.get('state')!='retained':fail(404,'closure_export_unavailable','This export is unavailable.')
    account=await db.users.find_one({'id':row['user_id']}) or {}
    closed=_date(account.get('deleted_at') or account.get('deactivated_at'))
    prepared_expiry=_date(row['expires_before_closure_at'])
    expiry=closed+timedelta(days=30) if closed and prepared_expiry and closed<=prepared_expiry else prepared_expiry
    if not expiry or datetime.now(timezone.utc)>=expiry:fail(410,'closure_export_expired','The 30-day private-draft export window has ended. Retention and holds still apply.')
    return row,expiry


async def closure_attachment_page(db,token,draft_id,after=None):
    archive,_=await closure_archive(db,token)
    frozen=next((v for v in archive['frozen'] if v['row']['draft_id']==draft_id),None)
    if not frozen:fail(404,'closure_file_unavailable','This export does not contain that draft.')
    if frozen.get('attachments_paginated'):
        query={'archive_id':archive['_id'],'draft_id':draft_id}
        if after:query['attachment_id']={'$gt':after}
        sources=await db.private_recovery_closure_files.find(query).sort('attachment_id',1).to_list(101)
        rows=[value['source'] for value in sources]
    else:rows=sorted([v for v in frozen.get('attachments',[]) if not after or v['attachment_id']>after],key=lambda v:v['attachment_id'])[:101]
    from core.recovery_attachments import decrypt
    _,keys,_=configuration();key=_unwrap(frozen['row'],keys);items=[]
    for item in rows[:100]:
        metadata=__import__('json').loads(decrypt(key,draft_id,item['attachment_id'],'manifest',item['manifest']))
        items.append({'attachment_id':item['attachment_id'],'metadata':metadata,'state':item['state']})
    return {'items':items,'next_after':rows[99]['attachment_id'] if len(rows)>100 else None}


async def read_closure_export(db,token):
    from core.recovery_custody import export_content
    row,expiry=await closure_archive(db,token);_,keys,_=configuration();drafts=[]
    for frozen in row['frozen']:
        source=frozen['row'];key=_unwrap(source,keys)
        value=RecoveryStore(db)._decrypt_snapshot(source,key)
        withhold=BARN_SUPPLIED.get(source['adapter']) if frozen.get('own_input_only') else None
        if withhold:value=await withhold(db,source['barn_id'],value)
        files=await closure_attachment_page(db,token,source['draft_id'])
        drafts.append({'draft_id':source['draft_id'],'adapter':source['adapter'],
            'source_version':source.get('source_version'),'official_action':False,
            **export_content(source,key,value,frozen.get('access_at_freeze')),
            'attachments':files['items'],'attachments_next_after':files['next_after']})
    return {'format':'equinesync-private-closure-export-v1','archive_id':row['_id'],'frozen_at':row['created_at'],
            'expires_at':expiry.isoformat(),'drafts':drafts,'next_after':row.get('next_after'),'official_action':False}


async def read_closure_attachment(db,token,draft_id,attachment_id):
    archive,_=await closure_archive(db,token)
    frozen=next((v for v in archive['frozen'] if v['row']['draft_id']==draft_id),None)
    if frozen and frozen.get('attachments_paginated'):
        saved=await db.private_recovery_closure_files.find_one({'archive_id':archive['_id'],'draft_id':draft_id,'attachment_id':attachment_id})
        item=saved.get('source') if saved else None
    else:item=next((v for v in (frozen or {}).get('attachments',[]) if v['attachment_id']==attachment_id),None)
    if not frozen or not item:fail(404,'closure_file_unavailable','This export does not contain that file.')
    from core.recovery_attachments import decrypt
    _,keys,_=configuration();key=_unwrap(frozen['row'],keys)
    metadata=__import__('json').loads(decrypt(key,draft_id,attachment_id,'manifest',item['manifest']))
    parts=[];digest=hashlib.sha256()
    for i in range(item['chunk_count']):
        chunk=await db.private_recovery_attachment_chunks.find_one({'_id':f'{draft_id}:{attachment_id}:{i}'})
        if not chunk:fail(409,'closure_file_incomplete','This frozen file has incomplete bytes. The retained source has not been deleted.')
        plain=decrypt(key,draft_id,attachment_id,str(i),chunk);parts.append(plain);digest.update(plain)
    if digest.hexdigest()!=metadata['sha256']:fail(409,'closure_file_checksum','Frozen file checksum failed.')
    return metadata,b''.join(parts)
