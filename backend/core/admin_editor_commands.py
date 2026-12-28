"""Explicit administration commands; exact target CAS and original policy gates."""
from contextvars import ContextVar
from datetime import datetime,timedelta,timezone
import inspect,json,logging
from copy import deepcopy
from typing import get_type_hints
from fastapi import Depends,HTTPException,Request,Response
from types import MappingProxyType
from core import admin_action_claims as claims
from core import audit, platform_authority
from core.declared_routes import declared_route,endpoint_parameters
from core import recovery_admin_editors as recovery
from core.editor_commands import AUDIT_RECEIPT_FIELDS,register_editor_command,version,identity
from core.editor_commands import COLLECTION as EDITOR_RECEIPTS
from core.editor_commands import (CommandEvidenceUnavailable,CommandNotApplied,FACILITY_EDIT_CHANGED_MESSAGE,
                                  RECORD_CHANGED_CAUSE,_not_applied_editor_binding)
_guard=ContextVar('admin_editor_source',default=None)
logger=logging.getLogger(__name__)

# The guard's two refusals that mean the record changed after it was read at admission.
TARGET_CHANGED='The administration target changed.'
RECORD_CHANGED_WHILE_SAVING='The administration record changed while this action was saving.'
class GuardedCollection:
    def __init__(self,raw,name):self.raw,self.name=raw,name
    def __getattr__(self,key):return getattr(self.raw,key)
    async def update_one(self,query,update,*args,**kwargs):
        expected=_guard.get()
        if not expected or expected['collection']!=self.name:return await self.raw.update_one(query,update,*args,**kwargs)
        row=expected['row']
        # Match the complete BSON record so a concurrent addition or removal,
        # including a privilege change, cannot evade a partial-field predicate.
        # Only this read's failure is a refusal: nothing has been sent yet. A failure of the write below, or of the
        # read after it, says nothing about the record and stays what it is.
        try:found=await self.raw.find_one({'$and':[query,{'_id':row['_id']}]})
        except Exception as error:
            logger.exception('the record could not be read before its write collection=%s',self.name)
            raise HTTPException(503,'The current record could not be read, so nothing was changed.') from error
        if not found:raise HTTPException(409,TARGET_CHANGED)
        update=deepcopy(update)
        # P01-E (R-420-03): the proof is written in the same atomic update as the
        # effect; stamp it with the audit action running on this task so a later
        # reconciliation can read the outcome row back without replaying anything.
        proof=dict(expected['proof']);action_id=audit.current_action_id.get()
        if action_id:proof['audit_action_id']=action_id
        update.setdefault('$set',{})['_editor_command_proofs.'+expected['proof_key']]=proof
        result=await self.raw.update_one({'$and':[query,{'$expr':{'$eq':['$$ROOT',{'$literal':row}]}}]},update,*args,**kwargs)
        if result.matched_count!=1:raise HTTPException(409,RECORD_CHANGED_WHILE_SAVING)
        expected['row']=await self.raw.find_one({'_id':row['_id']})
        return result
class GuardedDB:
    def __init__(self,db):self.raw=db
    def __getitem__(self,key):return GuardedCollection(self.raw[key],key)
    def __getattr__(self,key):return self[key]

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

# R-487-D07: the aliases whose canonical handler runs under core.admin_action_claims, and the
# action and resource type it names there; its resource is the target record's own id. The support
# aliases joined with G4, the facility aliases with G5, and suspend and reactivate with G6. A handler
# that raises claims.NoEffect (suspend and reactivate, on an account already in that state; approve and
# reject on one already decided that way) has its own claim state there, NO_CHANGE, so its claim never
# reads as refused. Approve, reject and request-info joined with FF-42-R002 (2).
ALIAS_MAP={**{('admin_support_editor',alias):('admin.portal.support.'+name,'support_ticket')
              for alias,name in (('status','status_change'),('assign','assign'),('notes','add_note'))},
           ('admin_facility_editor','edit'):('admin.facility.updated','facility'),
           ('admin_facility_status_editor','disable'):('admin.facility.disabled','facility'),
           ('admin_facility_status_editor','reenable'):('admin.facility.reenabled','facility'),
           ('admin_user_action_editor','suspend'):('admin.user.suspend','user'),
           ('admin_user_action_editor','reactivate'):('admin.user.reactivate','user'),
           # FF-42-R002 (2): the three review actions joined the runner (routes/admin_portal/users._review_change).
           ('admin_user_action_editor','approve'):('admin.user.approve','user'),
           ('admin_user_action_editor','reject'):('admin.user.reject','user'),
           ('admin_user_action_editor','request-info'):('admin.user.request_info','user')}


