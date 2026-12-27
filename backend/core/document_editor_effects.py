"""Durable local document projections; recovery never reissues an external send.

The initial authorized write stores exact secondary row changes and stable inbox
identities. A receipt can finish only that stored projection, under current
horse-document authority, without deriving new recipients or a new decision.
"""
from fastapi import HTTPException
from core import horse_documents as docs
from core.editor_commands import version


def effect_id(user,action,request_id):return version([user['id'],action,request_id])
def field(key):return 'document_editor_effects.'+key
# Left out of a step's copy of a row and of the comparison with it. The requester's name is no part of what an answer
# depends on: a deleted account's goes (horse_documents.forget_person), and no copy made here keeps it.
INTERNAL={'document_editor_effects','document_projection_proofs','requested_by_name'}
def source_row(row):return {k:v for k,v in row.items() if k not in INTERNAL}
def source_filter(row):
    visible={'$arrayToObject':{'$filter':{'input':{'$objectToArray':'$$ROOT'},'as':'item','cond':{'$not':[{'$in':['$$item.k',sorted(INTERNAL)]}]}}}}
    return {'_id':row['_id'],'$expr':{'$eq':[visible,{'$literal':source_row(row)}]}}


def ensure_idle(row):
    if any(value.get('state')=='pending' for value in (row.get('document_editor_effects') or {}).values()):
        raise HTTPException(409,'A document action needs its saved receipt checked before another decision.')


def inbox(user_ids,*,key,horse,event_type,title,summary,resource_id):
    stamp=docs._now_iso()
    return [{'_id':'document-editor:'+version([key,uid]),'id':'document-editor:'+version([key,uid]),'user_id':uid,
             'event_id':resource_id,'event_type':event_type,'category':'community_help','title':title,'summary':summary,
             'task_id':None,'subject_horse_ids':[horse['id']],'occurred_at':stamp,'read_at':None,'created_at':stamp}
            for uid in dict.fromkeys(uid for uid in user_ids if uid)]


async def repair(db,collection,row,key):
    plan=(row.get('document_editor_effects') or {}).get(key)
    if not plan:return None
    if plan['state']=='complete':return plan['result']
    # Steps are immutable, exact, previously authorized row projections. Their
    # own marker distinguishes a completed step from a coincidental same value.
    for number,step in enumerate(plan.get('steps',[])):
        proof=key+':'+str(number)
        current=await db[step['collection']].find_one({'_id':step['before']['_id']})
        if not current:raise HTTPException(409,'A document dependency changed; keep this action held.')
        if proof in current.get('document_projection_proofs',[]):continue
        changed=await db[step['collection']].update_one(source_filter(step['before']),
            {'$set':step['set'],'$addToSet':{'document_projection_proofs':proof}})
        if not changed.matched_count:raise HTTPException(409,'A document dependency changed; keep this action held.')
    for notification in plan.get('notifications',[]):
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        await in_app_notices.update_one(db, {'_id':notification['_id']},{'$setOnInsert':notification},upsert=True)
    changed=await db[collection].update_one({'_id':row['_id'],field(key)+'.state':'pending'},
        {'$set':{**plan.get('final',{}),field(key)+'.state':'complete'}})
    if not changed.matched_count:
        current=await db[collection].find_one({'_id':row['_id']})
        if ((current or {}).get('document_editor_effects',{}).get(key) or {}).get('state')!='complete':
            raise HTTPException(409,'Document completion requires a verified receipt.')
    return plan['result']


async def reconcile(db,user,horse_id,action,request_id):
    key=effect_id(user,action,request_id)
    collection=docs.REQUESTS_COLLECTION if action in {'request','cancel'} else docs.COLLECTION
    row=await db[collection].find_one({'horse_id':horse_id,field(key)+'.actor_id':user['id']})
    if not row:return None
    result=await repair(db,collection,row,key)
    return {'state':'completed','result':result} if result else None


