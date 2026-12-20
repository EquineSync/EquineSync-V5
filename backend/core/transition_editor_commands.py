"""Explicit transition commands with exact current records and held outcomes."""
from contextvars import ContextVar
from fastapi import Depends,HTTPException,Response
from core import care_editor_commands as ce, barn_joining as bj, horse_moves as hm, paywall_gate
from core import recovery_transition_editors as recovery
from core.editor_commands import identity,receipt_view,validate_projection

CURRENT=ContextVar('transition_editor_request',default=None)
# The most rows one exact removal takes (delete_many). A caller that must check first counts with the same query.
REMOVAL_LIMIT=5000
COMMAND_CONTEXT=ContextVar('transition_command_context',default=None)

async def update_one(db,collection,query,updates,**kwargs):
    if ce._guard.get() is None:return await db[collection].update_one(query,updates,**kwargs)
    result=await ce.update_one(db,collection,query,updates,**kwargs)
    if not result.matched_count and not getattr(result,'upserted_id',None):raise HTTPException(409,'The transition source changed.')
    return result

async def update_one_in_session(db,collection,query,updates,session):
    """``update_one`` for a write that commits with others in the caller's transaction (barn creation and the barn
    plan that moves with it, core.barn_plan). An existing row only.

    A function of its own, as the access editor's session branch is: ``ce.update_one`` refuses a ``session``
    argument, and that refusal is relied on (tests/test_access_editor_command_sessions.py).

    What holds the write to its source: the query itself (for barn creation, the person still in their private
    workspace and still carrying this command's marker), and, under a registered command, a filter on every field
    of the row as it is read inside the transaction (``ce.snapshot_filter``). The command's reviewed copy of the
    person's row is NOT what is compared here: the marker write before this one already consumed it
    (``ce.update_one`` pops it), so ``ce.guarded_source`` returns the row just read. A transaction MongoDB retries
    reads the row again and applies the same two checks.

    Exactly one row must match, on either path: a second, overlapping creation finds the person already moved, and
    stops inside its transaction."""
    if ce._guard.get() is None:
        result=await db[collection].update_one(query,updates,session=session)
        if result.matched_count!=1:raise HTTPException(409,'The transition source changed.')
        return result
    before=await db[collection].find_one(query,session=session)
    if before is None:raise HTTPException(409,'The transition source changed.')
    result=await db[collection].update_one(ce.snapshot_filter(query,ce.guarded_source(collection,before),updates),updates,session=session)
    if result.matched_count!=1:raise HTTPException(409,'The transition source changed.')
    return result

async def claim_move(db,row):
    request=CURRENT.get()
    if not request:return
    if row.get('editor_effect_request_id') and row['editor_effect_request_id']!=request:
        raise HTTPException(409,'An earlier move action requires a verified outcome.')
    await update_one(db,hm.COLLECTION,{'id':row['id']},{'$set':{'editor_effect_request_id':request}})

async def reserve_creation(db,collection,identity_key,row_id,terminal_collection,terminal_states):
    if not CURRENT.get():return
    from pymongo.errors import DuplicateKeyError
    key={'_id':identity_key,'record_id':row_id,'request_id':CURRENT.get()}
    try:await db[collection].insert_one(key);return
    except DuplicateKeyError:prior=await db[collection].find_one({'_id':identity_key})
    record=await db[terminal_collection].find_one({'id':prior['record_id']})
    if not record or record.get('status') not in terminal_states:raise HTTPException(409,'A previous transition is pending or needs review.')
    result=await db[collection].update_one(prior,{'$set':{'record_id':row_id,'request_id':CURRENT.get()}})
    if not result.matched_count:raise HTTPException(409,'Another transition is being prepared.')

async def delete_many(db,collection,query):
    if not CURRENT.get():return await db[collection].delete_many(query)
    # Bind deletions to the exact records selected now; changed/new rows cannot
    # be swept up by a previously prepared deletion operation.
    rows=await db[collection].find(query).to_list(REMOVAL_LIMIT+1)
    if len(rows)>REMOVAL_LIMIT:raise HTTPException(409,'This removal requires a bounded review.')
    if not rows:
        from pymongo.results import DeleteResult
        return DeleteResult({'n':0},True)
    result=await db[collection].delete_many({'$and':[query,{'$expr': {'$in': ['$$ROOT', {'$literal': rows}]}}]})
    if result.deleted_count!=len(rows):raise HTTPException(409,'A retained record changed. Check the held action.')
    return result


