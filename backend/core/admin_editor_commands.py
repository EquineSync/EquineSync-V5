"""Explicit administration commands; exact target CAS and original policy gates."""
from contextvars import ContextVar
import inspect,json
from copy import deepcopy
from typing import get_type_hints
from fastapi import Depends,HTTPException,Request,Response
from fastapi.routing import APIRoute
from core import admin_action_claims as claims
from core import audit
from core import recovery_admin_editors as recovery
from core.editor_commands import AUDIT_RECEIPT_FIELDS,register_editor_command,version,identity
from core.editor_commands import COLLECTION as EDITOR_RECEIPTS
_guard=ContextVar('admin_editor_source',default=None)

class GuardedCollection:
    def __init__(self,raw,name):self.raw,self.name=raw,name
    def __getattr__(self,key):return getattr(self.raw,key)
    async def update_one(self,query,update,*args,**kwargs):
        expected=_guard.get()
        if not expected or expected['collection']!=self.name:return await self.raw.update_one(query,update,*args,**kwargs)
        row=expected['row']
        # Match the complete BSON record so a concurrent addition or removal,
        # including a privilege change, cannot evade a partial-field predicate.
        if not await self.raw.find_one({'$and':[query,{'_id':row['_id']}]}):raise HTTPException(409,'The administration target changed.')
        update=deepcopy(update)
        # P01-E (R-420-03): the proof is written in the same atomic update as the
        # effect; stamp it with the audit action running on this task so a later
        # reconciliation can read the outcome row back without replaying anything.
        proof=dict(expected['proof']);action_id=audit.current_action_id.get()
        if action_id:proof['audit_action_id']=action_id
        update.setdefault('$set',{})['_editor_command_proofs.'+expected['proof_key']]=proof
        result=await self.raw.update_one({'$and':[query,{'$expr':{'$eq':['$$ROOT',{'$literal':row}]}}]},update,*args,**kwargs)
        if result.matched_count!=1:raise HTTPException(409,'The administration record changed while this action was saving.')
        expected['row']=await self.raw.find_one({'_id':row['_id']})
        return result
class GuardedDB:
    def __init__(self,db):self.raw=db
    def __getitem__(self,key):return GuardedCollection(self.raw[key],key)
    def __getattr__(self,key):return self[key]