# Stored on each new receipt of a mapped command. Without it, "no claim" proves nothing: the receipt may be
# from before its command ran under the runner, and its write may have run without one.
RUNS_UNDER={'runner':claims.COLLECTION}


class BindingUnconfirmed(HTTPException):
    """The stored receipt could not be read as this command's own. Nothing ran, but nothing is closed on it either."""


def _unmatched(kind):
    return kind(409,{'code':'editor_receipt_pending','reason':'receipt_binding_unconfirmed',
        'message':'This action could not be matched to its saved request. Nothing was changed; check the record before trying again.'})


async def admit(db,user,adapter,action,context,base,request_id):
    """The stored receipt row, read back before the canonical handler is called. Returns its id,
    which is the action's identity, and the frozen editor half of the association. A row that is
    missing, unread, not pending, malformed or another input's is a held answer: nothing runs."""
    key=identity(user,adapter,action,request_id)
    try:
        stored=await db[EDITOR_RECEIPTS].find_one({'_id':key['_id']})
        if not stored or stored.get('state')!='pending':raise CommandEvidenceUnavailable('receipt not pending')
        editor=_not_applied_editor_binding(stored)
        if any(stored.get(k)!=key[k] for k in ('actor_id','barn_id','adapter','action','request_id')):raise CommandEvidenceUnavailable('identity')
        if stored.get('context')!=context or stored.get('base_version')!=base:raise CommandEvidenceUnavailable('input')
    except Exception as error:raise _unmatched(BindingUnconfirmed) from error
    try:
        # R-487-D07-04: the receipt id is this alias's action key from here on; a direct request
        # that sends it is refused. (A direct owner before this does not block the alias, whose
        # claims live in their own namespace.)
        await claims.reserve_key(db,user['id'],key['_id'],claims.ALIAS_PROTOCOL)
    except Exception as error:raise _unmatched(HTTPException) from error
    return key['_id'],MappingProxyType({**{k:editor[k] for k in claims._EDITOR_FIELDS if k!='context'},
                                        'context':MappingProxyType(dict(editor['context']))})


def _hash64(v):return type(v) is str and len(v)==64 and set(v)<=set('0123456789abcdef')
def _text(v,maximum):return type(v) is str and 0<len(v)<=maximum and bool(v.strip())


def _claim_ok(c,mapped,receipt_row):
    """The claim found under this receipt's id is this receipt's: its own fields by type, bound and
    exact source, its id recomputed, its action and type the mapped ones, its actor the receipt's."""
    actor=c.get('actor') or {}
    return (c.get('state') in claims.STATES
            and all(_hash64(c.get(k)) for k in ('_id','fingerprint','proof_key')) and c['proof_key']==receipt_row['_id']
            and _text(c.get('action_id'),256) and (c.get('action'),c.get('resource_type'))==mapped
            and (c.get('resource_id') is None or _text(c['resource_id'],256)) and actor.get('id')==receipt_row['actor_id']
            and c['_id']==claims.claim_identity(actor.get('id'),c['action'],c['resource_type'],c['resource_id'],c['proof_key'],alias=True))


async def _receipt_claim(db_,receipt_row):
    """The one claim stored under this receipt's id, checked to be its own; None when there is none.
    Ambiguous or malformed raises, and so does a failed read."""
    editor=_not_applied_editor_binding(receipt_row)
    mapped=ALIAS_MAP[(receipt_row['adapter'],receipt_row['action'])]
    rows=await claims._store(db_).find({'proof_key':receipt_row['_id']}).to_list(2)
    if not rows:return None
    if len(rows)!=1 or not _claim_ok(rows[0],mapped,receipt_row):raise CommandEvidenceUnavailable('claim identity')
    # Every field of the association is one of the receipt's or the claim's, both checked above.
    # Compared as text, so a reordered field or another type is not the same association.
    if 'association' in rows[0] and json.dumps(rows[0]['association'])!=json.dumps(claims.association(editor,rows[0])):
        raise CommandEvidenceUnavailable('association')
    return rows[0]


async def _no_change(db_,context,receipt_row):
    """G6: a command whose handler found nothing to change answers with the proof its no-op writes. If it stopped
    before that write, its claim (NO_CHANGE: no write started, no lease) is the evidence, and the answer is the one
    the proof would give (its claim is terminal: only that one update writes it). None when its claim is anything else;
    unread, ambiguous or malformed raises (held)."""
    try:c=await _receipt_claim(db_,receipt_row)
    except CommandEvidenceUnavailable:raise
    except Exception as error:raise CommandEvidenceUnavailable('claim unreadable') from error
    if c is None or c['state']!=claims.NO_CHANGE:return None
    return {'state':'completed','result':{'id':context['subject_id'],'ok':True}}


