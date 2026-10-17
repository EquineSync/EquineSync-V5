"""Content-free source references recorded during an author's authorized save/read."""
from core.input_recovery import now
import hashlib
import json

async def record_snapshot_sources(db,row,payload):
    if row.get('adapter') == 'ai_workflow':
        ids = {(s.get('attachment') or {}).get('source_id') for s in payload.get('sources', [])}
        workflow = await db.ai_workflows.find_one({'id': row.get('record_id'), 'user_id': row['user_id'], 'barn_id': row['barn_id']})
        for slot in (workflow or {}).get('sources', []):
            job = await db.ai_draft_jobs.find_one({'id': slot.get('job_id'), 'workflow_id': workflow['id'], 'user_id': row['user_id'], 'barn_id': row['barn_id']})
            if job: ids.add(job.get('source_id'))
        for source_id in ids - {None, ''}:
            await record_snapshot_sources(db, {**row, 'adapter': 'ai_intake'}, {'attachment': {'source_id': source_id}})
        return
    if row.get('adapter')=='ai_intake':source_id=(payload.get('attachment') or {}).get('source_id')
    elif row.get('adapter')=='ai_review':source_id=(row.get('ai_original_output') or {}).get('source_id')
    else:return
    if not source_id:return
    source=await db.ai_draft_sources.find_one({'id':source_id,'user_id':row['user_id'],'barn_id':row['barn_id']})
    if not source:return
    await db.private_recovery_source_references.update_one({'_id':row['draft_id']+':'+source_id},{'$setOnInsert':{
        'draft_id':row['draft_id'],'source_id':source_id,'source_collection':'ai_draft_sources',
        'user_id':row['user_id'],'barn_id':row['barn_id'],'recorded_at':now()}},upsert=True)

async def source_graph(db,draft_id):
    references=await db.private_recovery_source_references.find({'draft_id':draft_id}).to_list(101)
    items=[];truncated=len(references)>100
    for ref in references[:100]:
        source=await db.ai_draft_sources.find_one({'id':ref['source_id']})
        jobs=await db.ai_draft_jobs.find({'source_id':ref['source_id']},{'_id':0,'id':1,'status':1}).to_list(1001)
        official=[]
        for collection in ('inventory','ai_work_repair_tickets'):
            rows=await db[collection].find({'source_id':ref['source_id']},{'_id':0,'id':1,'deleted_at':1}).to_list(1001)
            truncated=truncated or len(rows)>1000
            official.extend({'collection':collection,**row} for row in rows[:1000])
        peers=await db.private_recovery_source_references.find({'source_id':ref['source_id']},{'_id':0,'draft_id':1}).to_list(1001)
        private=[]
        for peer in peers[:1000]:
            row=await db.private_input_recovery.find_one({'draft_id':peer['draft_id']},{'_id':0,'draft_id':1,'state':1,'discarded_at':1})
            private.append(row or {'draft_id':peer['draft_id'],'state':'unknown'})
        truncated=truncated or len(jobs)>1000 or len(peers)>1000
        items.append({'source_id':ref['source_id'],'source_present':bool(source),'source_status':(source or {}).get('status'),'source_fingerprint':hashlib.sha256(json.dumps(source,sort_keys=True,default=str).encode()).hexdigest(),
                      'storage_key_present':bool((source or {}).get('storage_key')),'jobs':jobs[:1000],'official_records':official,'private_references':private,
                      'policy':'official_record_controls' if official else 'private_source_pending_review'})
    return {'items':items,'truncated':truncated,'registered_consumers':['ai_draft_jobs','inventory','ai_work_repair_tickets','private_recovery_source_references']}
