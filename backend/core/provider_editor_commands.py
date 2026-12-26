"""Provider authoring with immutable effect identity and held unknown sends."""
from contextvars import ContextVar
from fastapi import Depends,HTTPException,Response
from pydantic import BaseModel,ConfigDict,Field
from core import recovery_provider_editors as recovery
from core.editor_commands import register_editor_command,version
from core.provider_access import require_provider_horse_access
from core.input_recovery import now
from core.recovery_attachments import manifest,decrypt,COLLECTION
import json
active_command=ContextVar('provider_editor_command',default=None)
COLLECTIONS={'provider_client_editor':'provider_client_requests','provider_reminder_editor':'provider_care_schedules','provider_message_editor':'messages','provider_document_editor':'provider_documents'}
def command_id(user,adapter,request_id):
    # C (lead, 15 Nov 2026, option a): the id of the record a provider editor command writes carries the provider's
    # resolved barn, as the receipt key does (core/editor_commands.identity) and as core/notification_editor_commands
    # does. Without it, the same request id sent under a second resolved barn claimed a new receipt but reached the
    # first command's row. Every id below comes from here; rows written before keep their old ids and are not
    # rewritten (find_command_row still finds them for a receipt left pending across the change).
    from core.tenancy import resolve_barn_id
    return version([user['id'],resolve_barn_id(user),adapter,request_id])
def _pre_barn_id(user,adapter,request_id):
    # The id rows were written under before command_id carried the barn. Read only, by find_command_row.
    return version([user['id'],adapter,request_id])
async def find_command_row(db,collection,user,adapter,action,receipt,extra):
    """The row a pending receipt's command wrote: under command_id, or, for a command claimed before ids carried the
    barn, under the old id. The old id has no barn, so it is used only when every other receipt for this provider,
    editor, action and request id (under another barn) is known not to have written it: rejected, or with its own row
    under its own command_id. Otherwise (the same request id sent under two barns before the change, or one still in
    flight) the receipt stays held rather than completing as another barn's record. Receipts are never deleted, so the
    receipt that wrote an old-id row is always among them."""
    row=await db[collection].find_one({'id':command_id(user,adapter,receipt['request_id']),**extra})
    if row:return row
    row=await db[collection].find_one({'id':_pre_barn_id(user,adapter,receipt['request_id']),**extra})
    if not row:return None
    from core.editor_commands import COLLECTION as RECEIPTS
    others=await db[RECEIPTS].find({'actor_id':user['id'],'adapter':adapter,'action':action,'request_id':receipt['request_id'],
                                    'barn_id':{'$ne':receipt.get('barn_id')}},{'_id':0,'barn_id':1,'state':1}).to_list(51)
    if len(others)>50:return None   # too many to check: held
    for other in others:
        if not other.get('barn_id'):return None   # a barn-less receipt: never cleared by another barn's row
        if other.get('state') in ('rejected','withdrawn'):continue   # refused before any write, or never arrived
        # Its own id is computed only by that receipt, so a row under it, whatever its state, is that receipt's write.
        own=command_id({'id':user['id'],'barn_id':other.get('barn_id')},adapter,receipt['request_id'])
        if not await db[collection].find_one({'id':own},{'_id':1}):return None   # it may have written the old row
    return row
def stamp(row):
    command=active_command.get()
    if command:row.update({'_id':command['id'],'id':command['id'],'recovery_request_id':command['request_id']})
    return row
async def source_records(db,user,adapter):
    query={'provider_user_id':user['id']}
    if adapter=='provider_message_editor':query['provider_message']=True
    rows=await db[COLLECTIONS[adapter]].find(query,{'_id':0}).sort('id',1).to_list(10001)
    if len(rows)>10000:raise HTTPException(409,'Provider source inventory requires review before editing')
    if adapter=='provider_client_editor':
        # P2: the review list and the source version are built from what the provider may read of each request, so
        # neither changes when an address signs up, nor shows an account, a name or a delivery result.
        from core import provider_client_requests as clients
        rows=[clients.provider_view(row) for row in rows]
    return rows
