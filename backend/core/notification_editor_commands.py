"""Preference and clock CAS commands; explicit SMS proof is never replayed."""
from fastapi import Depends,HTTPException,Response
from pydantic import BaseModel,ConfigDict,Field
from core import recovery_notifications as recovery
from core.editor_commands import register_editor_command,version
from core.onboarding_commands import cas_fields
from core.tenancy import resolve_barn_id
from datetime import datetime,timezone
class Clock(BaseModel):
    model_config=ConfigDict(extra='forbid')
    timezone:str
    quiet_hours_enabled:bool
    quiet_hours_start:str
    quiet_hours_end:str
class Proof(BaseModel):
    model_config=ConfigDict(extra='forbid')
    phone_number:str=Field(min_length=5,max_length=40)
    fresh_confirmed:bool

async def source(db,user,adapter):
    collection,key=('barns',{'id':resolve_barn_id(user)}) if adapter=='notification_barn_clock' else ('notification_preferences',{'user_id':user['id']})
    row=await db[collection].find_one(key,{'_id':0})
    fields=recovery.FORM_FIELDS[adapter]
    return collection,key,({field:row[field] for field in fields if field in row} if row else None)

def register(router,db,get_current_user,prefs_model,sms_callback,sms_model,get_prefs):
    for adapter in ('notification_preferences','notification_barn_clock','notification_sms_proof'):
        def make_source(adapter):
            async def endpoint(subject_id:str,response:Response,review:bool=False,user=Depends(get_current_user)):
                context={'adapter':adapter,'subject_id':subject_id,'source_version':'everyday-editor:v1'};await recovery.authorize(db,user,context)
                response.headers['Cache-Control']='no-store'
                if adapter=='notification_sms_proof':
                    result={'source_version':'new'}
                    if review:result['review']=[{'label':'current send requirements','values':{'fresh_confirmation_required':True}}]
                    return result
                _,_,current=await source(db,user,adapter)
                result={'source_version':version(current)}
                if review:result['review']=[{'label':'current settings','values':current or {}}]
                return result
            return endpoint
        router.add_api_route('/editor-sources/'+adapter,make_source(adapter),methods=['GET'])
    for adapter,model in (('notification_preferences',prefs_model),('notification_barn_clock',Clock)):
        def handlers(adapter):
            async def preflight(body,user,context,base):
                if version((await source(db,user,adapter))[2])!=base:raise HTTPException(409,'The settings changed. Review the current settings before saving.')
                if adapter=='notification_barn_clock':
                    from core.barn_clock import valid_hhmm,valid_timezone
                    if not valid_timezone(body.timezone) or not valid_hhmm(body.quiet_hours_start) or not valid_hhmm(body.quiet_hours_end) or (body.quiet_hours_enabled and body.quiet_hours_start==body.quiet_hours_end):raise HTTPException(422,'Choose a valid time zone and quiet-hour interval.')
            async def execute(body,request,user,context,base,request_id):
                await preflight(body,user,context,base)
                collection,key,current=await source(db,user,adapter)
                fields={k:v for k,v in body.model_dump().items() if k in recovery.FORM_FIELDS[adapter]}
                if adapter=='notification_preferences' and 'inbox_rules' in fields:
                    # #1700 8033271430: rules sent without the incident switch keep it as stored. The write below is
                    # made only while the row is still the one read here, so this never undoes another save.
                    from core.incident_owner_notices import keeps_switch
                    fields['inbox_rules']=keeps_switch(fields['inbox_rules'],(current or {}).get('inbox_rules'))
                identity_field='id' if adapter=='notification_barn_clock' else 'user_id'
                # Existing rows can contain subscription/SMS data. Only this
                # editor's fields participate in CAS and are written.
                marker={'request_id':request_id,'actor_id':user['id'],'source_version':version(fields)}
                marker_name=adapter+'_command'
                await db[collection].create_index([(identity_field,1)],unique=True)
                if current is None:
                    from pymongo.errors import DuplicateKeyError
                    try:await db[collection].insert_one({**key,**fields,marker_name:marker})
                    except DuplicateKeyError:raise HTTPException(409,'The settings changed while saving.')
                else:
                    # #2302 8128561285: each stored value is matched as a value ($eq), never read as a query.
                    same={field:{'$eq':value} for field,value in current.items() if field not in key}
                    expected={**key,**same,**{field:{'$exists':False} for field in fields if field not in current}}
                    changed=await db[collection].update_one(expected,{'$set':{**fields,marker_name:marker}})
                    if not changed.matched_count:raise HTTPException(409,'The settings changed while saving.')
                await db.notification_editor_effects.update_one({'_id':version([user['id'],resolve_barn_id(user),adapter,request_id])},{'$setOnInsert':{'actor_id':user['id'],'adapter':adapter,'request_id':request_id,'source_version':version(fields),'status':'saved'}},upsert=True)
                return {'ok':True,'status':'saved','source_version':version(fields)}
            async def reconcile(user,context,receipt):
                row=await db.notification_editor_effects.find_one({'_id':version([user['id'],resolve_barn_id(user),adapter,receipt['request_id']])})
                if not row:
                    collection,key,_=await source(db,user,adapter)
                    saved=await db[collection].find_one({**key,adapter+'_command.request_id':receipt['request_id'],adapter+'_command.actor_id':user['id']})
                    row=(saved or {}).get(adapter+'_command')
                return {'state':'completed','result':{'ok':True,'status':'saved','source_version':row['source_version']}} if row else None
            return preflight,execute,reconcile
        preflight,execute,reconcile=handlers(adapter)
        register_editor_command(router,db=db,get_current_user=get_current_user,adapter=adapter,action='save',model=model,authorize=recovery.authorize,preflight=preflight,execute=execute,reconcile=reconcile,data_fields=recovery.FORM_FIELDS[adapter])
    async def proof_preflight(body,user,context,base):
        import notifications
        if not body.fresh_confirmed:raise HTTPException(422,'Confirm this send now. A restored input never confirms a text.')
        notifications._normalize_phone(body.phone_number)
        if not notifications._sms_send_enabled() or not notifications._is_sms_configured():raise HTTPException(409,'Twilio SMS sending is not enabled/configured')
    async def proof(body,request,user,context,base,request_id):
        return await sms_callback(sms_model(phone_number=body.phone_number),user=user)
    register_editor_command(router,db=db,get_current_user=get_current_user,adapter='notification_sms_proof',action='send',model=Proof,authorize=recovery.authorize,preflight=proof_preflight,execute=proof,project_result=lambda result:{key:result[key] for key in ('status','message_sid_hash','phone_hash','body_hash') if key in result},
                            withdrawable=False)   # a platform admin's send: none of their write routes is added to (core/admin_editor_commands.py)