async def validate_request(db,user,horse,viewer,body):
    if viewer!=docs.VIEWER_FACILITY or not docs.has_capability(user,'health:write'):raise HTTPException(403,'Barn health staff only.')
    if body.kind not in docs.DOCUMENT_KINDS:raise HTTPException(422,'Choose a supported document kind.')
    docs._clean_date(body.due_date or None,'due_date')
    if await db[docs.REQUESTS_COLLECTION].find_one({'horse_id':horse['id'],'kind':body.kind,'status':'open'}):raise HTTPException(409,'A request for this document is already open.')


async def request_document(db,user,horse,viewer,body,request_id):
    await validate_request(db,user,horse,viewer,body)
    key=effect_id(user,'request',request_id);identity='document-request:'+key;stamp=docs._now_iso()
    row={'_id':identity,'id':identity,'barn_id':horse['barn_id'],'horse_id':horse['id'],'horse_name':horse.get('name'),
         'kind':body.kind,'kind_label':docs.KIND_LABELS[body.kind],'note':body.note.strip()[:1000] or None,
         'due_date':docs._clean_date(body.due_date or None,'due_date'),'status':'open','requested_by_user_id':user['id'],
         'requested_by_name':user.get('full_name'),'created_at':stamp}
    notifications=inbox(docs.owner_user_ids(horse),key=key,horse=horse,event_type='document.requested',title=f"{row['kind_label']} requested for {horse.get('name')}",
        summary=(row['note'] or f"Please upload {horse.get('name')}'s {row['kind_label']}")+(f" by {row['due_date'][:10]}" if row['due_date'] else ''),resource_id=identity)
    row['document_editor_effects']={key:{'actor_id':user['id'],'state':'pending','result':{'id':identity,'status':'open'},'notifications':notifications}}
    await db[docs.REQUESTS_COLLECTION].insert_one(row)
    return await repair(db,docs.REQUESTS_COLLECTION,row,key)


async def reason_source(db,user,horse,viewer,body,action):
    if not body.reason.strip():raise HTTPException(422,'A reason is required.')
    if action in {'decline','cancel'} and (viewer!=docs.VIEWER_FACILITY or not docs.has_capability(user,'health:write')):raise HTTPException(403,'Barn health staff only.')
    docs.refuse_minor_owner(viewer)
    if action=='revoke' and (viewer==docs.VIEWER_PROVIDER or (viewer==docs.VIEWER_FACILITY and not docs.has_capability(user,'health:write'))):raise HTTPException(403,'Only the owner or authorized barn staff may revoke this document.')
    collection=docs.REQUESTS_COLLECTION if action=='cancel' else docs.COLLECTION
    row=await db[collection].find_one({'id':body.document_id,'horse_id':horse['id'],'archived_at':{'$exists':False}})
    if not row:raise HTTPException(404,'Document or request unavailable.')
    if action=='decline':docs.refuse_filer_review(user,row)   # the filer never declines what they filed
    ensure_idle(row)
    allowed={'decline':{docs.STATUS_UPLOADED},'revoke':{docs.STATUS_UPLOADED,docs.STATUS_DECLINED},'cancel':{'open'}}[action]
    if row.get('status') not in allowed:raise HTTPException(409,'This document or request changed; review its current status.')
    return collection,row