async def source(db,user,adapter):return version(await source_records(db,user,adapter))
async def verify_source(db,user,adapter,base):
    if await source(db,user,adapter)!=base:raise HTTPException(409,'Provider records changed. Refresh the current source before submitting.')

def source_route(router,db,get_current_user,adapter):
    async def endpoint(subject_id:str,response:Response,review:bool=False,user=Depends(get_current_user)):
        await recovery.authorize(db,user,{'adapter':adapter,'subject_id':subject_id,'source_version':'everyday-editor:v1'})
        rows=await source_records(db,user,adapter);result={'source_version':version(rows)}
        response.headers['Cache-Control']='no-store'
        if review:
            fields={
                'provider_client_editor':{'id','owner_email','status','created_at','expires_at'},
                'provider_reminder_editor':{'id','horse_id','kind','interval_days','last_service_date','next_due_date','active'},
                'provider_message_editor':{'id','horse_id','to_user_id','subject','created_at'},
                'provider_document_editor':{'id','horse_id','kind','title','status','created_at'},
            }[adapter]
            visible=[]
            for row in rows:
                if row.get('horse_id'):
                    try:await require_provider_horse_access(db,user,row['horse_id'])
                    except HTTPException as error:
                        if error.status_code in {403,404}:continue
                        raise
                visible.append({'label':row.get('id','current record'),'values':{k:row[k] for k in fields if k in row}})
            result['review']=visible or [{'label':'current records','values':{'available_records':0}}]
        return result
    router.add_api_route('/editor-sources/'+adapter,endpoint,methods=['GET'])

def register_create(router,db,get_current_user,adapter,model,callback):
    source_route(router,db,get_current_user,adapter)
    async def preflight(body,user,context,base):
        await verify_source(db,user,adapter,base)
        await recovery.validate_references(db,user,{'form':body.model_dump()},adapter)
        if adapter=='provider_client_editor':
            from core import provider_client_requests as clients
            email=await clients.check_can_send(db,user,body.email)   # P2: the same refusals for every address
            # R1: an ordinary refusal by the shared mail limit comes back here, before a receipt is claimed. Read only;
            # create_request's spend still decides.
            from core import outbound_invites
            await outbound_invites.check(db,actor=user,barn_id=None,address=email,kind='provider_client_request')
        elif adapter=='provider_reminder_editor':
            from core import provider_care_reminders as care
            if body.last_service_date and not care.parse_day(body.last_service_date):raise HTTPException(422,'last_service_date must be YYYY-MM-DD')
            if await db[care.COLLECTION].find_one({'provider_user_id':user['id'],'horse_id':body.horse_id,'kind':body.kind,'active':True}):raise HTTPException(409,'An active schedule already exists for this horse and care type.')
    async def execute(body,request,user,context,base,request_id):
        from core import outbound_invites
        def not_applied(detail):
            # Nothing was saved: the receipt reads as refused with these fixed words, never held (provider_client_editor
            # is in core/editor_commands RELEASED_WORKSPACE_ADAPTERS; provider_reminder_editor is not).
            from core.editor_commands import ModuleActionNotApplied
            from core.tenancy import resolve_barn_id
            return ModuleActionNotApplied({'actor_id':user['id'],'barn_id':resolve_barn_id(user),'request_id':request_id,
                'action':'create','subject_id':context['subject_id'],'target_id':None,'effect':'not_recorded'},detail)
        from core import provider_client_requests as clients
        try:
            await preflight(body,user,context,base)
        except HTTPException as refusal:
            # A client request's preflight only reads and refuses with fixed words that name no one (a pending duplicate,
            # the provider's own address, a changed source, or R1's mail limit, LimitReached being a 429 spent after the
            # framework's own preflight), so a refusal on this re-run saved nothing, as
            # routes/invites.register_invite_action releases its own. Another adapter's refusal stays as it was.
            if adapter=='provider_client_editor' and 400<=refusal.status_code<500:raise not_applied(refusal.detail) from refusal
            raise
        token=active_command.set({'id':command_id(user,adapter,request_id),'request_id':request_id})
        try:
            result=await callback(body,request,user)
            return {'id':result['id'],'status':result.get('status','saved')}   # P2: no mail result for a client request
        except outbound_invites.LimitReached as refusal:
            # R1: create_request's spend refused, before the address is looked up or the request written. Only a client
            # request spends; no other adapter here can raise it.
            raise not_applied(refusal.detail) from refusal
        except clients.RefusedBeforeWrite as refusal:
            # create_request's own checks refused (its plan, the provider's own address, a pending duplicate) after the
            # re-run passed: before the spend and any write, with words about the provider's own account or rows.
            raise not_applied(refusal.detail) from refusal
        except clients.RequestNotWritten as refusal:
            # The insert met a duplicate key: this request wrote nothing, and the row holding the id is not this
            # request, so the receipt must not reconcile to it as this one's. (Since command_id carries the barn, a
            # replay under another barn no longer reaches this; it stays as the guard.)
            raise not_applied(clients.NOT_WRITTEN_MESSAGE) from refusal
        finally:active_command.reset(token)
    async def reconcile(user,context,receipt):
        row=await find_command_row(db,COLLECTIONS[adapter],user,adapter,'create',receipt,{'provider_user_id':user['id']})
        if not row:return None
        if adapter=='provider_client_editor':
            # A backstop: command_id carries the resolved barn, as the receipt key does, so a receipt from another barn
            # computes another id; a row from another barn must still never complete this receipt.
            from core.tenancy import PRIMARY_BARN_ID
            if (row.get('provider_barn_id') or PRIMARY_BARN_ID)!=receipt.get('barn_id'):return None
        await recovery.validate_references(db,user,{'form':row},adapter)
        return {'state':'completed','result':{'id':row['id'],'status':row.get('status','saved')}}
    register_editor_command(router,db=db,get_current_user=get_current_user,adapter=adapter,action='create',model=model,authorize=recovery.authorize,preflight=preflight,execute=execute,reconcile=reconcile)

