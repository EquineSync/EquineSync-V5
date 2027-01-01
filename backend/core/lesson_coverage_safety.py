"""Bounded contract/package safety: shared supported-writer admission fence.

No operational contract ledger is inferred here. All current agreement writers
and completion touch this permanent trainer revision in the same transaction as
their canonical writes. A missing transaction facility never falls back to a
snapshot-only check. Raw database/older-worker writers are not this protocol.
"""
import os
from datetime import date, datetime
from fastapi import HTTPException
from pymongo.errors import CollectionInvalid, DuplicateKeyError, OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern
from core.tenancy import barn_filter, resolve_barn_id

FENCES = 'lesson_coverage_revisions'
MESSAGE = 'Completion not recorded — coverage review is needed before using a purchased lesson credit.'

def review():
    # Operational users receive no agreement IDs, terms, amounts or payer data.
    return {'code': 'lesson_coverage_review_required', 'message': MESSAGE, 'effect': 'not_recorded'}

def protocol_ready():
    # This is an operator declaration after matched writer/fleet verification,
    # not evidence of that verification and never a user-facing entitlement.
    return os.environ.get('LESSON_COVERAGE_WRITERS_READY','').strip().lower()=='true'

def protocol_review():
    return {'code':'lesson_coverage_protocol_unavailable','message':'Completion not recorded — current lesson coverage checks are unavailable. Refresh status before trying again.','effect':'not_recorded'}

async def transaction(db, user, trainer_id, callback, *, completion_id=None):
    if not trainer_id:
        raise HTTPException(409, {'code': 'lesson_coverage_status_unavailable', 'message': 'Review the lesson trainer before recording completion.', 'effect': 'not_recorded'})
    barn_id=resolve_barn_id(user)
    key=f'{barn_id}:{trainer_id}'
    try:
        for name in (FENCES, 'lessons', 'lesson_training_events', 'trainer_package_purchases', 'trainer_billing_agreements'):
            try: await db.create_collection(name, check_exists=False)
            except CollectionInvalid: pass
            except OperationFailure as error:
                if error.code != 48: raise
        try:
            await db[FENCES].update_one({'_id':key}, {'$setOnInsert':{'barn_id':barn_id,'trainer_id':trainer_id,'revision':0}},upsert=True)
        except DuplicateKeyError: pass
        async def apply(session):
            changed=await db[FENCES].update_one({'_id':key}, {'$inc':{'revision':1}},session=session)
            if changed.matched_count != 1: raise HTTPException(503,'Coverage admission is unavailable; refresh status before another action.')
            return await callback(session)
        async with await db.client.start_session() as session:
            return await session.with_transaction(apply,read_concern=ReadConcern('snapshot'),write_concern=WriteConcern('majority'),max_commit_time_ms=10000)
    except HTTPException as error:
        # with_transaction has aborted before this branch. Only this server
        # boundary may witness a domain rejection; a raw detail returned after
        # this function/after an uncertain commit cannot manufacture it.
        if completion_id and error.status_code in {404,409}:
            from core.finance_editor_commands import CURRENT_COMMAND
            proof=CURRENT_COMMAND.get() or {}
            if proof.get('adapter')=='lesson_completion':
                detail=error.detail
                reject(user,completion_id,'lesson_completion_not_applied',
                    detail.get('message') if isinstance(detail,dict) else detail)
        raise
    except PyMongoError:
        raise HTTPException(503, {'code':'lesson_coverage_result_unconfirmed','message':'Result not confirmed. Refresh lesson status before another completion or undo.','effect':'unconfirmed'}) from None


def _date(value):
    if not isinstance(value,str): return None
    try: return date.fromisoformat(value).isoformat()
    except ValueError: return None

