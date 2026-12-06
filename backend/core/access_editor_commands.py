"""Explicit fixed access routes; typed domain handlers retain their authority."""
from typing import get_type_hints, get_origin
from contextvars import ContextVar
from core.editor_commands import identity, validate_projection

CURRENT = ContextVar("access_command_identity", default=None)
PROOF_FIELD = "access_command_proofs"
from fastapi import HTTPException

# name, action, endpoint name, path arguments (context field or data key)
GROUPS = {
 'barn_grants': [
  ('access_barn','invoice','grant_invoice_authority',{}), ('access_barn','draft','grant_invoice_draft_preparation',{}), ('access_barn','cover','offer_lesson_cover',{}),
  *[('access_barn',a,h,{'grant_id':('data','grant_id')}) for a,h in [('accept','accept_grant'),('decline','decline_grant'),('revoke','revoke_grant')]]],
 'delegations': [('access_delegation','grant','create_delegation',{}),('access_delegation','revoke','revoke_delegation',{'delegation_id':('data','delegation_id')})],
 'horses': [('access_sharing','save','put_member_sharing',{'horse_id':('context','subject_id')})],
 'student_guardians': [('access_guardian','restrict','restrict_guardian_link',{'student_id':('context','subject_id'),'link_id':('data','link_id')}),('access_guardian','lift','lift_guardian_link_restriction',{'student_id':('context','subject_id'),'link_id':('data','link_id')})],
 'minor_contact_restrictions': [('access_contact','create','create_restriction',{}),('access_contact','withdraw','withdraw_restriction',{'restriction_id':('data','restriction_id')})],
 'safeguarding': [('access_report','create','open_protected_report',{}),('access_report_close','close','close_protected_report',{'report_id':('context','subject_id')}),('access_report_close','restore','restore_protected_report_guardian',{'report_id':('context','subject_id')})],
 'leasee_grants': [('access_lease','create','create_leasee_grant',{'horse_id':('context','subject_id')}),('access_lease','revoke','revoke_leasee_grant',{'horse_id':('context','subject_id'),'grant_id':('data','grant_id')}),('access_lease','terms','record_leasee_terms',{'horse_id':('context','subject_id'),'grant_id':('data','grant_id')})],
 'horse_ledger_grants': [
  ('access_ledger','create','create_ledger_grant',{'horse_id':('context','subject_id')}),
  ('access_ledger','revoke','revoke_ledger_grant',{'horse_id':('context','subject_id'),'grant_id':('data','grant_id')}),
  ('access_ledger','extend','extend_ledger_grant',{'horse_id':('context','subject_id'),'grant_id':('data','grant_id')}),
  ('access_ledger','listing','put_listing',{'horse_id':('context','subject_id')}),
  ('access_ledger','request_removal','request_custodian_removal',{'horse_id':('context','subject_id')}),
  ('access_ledger','approve_removal','approve_custodian_removal',{'horse_id':('context','subject_id'),'removal_id':('data','removal_id')}),
  ('access_ledger','cancel_removal','cancel_custodian_removal',{'horse_id':('context','subject_id'),'removal_id':('data','removal_id')}),
  ('access_ledger','undo_removal','undo_custodian_removal',{'horse_id':('context','subject_id'),'removal_id':('data','removal_id')})],
}


def safe_result(row):
    out = {'ok': True}
    for key in ('id','status','horse_id','student_profile_id','lesson_ready_decision','guardian_withheld','guardian_notice_scope'):
        if isinstance(row.get(key), (str,int,bool)): out[key]=row[key]
    for key in ('grant','removal','link'):
        if isinstance(row.get(key),dict):
            out.update({k:row[key][k] for k in ('id','status') if k in row[key]})
            # FF-07-R002: a lease awaiting its signed agreement says so (only then, so other receipts are unchanged).
            if row[key].get('awaiting_agreement') is True: out['awaiting_agreement'] = True
    return out


