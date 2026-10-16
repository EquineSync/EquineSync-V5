"""Stable service request identities and scoped explicit decisions."""
from contextvars import ContextVar
from fastapi import Depends,HTTPException,Response
from pydantic import BaseModel,ConfigDict,Field
from core.editor_commands import register_editor_command,version
from core import recovery_notifications as recovery,barn_scope
from core.tenancy import barn_filter,resolve_barn_id
from core.horse_scope import horse_read_filter
from core.leasee_grants import is_owner_of
active_command=ContextVar('service_editor_command',default=None)
class ServiceForm(BaseModel):
    model_config=ConfigDict(extra='forbid')
    horse_id:str=Field(min_length=1,max_length=256)
    type:str
    details:str=''
    arena_name:str=''
    requested_date:str=''
    requested_time:str=''
    rental_duration:str='1_hour'
class Decision(BaseModel):
    model_config=ConfigDict(extra='forbid')
    target_id:str
    reason:str=''
async def request_source(db,user):
    extra={} if barn_scope.is_barn_lead(user) else {'$or':[{'requested_by':user['id']},{'owner_user_id':user['id']}]}
    rows=await db.service_requests.find(barn_filter(user,extra),{'_id':0}).sort('id',1).to_list(10001)
    if len(rows)>10000:raise HTTPException(409,'Service-request inventory requires a bounded review before editing')
    return rows
async def authorize_horse(db,user,horse_id):
    horse=await db.horses.find_one(horse_read_filter(user,{'id':horse_id}))
    uid=user['id']
    if not horse or (not barn_scope.is_barn_staff(user) and not (is_owner_of(user,horse) or horse.get('guardian_user_id')==uid or uid in horse.get('guardian_user_ids',[]) or uid in horse.get('lessee_user_ids',[]) or horse.get('rider_user_id')==uid or uid in horse.get('rider_user_ids',[]))):raise HTTPException(404,'Horse not found')
    return horse
async def verify_source(db,user,base):
    if version(await request_source(db,user))!=base:raise HTTPException(409,'The service request list changed. Review it before submitting.')

def register(router,db,get_current_user,create_callback,approve_callback,decline_callback,service_model,decline_model,validate):
    for adapter in ('service_request_editor','service_decision_notice','service_decision_portal'):
        def source_for(adapter):
            async def endpoint(subject_id:str,response:Response,review:bool=False,user=Depends(get_current_user)):
                await recovery.authorize(db,user,{'adapter':adapter,'subject_id':subject_id,'source_version':'everyday-editor:v1'})
                rows=await request_source(db,user);result={'source_version':version(rows)}
                response.headers['Cache-Control']='no-store'
                if review:
                    fields={'id','horse_id','horse_name','type','status','details','arena_name','requested_date','requested_time','rental_duration','created_at','decline_reason'}
                    result['review']=[{'label':row.get('id','current request'),'values':{key:row[key] for key in fields if key in row}} for row in rows] or [{'label':'current requests','values':{'available_requests':0}}]
                return result
            return endpoint
        router.add_api_route('/editor-sources/'+adapter,source_for(adapter),methods=['GET'])
    async def create_preflight(body,user,context,base):
        await verify_source(db,user,base);await authorize_horse(db,user,body.horse_id)
        if body.type not in {'extra_ride','grooming','body_clip','hand_walk','lesson','hauling','show_prep','arena_use'}:raise HTTPException(422,'Unknown service request type')
        if user.get('role') in {'horse_owner','parent'} and body.type!='arena_use':raise HTTPException(422,'Use the owner care request action')
        validate(service_model(**body.model_dump()))
    async def create(body,request,user,context,base,request_id):
        await create_preflight(body,user,context,base)
        token=active_command.set({'request_id':request_id,'actor_id':user['id'],'id':version([resolve_barn_id(user),user['id'],'service-request',request_id])})
        try:return await create_callback(service_model(**body.model_dump()),request,user)
        finally:active_command.reset(token)
    async def reconcile_create(user,context,receipt):
        row=await db.service_requests.find_one(barn_filter(user,{'recovery_request_id':receipt['request_id'],'requested_by':user['id']}))
        return {'state':'completed','result':{'id':row['id'],'status':row['status']}} if row else None
    register_editor_command(router,db=db,get_current_user=get_current_user,adapter='service_request_editor',action='create',model=ServiceForm,authorize=recovery.authorize,preflight=create_preflight,execute=create,reconcile=reconcile_create)
    for adapter in ('service_decision_notice','service_decision_portal'):
        for action in ('approve','decline'):
            def handlers(action):
                async def preflight(body,user,context,base):
                    await verify_source(db,user,base)
                    row=await db.service_requests.find_one(barn_filter(user,{'id':body.target_id,'status':'pending'}))
                    if not row:raise HTTPException(409,'This request is no longer pending')
                    if action=='approve' and row.get('type')=='arena_use':await check_arena_availability(db,row['barn_id'],arena_reservation_data(row))
                async def execute(body,request,user,context,base,request_id):
                    await preflight(body,user,context,base)
                    token=active_command.set({'request_id':request_id,'actor_id':user['id']})
                    try:
                        if action=='approve':return await approve_callback(body.target_id,request,user)
                        return await decline_callback(body.target_id,request,decline_model(reason=body.reason or None),user)
                    finally:active_command.reset(token)
                async def reconcile(user,context,receipt):
                    row=await db.service_requests.find_one(barn_filter(user,{'recovery_decision.request_id':receipt['request_id'],'recovery_decision.actor_id':user['id']}))
                    if not row:return None
                    if action=='approve' and row.get('type')=='arena_use':
                        from core.permissions import require
                        require(user,'service_request:approve')
                        status=await repair_arena_projection(db,user,row)
                        if status is None:return None
                    else:status=row['status']
                    return {'state':'completed','result':{'id':row['id'],'status':status}}
                return preflight,execute,reconcile
            preflight,execute,reconcile=handlers(action)
            register_editor_command(router,db=db,get_current_user=get_current_user,adapter=adapter,action=action,model=Decision,authorize=recovery.authorize,preflight=preflight,execute=execute,reconcile=reconcile)