async def purchase_for(db,user,lesson,session=None):
    """The rider's package credit a lesson would use: soonest-expiring first, then the
    oldest, skipping credits expired before the lesson starts (FF-14-R006). Every active
    purchase with credits for this rider and trainer is read: expired ones stay active
    until the at-expiry step, so a fixed limit could hide a usable credit behind them."""
    from core import package_terms
    trainer=lesson.get('trainer_id') or lesson.get('trainer_user_id')
    if not trainer or not lesson.get('rider_id'): return None
    rows=await db.trainer_package_purchases.find(barn_filter(user,{'rider_id':lesson['rider_id'],'trainer_user_id':trainer,
        'status':'active','lesson_credits_remaining':{'$gt':0}}),{'_id':0},**({'session':session} if session is not None else {})
        ).sort([('activated_at',1)]).to_list(None)
    usable=[row for row in rows if package_terms.usable_for(row,lesson.get('start_time'))]
    return min(usable,key=package_terms.selection_key) if usable else None

async def needs_review(db,user,lesson,session=None,*,decided=frozenset(),decision=None):
    """Potential coverage only; never units, weekly remaining or eligibility. ``decided``: the beneficiary kinds
    core.lesson_allowance decides for this lesson (FF-14-R002, switch on); every other check stands."""
    if decision is not None:
        from core import lesson_allowance as allowance
        # An exhausted group allowance does not authorize a whole ordinary package credit.
        if decision.state == 'none_left' and allowance.is_group(lesson):
            return True
        decided = allowance.decided_kinds(lesson)
    trainer=lesson.get('trainer_id') or lesson.get('trainer_user_id')
    rider=await db.riders.find_one(barn_filter(user,{'id':lesson.get('rider_id')}),{'_id':0},session=session)
    if not rider: return True
    if lesson.get('student_profile_id') and lesson['student_profile_id']!=rider.get('student_profile_id'): return True
    try:
        on=datetime.fromisoformat(lesson['start_time'].replace('Z','+00:00')).date().isoformat()
    except (KeyError,TypeError,ValueError): return True
    subjects={('rider',rider['id'])}
    if rider.get('student_profile_id'): subjects.add(('student',rider['student_profile_id']))
    if lesson.get('horse_id'): subjects.add(('horse',lesson['horse_id']))
    programs=await db.trainer_billing_programs.find(barn_filter(user,{'trainer_user_id':trainer}),{'_id':0},session=session).to_list(10001)
    if len(programs)>10000: return True
    if any(not p.get('id') for p in programs): return True
    rows=await db.trainer_billing_agreements.find(barn_filter(user,{'$or':[{'trainer_user_id':trainer},{'program_id':{'$in':[p['id'] for p in programs]}}]}),{'_id':0},session=session).to_list(10001)
    if len(rows)>10000: return True
    for row in rows:
        if row.get('status') in {'revoked','declined'}: continue
        versions=row.get('versions')
        if not isinstance(versions,list): return True
        accepted=[]
        for v in versions:
            if not isinstance(v,dict): return True
            state=v.get('status')
            if state == 'withdrawn':
                from core.trainer_agreement_changes import recorded_withdrawal
                if recorded_withdrawal(row, v):
                    continue
            # An unresolved legacy value can conceal prior accepted evidence;
            # it cannot prove that contract coverage is absent.
            if not isinstance(state,str) or state not in {'pending','accepted','declined'}: return True
            if state != 'accepted': continue
            first=_date(v.get('effective_from'));last=_date(v.get('effective_through')) if v.get('effective_through') is not None else None
            if not first or (v.get('effective_through') is not None and not last) or (last and last<first): return True
            if first > on: continue
            if not isinstance(v.get('version'),int) or isinstance(v.get('version'),bool): return True
            accepted.append(v)
        if not accepted: continue
        latest=max(accepted,key=lambda v:(v['effective_from'],v['version']))
        if sum((v['effective_from'],v['version'])==(latest['effective_from'],latest['version']) for v in accepted)!=1: return True
        if latest.get('effective_through') and latest['effective_through'] < on: continue
        beneficiary=latest.get('beneficiary')
        if not isinstance(beneficiary,dict) or beneficiary.get('kind') not in {'rider','student','horse'}: return True
        if beneficiary['kind']=='horse' and 'horse' in decided: continue  # FF-14-R002 AQ7: out of coverage, whatever its id
        if not beneficiary.get('id'): return True
        if (beneficiary['kind'],beneficiary['id']) not in subjects: continue
        if beneficiary['kind'] in decided: continue
        prog=next((p for p in programs if p['id']==row.get('program_id')),None)
        if not prog or prog.get('status')!='active' or row.get('trainer_user_id')!=trainer: return True
        if (not latest.get('source_hash') or latest.get('accepted_source_hash')!=latest.get('source_hash')
                or not latest.get('payer_user_id') or latest.get('accepted_by')!=latest.get('payer_user_id')): return True
        count=latest.get('allowance_count');period=latest.get('allowance_period')
        if type(count) is int and count==0 and period=='not_included': continue
        # Any remaining potentially applicable accepted source needs actual
        # operational resolution; even a valid financial count is not remaining.
        return True
    return False