def register(router, db, get_current_user, group, namespace):
    from core import care_editor_commands as ce
    seen=set()
    for name, action, handler, paths in GROUPS[group]:
        if name not in seen: ce.register_source(router, db, get_current_user, name); seen.add(name)
        callback=namespace[handler]
        model=get_type_hints(callback).get('body',dict)
        if get_origin(model) is dict: model=dict
        pathdata={key: source for key, (origin,source) in paths.items() if origin=='data'}
        async def validate(body,user,context, name=name, action=action, pathdata=pathdata):
            for key in pathdata.values():
                if not isinstance(body.get(key),str) or not body[key].strip(): raise HTTPException(422, 'Select the current access record.')
            if name=='access_contact' and action=='create' and body.get('student_profile_id') != context['subject_id']: raise HTTPException(422, 'This input belongs to a different student.')
            if name=='access_contact' and action=='withdraw':
                row=await db.minor_contact_restrictions.find_one({'id':body['restriction_id'], 'student_profile_id':context['subject_id'], 'guardian_user_id':user['id']})
                if not row: raise HTTPException(404, 'Contact restriction unavailable in this student context.')
            if name=='access_ledger' and action=='create':
                # FF-07-R003: the share's checks and its reviewed version before
                # the receipt is claimed, so a stale review is rejected, not held.
                from core import horse_ledger_grants as hlg
                try:
                    checked = await hlg.check_share(db, horse_id=context['subject_id'], user=user, body=body)
                    await hlg.require_reviewed(db, checked, body.get('projection_version'))
                except hlg.ShareRefused as exc: raise HTTPException(exc.status, exc.detail) from None
            if name=='access_ledger' and action=='extend':
                # Providers 5a: refused before the receipt is claimed, so a date that isn't later or access that has
                # ended comes back rejected, never held pending.
                from core import horse_ledger_grants as hlg
                if not hlg.extend_enabled(): raise HTTPException(404, 'Not found')
                horse = await db.horses.find_one({'id': context['subject_id']}, {'_id': 0})
                row = await db[hlg.COLLECTION].find_one({'id': body.get('grant_id'), 'horse_id': context['subject_id'],
                                                         'grant_type': hlg.GRANT_TYPE}, {'_id': 0})
                if not horse or not row: raise HTTPException(404, 'Grant not found')
                if not await hlg.acts_as_owner(db, user, horse): raise HTTPException(403, "Only the horse's owner may extend this access.")
                if body.get('confirmed') is not True: raise HTTPException(422, 'Confirm what the extension means before extending.')
                try:
                    hlg.check_extend(row, body.get('ends_at'), hlg.now_utc())
                    await hlg.check_grantee_standing(db, row)
                except hlg.ShareRefused as exc: raise HTTPException(exc.status, exc.detail) from None
            if name=='access_ledger' and action=='request_removal':
                from core import horse_ledger_grants as hlg
                horse = await db.horses.find_one({'id': context['subject_id']}, {'_id': 0})
                target = body.get('target_user_id')
                if horse and isinstance(target, str) and target and await hlg.owns_in_own_right(db, {'id': target}, horse):
                    raise HTTPException(409, 'That account owns this horse, so it cannot be removed from it.')  # before the claim
            if name=='access_ledger' and action=='cancel_removal':
                from core import horse_ledger_grants as hlg
                horse = await db.horses.find_one({'id': context['subject_id']}, {'_id': 0})
                row = await db[hlg.REMOVAL_COLLECTION].find_one({'id': body.get('removal_id'), 'horse_id': context['subject_id']}, {'_id': 0})
                # Before the receipt is claimed. Someone who opened it without deciding may still take it back.
                if horse and row and row.get('initiated_by_user_id') != user.get('id') and await hlg.decides_as_owner(db, user, horse) \
                        and await hlg.recused_from_removal(db, user, horse, row, row.get('successor_user_id')):
                    raise HTTPException(403, hlg.REMOVAL_RECUSAL)
            if name=='access_ledger' and action=='undo_removal':
                # Founder, 8 Nov (item 2): refused before the receipt is claimed, as approving is.
                from core import horse_ledger_grants as hlg
                if not hlg.removal_undo_on(): raise HTTPException(404, 'Not found')
                horse = await db.horses.find_one({'id': context['subject_id']}, {'_id': 0})
                row = await db[hlg.REMOVAL_COLLECTION].find_one({'id': body.get('removal_id'), 'horse_id': context['subject_id']}, {'_id': 0})
                if horse and row and not await hlg.decides_as_owner(db, user, horse):
                    raise HTTPException(403, "Only the horse's owner may undo a removal.")
                if horse and row and await hlg.recused_from_removal(db, user, horse, row, row.get('successor_user_id')):
                    raise HTTPException(403, hlg.REMOVAL_RECUSAL)
                if row and not (row.get('status') == hlg.REMOVAL_APPROVED or (horse and await hlg.undo_unfinished(db, row, horse))):
                    raise HTTPException(409, hlg.UNDO_NOT_APPROVED)
            if name=='access_ledger' and action=='approve_removal':
                # FF-07-R006: a stale request or a wrong grant choice is refused
                # before the receipt is claimed, never held as an unknown attempt.
                from core import horse_ledger_grants as hlg
                horse = await db.horses.find_one({'id': context['subject_id']}, {'_id': 0})
                row = await db[hlg.REMOVAL_COLLECTION].find_one({'id': body.get('removal_id'), 'horse_id': context['subject_id']}, {'_id': 0})
                if horse and row and not await hlg.decides_as_owner(db, user, horse):  # FF-07-R001, C104
                    raise HTTPException(403, "Only the horse's owner may approve the transfer of care.")
                if horse and row and await hlg.recused_from_removal(db, user, horse, row, body.get('successor_user_id')):
                    raise HTTPException(403, hlg.REMOVAL_RECUSAL)
                if row and row.get('status') not in (*hlg.REMOVAL_OPEN, hlg.REMOVAL_APPROVING):
                    raise HTTPException(409, f"This request is {row.get('status')}.")
                if horse and row and row.get('status') in hlg.REMOVAL_OPEN:
                    if await hlg.current_custody(db, row, horse) != row.get('target_role'):
                        raise HTTPException(409, {'code': hlg.STALE_CODE, 'message': hlg.STALE_MESSAGE})
                    ids = body.get('end_issued_grant_ids') or []
                    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                        raise HTTPException(422, 'end_issued_grant_ids must be a list of grant ids')
                    try: await hlg.grants_to_end(db, row=row, horse=horse, ids=ids)
                    except ValueError as exc: raise HTTPException(422, str(exc)) from None
            if name=='access_lease' and action in {'create','terms'}:
                # FF-07-R002: input and state checks before the receipt is
                # claimed, so a mistake comes back rejected, never held pending.
                await _validate_lease_terms(db,body,user,context,action)
            if name=='access_delegation' and action=='grant':
                # FF-04-R004 PR 2: with offers on, a delegator its acceptance would refuse is refused before the
                # receipt is claimed, so they see it refused, not held. Only for a list of capabilities (anything else
                # is left to the field check below) and only where grant's own role and capability checks on the
                # session pass, so those keep their own words. With offers off nothing here runs.
                from core import delegation as dlg
                if dlg.acceptance_enabled() and isinstance(body.get('capabilities'), list):
                    from core.permissions import has_capability
                    from pymongo.errors import PyMongoError
                    caps = sorted({c.strip() for c in body['capabilities'] if isinstance(c, str) and c.strip()})
                    if (caps and (user.get('role') or '').strip().lower() in dlg.DELEGATOR_ROLES
                            and all(c in dlg.DELEGABLE_CAPABILITIES and has_capability(user, c) for c in caps)):
                        # The lead's hold on #1778 (6 Dec): a store failure in this read comes before the claim, so it
                        # is refused (the client releases the attempt); any other error stays unclassified, and held.
                        try:
                            current = await dlg.may_offer(db, user.get('id'), user.get('barn_id'), caps)
                        except PyMongoError as exc:
                            raise HTTPException(503, dlg.NOT_CHECKED) from exc
                        if not current:
                            raise HTTPException(403, dlg.NOT_CURRENT)
            if name=='access_sharing':
                from core.horse_sharing import clean_settings
                try: clean_settings(body)
                except ValueError as exc: raise HTTPException(422,str(exc)) from exc

        args={key:(source if origin=='context' else (lambda body,ctx,k=source:body[k])) for key,(origin,source) in paths.items()}
        async def execute(body,request,user,context,base_version,request_id, callback=callback, model=model, args=args, pathdata=pathdata, name=name, action=action):
            import inspect
            params=inspect.signature(callback).parameters
            kwargs={'user':user}
            if 'request' in params: kwargs['request']=request
            if 'body' in params:
                payload={k:v for k,v in body.items() if k not in pathdata.values()}
                kwargs['body']=model(**payload) if model is not dict else payload
            for key,source in args.items(): kwargs[key]=context[source] if isinstance(source,str) else source(body,context)
            token = CURRENT.set(identity(user, "care_editor_"+name, action, request_id))
            try: return await callback(**kwargs)
            finally: CURRENT.reset(token)
        async def prevalidate(body,user,context, validate=validate,model=model,pathdata=pathdata,callback=callback):
            import inspect
            await validate(body,user,context)
            if 'body' in inspect.signature(callback).parameters and model is not dict:
                try: model(**{k:v for k,v in body.items() if k not in pathdata.values()})
                except Exception as exc: raise HTTPException(422, 'Review the required fields for this access action.') from exc
        ce.register(router,db,get_current_user,name,action,execute,validator=prevalidate,project_result=safe_result, reconcile=lambda user,context,claim: reconcile(db,user,context,claim))
        from core.access_notification_repair import register as register_notice_repair
        register_notice_repair(router,db,get_current_user,name,action)