async def confirmed_not_applied(db_,user,receipt_row):
    """D07, read-only: the sealed claim's witness; None only when the claims were read and none
    under this receipt's id is sealed. Anything unread, ambiguous or malformed raises (held)."""
    try:
        c=await _receipt_claim(db_,receipt_row)
        if c is None or c['state']!=claims.SEALED:return None
        # A superseded action's write had started, so its marker stays; every other seal has none.
        clear=('lease','lease_until')+(() if c.get('reason')==claims.SUPERSEDED_REASON else ('effect_started_at',))
        if ('association' not in c or c.get('reason') not in claims.NOT_APPLIED_REASONS or not _text(c.get('sealed_at'),64)
                or any(f not in c or c[f] is not None for f in clear)):
            raise CommandEvidenceUnavailable('seal')
        return claims.witness_of(c)
    except CommandEvidenceUnavailable:raise
    except Exception as error:raise CommandEvidenceUnavailable('claim unreadable') from error

def _past_the_lease(receipt_row):
    try:return datetime.now(timezone.utc)-datetime.fromisoformat(receipt_row['started_at'])>timedelta(seconds=claims.LEASE_SECONDS)
    except (KeyError,TypeError,ValueError):return False


async def close_not_applied(db_,user,receipt_row,*,own=False):
    """Seal the claim of a pending receipt whose action applied nothing and never can (issue 1953; the
    cases are in core.admin_action_claims, "Closing an alias's receipt"). Its answer is not evidence:
    confirmed_not_applied reads the claim again. ``own``: asked by the command itself after its handler
    stopped, so a missing claim needs no wait."""
    store=claims._store(db_)
    claim=await _receipt_claim(db_,receipt_row)
    if claim is None:
        if receipt_row.get('operation')!=RUNS_UNDER or not (own or _past_the_lease(receipt_row)):return
        _,_,target=await recovery.target(db_,receipt_row['context'])
        action,resource_type=ALIAS_MAP[(receipt_row['adapter'],receipt_row['action'])]
        await claims.seal_unrecorded(store,_not_applied_editor_binding(receipt_row),actor_id=receipt_row['actor_id'],
                                     action=action,resource_type=resource_type,resource_id=target['id'])
        claim=await _receipt_claim(db_,receipt_row)  # the original's, if it was stored after all
        if claim is None:return
    await claims.seal_unapplied(store,claim)
    claim=await _receipt_claim(db_,receipt_row)
    # The seal comes first, and is read back: a lost resolution row must not keep the receipt pending.
    if claim and claim['state']==claims.SEALED:await _answer_intent(user,claim)


async def _answer_intent(user,claim):
    """The resolution row of a sealed claim whose intent row has no answer. Where that cannot be read the row is
    written all the same: its id is the action's own, so there is never a second one. An action that stored no
    claim has no intent row."""
    if claim['reason']==claims.UNRECORDED_REASON:return
    if await audit.intent_unanswered(claim['action_id']) is False:return
    await audit.record_resolution(action=claim['action'],action_id=claim['action_id'],user=user,
        resource_type=claim['resource_type'],resource_id=claim['resource_id'],applied=False,
        metadata={'claim_id':claim['_id'],'not_applied':True,'initiated_by':claim['actor'].get('id'),'resolved_by':user.get('id')})


async def _answer_refused_intent(db_,user,witness):
    """The runner sealed a refused intent itself. The refusal may be a lost answer, with the row stored."""
    try:
        claim=await claims._store(db_).find_one({'_id':witness['claim_id']})
        if claim and claim['state']==claims.SEALED:await _answer_intent(user,claim)
    except Exception:logger.exception('answering a refused intent failed claim=%s',witness['claim_id'])


async def check_not_applied(db_,user,receipt_row):
    """close_not_applied as a check of the receipt asks it: a failure is logged, and the receipt stays pending."""
    try:await close_not_applied(db_,user,receipt_row)
    except Exception:logger.exception('closing a receipt failed adapter=%s action=%s',receipt_row.get('adapter'),receipt_row.get('action'))


class FacilityChanged(HTTPException):
    """G5: a facility edit's version check found the facility moved on from the version the drawer holds. Raised
    only for admin_facility_editor; _refusal_cause keys on this type, never on its words."""