def parties_review(lesson):
    return bool(lesson.get('status')=='substituted' or lesson.get('substitution_state') not in (None,'') or any(k in lesson and lesson[k] not in (None,'') for k in ('substitute_rider_id','substitute_trainer_id','substitute_horse_id')))

def package_hold(purchase):
    from core.billing_projection import project_package_purchase
    if project_package_purchase(purchase)['hold']: return True
    events=purchase.get('lesson_credit_events')
    if events is None: return False  # existing empty/legacy purchase shape
    if not isinstance(events,list): return True
    ids=[]
    for event in events:
        if (not isinstance(event,dict) or not isinstance(event.get('id'),str) or not event.get('id')
                or not isinstance(event.get('lesson_id'),str) or not event.get('lesson_id')
                or not isinstance(event.get('completed_at'),str) or not event.get('completed_at') or type(event.get('restored')) is not bool): return True
        # A late cancel's credit (core/package_late_cancel) carries kind "late_cancel" and its cancelled_at, and its
        # completed_at is that cancel time, so it passes here as any other credit used.
        ids.append(event['id'])
    return len(ids)!=len(set(ids))

def _safety_hold(unavailable=False):
    # Operational admission never publishes the stop reason or subject details.
    return {
        'code': 'lesson_safety_status_unavailable' if unavailable else 'lesson_safety_stop',
        'message': ('Current lesson safety checks are unavailable. Refresh status before recording completion.'
                    if unavailable else 'Completion not recorded — a current safety stop requires authorized review.'),
        'effect': 'not_recorded',
    }

async def _current_safety(db, user, subjects, session=None):
    """Check committed subject state; this does not fence new stop insertion.

    Completion supplies its transaction session and already-authorized subject
    records. Stop raise/lift writers do not yet join the subject revision fence.
    """
    if not subjects or any(not row or not row.get('id') for row in subjects):
        return _safety_hold(unavailable=True)
    for row in subjects:
        safety_stop_active = row.get('safety_stop_active')
        # Missing/null remains optional; malformed data cannot establish an
        # inactive flag. Do not coerce or disclose the stored value.
        if safety_stop_active is not None and type(safety_stop_active) is not bool:
            return _safety_hold(unavailable=True)
        suitability = row.get('suitability_status')
        if suitability is not None and not isinstance(suitability, str):
            return _safety_hold(unavailable=True)
        if safety_stop_active is True or (suitability or '').strip().lower() in {'blocked', 'not_suitable', 'safety_stop'}:
            return _safety_hold()
    stops = getattr(db, 'safety_stops', None)
    if stops is None:
        return _safety_hold(unavailable=True)
    stop = await stops.find_one(barn_filter(user, {
        'subject_id': {'$in': [row['id'] for row in subjects]},
        'status': {'$in': ['active', 'hard_stop']},
    }), {'_id': 0, 'id': 1}, session=session)
    return _safety_hold() if stop is not None else None