def install(router,db,get_current_user):
    async def _release_refused(refused,context,key):
        """R-487-D07: the canonical action's intent was refused before any effect.
        The editor framework saved this command's receipt as pending first, and a
        pending receipt only completes from a domain proof, which correctly does
        not exist; the admin editor would be held for ever. With the identity-bound
        witnesses (the refusal precedes any effect, and no proof for this receipt is
        on the record) this command's own pending receipt is removed and the answer
        is the framework's pre-claim rejection, which releases the held attempt in
        the editor. Without both witnesses nothing is removed and the receipt stays
        held. No shared editor code changes."""
        if not getattr(refused,'before_effect',False):return
        try:
            _,_,row=await recovery.target(db,context)
            if (row.get('_editor_command_proofs') or {}).get(key):return
            removed=await db[EDITOR_RECEIPTS].delete_one({'_id':key,'state':'pending'})
        except Exception:return
        if getattr(removed,'deleted_count',0)==1:
            raise HTTPException(503,{'code':'editor_command_rejected','cause':'audit_unavailable',
                'message':'The audit store did not confirm this action, so nothing was saved. Try again once audit is healthy.'}) from refused
    specs=[]
    for action,method,suffix,fields in [('edit','PATCH','',recovery.FORM_FIELDS['admin_facility_editor']),('disable','POST','/disable',{'reason_category','reason_details'}),('reenable','POST','/reenable',set())]:
        specs.append(('admin_facility_editor' if action=='edit' else 'admin_facility_status_editor',action,method,'/admin/portal/facilities/{barn_id}'+suffix,'barn_id',fields))
    for action,fields in [('status',{'status'}),('assign',{'assignee_user_id'}),('notes',{'body'})]:specs.append(('admin_support_editor',action,'POST','/admin/portal/support/{ticket_ref}/'+action,'ticket_ref',fields))
    for action,fields in [('approve',{'barn_id'}),('reject',{'review_note'}),('request-info',{'review_note'}),('suspend',set()),('reactivate',set())]:specs.append(('admin_user_action_editor',action,'POST','/admin/portal/users/{user_id}/'+action,'user_id',fields))
    sources=set()
    for adapter,action,method,path,target_param,fields in specs:
        route=next(r for r in router.routes if isinstance(r,APIRoute) and r.path==path and method in r.methods)
        # No hidden parameter dependency may be bypassed by this explicit binding.
        if any(d.name not in {None,'user'} for d in route.dependant.dependencies):raise RuntimeError('Administration command requires an explicit dependency binding: '+path)
        if adapter not in sources:
            def add_source(adapter):
                async def source(subject_id:str,response:Response,review:bool=False,user=Depends(get_current_user)):
                    context={'adapter':adapter,'subject_id':subject_id,'source_version':recovery.SOURCE_VERSION}
                    await recovery.authorize(db,user,context)
                    _,_,row=await recovery.target(db,context);response.headers['Cache-Control']='no-store'
                    result={'source_version':version(row)}
                    if review:
                        allowed = recovery.FORM_FIELDS['admin_facility_editor'] | {'status'} if adapter.startswith('admin_facility_') else {'subject','description','status','assignee_user_id','internal_notes'} if adapter=='admin_support_editor' else {'full_name','email','role','role_status','account_status','barn_id'}
                        values={k:row[k] for k in allowed if k in row}
                        if 'internal_notes' in values:values['internal_notes']=[{k:n[k] for k in ('body','created_at') if k in n} for n in (values['internal_notes'] or [])]
                        result['review']=[{'label':'current record','values':values}]
                    return result
                router.add_api_route('/editor-sources/'+adapter,source,methods=['GET'])
            add_source(adapter);sources.add(adapter)
        def bind(adapter,action,route,target_param,fields):
            callback=route.endpoint; hints=get_type_hints(callback);model=hints.get('body')
            async def preflight(data,user,context,base):
                await recovery.authorize(db,user,context)
                expected_record=({'notes':'note','assign':'assignment','status':'status'}[action] if adapter=='admin_support_editor' else action if adapter in {'admin_user_action_editor','admin_facility_status_editor'} else None)
                if context.get('record_id')!=expected_record:raise HTTPException(422,'This action does not match the administration editor.')
                _,_,row=await recovery.target(db,context)
                if version(row)!=base:raise HTTPException(409,'The administration record changed. Review the current record before acting.')
                if model:model.model_validate(data)
                if adapter=='admin_user_action_editor':
                    from routes.admin_portal.users import _check_user_mutation_allowed
                    current=await db.users.find_one({'id':user['id']})
                    _check_user_mutation_allowed(current,row,action)
                    if action=='approve' and data.get('barn_id') and not await db.barns.find_one({'id':data['barn_id']}):raise HTTPException(404,'Barn not found.')
                elif adapter=='admin_facility_editor':
                    from routes.admin_portal.facilities import _validate_facility_patch
                    _validate_facility_patch(data)
                elif adapter=='admin_facility_status_editor':
                    from routes.admin_portal._helpers import _FACILITY_DISABLE_REASON_CATEGORIES,_FACILITY_DISABLE_DETAILS_MAX_LEN
                    if action=='disable':
                        if not isinstance(data.get('reason_category'),str) or data['reason_category'].strip() not in _FACILITY_DISABLE_REASON_CATEGORIES:raise HTTPException(422,'Choose a valid reason category.')
                        if not isinstance(data.get('reason_details',''),str) or len(data.get('reason_details','').strip())>_FACILITY_DISABLE_DETAILS_MAX_LEN:raise HTTPException(422,'Review the reason details.')
                        if row.get('status','').strip().lower()=='disabled':raise HTTPException(409,'Facility already disabled.')
                    elif row.get('status','').strip().lower()!='disabled':raise HTTPException(409,'Facility is not disabled.')
            async def execute(data,request,user,context,base,request_id):
                await preflight(data,user,context,base)
                collection,query,row=await recovery.target(db,context)
                if version(row)!=base:raise HTTPException(409,'The administration record changed before saving.')
                body=json.dumps(data).encode()
                async def receive():return {'type':'http.request','body':body,'more_body':False}
                domain_request=Request(dict(request.scope),receive)
                args={target_param:context['subject_id'],'user':user,'request':domain_request}
                if model:args['body']=model.model_validate(data)
                key=identity(user,adapter,action,request_id)['_id']
                proof={'id':context['subject_id'],'ok':True}
                token=_guard.set({'collection':collection,'row':row,'proof_key':key,'proof':proof})
                # R-487-01 (P01-E2): the canonical handler runs under this receipt's identity,
                # so the alias and its canonical action name one action and one action id.
                claim_token=claims.alias_key.set(key)
                try:
                    result=await callback(**args)
                    if result.get("_noop"):
                        await GuardedCollection(db[collection],collection).update_one(query,{"$set":{}})
                except audit.AuditUnavailable as refused:
                    claims.alias_key.reset(claim_token);_guard.reset(token);claim_token=token=None
                    await _release_refused(refused,context,key)
                    raise
                finally:
                    if claim_token is not None:claims.alias_key.reset(claim_token)
                    if token is not None:_guard.reset(token)
                # R-420-03: the audit fields of a fail-closed action ride on the acknowledgement
                return {'id':context['subject_id'],'ok':True,**({'note_id':result['note_id']} if result.get('note_id') else {}),**{k:result[k] for k in AUDIT_RECEIPT_FIELDS if k in result}}
            async def reconcile(user,context,receipt):
                # This marker is part of the same atomic target update. Audit
                # remains observational per core.audit; no domain effect is replayed.
                _,_,row=await recovery.target(db,context)
                proof=(row.get('_editor_command_proofs') or {}).get(receipt['_id'])
                if proof and proof.get('id')==context['subject_id']:
                    result={'id':proof['id'],'ok':proof.get('ok',True)}
                    # R-420-03: the outcome audit is read back, never rewritten
                    if proof.get('audit_action_id'):
                        # R-420-D11: only a found outcome row settles the verification. The proof is
                        # saved before the outcome row is written, so an absent row is not a loss:
                        # the receipt keeps the exact identity with its verification unknown.
                        fresh=await audit.outcome_status(proof['audit_action_id'])
                        result.update(fresh if fresh.get('audit_outcome_recorded') is True else {'audit_action_id':proof['audit_action_id'],'audit_outcome_recorded':None})
                    return {'state':'completed','result':result}
            register_editor_command(router,db=db,get_current_user=get_current_user,adapter=adapter,action=action,model=dict,authorize=recovery.authorize,execute=execute,preflight=preflight,reconcile=reconcile,data_fields=fields,dependencies=route.dependencies)
        bind(adapter,action,route,target_param,fields)