async def _validate_lease_terms(db, body, user, context, action):
    from core import leasee_grants as lg
    from core.tenancy import barn_filter
    try: lg.clean_terms(body.get('terms'))
    except ValueError as exc: raise HTTPException(422, str(exc)) from exc
    if action != 'terms': return
    expected = body.get('expected_version')
    try: expected = None if expected is None else int(expected)
    except (TypeError, ValueError): raise HTTPException(422, 'expected_version must be a number') from None
    horse = await db.horses.find_one(barn_filter(user, {'id': context['subject_id']}), {'_id': 0})
    row = await db[lg.COLLECTION].find_one(
        {'id': body.get('grant_id'), 'horse_id': context['subject_id'], 'grant_type': lg.GRANT_TYPE}, {'_id': 0})
    if not horse or not row: raise HTTPException(404, 'Grant not found')
    if not lg.may_revoke(user, horse, row, owner=await lg.acts_as_owner(db, user, horse)): raise HTTPException(403, 'You may not record lease terms on this grant.')
    try: lg.check_terms_writable(row, expected)
    except lg.TermsConflict as exc: raise HTTPException(409, str(exc)) from exc


async def update_one(db, collection, query, updates, *, final_result=None, **kwargs):
    if final_result is not None: updates = proven_update(updates, final_result)
    from core import care_editor_commands as ce
    session = kwargs.get('session')
    if session is not None:
        # The caller owns session qualification, subject witnesses and commit.
        # Keep a reviewed entry intact across transaction callback retries;
        # without one, guarded_source supplies only the current-row baseline.
        if kwargs.get('upsert', False) is not False:
            raise HTTPException(409, 'Session-bound authority updates require an existing record.')
        before = await db[collection].find_one(query, session=session)
        if before is None:
            raise HTTPException(409, 'This authority record changed before the action could be saved.')
        expected = ce.guarded_source(collection, before)
        result = await db[collection].update_one(ce.snapshot_filter(query, expected, updates), updates, **kwargs)
        if result.matched_count != 1:
            raise HTTPException(409, 'This authority record changed before the action could be saved.')
        return result
    if getattr(db, '_student_contact_transaction', None) is True:
        # A retrying transaction must retain the originally reviewed baseline.
        # ce.update_one consumes rows.pop(), so use its non-consuming source
        # check and exact filter while the session-bound store supplies Mongo.
        before = await db[collection].find_one(query)
        if before is None:
            raise HTTPException(409, 'This authority record changed before the action could be saved.')
        expected = ce.guarded_source(collection, before)
        result = await db[collection].update_one(ce.snapshot_filter(query, expected, updates), updates, **kwargs)
        if result.matched_count != 1:
            raise HTTPException(409, 'This authority record changed before the action could be saved.')
        return result
    # Only registered access commands carry the reviewed raw-input baseline.
    if ce._guard.get() is None:
        return await db[collection].update_one(query, updates, **kwargs)
    return await ce.update_one(db, collection, query, updates, **kwargs)