def register_barn(router,db,get_current_user,namespace):
    async def actor_user(user=Depends(get_current_user)):
        return {**user,'barn_id':bj.private_workspace_id(user)}
    for name in ('barn_create','barn_join','barn_join_review'):ce.register_source(router,db,get_current_user,name)
    actions=[('barn_create','create','create_barn','CreateBarnIn'),('barn_join','request','request_to_join','JoinRequestIn'),('barn_join','withdraw','withdraw_request',None),('barn_join_review','approve','approve_join_request',None),('barn_join_review','decline','decline_join_request','DeclineIn')]
    for name,action,handler,model_name in actions:
        callback=namespace[handler];model=namespace[model_name] if model_name else None
        async def validate(body,user,context,name=name,action=action,model=model):
            actual=await db.users.find_one({'id':user['id']},{'_id':0}) or user
            if name in {'barn_create','barn_join'} and action!='withdraw':bj._require_private(actual)
            if action=='create' and (barn_scope_role(actual) not in bj.CREATOR_ROLES or bj._is_minor(actual)):raise HTTPException(403,'Only an eligible adult account can create a facility.')
            # Founder, 10 Nov 2026 (core/paywall_gate.py): the same refusal as /barn-access/create, here so no receipt is
            # left pending for a facility an owner with no paid plan in force cannot make.
            # The same for a horse owner while the gate covers barn owners (lead, 15 Nov 2026): refused here, before a receipt.
            if name=='barn_create' and action=='create' and paywall_gate.barn_creation_refusal(actual):raise HTTPException(403,paywall_gate.barn_creation_refusal(actual))
            if action=='create':
                # Slice 1b: the same for a workspace read-only after a free period that ended unpaid (FINANCE_FEATURES=free_period).
                required,read_only=await paywall_gate.payment_required_and_free_period_read_only(db,actual)
                if required:raise HTTPException(paywall_gate.STATUS_CODE,paywall_gate.DETAIL)
                if read_only:raise paywall_gate.free_period_read_only_refusal()
            payload={k:v for k,v in body.items() if k not in {'request_id','confirmed'}}
            if model:
                try:model(**payload)
                except Exception as exc:raise HTTPException(422,'Review the required transition fields.') from exc
            if action=='withdraw' and not await db.barn_join_requests.find_one({'id':body.get('request_id'),'user_id':actual['id'],'status':'pending'}):raise HTTPException(404,'Pending request unavailable.')
            if name=='barn_join_review' and body.get('confirmed') is not True:raise HTTPException(422,'Confirm this current decision.')
            # 21n (lead, 15 Nov 2026): refused here, before the receipt is claimed, never inside the handler after it.
            if name=='barn_join' and action=='request' and barn_scope_role(actual) not in bj.JOINABLE_ROLES:raise HTTPException(403,bj.JOIN_BY_INVITATION)
            if name=='barn_join_review' and action=='approve':
                pending=await db.barn_join_requests.find_one({'id':context.get('subject_id'),'barn_id':user.get('barn_id'),'status':'pending'},{'_id':0,'role':1,'user_id':1})
                asker=await db.users.find_one({'id':(pending or {}).get('user_id')},{'_id':0,'id':1,'role':1,'workspace':1}) if pending else None
                if pending and not bj._may_approve(pending,asker):raise HTTPException(409,bj.approve_refusal(pending,asker))
        async def execute(body,request,user,context,base,request_id,callback=callback,model=model,name=name,action=action):
            actual=await db.users.find_one({'id':user['id']},{'_id':0}) or user
            token=CURRENT.set(request_id)
            context_token=COMMAND_CONTEXT.set({'adapter':context['adapter'],'action':action,'identity_user':user})
            try:
                kwargs={'user':actual}
                if action=='withdraw':kwargs['request_id']=body['request_id']
                else:
                    kwargs['request']=request
                    if name=='barn_join_review':kwargs['request_id']=context['subject_id']
                    if model:kwargs['body']=model(**{k:v for k,v in body.items() if k not in {'request_id','confirmed'}})
                try:result=await callback(**kwargs)
                except bj.BarnNotCreated as error:
                    # Known not to have happened (core.barn_joining): the receipt is released as not applied, so the
                    # person can create their barn on the next try. The framework checks this witness field by field.
                    from core.editor_commands import ModuleActionNotApplied
                    raise ModuleActionNotApplied({'actor_id':user['id'],'barn_id':user.get('barn_id'),'request_id':request_id,'action':action,
                                                  'subject_id':context.get('subject_id'),'target_id':(body or {}).get('target_id'),
                                                  'effect':'not_recorded'},bj.NOT_CREATED) from error
                except HTTPException as error:
                    # The callback asks who may create a barn twice more: the route first (routes/barn_joining.py
                    # create_barn), then create_own_barn as its last word (core/barn_joining.py), each BEFORE any
                    # write. The check before the claim already passed, so either refusal is the answer having changed
                    # since. Raised as it is, it left the receipt pending for good. It is a witness that nothing was
                    # made: the receipt is released with the refusal's own words, exactly as a creation known not to
                    # have committed is (the lead's reviewer on #1539).
                    # The route asks one more thing there, also before any write: whether the account has paid
                    # (routes/barn_joining.create_barn; 402 payment_required). A plan that lapsed since the check
                    # before the claim is the same kind of witness, and is released the same way (the lead's review of
                    # #1553). Any other refusal is passed on as it is: the editor does not guess.
                    from core.editor_commands import KEPT_REFUSAL_CODES, ModuleActionNotApplied
                    detail=error.detail
                    cannot_create=error.status_code==403 and isinstance(detail,dict) and detail.get('code') in KEPT_REFUSAL_CODES
                    not_paid=((error.status_code==paywall_gate.STATUS_CODE and detail==paywall_gate.DETAIL)
                              # Slice 1b: read-only after a free period that ended unpaid is the same kind of witness.
                              or (error.status_code==paywall_gate.FREE_PERIOD_READ_ONLY_STATUS
                                  and detail==paywall_gate.FREE_PERIOD_READ_ONLY_DETAIL))
                    if not (name=='barn_create' and action=='create' and (cannot_create or not_paid)):raise
                    raise ModuleActionNotApplied({'actor_id':user['id'],'barn_id':user.get('barn_id'),'request_id':request_id,'action':action,
                                                  'subject_id':context.get('subject_id'),'target_id':(body or {}).get('target_id'),
                                                  'effect':'not_recorded'},detail) from error
                if name=='barn_create':return {'id':result['barn']['id'],'role':result['role'],'status':'created'}
                return {'id':result['id'],'status':result['status']}
            finally:CURRENT.reset(token);COMMAND_CONTEXT.reset(context_token)
        ce.register(router,db,actor_user if name=='barn_create' else get_current_user,name,action,execute,validator=validate,project_result=lambda row:row,reconcile=lambda user,context,claim: reconcile(db,user,context,claim),
                    # Barn creation is claimed under the person's private workspace, not the barn the page names, and the
                    # list below would show a withdrawn one as a creation still awaiting confirmation.
                    withdrawable=name!='barn_create')
    # The original actor can find the exact creation receipt after changing
    # facility. This exposes acknowledgements only, never the old private draft.
    @router.get('/barn-access/creation-receipts')
    async def actor_receipts(response:Response,user=Depends(get_current_user)):
        response.headers['Cache-Control']='no-store'
        rows=await db.registered_editor_command_receipts.find({'actor_id':user['id'],'barn_id':bj.private_workspace_id(user),'adapter':'care_editor_barn_create','action':'create'}).sort('started_at',-1).to_list(20)
        for row in rows:
            if row['state']=='pending':
                proof=await reconcile(db,user,row['context'],row)
                if proof:
                    result=validate_projection(proof['result'])
                    await db.registered_editor_command_receipts.update_one({'_id':row['_id'],'state':'pending'},{'$set':{'state':'completed','result':result,'reconciled_from_domain_proof':True}})
                    row.update(state='completed',result=result)
        return {'receipts':[receipt_view(row) for row in rows]}


