"""W1 orchestration over exact dormant Identity/shared source, synthetic storage.

All positive policies and readiness are fixture-local. No real transaction,
permission, index, producer fence, retention or runtime acceptance is asserted.
"""
from test_care_instruction_versions import (
    bundle, run, environment, copy, SimpleNamespace, MappingProxyType,
    Int64, pytest, HTTPException, Session, View, guard_integrity,
)


def admit_synthetic(b, e, *, policy=True):
    db, session = e.db, e.session
    b.care._W1_BINDINGS = (b.care._W1Binding(db, db.client,
        tuple((k,'a'*64) for k in sorted(b.care.READINESS_CONTRACTS))),)
    m=b.memberships
    m._PRINCIPAL_BINDINGS=MappingProxyType({m.PRINCIPAL_STORAGE_VERSION:
        m._PrincipalReadiness(db,m.PRINCIPAL_STORAGE_VERSION,'synthetic','synthetic','synthetic')})
    def attempt_id(db, session, view):
        assert view.session is session and session.in_transaction
        return ('synthetic-attempt-'+str(session._server_session.transaction_id)).encode()
    c=b.commands
    c._DOMAIN_GUARD_BINDINGS=(c._DomainGuardBinding(db=db,session_type=Session,
        attempt_id=attempt_id,contracts={k:'b'*64 for k in c._DOMAIN_GUARD_CONTRACTS}),)
    e.policy_calls=[]; e.deny=False; e.change_attempt=False
    if not policy:return
    ident=b.identity

    async def prepare(db, *, attempt, actor_id, binding, expected, session):
        row=next(r for r in db.users.rows if r['id']==actor_id)
        await ident._care_guard_row(attempt,'users',actor_id,row['_id'],{'role':(True,'synthetic-role')})
        if attempt.action=='R1':
            found=await c.read_domain_operation(db,locator=binding['locator'],session=session)
            frozen=await c.read_operation_plan(db,**found['scope'],session=session)
            proof=await db.care_assignment_proofs.find_one({'_id':frozen['plan']['proof_id']},session=session)
            if proof is None:raise RuntimeError('synthetic proof unavailable')
            key=found['scope']['receipt_key']
            return {'operation':tuple(key[k] for k in ('actor_id','barn_id','adapter','action','request_id')),
                'fingerprint':found['scope']['fingerprint'],'expected_postimage':proof}
        # Meaningful call compatibility: exact original operation and source are
        # consumed, no copied permission booleans or whole-role shortcut.
        assert binding['operation']==e.op and binding['source']==e.source
        await ident._care_guard_row(attempt,'horses','horse-a','physical-horse',{'barn_id':(True,'barn-a')})
        await ident._care_guard_row(attempt,'feed_templates','meal-a','physical-meal',{'barn_id':(True,'barn-a')})
        return expected

    async def verify(db, *, plan, staged, session):
        expected=plan['expected_postimage']
        assert staged==expected
        if 'records' in expected:
            for op,collection,*rows in expected['records']:
                row=rows[-1]
                actual=await db[collection].find_one({'_id':row['_id']},session=session)
                if actual!=row:raise RuntimeError('actual staged postimage mismatch')
            result=expected['projection']
        else:
            actual=await db.care_assignment_proofs.find_one({'_id':expected['_id']},session=session)
            if actual!=expected or actual['authorization']['action']!='A1':
                raise RuntimeError('historical proof decision mismatch')
            result=actual['result']
        e.policy_calls.append(('verify',session))
        return copy.deepcopy(result)

    async def authorize(db, *, actor_id, plan, t_auth, session):
        assert t_auth.tzinfo is not None
        e.policy_calls.append(('authorize',session))
        if e.deny:raise RuntimeError('synthetic authority refused')
        if e.change_attempt:session._server_session.transaction_id+=1

    async def persist(db, *, plan, decision, session):
        expected=plan['expected_postimage']; proof=next(r[-1] for r in expected['records'] if r[1]=='care_assignment_proofs')
        ack=await db.care_assignment_proofs.update_one({'_id':proof['_id'],'authorization':None},
            {'$set':{'authorization':decision}},session=session)
        if ack.modified_count!=1:raise RuntimeError('authorization slot mismatch')
        e.policy_calls.append(('persist',session))

    b.identity._CARE_POLICIES=MappingProxyType({
        'A1':ident._CarePolicy('synthetic-a1:v1','mutation',prepare,verify,authorize,persist),
        'R1':ident._CarePolicy('synthetic-r1:v1','read',prepare,verify,authorize,None),
    })