def _stale(adapter,general,*,own_words):
    """A version check's 409. The facility edit's is FacilityChanged, with the facility's words only where the answer
    reaches the screen as it is (the framework's first preflight, before any receipt); inside the command its words
    are the general ones, and the receipt's cause gives the facility's. Every other adapter keeps its plain refusal."""
    if adapter!='admin_facility_editor':return HTTPException(409,general)
    return FacilityChanged(409,FACILITY_EDIT_CHANGED_MESSAGE if own_words else general)


def _refusal_cause(adapter,error):
    """G5: RECORD_CHANGED_CAUSE when a facility edit's refusal itself shows the facility changed after it was opened:
    either version check (FacilityChanged), the guard's two 409s and the runner's admin_action_target_changed. Any
    other refusal (a read failure, a missing facility, a stop) has no cause, and keeps the general words."""
    if adapter!='admin_facility_editor' or not isinstance(error,HTTPException) or error.status_code!=409:return None
    if isinstance(error,FacilityChanged):return RECORD_CHANGED_CAUSE
    detail=error.detail
    if detail in (TARGET_CHANGED,RECORD_CHANGED_WHILE_SAVING):return RECORD_CHANGED_CAUSE
    if isinstance(detail,dict) and detail.get('code')=='admin_action_target_changed':return RECORD_CHANGED_CAUSE
    return None