async def insert_grant_pending(db, collection, row):
    """An access row cannot become active ahead of its reviewed horse write."""
    from core import care_editor_commands as ce
    if ce._guard.get() is None:
        await db[collection].insert_one(dict(row)); return False
    pending = {**row, 'status': 'editor_pending', 'editor_intended_status': row.get('status')}
    await db[collection].insert_one(pending)
    return True


async def finalize_grant(db, collection, row):
    await update_one(db, collection, {'id': row['id'], 'status': 'editor_pending'}, {'$set': {'status': row['status']}, '$unset': {'editor_intended_status': ''}}, final_result=safe_result(row) if not row.get('grantee_user_id') else None)


def proof(result):
    claim = CURRENT.get()
    return {claim['_id']: {'result': validate_projection(safe_result(result))}} if claim else {}


def proven_row(row, result=None):
    marker = proof(result or row)
    return {**row, **({PROOF_FIELD: marker} if marker else {})}


def proven_update(update, result):
    marker = proof(result)
    return {**update, '$set': {**update.get('$set', {}), **{PROOF_FIELD+'.'+key: value for key,value in marker.items()}}}


async def final_insert(db, collection, row, *, session=None):
    kwargs = {} if session is None else {'session': session}
    await db[collection].insert_one(proven_row(dict(row)), **kwargs)