def register_messages(router,db,get_current_user,model):
    from core import provider_messaging as pm
    adapter='provider_message_editor';source_route(router,db,get_current_user,adapter)
    async def preflight(body,user,context,base):
        await verify_source(db,user,adapter,base);await recovery.validate_references(db,user,{'form':body.model_dump()},adapter)
        if not body.subject.strip() or not body.body.strip():raise HTTPException(422,'Subject and message are required')
        if body.shared_listing_id is not None:
            # FF-27 D5 (switched): a hidden or unknown listing is refused before the command is claimed, so nothing is
            # stored; compose_message checks again as it stores.
            from core import directory_shares
            shared={directory_shares.FIELD:body.shared_listing_id}
            directory_shares.take(shared);await directory_shares.require_shown(db,shared)
    async def send(body,request,user,context,base,request_id):
        await preflight(body,user,context,base)
        result=await pm.send_provider_message(db,user,**body.model_dump(),request=request,new_id=lambda:command_id(user,adapter,request_id))
        from core import audit
        await audit.record(action='provider.message.sent',user=user,request=request,barn_id=result.get('barn_id'),resource_type='message',resource_id=result['id'],metadata={'horse_id':body.horse_id,'to_user_id':body.to_user_id,'capability':pm.CAPABILITY},_db=db)
        return {'id':result['id'],'status':'in_app_saved'}
    async def reconcile(user,context,receipt):
        row=await find_command_row(db,'messages',user,adapter,'send',receipt,{'from_user_id':user['id'],'provider_message':True})
        if not row:return None
        await recovery.validate_references(db,user,{'form':row},adapter)
        return {'state':'completed','result':{'id':row['id'],'status':'in_app_saved'}}
    register_editor_command(router,db=db,get_current_user=get_current_user,adapter=adapter,action='send',model=model,authorize=recovery.authorize,preflight=preflight,execute=send,reconcile=reconcile)

class Attachment(BaseModel):
    model_config=ConfigDict(extra='forbid')
    horse_id:str
    kind:str
    title:str=''
    private_draft_id:str
    private_attachment_id:str

