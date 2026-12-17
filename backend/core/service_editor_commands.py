"""Stable service request identities and scoped explicit decisions."""
from contextvars import ContextVar
from fastapi import Depends,HTTPException,Response
from pydantic import BaseModel,ConfigDict,Field
from core.editor_commands import register_editor_command,version,default_projection
from core import recovery_notifications as recovery,barn_scope,service_request_fence
from core.tenancy import barn_filter,resolve_barn_id
from core.horse_scope import horse_read_filter
from core.provider_lessee_reads import is_active_lessee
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
    # FD-27 (lead, #1700): GET /service-requests's rule, through the same helper (core/service_request_fence): a request
    # on a horse whose owner removed this reader only if they sent it, and as they sent it, so their review and
    # source_version never carry what the barn did since on that horse.
    extra,fenced=await service_request_fence.reader_scope(db,user,extra)
    rows=await db.service_requests.find(barn_filter(user,extra),{'_id':0}).sort('id',1).to_list(10001)
    if len(rows)>10000:raise HTTPException(409,'Service-request inventory requires a bounded review before editing')
    return service_request_fence.as_the_reader_may_see(rows,fenced)
async def authorize_horse(db,user,horse_id):
    horse=await db.horses.find_one(horse_read_filter(user,{'id':horse_id}))
    uid=user['id']
    # FF-07-R004: a lessee through the lease itself, as routes/operations create_sr.
    # B7-5: a minor owner's verified guardian through a link that stands, never the horse record's guardian fields.
    from core import care_item_instructions as cii
    from core.leasee_grants import asks_from_an_owner_record, is_owner_of
    if not horse or (not barn_scope.is_barn_staff(user) and not (is_owner_of(user,horse) or horse.get('rider_user_id')==uid or uid in horse.get('rider_user_ids',[]) or await is_active_lessee(db,user,horse) or await cii.guardian_of_minor_owner(db,user,horse,horse.get('barn_id') or '') or await asks_from_an_owner_record(db,user,horse))):raise HTTPException(404,'Horse not found')
    return horse
async def verify_source(db,user,base):
    if version(await request_source(db,user))!=base:raise HTTPException(409,'The service request list changed. Review it before submitting.')