def barn_scope_role(user):
    from core.barn_scope import role_of
    return role_of(user)


def register_moves(router,db,get_current_user,namespace):
    for name in ('horse_move','horse_move_action'):ce.register_source(router,db,get_current_user,name)
    for action,handler,model_name in [('facility','start_facility_move','FacilityMoveIn'),('trainer','start_trainer_move','TrainerMoveIn'),('approve','approve_move',None),('decline','decline_move','DeclineIn'),('cancel','cancel_move',None),('delete-retained','delete_retained_records',None),('delete-my-training','delete_my_training_records',None)]:
        name='horse_move' if action in {'facility','trainer'} else 'horse_move_action';callback=namespace[handler];model=namespace[model_name] if model_name else None
        async def validate(body,user,context,action=action,name=name,model=model):
            if name=='horse_move_action':
                row=await hm._load(db,user,context['subject_id']);view=hm.view(user,row)
                allowed=view['can_answer'] if action in {'approve','decline'} else view['can_cancel'] if action=='cancel' else view['can_delete_retained'] if action=='delete-retained' else view['can_delete_own_training']
                if not allowed:raise HTTPException(403,'This transition is not awaiting your decision.')
                if action in {'approve','delete-retained','delete-my-training'} and body.get('confirmed') is not True:raise HTTPException(422,'Confirm this current transition decision.')
                # Care W1 hold, refused here so no receipt is left pending for a move that cannot proceed.
                if action=='approve' and row.get('kind')==hm.KIND_FACILITY and row.get('status')=='awaiting_destination':await hm.require_schedule_releasable(db,row['horse_id'],row.get('source_barn_id'))
            if action=='facility':
                horse=await db.horses.find_one({'id':body.get('horse_id')},{'_id':0,'barn_id':1})
                if horse:await hm.require_schedule_releasable(db,body.get('horse_id'),horse.get('barn_id'))
            if model:
                try:model(**{k:v for k,v in body.items() if k!='confirmed'})
                except Exception as exc:raise HTTPException(422,'Review the required move fields.') from exc
        async def execute(body,request,user,context,base,request_id,name=name,callback=callback,model=model,action=action):
            token=CURRENT.set(request_id)
            context_token=COMMAND_CONTEXT.set({'adapter':context['adapter'],'action':action,'identity_user':user})
            try:
                kwargs={'user':user,'request':request}
                if model:kwargs['body']=model(**{k:v for k,v in body.items() if k!='confirmed'})
                if name=='horse_move_action':kwargs['move_id']=context['subject_id']
                result=await callback(**kwargs)
                return {'id':result['id'],'status':result['status']}
            finally:CURRENT.reset(token);COMMAND_CONTEXT.reset(context_token)
        ce.register(router,db,get_current_user,name,action,execute,validator=validate,project_result=lambda row:row,reconcile=lambda user,context,claim: reconcile(db,user,context,claim))