async def status(db,user,lesson):
    if lesson.get('completed') or lesson.get('cancelled') or lesson.get('status')=='cancelled': return None
    if parties_review(lesson): return {'code':'lesson_parties_review_required','message':'Completion not recorded — the substituted lesson parties and coverage need review.','effect':'not_recorded'}
    try:
        subjects = [await db.riders.find_one(barn_filter(user, {'id': lesson.get('rider_id')}), {'_id': 0})]
        if lesson.get('horse_id'):
            subjects.append(await db.horses.find_one(barn_filter(user, {'id': lesson['horse_id']}), {'_id': 0}))
        safety = await _current_safety(db, user, subjects)
        if safety: return safety
    except PyMongoError:
        return _safety_hold(unavailable=True)
    try:
        from core import lesson_allowance as allowance
        # FF-14-R002: the allowance is decided first; the package checks are for a credit the lesson will use.
        decision=await allowance.decide(db,user,lesson) if allowance.on() else None
        if decision is not None and decision.state=='review': return allowance.review()
        if lesson.get("coverage_choice_ref"):
            from core import lesson_coverage_choice as choice
            try:
                _, purchase = await choice.for_completion(db, user, lesson, decision)
            except HTTPException as error:
                if error.detail != choice.changed().detail: raise
                return error.detail
        else:
            purchase=await purchase_for(db,user,lesson) if allowance.package_used(decision) else None
        if purchase:
            if not protocol_ready(): return protocol_review()
            if package_hold(purchase):
                return {'code':'lesson_package_review_required','message':'Completion not recorded — package status needs review.','effect':'not_recorded'}
            if await needs_review(db,user,lesson,decision=decision): return review()
    except PyMongoError:
        return {'code':'lesson_coverage_status_unavailable','message':'Coverage status is unavailable. Refresh status before recording completion.','effect':'not_recorded'}
    return None

def reject(user,lesson_id,code,message):
    from core.finance_editor_commands import CURRENT_COMMAND
    proof = CURRENT_COMMAND.get() or {}
    detail={'code':code,'message':message,'effect':'not_recorded'}
    if proof.get('adapter') == 'lesson_completion' and proof.get('action') in {'complete','reopen'}:
        from core.editor_commands import LessonCompletionNotApplied
        raise LessonCompletionNotApplied({'actor_id':user['id'],'barn_id':resolve_barn_id(user),
            'request_id':proof['request_id'],'lesson_id':lesson_id,'action':proof['action'],'effect':'not_recorded'},detail)
    raise HTTPException(409,detail)

async def agreement_write(db,user,trainer_id,operation,*args,**kwargs):
    """Every supported canonical agreement writer joins the same revision."""
    async def apply(session):
        return await getattr(db.trainer_billing_agreements,operation)(*args,session=session,**kwargs)
    return await transaction(db,user,trainer_id,apply)

async def completion_state(db,user,lesson):
    """Current read-only attribution; no private package terms are projected."""
    if lesson.get('reopen_command'):
        return {'delivery':'recorded' if lesson.get('completed') else 'not_recorded','allocation':'unconfirmed'}
    if not lesson.get('completed'):
        return await _late_cancel_state(db,user,lesson) if lesson.get('cancel_late') is True else {'delivery':'not_recorded','allocation':'not_used'}
    if lesson.get('package_allocation_state')=='held': return {'delivery':'recorded','allocation':'review_required'}
    purchase_id=lesson.get('package_credit_purchase_id')
    if not purchase_id:
        return {'delivery':'recorded','allocation':'unconfirmed' if lesson.get('package_allocation_state')=='completed' else 'not_used'}
    purchase=await db.trainer_package_purchases.find_one(barn_filter(user,{'id':purchase_id,
        'rider_id':lesson.get('rider_id'),'trainer_user_id':lesson.get('trainer_id') or lesson.get('trainer_user_id')}),{'_id':0},session=None)
    if not purchase or package_hold(purchase): return {'delivery':'recorded','allocation':'review_required'}
    history=purchase.get('lesson_credit_events')
    if not isinstance(history,list): return {'delivery':'recorded','allocation':'review_required'}
    matches=[event for event in history if event.get('id')==lesson.get('package_credit_event_id')
        and event.get('lesson_id')==lesson['id'] and event.get('completed_at')==lesson.get('completed_at') and event.get('restored') is False]
    return {'delivery':'recorded','allocation':'used' if len(matches)==1 else 'review_required'}