def action_authorize(action):
    """The decision command's own authorize: the editor's (core/recovery_notifications.authorize, which admits a holder
    of either decision), then the action's own capability, so an approve-only holder approves through the editor and a
    decline-only holder declines (lead, #1700, 17 Dec; live, no switch)."""
    async def authorize(db,user,context):
        await recovery.authorize(db,user,context)
        from core.permissions import require
        require(user,'service_request:'+action)
    return authorize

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
    def notices_on():
        from core import arena_request_notices as notices
        return notices.facility_features.enabled(notices.FEATURE)

    async def decision_row(user, adapter, action, operation_id):
        from core.permissions import require
        require(user, "service_request:" + action)
        decision = "approved" if action == "approve" else "declined"
        return await db.service_requests.find_one(barn_filter(user, {
            "status": decision, decision + "_by_user_id": user["id"],
            "recovery_decision.request_id": operation_id, "recovery_decision.actor_id": user["id"],
            "recovery_decision.adapter": adapter, "recovery_decision.action": action,
            **await service_request_fence.decision_clause(db, user),
        }))

    async def scoped_notice(adapter, action, operation_id, user):
        if adapter not in ("service_decision_notice", "service_decision_portal") or action not in ("approve", "decline"):
            raise HTTPException(404, "Decision not found")
        row = await decision_row(user, adapter, action, operation_id)
        if not row:
            raise HTTPException(404, "Decision not found")
        # #1780 (lead, #1700, 17 Dec): reading or retrying a notice goes by the capability of the decision saved
        saved = "service_request:approve" if row.get("status") == "approved" else "service_request:decline"
        await service_request_fence.require_decision_reach(db, user, saved, row)
        if row.get("type") != "arena_use":
            raise HTTPException(404, "Decision not found")
        return row

    notice_path = "/arena-decision-notices/{adapter}/{action}/{operation_id}"

    @router.get(notice_path)
    async def decision_notice(adapter: str, action: str, operation_id: str, response: Response,
                              user=Depends(get_current_user)):
        from core.arena_request_notices import observed_delivery
        # With notices off there is no notice to read, as before notices existed. A receipt completed while they were
        # on keeps its notice operation, and a screen that replays it reads here and is refused.
        if not notices_on():
            raise HTTPException(404, "Arena decision notices are off")
        row = await scoped_notice(adapter, action, operation_id, user)
        response.headers["Cache-Control"] = "no-store"
        evidence = row.get("arena_notice_receipt") or {}
        state = "unknown"
        if (evidence.get("operation") == row["recovery_decision"] and
                evidence.get("recipient") == row.get("requested_by")):
            state = evidence.get("status", "unknown")
        if state in ("unknown", "failed"):
            observed = await observed_delivery(db, row, row["status"])
            if observed == "delivered":
                state = observed
        # Offered only when the retry would be accepted now: its own checks stay, and the unused retry is kept for a
        # requester who becomes eligible again.
        retry = state == "failed" and evidence.get("retried") is False
        if retry:
            from core.arena_request_notices import eligible_requester
            retry = bool(await eligible_requester(db, row))
        return {"id": row["id"], "status": row["status"], "notice_status": state, "retry_available": retry}

    @router.post(notice_path + "/retry")
    async def retry_notice(adapter: str, action: str, operation_id: str, user=Depends(get_current_user)):
        from core import arena_request_notices as notices
        row = await scoped_notice(adapter, action, operation_id, user)
        if not notices.facility_features.enabled(notices.FEATURE) or not await notices.eligible_requester(db, row):
            raise HTTPException(403, "Notice delivery is unavailable")
        # Claim a single retry only for the recorded definitive failure. An
        # interrupted claim remains unknown until positive delivery evidence exists.
        from pymongo.errors import PyMongoError
        try:
            observed = await notices.observed_delivery(db, row, row["status"], require_read=True)
        except PyMongoError as error:
            raise HTTPException(503, "Notice delivery could not be checked") from error
        if observed == "delivered":
            raise HTTPException(409, "This notice was already delivered")
        evidence = {"status": "failed", "recipient": row["requested_by"],
                    "operation": row["recovery_decision"], "retried": False}
        claim = await db.service_requests.update_one(barn_filter(user, {
            "id": row["id"], "status": row["status"], "requested_by": row["requested_by"],
            "recovery_decision": row["recovery_decision"], "arena_notice_receipt": evidence,
            **await service_request_fence.decision_clause(db, user),
        }), {"$set": {"arena_notice_receipt.status": "unknown", "arena_notice_receipt.retried": True}})
        if not claim.matched_count:
            raise HTTPException(409, "This operation has no eligible failed notice to retry")
        result = await notices.finish_decision(db, row, row["status"], retried=True)
        return {"id": row["id"], "status": row["status"], "notice_status": result["notice_status"]}

    def notice_reference(row):
        # Only a decision saved with notices on names its screen; only then, and only while they are on, does
        # the screen get an operation to read the notice by.
        operation = row.get("recovery_decision") or {}
        if notices_on() and row.get("type") == "arena_use" and operation.get("adapter"):
            return {"notice_operation_id": operation["request_id"]}
        return {}

    def decision_projection(row):
        return {**default_projection(row), **notice_reference(row)}

    for adapter in ('service_decision_notice','service_decision_portal'):
        for action in ('approve','decline'):
            def handlers(adapter, action):
                async def preflight(body,user,context,base):
                    # The action's own capability before anything is looked up (lead, #1700, 17 Dec; live, no switch).
                    from core.permissions import require
                    require(user,'service_request:'+action)
                    await verify_source(db,user,base)
                    # FD-27 (lead, #1700, 29 Nov 01:38Z): a request on a fenced horse is answered as an id that does not exist.
                    row=await db.service_requests.find_one(barn_filter(user,{'id':body.target_id,**(await service_request_fence.decision_clause(db,user))}))
                    if not row:raise HTTPException(409,'This request is no longer pending')
                    # #1780 (lead, #1700, 17 Dec): the delegator's reach too, before the status is read.
                    await service_request_fence.require_decision_reach(db,user,'service_request:'+action,row)
                    if row.get('status')!='pending':raise HTTPException(409,'This request is no longer pending')
                    if action=='approve' and row.get('type')=='arena_use':await check_arena_availability(db,row['barn_id'],arena_reservation_data(row))
                async def execute(body,request,user,context,base,request_id):
                    await preflight(body,user,context,base)
                    # With notices off the decision is saved as before they existed, naming neither screen nor action.
                    token=active_command.set({'request_id':request_id,'actor_id':user['id'],**({'adapter':adapter,'action':action} if notices_on() else {})})
                    try:
                        if action=='approve':return await approve_callback(body.target_id,request,user)
                        return await decline_callback(body.target_id,request,decline_model(reason=body.reason or None),user)
                    finally:active_command.reset(token)
                async def reconcile(user,context,receipt):
                    # As before notices: a lost reply completes from the decision this manager saved under this
                    # operation, with no fence or decision-permission check, since nothing is decided again here.
                    # The one narrowing: the decision must be this screen's and this action's. A decision saved with
                    # notices on names both; one saved without them names neither, and the manager recorded for this
                    # kind of decision stands in for the action.
                    decided = "approved" if action == "approve" else "declined"
                    saved = {"recovery_decision.request_id": receipt["request_id"], "recovery_decision.actor_id": user["id"]}
                    row = await db.service_requests.find_one(barn_filter(user, {
                        **saved, "recovery_decision.adapter": adapter, "recovery_decision.action": action}))
                    if not row:
                        row = await db.service_requests.find_one(barn_filter(user, {
                            **saved, "recovery_decision.adapter": {"$exists": False}, decided + "_by_user_id": user["id"]}))
                    if not row:return None
                    if action == "approve" and row.get("type") == "arena_use":
                        # An approval may have saved its decision before its booking was written (an older server
                        # did): finish that exact booking, or return it to review, never a new approval.
                        from core.permissions import require
                        require(user, "service_request:approve")
                        status = await repair_arena_projection(db, user, row)
                        if status is None:
                            return None
                    else:
                        status = row["status"]
                    return {"state": "completed", "result": {"id": row["id"], "status": status,
                                                             **(notice_reference(row) if status == decided else {})}}
                return preflight,execute,reconcile
            preflight,execute,reconcile=handlers(adapter, action)
            register_editor_command(router,db=db,get_current_user=get_current_user,adapter=adapter,action=action,model=Decision,project_result=decision_projection,authorize=action_authorize(action),preflight=preflight,execute=execute,reconcile=reconcile)