async def acknowledge_noop(db, collection, row):
    # A freshly authorized no-op has a real atomic acknowledgement; a pending
    # earlier mutation is never inferred successful from the current status.
    if CURRENT.get():
        await update_one(db, collection, {'id':row['id']}, {'$set':{}}, final_result=row)
    return row


async def notify_final(db, user_ids, *, result, event_type, title, summary, resource_id, now, category='ledger_access'):
    """Final local inbox insert carries proof of all preceding domain phases.

    For multiple notices use notify_final_batch, so the first notice can never
    be mistaken for completion. This helper never performs email/SMS delivery.
    """
    notices=[{'user_id':uid,'event_type':event_type,'category':category,'title':title,'summary':summary,
              'event_id':resource_id,'task_id':None,'subject_horse_ids':[],'occurred_at':now.isoformat(),
              'created_at':now.isoformat(),'read_at':None} for uid in dict.fromkeys(uid for uid in user_ids if uid)]
    await notify_final_batch(db, notices, result=result)


async def notify_final_batch(db, notices, *, result):
    from uuid import uuid4
    claim=CURRENT.get()
    if not claim:
        from core import in_app_notices  # C47: the one in-app notice writer (call time); already routed: hlc_notices.notify_grant/notify_final_batch (also safeguarding report notices to leads, never copied to a guardian)
        for notice in notices:await in_app_notices.insert_one(db, {'id':uuid4().hex,**notice}, already_routed=True)
        return
    from core.access_notification_repair import save_plan,deliver
    plan=await save_plan(db,claim,safe_result(result),notices)
    await deliver(db,plan)


async def reconcile(db,user,context,claim):
    # authorize() already revalidated the exact current actor/context. A proof
    # exists only on an explicitly final canonical effect, never on an initial
    # grant status or the first of several notifications.
    collections={
        'access_barn':('barn_privilege_grants',), 'access_delegation':('delegations',),
        'access_contact':('minor_contact_restrictions',), 'access_sharing':('horses',),
        'access_guardian':('student_profiles',), 'access_report':('safeguarding_reports','notifications'),
        'access_report_close':('safeguarding_reports',),
        'access_lease':('horse_access_grants','notifications'),
        'access_ledger':('horse_access_grants','custodian_removal_requests','horses','notifications'),
    }
    marker=PROOF_FIELD+'.'+claim['_id']
    for collection in collections.get(claim['adapter'].removeprefix('care_editor_'),()):
        row=await db[collection].find_one({marker:{'$exists':True}}, {'_id':0,marker:1})
        if row:return {'state':'completed','result':row[PROOF_FIELD][claim['_id']]['result']}
    return None
