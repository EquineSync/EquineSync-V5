"""Explicit administration commands; exact target CAS and original policy gates."""
from contextvars import ContextVar
import inspect,json
from copy import deepcopy
from typing import get_type_hints
from fastapi import Depends,HTTPException,Request,Response
from core import admin_action_claims as claims
from core import audit, platform_authority
from core.declared_routes import declared_route,endpoint_parameters
from core import recovery_admin_editors as recovery
from types import MappingProxyType
from core.editor_commands import AUDIT_RECEIPT_FIELDS,register_editor_command,version,identity
from core.editor_commands import COLLECTION as EDITOR_RECEIPTS
from core.editor_commands import CommandEvidenceUnavailable,CommandNotApplied,_not_applied_editor_binding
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
# R-487-D07: every admin alias and the canonical action it names (ACK item 2).
ALIAS_MAP={('admin_facility_editor','edit'):('admin.facility.updated','facility'),
    ('admin_facility_status_editor','disable'):('admin.facility.disabled','facility'),
    ('admin_facility_status_editor','reenable'):('admin.facility.reenabled','facility'),
    ('admin_support_editor','status'):('admin.portal.support.status_change','support_ticket'),
    ('admin_support_editor','assign'):('admin.portal.support.assign','support_ticket'),
    ('admin_support_editor','notes'):('admin.portal.support.add_note','support_ticket'),
    **{('admin_user_action_editor',a):('admin.user.'+a.replace('-','_'),'user') for a in ('approve','reject','request-info','suspend','reactivate')}}
class GuardedDB:
    def __init__(self,db):self.raw=db
    def __getitem__(self,key):return GuardedCollection(self.raw[key],key)
    def __getattr__(self,key):return self[key]

async def admit(db,user,adapter,action,context,base,request_id):
    """D07-ACK-02: the acknowledged stored receipt row, admitted before any call
    into the canonical handler. Missing, unread, not pending, malformed or
    mismatched: a held answer, and nothing canonical runs."""
    key=identity(user,adapter,action,request_id)
    try:
        stored=await db[EDITOR_RECEIPTS].find_one({'_id':key['_id']})
        if not stored or stored.get('state')!='pending':raise CommandEvidenceUnavailable('receipt not pending')
        editor=_not_applied_editor_binding(stored)
        if any(stored.get(k)!=key[k] for k in ('actor_id','barn_id','adapter','action','request_id')):raise CommandEvidenceUnavailable('identity')
        if stored.get('context')!=context or stored.get('base_version')!=base:raise CommandEvidenceUnavailable('input')
        # R-487-D07-04: the admitted receipt owns its id as an action key before any
        # further awaited alias work (a unique insert; a direct owner does not block the
        # alias, whose claims live in their own namespace).
        await claims.reserve_key(db,user['id'],key['_id'],claims.ALIAS_PROTOCOL)
    except Exception as error:
        raise HTTPException(409,{'code':'editor_receipt_pending','reason':'receipt_binding_unconfirmed',
            'message':'This action could not be matched to its saved request. Nothing was changed; check the record before trying again.'}) from error
    frozen={**{k:editor[k] for k in claims._EDITOR_FIELDS if k!='context'},'context':MappingProxyType(dict(editor['context']))}
    return key['_id'],MappingProxyType(frozen)
_HEX=frozenset('0123456789abcdef')
_ASSOCIATION_KEYS=(*claims._EDITOR_FIELDS,'claim_id','action_id','canonical_action','resource_type','resource_id','canonical_fingerprint','proof_key')
def _hash64(v):return type(v) is str and len(v)==64 and set(v)<=_HEX
def _text(v,maximum):return type(v) is str and 0<len(v)<=maximum and bool(v.strip())
def _canonical_ok(c,mapped):
    """R-487-D07-02: the candidate's own canonical fields, by schema (types,
    bounds, hashes, nullability) and by their exact source relationships."""
    return (_hash64(c.get('_id')) and _hash64(c.get('fingerprint')) and _hash64(c.get('proof_key'))
            and _text(c.get('action_id'),256) and _text(c.get('action'),128) and _text(c.get('resource_type'),128)
            and (c.get('resource_id') is None or _text(c.get('resource_id'),256))
            and (c.get('action'),c.get('resource_type'))==mapped)