async def _late_cancel_state(db,user,lesson):
    """FF-14-R007-b: a late cancel that used a package credit (core/package_late_cancel) says so, checked against the
    purchase as a completion's credit is. A credit the trainer returned, or none used, is not_used. So is a late cancel
    while the package needed review (no allocation state, reason late_cancel_review): it used no credit, and nothing
    takes one later."""
    state=lesson.get('package_allocation_state')
    if state!='late_cancel':
        return {'delivery':'not_recorded','allocation':'not_used'}
    purchase=await db.trainer_package_purchases.find_one(barn_filter(user,{'id':lesson.get('package_credit_purchase_id'),
        'rider_id':lesson.get('rider_id'),'trainer_user_id':lesson.get('trainer_id') or lesson.get('trainer_user_id')}),{'_id':0},session=None)
    if not purchase or package_hold(purchase) or not isinstance(purchase.get('lesson_credit_events'),list):
        return {'delivery':'not_recorded','allocation':'review_required'}
    matches=[event for event in purchase['lesson_credit_events'] if event.get('id')==lesson.get('package_credit_event_id')
        and event.get('lesson_id')==lesson['id'] and event.get('kind')=='late_cancel' and event.get('restored') is False]
    return {'delivery':'not_recorded','allocation':'used_by_late_cancel' if len(matches)==1 else 'review_required'}

class _SessionCollection:
    def __init__(self,collection,session): self.collection,self.session=collection,session
    def __getattr__(self,name):
        method=getattr(self.collection,name)
        def call(*args,**kwargs): return method(*args,**{**kwargs,'session':self.session})
        return call
class _SessionDB:
    def __init__(self,db,session): self.db,self.session=db,session
    def __getitem__(self,name): return _SessionCollection(self.db[name],self.session)
    def __getattr__(self,name): return self[name]