def register_owner(router,db,get_current_user,create_callback,receipt_callback):
    def data(body,request_id):
        return {'request_type':'appointment_request' if body.type in {'lesson','hauling','show_prep'} else 'care_follow_up','message':'Service type: '+body.type.replace('_',' ')+ ('\nDetails: '+body.details.strip() if body.details.strip() else ''),'preferred_contact':'app','request_id':request_id,**({'service_type':body.type} if body.type in {'lesson','hauling','show_prep'} else {})}
    async def preflight(body,user,context,base):
        await verify_source(db,user,base);horse=await authorize_horse(db,user,body.horse_id)
        # The callback refuses this too, after the claim: here the form stays free, for a minor named on the horse as well.
        from core import leasee_grants
        if await leasee_grants.owner_writes_closed(db,user,horse):raise HTTPException(403,leasee_grants.MINOR_OWNER_MESSAGE)
        if user.get('role') not in {'horse_owner','parent'} or body.type not in {'extra_ride','grooming','body_clip','hand_walk','lesson','hauling','show_prep'}:raise HTTPException(422,'Use an authorized owner care request type')
        if body.type=='lesson':
            from core import lesson_booking_requests
            await lesson_booking_requests.refuse_a_minor(db,user)
        # FF-06-R005: the callback refuses a merged profile too, after the claim; here the form stays free (two gates, one rule).
        from core.horse_scope import refuse_merged
        await refuse_merged(db,user,horse)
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
    from core import arena_admission,arena_resources
    if arena_resources.enabled():
        # FF-19: the same arena record, local-time holds and rows as the approval itself.
        return await arena_admission.classify(db,barn_id,data,None,source_request_id=data['source_request_id'])
    rows=await db.arena_schedule_blocks.find({'barn_id':barn_id,'archived_at':{'$exists':False},'data.date':data['date'],'data.source_request_id':{'$ne':data['source_request_id']}},{'_id':0}).to_list(10001)
    if len(rows)>10000:raise HTTPException(409,'Arena inventory requires review')
    conflict=_classify_arena_conflicts(data,rows)
    if conflict['requires_review']:raise arena_admission.refused(conflict)
    return {**data,'conflict_state':conflict['state'],'conflict_details':conflict}

async def repair_arena_projection(db,user,row):
    """Finish the exact durable approval projection; never issue a new approval.

    If another booking now conflicts, restore the request to review and return
    that explicit outcome instead of reporting an approved reservation.
    """
    from core import arena_admission
    return await arena_admission.repair_request(db,row)