def _association_ok(a,editor,c):
    """R-487-D07-02: a present association, validated as the closed schema
    (exact sixteen keys in order, each field typed and bounded) and against its
    exact sources (the validated editor half of the stored receipt; the
    candidate's already validated canonical fields)."""
    if type(a) is not dict or tuple(a)!=_ASSOCIATION_KEYS:return False
    if {k:a[k] for k in claims._EDITOR_FIELDS}!=editor or list(a['context'])!=list(editor['context']):return False
    return (_hash64(a['claim_id']) and a['claim_id']==c['_id'] and _text(a['action_id'],256) and a['action_id']==c['action_id']
            and _text(a['canonical_action'],128) and a['canonical_action']==c['action']
            and _text(a['resource_type'],128) and a['resource_type']==c['resource_type']
            and (a['resource_id'] is None or _text(a['resource_id'],256)) and a['resource_id']==c['resource_id']
            and _hash64(a['canonical_fingerprint']) and a['canonical_fingerprint']==c['fingerprint']
            and _hash64(a['proof_key']) and a['proof_key']==c['proof_key']==editor['receipt_id'])
async def confirmed_not_applied(db_,user,receipt_row):
    """D07: read-only. None only when the authoritative lookup found no matching
    seal; any failure, ambiguity, unrecognised state, inconsistent identity,
    wrong mapping or malformed present association raises (held)."""
    try:
        editor=_not_applied_editor_binding(receipt_row)
        mapped=ALIAS_MAP.get((receipt_row['adapter'],receipt_row['action']))
        if mapped is None:raise CommandEvidenceUnavailable('unmapped alias')
        rows=await claims._store(db_).find({'proof_key':receipt_row['_id']}).to_list(2)
    except CommandEvidenceUnavailable:raise
    except Exception as error:raise CommandEvidenceUnavailable('claim read failed') from error
    if not rows:return None
    if len(rows)!=1:raise CommandEvidenceUnavailable('ambiguous claims')
    c=rows[0]
    try:
        actor=c.get('actor') or {}
        ok=(c.get('state') in claims.STATES and type(c.get('_id')) is str and len(c['_id'])==64
            and c['_id']==claims.claim_identity(actor.get('id'),c.get('action'),c.get('resource_type'),c.get('resource_id'),c.get('proof_key'),alias=True)
            and c.get('proof_key')==receipt_row['_id'] and type(c.get('action_id')) is str and 0<len(c['action_id'].strip())<=256
            and (c.get('action'),c.get('resource_type'))==mapped and actor.get('id')==receipt_row['actor_id']
            and _canonical_ok(c,mapped))
    except Exception as error:raise CommandEvidenceUnavailable('claim unreadable') from error
    if not ok:raise CommandEvidenceUnavailable('claim identity')
    if 'association' in c:
        expected=claims.association(editor,c)
        if (not _association_ok(c['association'],editor,c) or c['association']!=expected
                or list(c['association'])!=list(expected)):raise CommandEvidenceUnavailable('association')
    if c['state']!=claims.SEALED:return None
    if ('association' not in c or c.get('reason')!=claims.NOT_APPLIED_REASON
            or any(f not in c or c[f] is not None for f in ('effect_started_at','lease','lease_until'))
            or type(c.get('sealed_at')) is not str or not 0<len(c['sealed_at'])<=64):
        raise CommandEvidenceUnavailable('seal')
    return claims.witness_of(c)

def _specs():
    # (adapter, action, method, path, target parameter, editable fields). Every
    # route is declared directly on the admin portal router that install() receives.
    specs=[]
    for action,method,suffix,fields in [('edit','PATCH','',recovery.FORM_FIELDS['admin_facility_editor']),('disable','POST','/disable',{'reason_category','reason_details'}),('reenable','POST','/reenable',set())]:
        specs.append(('admin_facility_editor' if action=='edit' else 'admin_facility_status_editor',action,method,'/admin/portal/facilities/{barn_id}'+suffix,'barn_id',fields))
    for action,fields in [('status',{'status'}),('assign',{'assignee_user_id'}),('notes',{'body'})]:specs.append(('admin_support_editor',action,'POST','/admin/portal/support/{ticket_ref}/'+action,'ticket_ref',fields))
    for action,fields in [('approve',{'barn_id'}),('reject',{'review_note'}),('request-info',{'review_note'}),('suspend',set()),('reactivate',set())]:specs.append(('admin_user_action_editor',action,'POST','/admin/portal/users/{user_id}/'+action,'user_id',fields))
    return specs
SPECS=_specs()

def command_roles(adapter,action):
    """The roles a command's own gate checks (FF-42-R001 H2, rule 8): for a command row the switch decides, its row's,
    which records the canonical handler's roles (F-PM-2); with the switch off, or for any other command, the adapter's.

    It is asked in the command's preflight, the first check only a new command runs, before its claim is written. A
    request id the actor already used is answered from its stored receipt before preflight, as the receipt read is,
    with the adapter's roles: a replay runs nothing again."""
    key='POST /api/editor-commands/'+adapter+'/'+action
    if key not in platform_authority.ENFORCED:return None
    return platform_authority.roles(key,sorted(recovery.ADAPTER_ROLES[adapter]))