def register_owner(router,db,get_current_user,create_callback,receipt_callback):
    def data(body,request_id):
        return {'request_type':'appointment_request' if body.type in {'lesson','hauling','show_prep'} else 'care_follow_up','message':'Service type: '+body.type.replace('_',' ')+ ('\nDetails: '+body.details.strip() if body.details.strip() else ''),'preferred_contact':'app','request_id':request_id}
    async def preflight(body,user,context,base):
        await verify_source(db,user,base);await authorize_horse(db,user,body.horse_id)
        if user.get('role') not in {'horse_owner','parent'} or body.type not in {'extra_ride','grooming','body_clip','hand_walk','lesson','hauling','show_prep'}:raise HTTPException(422,'Use an authorized owner care request type')
    async def execute(body,request,user,context,base,request_id):
        await preflight(body,user,context,base)
        result=await create_callback(body.horse_id,data(body,request_id),user)
        return {'id':result['id'],'status':'pending','ok':True}
    async def reconcile(user,context,receipt):
        # Original owner route stores the exact stable request hash as _id.
        import hashlib,json
        rows=await db.service_requests.find(barn_filter(user,{'source':'owner_care_ledger','owner_user_id':user['id']})).to_list(10000)
        for row in rows:
            expected=hashlib.sha256(json.dumps([resolve_barn_id(user),user['id'],row['horse_id'],receipt['request_id']],separators=(',',':')).encode()).hexdigest()
            if row.get('_id')==expected:
                checked=await receipt_callback(row['horse_id'],receipt['request_id'],user)
                if checked.get('state')=='complete':return {'state':'completed','result':{'id':row['id'],'status':'pending','ok':True}}
        return None
    register_editor_command(router,db=db,get_current_user=get_current_user,adapter='service_request_editor',action='create_owner_request',model=ServiceForm,authorize=recovery.authorize,preflight=preflight,execute=execute,reconcile=reconcile)


def arena_reservation_data(row):
    from datetime import datetime,time,timedelta,timezone
    start=row.get('requested_time') or ''
    try:
        base=datetime.combine(datetime.now(timezone.utc).date(),time.fromisoformat(start))
        end=(base+timedelta(minutes={'30_min':30,'1_hour':60,'half_day':240,'full_day':480}.get(row.get('rental_duration'),60))).time().strftime('%H:%M')
    except ValueError:end=''
    return {'arena_name':row.get('arena_name') or 'Arena','title':f"Arena rental · {row.get('requester_name') or 'Owner'}",'date':row.get('requested_date') or '', 'start_time':start,'end_time':end,'rental_duration':row.get('rental_duration') or '', 'status':'reserved','visibility':'shared_with_owners','horse_name':row.get('horse_name') or '', 'owner_name':row.get('requester_name') or '', 'notes':row.get('details') or '', 'source_request_id':row['id']}

async def check_arena_availability(db,barn_id,data):
    from routes.backlog import _classify_arena_conflicts
    rows=await db.arena_schedule_blocks.find({'barn_id':barn_id,'archived_at':{'$exists':False},'data.date':data['date'],'data.source_request_id':{'$ne':data['source_request_id']}},{'_id':0}).to_list(10001)
    if len(rows)>10000:raise HTTPException(409,'Arena inventory requires review')
    conflict=_classify_arena_conflicts(data,rows)
    if conflict['requires_review']:raise HTTPException(409,{'code':'calendar_conflict_review_required',**conflict})
    return {**data,'conflict_state':conflict['state'],'conflict_details':conflict}

async def repair_arena_projection(db,user,row):
    """Finish the exact durable approval projection; never issue a new approval.

    If another booking now conflicts, restore the request to review and return
    that explicit outcome instead of reporting an approved reservation.
    """
    projection=row.get('arena_projection') or {}
    if projection.get('state')=='review_required':return 'reservation_review_required'
    query={'barn_id':row['barn_id'],'data.source_request_id':row['id']}
    block=await db.arena_schedule_blocks.find_one(query)
    if block:return 'approved'
    if row.get('status')!='approved' or projection.get('state')!='pending':return None
    block=projection['block']
    try:await check_arena_availability(db,row['barn_id'],block['data'])
    except HTTPException as error:
        if error.status_code!=409:raise
        await db.service_requests.update_one({'id':row['id'],'barn_id':row['barn_id'],'arena_projection.state':'pending','recovery_decision':row.get('recovery_decision')},{'$set':{'status':'pending','arena_projection.state':'review_required','last_approval_outcome':'reservation_review_required'}})
        return 'reservation_review_required'
    await db.arena_schedule_blocks.update_one({'_id':block['_id']},{'$setOnInsert':block},upsert=True)
    await db.service_requests.update_one({'id':row['id'],'barn_id':row['barn_id'],'arena_projection.state':'pending'},{'$set':{'arena_projection.state':'complete'}})
    return 'approved'