async def claim_join(db,row):
    request=CURRENT.get()
    if row.get('editor_effect_request_id') and row['editor_effect_request_id']!=request:raise HTTPException(409,'A previous decision needs a verified outcome.')
    if request:await update_one(db,bj.COLLECTION,{'id':row['id']},{'$set':{'editor_effect_request_id':request}})

def canonical_marker(result):
    context=COMMAND_CONTEXT.get()
    if not context:return {}
    key=identity(context['identity_user'],context['adapter'],context['action'],CURRENT.get())
    return {key['_id']:{'actor_id':key['actor_id'],'result':result}}


def proven_row(row,result):
    marker=canonical_marker(result)
    return {**row, **({'editor_command_proofs':marker} if marker else {})}


def proven_update(update,result):
    marker=canonical_marker(result)
    return {**update, '$set':{**update.get('$set',{}), **{'editor_command_proofs.'+key:value for key,value in marker.items()}}}

async def record_proof(db,user,result):
    context=COMMAND_CONTEXT.get()
    if not context:return result
    key=identity(context['identity_user'],context['adapter'],context['action'],CURRENT.get())
    await db.transition_effect_proofs.update_one({'_id':key['_id']},{'$setOnInsert':{**key,'result':result}},upsert=True)
    return result

async def reconcile(db,user,context,claim):
    row=await db.transition_effect_proofs.find_one({'_id':claim['_id'],'actor_id':user['id']})
    if row:return {'state':'completed','result':row['result']}
    # The final authoritative insert/update stores its safe acknowledgement in
    # the same Mongo operation. A separate receipt/proof-write failure cannot
    # hide an already completed move or membership decision.
    marker_path='editor_command_proofs.'+claim['_id']
    for collection in (bj.COLLECTION,hm.COLLECTION):
        row=await db[collection].find_one({marker_path+'.actor_id':user['id']})
        if row:return {'state':'completed','result':row['editor_command_proofs'][claim['_id']]['result']}
    if claim['adapter']=='care_editor_barn_create':
        # Creation changes actor scope before its final membership mirror. Only
        # this exact creation intent plus every required persisted final state
        # proves success; partial phases stay held, without replaying mutations.
        actor=await db.users.find_one({'id':user['id'],'barn_creation_intent.command_id':claim['_id']})
        intent=(actor or {}).get('barn_creation_intent') or {};barn_id=intent.get('barn_id')
        if not barn_id or actor.get('barn_id')!=barn_id or actor.get('workspace')!='barn' or actor.get('role')!='barn_manager':return None
        barn=await db.barns.find_one({'id':barn_id,'created_by':user['id'],'source':'self_serve_signup'})
        membership=await db.account_memberships.find_one({'user_id':user['id'],'barn_id':barn_id,'role':'barn_manager','membership_status':'active','source':'users_mirror'})
        pending=await db[bj.COLLECTION].count_documents({'user_id':user['id'],'status':'pending'})
        if barn and membership and not pending:return {'state':'completed','result':{'id':barn_id,'role':'barn_manager','status':'created'}}
    return None