async def bind_authority(db,user,lesson,session,*,check_safety=True):
    """Positive authority docs are written, not merely read in a snapshot.

    ``check_safety=False``: returning an allowance unit a late cancel used (FF-14-R002) restores, as undo does, so a
    stop raised since doesn't prevent it.

    Existing current-home identity and explicit other-barn membership semantics
    are reused. These metadata increments conflict with role, membership,
    facility, identity and cover revocations even when those writers do not
    participate in the coverage revision protocol.
    """
    from core import billing_responsibility as br
    from core.permissions import has_capability
    store=_SessionDB(db,session)
    actor=await br.member_in_context(store,user,user['id'])
    if actor.get('role')!=user.get('role'):
        raise HTTPException(403,'Current lesson operating authority is unavailable')
    from core.auth import pending_account_blocked
    from core.config import user_verification_ok
    if pending_account_blocked(actor,'/api/lessons') or not user_verification_ok(actor):
        raise HTTPException(403,'Current lesson operating authority is unavailable')
    try:
        if int(actor.get('session_version') or 0)!=int(user.get('session_version') or 0):
            raise HTTPException(403,'This lesson session changed; sign in again')
    except (ValueError,TypeError): raise HTTPException(403,'This lesson session is unavailable') from None
    rows=[]
    if not has_capability(actor,'training:write'):
        from core.delegation import active_delegated_capabilities
        actor['delegated_capabilities']=await active_delegated_capabilities(store,actor)
        if not has_capability(actor,'training:write'):
            raise HTTPException(403,'Current lesson operating authority is unavailable')
        from datetime import timezone
        now=datetime.now(timezone.utc).isoformat()
        grants=await db.delegations.find({'to_user_id':user['id'],'barn_id':resolve_barn_id(user),'status':'active',
            'starts_at':{'$lte':now},'ends_at':{'$gt':now},'capabilities':'training:write'},session=session).to_list(51)
        if not grants or len(grants)>50: raise HTTPException(403,'Current lesson delegation needs review')
        # A delegation pauses while its delegator is suspended and ends when
        # the delegator is deleted or disabled. The delegator's row is positive
        # authority, so it is fenced like the actor's: a suspension committing
        # after this snapshot conflicts instead of completing under it.
        from core.account_memberships import PRINCIPAL_STATUS_PROJECTION,principal_is_current
        delegator_ids=sorted({grant.get('from_user_id') for grant in grants if isinstance(grant.get('from_user_id'),str)})
        delegators=await db.users.find({'id':{'$in':delegator_ids}},{**PRINCIPAL_STATUS_PROJECTION,'_id':1},
            session=session).to_list(len(delegator_ids)+1)
        current={row['id']:row for row in delegators if principal_is_current(row)}
        grants=[grant for grant in grants if isinstance(grant.get('from_user_id'),str) and grant['from_user_id'] in current]
        if not grants: raise HTTPException(403,'Current lesson operating authority is unavailable')
        rows.extend(('delegations',grant) for grant in grants)
        rows.extend(('users',current[uid]) for uid in sorted({grant['from_user_id'] for grant in grants}))
    async def one(collection,query):
        found=await db[collection].find(query,session=session).to_list(2)
        if len(found)!=1: raise HTTPException(409,'Current lesson source needs review')
        rows.append((collection,found[0]));return found[0]
    person=await one('users',{'id':user['id']})
    barn_id=resolve_barn_id(user)
    if (person.get('barn_id') or 'primary')!=barn_id:
        membership_id=actor.get('active_membership_id')
        if not membership_id: raise HTTPException(403,'Current membership is unavailable')
        await one('account_memberships',{'id':membership_id,'user_id':user['id'],'membership_status':'active','account_type':'facility'})
    facility=await one('barns',{'id':barn_id})
    if facility.get('status')=='disabled': raise HTTPException(403,'Facility unavailable')
    trainer=lesson.get('trainer_id') or lesson.get('trainer_user_id')
    if user.get('role')=='trainer' and trainer!=user['id']:
        await one('barn_privilege_grants',{'barn_id':barn_id,'kind':'lesson_cover','grantee_user_id':user['id'],'grantor_user_id':trainer,'status':'active'})
    rider=await one('riders',barn_filter(user,{'id':lesson.get('rider_id')}))
    if rider.get('deleted_at') or rider.get('status') in {'deleted','inactive','archived'}:
        raise HTTPException(409,'The current participant is unavailable')
    if rider.get('student_profile_id'):
        await one('student_profiles',barn_filter(user,{'id':rider['student_profile_id']}))
    subjects = [rider]
    if lesson.get('horse_id'):
        subjects.append(await one('horses',barn_filter(user,{'id':lesson['horse_id']})))
    # Undo binds the same authority for an already delivered lesson. A newly
    # raised stop must not prevent correcting that delivery or restoring credit.
    if check_safety and not lesson.get('completed'):
        safety = await _current_safety(db, user, subjects, session)
        if safety: raise HTTPException(409, safety)
    for collection,row in rows:
        changed=await db[collection].update_one({'_id':row['_id']},{'$inc':{'lesson_completion_authority_revision':1}},session=session)
        if changed.matched_count!=1: raise HTTPException(409,'Current lesson authority changed')