def stage(b,e):
    return b.care.stage_hay_assignment(e.db,original=e.original,operation=e.op,
        raw_data=e.data,session=e.session,view=e.view)


def read(b,e):
    return b.care.prepare_hay_receipt(e.db,original_reader=e.original,
        locator=e.op['receipt_key'],session=e.session,view=e.view)


def test_same_session_atomic_record_inventory_and_buffered_commit_release(bundle):
    e=environment(bundle);admit_synthetic(bundle,e);e.db.calls=[]
    pending=run(stage(bundle,e))
    assert type(pending) is bundle.identity._CareHandle
    expected=['care_instruction_bindings','care_instruction_versions','care_instruction_selections','task_templates','tasks','tasks','tasks','task_events','task_events','task_events','care_assignment_proofs','care_hay_owner_notices','audit_log']
    assert [c for c,op,_,s in e.db.calls if op=='insert']==expected
    assert all(s is e.session for c,op,q,s in e.db.calls)
    proof=e.db.care_assignment_proofs.rows[0]
    assert proof['authorization']['action']=='A1'
    assert proof['authorization']['operation'][0]=='actor-a'
    assert len(proof['task_ids'])==len(proof['event_ids'])==3
    assert e.db.audit_log.rows[0]['id']==e.plan['audit_id']
    assert e.db.audit_log.rows[0]['action']=='care.hay_assignment.created'
    assert e.db.audit_log.rows[0]['actor_user_id']=='actor-a'
    assert all(t['status']=='scheduled' for t in e.db.tasks.rows)
    assert e.db[bundle.commands.COLLECTION].rows[0]['state']=='pending'
    # Simulated driver outcome, not a real Mongo commit.
    e.session.in_transaction=False
    result=bundle.care.resolve_hay_decision(e.db,pending=pending,session=e.session,outcome='committed')
    assert result==proof['result'] and result['created']==3
    with pytest.raises(bundle.identity.CareAuthorityUnavailable):
        bundle.care.resolve_hay_decision(e.db,pending=pending,session=e.session,outcome='committed')


@pytest.mark.parametrize('outcome',['aborted','unknown'])
def test_no_visible_result_on_noncommitted_driver_outcome(bundle,outcome):
    e=environment(bundle);admit_synthetic(bundle,e);pending=run(stage(bundle,e))
    e.session.in_transaction=False
    assert bundle.care.resolve_hay_decision(e.db,pending=pending,session=e.session,outcome=outcome) is None
    # Fake memory is not rolled back; actual owner must abort the native attempt.


@pytest.mark.parametrize('collection',['care_instruction_bindings','care_instruction_versions','care_instruction_selections','task_templates','tasks','task_events','care_assignment_proofs','audit_log'])
def test_any_staged_write_failure_prevents_finalization_and_requires_abort(bundle,collection):
    e=environment(bundle);admit_synthetic(bundle,e);e.db.fail_insert=collection
    with pytest.raises(RuntimeError,match='synthetic insert failure'):run(stage(bundle,e))
    assert not e.policy_calls
    assert not bundle.identity._CARE_CONTEXTS


def test_unacknowledged_insert_is_not_a_receipt(bundle):
    e=environment(bundle);admit_synthetic(bundle,e);e.db.insert_ack=False
    with pytest.raises(bundle.care.CareAssignmentHeld,match='staged_write_unconfirmed'):run(stage(bundle,e))
    assert not e.policy_calls


@pytest.mark.parametrize('which',['w1','principal','a1','guard'])
def test_each_unbound_contract_denies_without_domain_insert(bundle,which):
    e=environment(bundle);admit_synthetic(bundle,e)
    if which=='w1':bundle.care._W1_BINDINGS=()
    elif which=='principal':bundle.memberships._PRINCIPAL_BINDINGS=MappingProxyType({})
    elif which=='a1':bundle.identity._CARE_POLICIES=MappingProxyType({})
    else:bundle.commands._DOMAIN_GUARD_BINDINGS=()
    e.db.calls=[]
    with pytest.raises((RuntimeError,HTTPException)):run(stage(bundle,e))
    assert not any(op=='insert' for _,op,_,_ in e.db.calls)