async def decide(db,user,horse,viewer,body,action,request_id):
    collection,row=await reason_source(db,user,horse,viewer,body,action)
    key=effect_id(user,action,request_id);stamp=docs._now_iso();steps=[];notifications=[]
    verb={'decline':'declined','revoke':'revoked','cancel':'cancelled'}[action]
    update={'status':verb,verb+'_at':stamp,verb+'_by_user_id':user['id'],{'decline':'decline_reason','revoke':'revoke_reason','cancel':'cancel_reason'}[action]:body.reason.strip()[:1000]}
    if action!='cancel':
        update[verb+'_by_name']=user.get('full_name')
        if action=='revoke':update['revoked_by_role']=viewer;update.update(await docs.owner_side_stamp(db,user,horse,viewer,act='revoked'))
        recipients=await docs.managers_told(db,horse,row['barn_id']) if viewer==docs.VIEWER_OWNER else docs.owner_user_ids(horse)
        if action=='revoke':recipients=[uid for uid in recipients if uid!=user['id']]
        notifications=inbox(recipients,key=key,horse=horse,event_type='document.'+verb,title=f"{row.get('title') or docs.KIND_LABELS.get(row.get('kind'),'Document')} for {horse.get('name')} was {verb}",summary=body.reason.strip()[:240],resource_id=row['id'])
    if action=='decline' and row.get('request_id'):
        request=await db[docs.REQUESTS_COLLECTION].find_one({'id':row['request_id'],'horse_id':horse['id']})
        if request:
            if request.get('status')!='fulfilled' or request.get('fulfilled_by_document_id')!=row['id']:raise HTTPException(409,'The linked request changed; review it before declining this document.')
            steps.append({'collection':docs.REQUESTS_COLLECTION,'before':source_row(request),'set':{'status':'open','fulfilled_at':None,'fulfilled_by_document_id':None}})
    plan={'actor_id':user['id'],'state':'pending','result':{'id':row['id'],'status':verb},'steps':steps,'notifications':notifications}
    changed=await db[collection].update_one(source_filter(row),{'$set':{**update,field(key):plan}})
    if not changed.matched_count:raise HTTPException(409,'The document changed while saving.')
    row.update(update);row.setdefault('document_editor_effects',{})[key]=plan
    return await repair(db,collection,row,key)


async def prepare_attachment(db,user,horse,row,sha256):
    key=effect_id(user,'attach',row['recovery_request_id'])
    if row['status']!=docs.STATUS_PENDING:raise HTTPException(409,'The attachment is no longer pending.')
    stamp=docs._now_iso();final={'status':docs.STATUS_UPLOADED,'uploaded_at':stamp,'sha256':sha256};steps=[];notifications=[]
    if row.get('supersedes_document_id'):
        prior=await db[docs.COLLECTION].find_one({'id':row['supersedes_document_id'],'horse_id':horse['id']})
        if not prior or prior.get('status') not in {docs.STATUS_UPLOADED,docs.STATUS_DECLINED}:raise HTTPException(409,'The document being corrected changed.')
        ensure_idle(prior)
        steps.append({'collection':docs.COLLECTION,'before':source_row(prior),'set':{'status':docs.STATUS_SUPERSEDED,'superseded_by_document_id':row['id'],'superseded_at':stamp}})
    request=await db[docs.REQUESTS_COLLECTION].find_one({'horse_id':horse['id'],'kind':row['kind'],'status':'open'})
    if request:
        ensure_idle(request)
        steps.append({'collection':docs.REQUESTS_COLLECTION,'before':source_row(request),'set':{'status':'fulfilled','fulfilled_at':stamp,'fulfilled_by_document_id':row['id']}})
        final['request_id']=request['id']
        recipients=await docs.managers_told(db,horse,row['barn_id'])
        notifications=inbox(recipients,key=key,horse=horse,event_type='document.request_fulfilled',title=f"{docs.KIND_LABELS.get(row['kind'],'Document')} received for {horse.get('name')}",summary=f"{user.get('full_name') or 'The owner'} uploaded the document the barn asked for.",resource_id=row['id'])
    if row.get('uploaded_by_role')==docs.VIEWER_FACILITY:
        # D-V11 staff filing: the owner is told who filed it, where, and who issued it. Its own key, so an owner who is
        # also told of the request's fulfilment gets both notices.
        notifications=notifications+[{**n,'barn_id':horse['barn_id']} for n in inbox(docs.owners_told_of_filing(horse,row),key=key+':owner',horse=horse,event_type=docs.FILED_FOR_OWNER_EVENT,resource_id=row['id'],**docs.filed_for_owner_notice(row,horse))]   # names the barn for an owner whose home is another (#1080)
    plan={'actor_id':user['id'],'state':'pending','result':{'id':row['id'],'status':docs.STATUS_UPLOADED},'steps':steps,'notifications':notifications,'final':final}
    row.setdefault('document_editor_effects',{})[key]=plan
    return row