def register_documents(router,db,get_current_user):
    from core import provider_documents as docs
    adapter='provider_document_editor';source_route(router,db,get_current_user,adapter)
    async def checked(body,user,context,base):
        await verify_source(db,user,adapter,base)
        horse=await require_provider_horse_access(db,user,body.horse_id)
        draft,key,item=await manifest(db,user,body.private_draft_id,body.private_attachment_id)
        if draft['adapter']!=adapter or draft.get('subject_id')!='provider-dashboard' or item['state']!='ready':raise HTTPException(409,'Preserve the complete file in this provider editor first')
        metadata=json.loads(decrypt(key,draft['draft_id'],item['attachment_id'],'manifest',item['manifest']))
        docs.validate_upload('document',metadata['type'],metadata['size'])
        if body.kind not in docs.DOCUMENT_KINDS:raise HTTPException(422,'Unsupported provider document kind')
        return horse,draft,item,metadata
    async def preflight(body,user,context,base):await checked(body,user,context,base)
    async def attach(body,request,user,context,base,request_id):
        from core.editor_commands import ModuleActionNotApplied
        from core.tenancy import resolve_barn_id
        def not_applied(detail):
            # Nothing was saved: the receipt reads as refused, with these words (provider_document_editor is in
            # core/editor_commands RELEASED_WORKSPACE_ADAPTERS), so the dashboard releases the attempt.
            return ModuleActionNotApplied({'actor_id':user['id'],'barn_id':resolve_barn_id(user),'request_id':request_id,
                'action':'attach','subject_id':context.get('subject_id'),'target_id':None,'effect':'not_recorded'},detail)
        try:
            horse,draft,item,meta=await checked(body,user,context,base)
        except HTTPException as refusal:
            # The check writes nothing but a refused capability's own audit row, and this re-run of it comes after the
            # receipt is claimed: a 4xx here (the file discarded since the preflight, the grant gone, the source
            # changed) saved nothing. A 5xx (a store or a key unavailable) is answered as it is and stays held, as
            # register_create's does.
            if 400<=refusal.status_code<500:raise not_applied(refusal.detail) from refusal
            raise
        identity=command_id(user,adapter,request_id)
        # The file can be discarded between the check above and this write, which matches only a ready file. A write
        # that matched nothing is refused in the check's own words before the document or its audit row is written,
        # recorded as saving nothing as above. A repeat of the request never reaches here: its receipt answers it.
        claimed=await db[COLLECTION].update_one({'_id':item['_id'],'state':'ready'},{'$addToSet':{'dependencies':{'kind':'provider_document','target_id':identity,'state':'accepted','policy':'official_record_controls'}},'$set':{'dependency_inventory':'official_reference'}})
        if claimed.matched_count!=1:raise not_applied('Preserve the complete file in this provider editor first')
        row={'_id':identity,'id':identity,'barn_id':horse['barn_id'],'horse_id':horse['id'],'horse_name':horse.get('name'),'provider_user_id':user['id'],'provider_name':user.get('full_name'),'kind':body.kind,'title':body.title.strip()[:160] or meta['name'],'filename':meta['name'],'mime_type':meta['type'],'byte_size':meta['size'],'sha256':meta['sha256'],'storage_provider':'protected_recovery','private_draft_id':draft['draft_id'],'private_attachment_id':item['attachment_id'],'status':'uploaded','created_at':now(),'uploaded_at':now()}
        await db.provider_documents.update_one({'_id':identity},{'$setOnInsert':row},upsert=True)
        from core import audit
        await audit.record(action='provider.document.uploaded',user=user,request=request,barn_id=horse['barn_id'],resource_type='provider_document',resource_id=identity,metadata={'horse_id':body.horse_id,'kind':body.kind,'sha256_present':True},_db=db)
        return {'id':identity,'status':'uploaded'}
    async def reconcile(user,context,receipt):
        row=await find_command_row(db,'provider_documents',user,adapter,'attach',receipt,{'provider_user_id':user['id'],'status':'uploaded'})
        if not row:return None
        await require_provider_horse_access(db,user,row['horse_id'])
        return {'state':'completed','result':{'id':row['id'],'status':'uploaded'}}
    register_editor_command(router,db=db,get_current_user=get_current_user,adapter=adapter,action='attach',model=Attachment,authorize=recovery.authorize,preflight=preflight,execute=attach,reconcile=reconcile)