@pytest.mark.parametrize('change',['session','view','guard_revision','completed','horse','existing'])
def test_scope_prestate_and_participating_attempt_mismatch_hold(bundle,change):
    e=environment(bundle);admit_synthetic(bundle,e)
    if change=='session':e.session.client=object()
    elif change=='view':e.view.session=Session(e.db)
    elif change=='guard_revision':e.db[bundle.commands.COLLECTION].rows[0]['_domain_guard_revision']=0
    elif change=='completed':e.db[bundle.commands.COLLECTION].rows[0]['state']='completed'
    elif change=='horse':e.db.horses.rows[0]['name']='Changed'
    else:e.db.task_templates.rows.append({'_id':'existing','barn_id':'barn-a','feed_horse_id':'horse-a','feed_template_id':'meal-a'})
    e.db.calls=[]
    with pytest.raises((RuntimeError,HTTPException,AssertionError)):run(stage(bundle,e))
    assert not any(op=='insert' for _,op,_,_ in e.db.calls)


@pytest.mark.parametrize('mutation',['bool_window','bool_quantity','other_horse'])
def test_self_consistent_foreign_frozen_winner_is_rejected_before_writes(bundle,mutation):
    changes = {'producer_input': {'meal':'morning','hay_type':'synthetic hay','hay_lbs':1.0}} if mutation=='bool_quantity' else {}
    e=environment(bundle,**changes);admit_synthetic(bundle,e)
    row=e.db[bundle.commands.COLLECTION].rows[0]
    if mutation=='bool_window':row['operation_plan']['window_minutes_before']=False
    elif mutation=='bool_quantity':row['operation_plan']['source']['content']['hay_lbs']=True
    else:row['operation_plan']['horse_id']='other-horse'
    row['operation_plan_digest']=bundle.commands._plan_snapshot(row['operation_plan'],e.op['receipt_key'])['digest']
    e.db.calls=[]
    with pytest.raises(bundle.care.CareAssignmentHeld,match='frozen_plan_changed'):run(stage(bundle,e))
    assert not any(op=='insert' for _,op,_,_ in e.db.calls)


@pytest.mark.parametrize('fault',['authority','attempt'])
def test_late_authority_or_attempt_change_cannot_release_result(bundle,fault):
    e=environment(bundle);admit_synthetic(bundle,e)
    if fault=='authority':e.deny=True
    else:e.change_attempt=True
    with pytest.raises(RuntimeError):run(stage(bundle,e))
    assert not any(name=='persist' for name,_ in e.policy_calls)
    assert e.db.care_assignment_proofs.rows[0]['authorization'] is None


def test_r1_current_reader_and_historical_proof_without_current_source_replay(bundle):
    e=environment(bundle);admit_synthetic(bundle,e);pending=run(stage(bundle,e))
    e.session.in_transaction=False
    bundle.care.resolve_hay_decision(e.db,pending=pending,session=e.session,outcome='committed')
    old_auth=copy.deepcopy(e.db.care_assignment_proofs.rows[0]['authorization'])
    e.session=Session(e.db);e.view=View(e.session)
    e.db.users.rows.append({'_id':'physical-reader','id':'reader-b','barn_id':'barn-a','role':'synthetic-role','_care_authority_guard_rev':Int64(0)})
    e.original=bundle.identity.PrincipalContext('reader-b',None,'barn-a','synthetic-role','barn-a','synthetic-role')
    e.db.feed_templates.rows=[];e.db.onboarding_command_receipts.rows=[];e.db.calls=[]
    read_pending=run(read(bundle,e))
    assert not any(c in {'feed_templates','onboarding_command_receipts'} for c,_,_,_ in e.db.calls)
    assert not any(op=='insert' for _,op,_,_ in e.db.calls)
    assert e.db.care_assignment_proofs.rows[0]['authorization']==old_auth
    e.session.in_transaction=False
    assert bundle.care.resolve_hay_decision(e.db,pending=read_pending,session=e.session,outcome='committed')==e.db.care_assignment_proofs.rows[0]['result']


@pytest.mark.parametrize('fault',['unbound','denied','wrong_proof','missing_decision'])
def test_r1_fail_closed_never_replays_assignment(bundle,fault):
    e=environment(bundle);admit_synthetic(bundle,e);run(stage(bundle,e))
    if fault=='unbound':bundle.identity._CARE_POLICIES=MappingProxyType({})
    elif fault=='denied':e.deny=True
    elif fault=='wrong_proof':e.db.care_assignment_proofs.rows[0]['operation']['receipt_key']['request_id']='different'
    else:e.db.care_assignment_proofs.rows[0]['authorization']=None
    e.db.calls=[]
    with pytest.raises((RuntimeError,HTTPException)):run(read(bundle,e))
    assert not any(op=='insert' for _,op,_,_ in e.db.calls)