async def _closed_after(db_,user,adapter,action,context,base,request_id):
    """After the command's own handler stopped: the witness when nothing was applied, else None."""
    try:
        stored=await db_[EDITOR_RECEIPTS].find_one({'_id':identity(user,adapter,action,request_id)['_id']})
        if not stored or stored.get('context')!=context or stored.get('base_version')!=base:return None
        await close_not_applied(db_,user,stored,own=True)
        return await confirmed_not_applied(db_,user,stored)
    except Exception:
        logger.exception('closing a refused command failed adapter=%s action=%s',adapter,action)
        return None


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
                        if 'internal_notes' in values:
                            from routes.admin_portal.support import notes_in_order
                            values['internal_notes']=[{k:n[k] for k in ('body','ts') if k in n} for n in notes_in_order(values['internal_notes'])]
                        result['review']=[{'label':'current record','values':values}]
                    return result
                router.add_api_route('/editor-sources/'+adapter,source,methods=['GET'])
            add_source(adapter);sources.add(adapter)
        def bind(adapter,action,route,target_param,fields):
            callback=route.endpoint; hints=get_type_hints(callback);model=hints.get('body')
            async def preflight(data,user,context,base,*,own_words=True):
                # own_words: the framework's run, whose refusal reaches the screen as it is. perform() runs the
                # checks again after the receipt is stored, where an unclosed refusal must not say "not saved".
                await recovery.authorize(db,user,context,roles=command_roles(adapter,action))
                expected_record=({'notes':'note','assign':'assignment','status':'status'}[action] if adapter=='admin_support_editor' else action if adapter in {'admin_user_action_editor','admin_facility_status_editor'} else None)
                if context.get('record_id')!=expected_record:raise HTTPException(422,'This action does not match the administration editor.')
                _,_,row=await recovery.target(db,context)
                if version(row)!=base:raise _stale(adapter,'The administration record changed. Review the current record before acting.',own_words=own_words)
                if model:model.model_validate(data)
                if adapter=='admin_user_action_editor':
                    from routes.admin_portal.users import _check_user_mutation_allowed
                    current=await db.users.find_one({'id':user['id']})
                    _check_user_mutation_allowed(current,row,action)
                    if action=='approve' and data.get('barn_id') and not await db.barns.find_one({'id':data['barn_id']}):raise HTTPException(404,'Barn not found.')
                elif adapter=='admin_support_editor':
                    from routes.admin_portal.support import check_support_change
                    await check_support_change(db,action,data)
                elif adapter=='admin_facility_editor':
                    from routes.admin_portal.facilities import _validate_facility_patch
                    _validate_facility_patch(data)
                elif adapter=='admin_facility_status_editor':
                    from routes.admin_portal._helpers import _FACILITY_DISABLE_REASON_CATEGORIES,_FACILITY_DISABLE_DETAILS_MAX_LEN
                    if action=='disable':
                        if not isinstance(data.get('reason_category'),str) or data['reason_category'].strip() not in _FACILITY_DISABLE_REASON_CATEGORIES:raise HTTPException(422,'Choose a valid reason category.')
                        if not isinstance(data.get('reason_details',''),str) or len(data.get('reason_details','').strip())>_FACILITY_DISABLE_DETAILS_MAX_LEN:raise HTTPException(422,'Review the reason details.')
                        if (row.get('status') or '').strip().lower()=='disabled':raise HTTPException(409,'Facility already disabled.')
                    elif (row.get('status') or '').strip().lower()!='disabled':raise HTTPException(409,'Facility is not disabled.')
            mapped=(adapter,action) in ALIAS_MAP
            async def execute(data,request,user,context,base,request_id):
                try:return await perform(data,request,user,context,base,request_id)
                except CommandNotApplied as sealed:
                    await _answer_refused_intent(db,user,sealed.witness)
                    raise
                except Exception as error:
                    # A lost authority keeps its own answer, and an unmatched receipt is held: a later,
                    # authorized check of the receipt may close either.
                    if not mapped or isinstance(error,BindingUnconfirmed) or (isinstance(error,HTTPException) and error.status_code in (401,403)):raise
                    witness=await _closed_after(db,user,adapter,action,context,base,request_id)
                    if witness is None:raise
                    if not isinstance(error,HTTPException):
                        logger.error('a command stopped before its write adapter=%s action=%s',adapter,action,exc_info=error)
                    raise CommandNotApplied(witness,cause=_refusal_cause(adapter,error)) from error
            async def perform(data,request,user,context,base,request_id):
                # The stored receipt is admitted before anything canonical runs.
                admitted=await admit(db,user,adapter,action,context,base,request_id) if mapped else (None,None)
                await preflight(data,user,context,base,own_words=False)
                collection,query,row=await recovery.target(db,context)
                if version(row)!=base:raise _stale(adapter,'The administration record changed before saving.',own_words=False)
                body=json.dumps(data).encode()
                async def receive():return {'type':'http.request','body':body,'more_body':False}
                domain_request=Request(dict(request.scope),receive)
                args={target_param:context['subject_id'],'user':user,'request':domain_request}
                if model:args['body']=model.model_validate(data)
                key=identity(user,adapter,action,request_id)['_id']
                proof={'id':context['subject_id'],'ok':True}
                token=_guard.set({'collection':collection,'row':row,'proof_key':key,'proof':proof})
                # R-487-01: the canonical handler runs under this receipt's identity, so the alias and its
                # canonical action are one action with one action id.
                claim_token=claims.alias_key.set(admitted[0]);binding_token=claims.alias_binding.set(admitted[1])
                try:
                    result=await callback(**args)
                    if result.get("_noop"):
                        await GuardedCollection(db[collection],collection).update_one(query,{"$set":{}})
                except claims.NotAppliedWitness as sealed:
                    # Its intent was refused before any effect and its claim is confirmed sealed.
                    raise CommandNotApplied(sealed.witness) from sealed
                finally:
                    claims.alias_binding.reset(binding_token);claims.alias_key.reset(claim_token);_guard.reset(token)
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
            async def observe(user,context,receipt):
                # The strict reader an alias with a not-applied receipt needs: None only when the target
                # was read and carries no proof for this receipt. A target not read, or a proof that is
                # malformed or another's, raises (held). The audit outcome stays unknown here: the shared
                # recovery reads it back once, by its exact id.
                try:_,_,row=await recovery.target(db,context)
                except Exception as error:raise CommandEvidenceUnavailable('target unavailable') from error
                proofs=row.get(claims.PROOF_FIELD,{})
                if not isinstance(proofs,dict):raise CommandEvidenceUnavailable('proofs malformed')
                if receipt['_id'] not in proofs:return await _no_change(db,context,receipt)
                proof=proofs[receipt['_id']]
                if (not isinstance(proof,dict) or proof.get('id')!=context['subject_id'] or proof.get('ok') is not True
                        or ('audit_action_id' in proof and not _text(proof['audit_action_id'],256))):
                    raise CommandEvidenceUnavailable('proof malformed')
                # A proof saved before these routes had an action id names none, and neither does its receipt.
                named={'audit_action_id':proof['audit_action_id'],'audit_outcome_recorded':None} if 'audit_action_id' in proof else {}
                return {'state':'completed','result':{'id':proof['id'],'ok':True,**named}}
            register_editor_command(router,db=db,get_current_user=get_current_user,adapter=adapter,action=action,model=dict,authorize=recovery.authorize,execute=execute,preflight=preflight,reconcile=observe if mapped else reconcile,data_fields=fields,dependencies=route.dependencies,not_applied=confirmed_not_applied if mapped else None,
                claim_record=(lambda data,user,context:RUNS_UNDER) if mapped else None,close_not_applied=check_not_applied if mapped else None,
                                    # A platform admin's write routes are the founder-approved APG-01 list
                                    # (core/platform_authority.py, core/audit_policy.py); this adds none.
                                    withdrawable=False)
        bind(adapter,action,route,target_param,fields)