def install(router,db,get_current_user):
    sources=set()
    for adapter,action,method,path,target_param,fields in SPECS:
        # Fails closed: a missing or duplicated declaration raises at startup.
        route=declared_route(router,path,method)
        # No hidden parameter dependency may be bypassed by this explicit binding.
        if any(name!='user' for name in endpoint_parameters(route).dependencies):raise RuntimeError('Administration command requires an explicit dependency binding: '+path)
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
                await recovery.authorize(db,user,context,roles=command_roles(adapter,action))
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
                # D07-ACK-02: admit the stored receipt before anything canonical runs
                key,binding=await admit(db,user,adapter,action,context,base,request_id)
                await preflight(data,user,context,base)
                collection,query,row=await recovery.target(db,context)
                if version(row)!=base:raise HTTPException(409,'The administration record changed before saving.')
                body=json.dumps(data).encode()
                async def receive():return {'type':'http.request','body':body,'more_body':False}
                domain_request=Request(dict(request.scope),receive)
                args={target_param:context['subject_id'],'user':user,'request':domain_request}
                if model:args['body']=model.model_validate(data)
                proof={'id':context['subject_id'],'ok':True}
                token=_guard.set({'collection':collection,'row':row,'proof_key':key,'proof':proof})
                # R-487-01 (P01-E2): the canonical handler runs under this receipt's identity,
                # so the alias and its canonical action name one action and one action id.
                # R-487-D07: the admitted binding rides beside it; both are reset in finally.
                claim_token=claims.alias_key.set(key);binding_token=claims.alias_binding.set(binding)
                try:
                    result=await callback(**args)
                    if result.get("_noop"):
                        await GuardedCollection(db[collection],collection).update_one(query,{"$set":{}})
                except claims.NotAppliedWitness as sealed:
                    # the canonical claim is confirmed sealed: Care's typed no-effect assertion
                    raise CommandNotApplied(sealed.witness) from sealed
                finally:
                    claims.alias_binding.reset(binding_token);claims.alias_key.reset(claim_token);_guard.reset(token)
                # R-420-03: the audit fields of a fail-closed action ride on the acknowledgement
                return {'id':context['subject_id'],'ok':True,**({'note_id':result['note_id']} if result.get('note_id') else {}),**{k:result[k] for k in AUDIT_RECEIPT_FIELDS if k in result}}
            async def reconcile(user,context,receipt):
                # This marker is part of the same atomic target update. Audit
                # remains observational per core.audit; no domain effect is replayed.
                # D07 (strict positive observer): None only when the target was read and
                # carries no proof for this receipt; an unread target or a present but
                # malformed or mismatched proof raises (held), never absence.
                try:_,_,row=await recovery.target(db,context)
                except Exception as error:raise CommandEvidenceUnavailable('target unavailable') from error
                # R-487-D07-03: an absent container is no proof; a present one that is
                # not a mapping (an explicit null included) is malformed evidence.
                if '_editor_command_proofs' not in row:return None
                proofs=row['_editor_command_proofs']
                if not isinstance(proofs,dict):raise CommandEvidenceUnavailable('proofs malformed')
                if receipt['_id'] not in proofs:return None
                proof=proofs[receipt['_id']]
                if (not isinstance(proof,dict) or proof.get('id')!=context['subject_id'] or proof.get('ok') is not True
                        or ('audit_action_id' in proof and (type(proof['audit_action_id']) is not str or not proof['audit_action_id'].strip()))):
                    raise CommandEvidenceUnavailable('proof malformed')
                result={'id':proof['id'],'ok':True}
                # R-420-03 / R-420-D11: the outcome audit is read back, never rewritten. D07: this
                # observer reports domain evidence only, so the identity is carried with its
                # verification unknown; the shared receipt recovery re-reads it by exact id once
                # and only a found outcome row settles it.
                if proof.get('audit_action_id'):
                    result.update({'audit_action_id':proof['audit_action_id'],'audit_outcome_recorded':None})
                return {'state':'completed','result':result}
            register_editor_command(router,db=db,get_current_user=get_current_user,adapter=adapter,action=action,model=dict,authorize=recovery.authorize,execute=execute,preflight=preflight,reconcile=reconcile,data_fields=fields,dependencies=route.dependencies,not_applied=confirmed_not_applied)
        bind(adapter,action,route,target_param,fields)