def test_r1_boolean_created_is_not_integer_one(bundle):
    e=environment(bundle,effective_from='2026-10-26T00:00:00Z')
    admit_synthetic(bundle,e);run(stage(bundle,e))
    assert e.db.care_assignment_proofs.rows[0]['result']['created']==1
    e.db.care_assignment_proofs.rows[0]['result']['created']=True
    e.db.calls=[]
    with pytest.raises(bundle.care.CareAssignmentHeld,match='canonical_assignment_proof_unconfirmed'):
        run(read(bundle,e))
    assert not any(op=='insert' for _,op,_,_ in e.db.calls)


@pytest.mark.parametrize('marker',[None,'binding-a'])
def test_legacy_read_write_retire_and_materializer_hold_marked_records(bundle,marker):
    e=environment(bundle)
    e.db.task_templates.rows=[{'_id':'template','id':'template','tenant_id':'default','barn_id':'barn-a','category':'feed','active':True,'feed_horse_id':'horse-a','feed_template_id':'meal-a','care_instruction_binding_id':marker}]
    view=run(bundle.feed.horse_feed_view(e.db,barn_id='barn-a',horse={'id':'horse-a'}))
    # The Feed tab still opens; the marked meal is shown held, not restated.
    assert view['meals'][0]['care_assignment_held'] is True and view['meals'][0]['ration'] is None
    operations=[
        bundle.feed.set_horse_meal(e.db,object(),user={},barn_id='barn-a',horse={'id':'horse-a'},feed_template={'id':'meal-a'},on=True),
        bundle.feed.retire_meal(e.db,barn_id='barn-a',feed_template_id='meal-a'),
        bundle.engine.TaskEngine(e.db).materialize_template(e.db.task_templates.rows[0]),
    ]
    for operation in operations:
        with pytest.raises((bundle.care.CareAssignmentHeld,HTTPException)):run(operation)
    assert not any(op in {'insert','update'} for _,op,_,_ in e.db.calls)


def test_ordinary_materializer_not_starved_by_500_care_rows(bundle):
    e=environment(bundle);engine=bundle.engine.TaskEngine(e.db)
    e.db.task_templates.rows=[{'tenant_id':'default','active':True,'id':str(i),'care_instruction_binding_id':'x'} for i in range(500)]
    e.db.task_templates.rows.append({'tenant_id':'default','active':True,'id':'ordinary'})
    seen=[]
    async def materialize(template):seen.append(template['id']);return 1
    engine.materialize_template=materialize
    assert run(engine.materialize_all())==1 and seen==['ordinary']
    assert any(q.get('care_instruction_binding_id')=={'$exists':False} for c,op,q,s in e.db.calls if op=='find')


def test_ordinary_feed_projection_still_reports_legacy_meal(bundle):
    e=environment(bundle)
    result=run(bundle.feed.horse_feed_view(e.db,barn_id='barn-a',horse={'id':'horse-a'}))
    assert result['meals'][0]['time']=='07:00'
    assert result['meals'][0]['on_schedule'] is False


@pytest.mark.parametrize('method',['PATCH','DELETE'])
def test_generic_template_route_refuses_care_marker_before_writes(bundle,method):
    e=environment(bundle)
    e.db.task_templates.rows=[{'id':'template-a','tenant_id':'default','barn_id':'barn-a','care_instruction_binding_id':None}]
    # Explicit synthetic entry admission only; not an assertion about real roles.
    def admitted(user):assert user=={'id':'synthetic-router-actor','barn_id':'barn-a'}
    bundle.engine.barn_scope.require_barn_lead=admitted
    async def principal():raise AssertionError('Dependency execution not admitted')
    router=bundle.engine.build_router(e.db,principal)
    endpoint=next(r.endpoint for r in router.routes if r.path=='/task-templates/{tpl_id}' and method in r.methods)
    kwargs={'tpl_id':'template-a','user':{'id':'synthetic-router-actor','barn_id':'barn-a'},'_active':None}
    if method=='PATCH':kwargs['body']=bundle.engine.TaskTemplateIn(category='feed',title='Synthetic')
    with pytest.raises(HTTPException) as error:run(endpoint(**kwargs))
    assert error.value.status_code==409
    assert not any(op in {'insert','update'} for _,op,_,_ in e.db.calls)
