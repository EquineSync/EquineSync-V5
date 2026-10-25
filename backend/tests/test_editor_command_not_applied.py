"""Dormant P0 transport contracts with fixed in-memory operations and proof.

No application/auth/provider import, real storage, HTTP service or global core
replacement. The qualified isolated run installs refusal hooks before importing
FastAPI/PyMongo; ordinary CI does not install process-wide hooks. Fake policy
below exercises dispatch; it is
not an implementation of Identity/HLC/Provider authority or Mongo durability.
"""
import asyncio
import builtins
import copy
from contextlib import contextmanager
import importlib.util
import os
from pathlib import Path
import sys
import types
import uuid


def _install_isolated_refusal_guard():
    """Fail loud in the dedicated P0 process; this is not an OS sandbox.

    Pytest's own startup precedes test-module collection. These hooks cover the
    subsequent FastAPI/PyMongo imports and selected cases, not that earlier
    startup. Anonymous AF_UNIX socketpairs used by asyncio remain available.
    The audit hook is disabled at exit (Python cannot remove an audit hook),
    and the previously empty profile slot is restored. No modules are replaced.
    """
    import atexit
    import socket
    import threading

    if sys.getprofile() is not None or threading.getprofile() is not None:
        raise RuntimeError("P0 isolated run requires an unused profile slot")
    enabled = True

    def refuse(operation):
        raise RuntimeError("P0 isolated run forbids " + operation)

    def audit(event, args):
        if not enabled:
            return
        if event == "socket.__new__":
            _, family, kind, protocol = args
            if family != socket.AF_UNIX or kind != socket.SOCK_STREAM or protocol != 0:
                refuse("non-anonymous network sockets")
        elif event.startswith("socket."):
            # __new__ above is the only admitted socket audit event. This
            # refuses connect, bind, sendto/sendmsg and name resolution.
            refuse(event)
        elif event in {"subprocess.Popen", "os.system", "os.posix_spawn",
                       "os.fork", "os.forkpty", "os.exec", "os.spawn",
                       "sqlite3.connect", "ctypes.dlopen", "ctypes.dlsym"}:
            refuse(event)

    def profile(frame, event, arg):
        if enabled and event == "call":
            module = frame.f_globals.get("__name__", "")
            constructor = frame.f_code.co_name in {"__init__", "__new__"}
            if constructor and (module.startswith("pymongo.") or module.startswith("motor.")):
                owner = frame.f_code.co_qualname.split(".")[0]
                if owner in {"MongoClient", "AsyncMongoClient", "AgnosticClient"}:
                    refuse("real database client construction")

    def cleanup():
        nonlocal enabled
        enabled = False
        if sys.getprofile() is profile:
            sys.setprofile(None)
        if threading.getprofile() is profile:
            threading.setprofile(None)

    sys.addaudithook(audit)
    sys.setprofile(profile)
    threading.setprofile(profile)
    atexit.register(cleanup)
    return profile


_ISOLATED_PROFILE = None
if os.environ.get("EQUINESYNC_D07_ISOLATED") == "1":
    _ISOLATED_PROFILE = _install_isolated_refusal_guard()

import pytest
from fastapi import APIRouter, HTTPException, Request, Response
from pymongo.errors import DuplicateKeyError


USER = {"id": "actor-a", "barn_id": "barn-a"}
ADAPTER = "synthetic_domain"
ACTION = "decide"
MISSING = object()
ALLOWED_IMPORTS = frozenset({
    ("hashlib", (), 0), ("json", (), 0),
    ("datetime", ("datetime", "timezone"), 0),
    ("weakref", ("WeakKeyDictionary",), 0),
    ("bson.int64", ("Int64",), 0),
    ("fastapi", ("Depends", "HTTPException", "Request", "Response"), 0),
    ("pydantic", ("BaseModel", "ConfigDict", "Field", "ValidationError"), 0),
    ("pymongo.errors", ("DuplicateKeyError",), 0),
})


@contextmanager
def load_wrapper():
    name = "_editor_domain_private_" + uuid.uuid4().hex
    path = Path(__file__).parents[1] / "core" / "editor_commands.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    tenancy = types.ModuleType(name + "_tenancy")
    tenancy.resolve_barn_id = lambda user: user.get("barn_id")
    audit = types.ModuleType(name + "_audit")
    module._test_audit = audit
    original_import = builtins.__import__

    def local_import(name, globals=None, locals=None, fromlist=(), level=0):
        key = (name, tuple(fromlist or ()), level)
        if key == ("core.tenancy", ("resolve_barn_id",), 0):
            return tenancy
        if key == ("core", ("audit",), 0):
            return types.SimpleNamespace(audit=audit)
        if key not in ALLOWED_IMPORTS:
            raise ImportError("Unadmitted direct wrapper import: " + repr(key))
        return original_import(name, globals, locals, fromlist, level)

    module.__builtins__ = dict(vars(builtins), __import__=local_import)
    if sys.modules.setdefault(name, module) is not module:
        raise RuntimeError("Private module name collision")
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        if sys.modules.get(name) is module:
            del sys.modules[name]


@pytest.fixture
def wrapper():
    with load_wrapper() as module:
        yield module


@pytest.fixture(autouse=True)
def isolated_guard_integrity():
    if _ISOLATED_PROFILE is not None:
        import threading
        assert sys.getprofile() is _ISOLATED_PROFILE
        assert threading.getprofile() is _ISOLATED_PROFILE
    yield
    if _ISOLATED_PROFILE is not None:
        assert sys.getprofile() is _ISOLATED_PROFILE
        assert threading.getprofile() is _ISOLATED_PROFILE


def run(awaitable):
    return asyncio.run(awaitable)


def request():
    return Request({"type": "http", "method": "POST", "path": "/synthetic", "headers": []})


def command_body(m, **changes):
    value = dict(request_id='request-d07', base_version='baseline-original',
                 context=dict(subject_id='subject', record_id='record', source_version='v1'), data={'name':'private'})
    value.update(changes)
    return m.Command.model_validate(value)


def witness(row):
    return dict(schema='admin_action_not_applied/v1',receipt_id=row['_id'],proof_key=row['_id'],
        **{k:copy.deepcopy(row[k]) for k in ('request_id','adapter','action','actor_id','barn_id','context','base_version')},
        editor_fingerprint=row['fingerprint'],canonical_fingerprint='b'*64,claim_id='claim-native',action_id='action-native',
        canonical_action='synthetic.refuse',resource_type='synthetic',resource_id='resource',
        reason='intent_refused',sealed_at='2026-10-24T00:00:00+00:00')


class Store:
    def __init__(self):
        self.row=None;self.updates=[];self.mode='normal';self.mutate=None;self.failed_reads=False
    async def find_one(self,query,**kwargs):
        if self.failed_reads:raise OSError('synthetic read failed')
        if self.row is None or any(self.row.get(k)!=v for k,v in query.items()):return None
        return copy.deepcopy(self.row)
    async def insert_one(self,row):
        assert self.row is None
        self.row=copy.deepcopy(row)
    async def update_one(self,query,update,**kwargs):
        self.updates.append((copy.deepcopy(query),copy.deepcopy(update)))
        if self.mode=='before':raise OSError('not applied')
        if self.mode=='read_failed':self.failed_reads=True;raise OSError('uncertain')
        if self.mutate:self.mutate(self.row,update)
        matches=all(self.row.get(k)==v for k,v in query.items() if k!='$expr')
        if matches:
            self.row.update(copy.deepcopy(update['$set']))
        if self.mode=='after':raise OSError('landed, acknowledgement lost')
        return types.SimpleNamespace(matched_count=int(matches),acknowledged=True)


class Harness:
    def __init__(self,m,*,opted=True):
        self.m=m;self.store=Store();self.db={m.COLLECTION:self.store};self.events=[];self.executions=0
        self.positive=None;self.positive_error=None;self.seal=None;self.read_error=None;self.mutate_callback=False;self.allowed=True
        self.result={'id':'effect'};self.execute_mode='success';self.exception_witness=None
        self.router=APIRouter()
        async def user():return USER
        async def authorize(db,user,context):
            self.events.append('authorize')
            if not self.allowed:raise HTTPException(403,'synthetic denial')
        async def reconcile(user,context,row):
            self.events.append(('positive',copy.deepcopy(user),copy.deepcopy(row)))
            if self.positive_error:raise self.positive_error
            return copy.deepcopy(self.positive)
        async def seal(db,user,row):
            assert db is self.db
            self.events.append(('seal',copy.deepcopy(user),copy.deepcopy(row)))
            if self.read_error:raise self.read_error
            output=copy.deepcopy(self.seal)
            if self.mutate_callback:row['context']['record_id']='tampered';row['fingerprint']='c'*64
            return output
        async def execute(parsed,request,user,context,base,request_id):
            self.executions+=1
            if self.execute_mode=='refuse':
                self.seal=self.exception_witness or witness(self.store.row)
                raise m.CommandNotApplied(self.seal)
            if self.execute_mode=='unknown':raise OSError('after potential effect')
            return self.result
        m.register_editor_command(self.router,db=self.db,get_current_user=user,adapter=ADAPTER,action=ACTION,model=dict,
            authorize=authorize,execute=execute,reconcile=reconcile,**({'not_applied':seal} if opted else {}))
        self.post=next(r.endpoint for r in self.router.routes if 'POST' in r.methods)
        self.get=next(r.endpoint for r in self.router.routes if 'GET' in r.methods)
    def seed(self,state='pending'):
        b=command_body(self.m);context={'adapter':ADAPTER,**b.context.model_dump()}
        self.store.row={**self.m.identity(USER,ADAPTER,ACTION,b.request_id),'context':context,
            'fingerprint':self.m.version({'context':context,'data':b.data,'base_version':b.base_version}),
            'base_version':b.base_version,'state':state}
        if state=='completed':self.store.row['result']={'id':'effect'}
        return self.store.row
    def reject(self):
        row=self.seed();self.seal=witness(row)
        row.update(state='rejected',rejection_code='command_not_applied',retry_with_new_request=True,
                   no_effect_proof=self.m._not_applied_proof(self.seal),rejected_at='2026-10-24T01:00:00Z')
        return row
    def read(self):return run(self.get('request-d07',Response(),USER))
    def submit(self,**changes):return run(self.post(command_body(self.m,**changes),request(),Response(),USER))


def held(call,reason=None):
    with pytest.raises(HTTPException) as error:call()
    assert error.value.status_code==409
    assert error.value.detail['code']=='editor_receipt_pending'
    if reason:assert error.value.detail['reason']==reason


@pytest.mark.parametrize('bad', ['noncallable','no_reconcile','bad_reconcile','protected','domain'])
def test_S01_registration_rejects_before_routes(wrapper,bad):
    router=APIRouter()
    async def callback(*args):return None
    args=dict(db={},get_current_user=callback,adapter=ADAPTER,action=ACTION,model=dict,authorize=callback,execute=callback,
              reconcile=callback,not_applied=callback)
    args.update({'noncallable':{'not_applied':True},'no_reconcile':{'reconcile':None},
                 'bad_reconcile':{'reconcile':True},'protected':{'protected_receipt_handler':callback},
                 'domain':{'receipt_handler':callback}}[bad])
    with pytest.raises(ValueError):wrapper.register_editor_command(router,**args)
    assert router.routes==[]


@pytest.mark.parametrize('path',['read','submit'])
def test_S02_authority_precedes_all_evidence_and_no_effect(wrapper,path):
    h=Harness(wrapper);h.seed();h.allowed=False
    with pytest.raises(HTTPException) as e:getattr(h,path)()
    assert e.value.status_code==403 and h.events==['authorize'] and h.executions==0 and not h.store.updates


FIELDS=('schema','receipt_id','proof_key','request_id','adapter','action','actor_id','barn_id','editor_fingerprint','context',
        'base_version','claim_id','action_id','canonical_action','resource_type','resource_id','canonical_fingerprint','reason','sealed_at')
@pytest.mark.parametrize('field',FIELDS)
@pytest.mark.parametrize('mutation',['missing','wrong_type'])
def test_S03_each_missing_or_wrong_type_witness_field_holds(wrapper,field,mutation):
    h=Harness(wrapper);row=h.seed();h.seal=witness(row)
    if mutation=='missing':del h.seal[field]
    else:h.seal[field]=[]
    held(h.read);assert not h.store.updates and h.executions==0


@pytest.mark.parametrize('field',['receipt_id','proof_key','request_id','adapter','action','actor_id','barn_id','editor_fingerprint','base_version'])
def test_S03_each_editor_binding_mismatch_holds(wrapper,field):
    h=Harness(wrapper);h.seal=witness(h.seed());h.seal[field]='a'*64 if field in {'receipt_id','proof_key','editor_fingerprint'} else 'different'
    held(h.read);assert not h.store.updates


@pytest.mark.parametrize('mutation',['extra','context_extra','context_missing_null','context_mismatch','context_source_type','uppercase_hash',
    'oversize','blank_claim','blank_action','empty_base','naive_time','invalid_time','oversize_time','bad_reason','bad_schema','numeric_id'])
def test_S03_closed_bounds_and_no_coercion(wrapper,mutation):
    h=Harness(wrapper);h.seal=witness(h.seed());w=h.seal
    if mutation=='extra':w['raw']='private'
    elif mutation=='context_extra':w['context']['x']=None
    elif mutation=='context_missing_null':del w['context']['record_id']
    elif mutation=='context_mismatch':w['context']['record_id']='other'
    elif mutation=='context_source_type':w['context']['source_version']=1
    elif mutation=='uppercase_hash':w['canonical_fingerprint']='A'*64
    elif mutation=='oversize':w['claim_id']='x'*257
    elif mutation=='blank_claim':w['claim_id']=' '
    elif mutation=='blank_action':w['canonical_action']=' '
    elif mutation=='empty_base':w['base_version']=''
    elif mutation=='naive_time':w['sealed_at']='2026-10-24T00:00:00'
    elif mutation=='invalid_time':w['sealed_at']='tomorrow'
    elif mutation=='oversize_time':w['sealed_at']='x'*65
    elif mutation=='bad_reason':w['reason']='not_known'
    elif mutation=='bad_schema':w['schema']='v0'
    elif mutation=='numeric_id':w['resource_id']=123
    held(h.read);assert not h.store.updates


def test_S04_exception_and_callback_are_detached(wrapper):
    h=Harness(wrapper);original=witness(h.seed());error=wrapper.CommandNotApplied(original)
    original['context']['record_id']='changed';error.witness['claim_id']='changed'
    assert error.witness['context']['record_id']=='record' and error.witness['claim_id']=='claim-native'
    h.seal=error.witness;h.mutate_callback=True
    result=h.read();assert result['retry_with_new_request'] is True
    assert h.store.row['context']['record_id']=='record'
    callbacks=[e for e in h.events if isinstance(e,tuple)];assert all(e[1]==USER for e in callbacks)


def test_S05_immediate_refusal_exact_cas_hidden_proof_and_separate_hashes(wrapper):
    h=Harness(wrapper);h.execute_mode='refuse';result=h.submit()
    assert result=={'state':'rejected','request_id':'request-d07','adapter':ADAPTER,'action':ACTION,
                   'rejection_code':'command_not_applied','retry_with_new_request':True,
                   'message':'Nothing was saved by this action. Submit it again.'}
    assert h.seal['canonical_fingerprint']!=h.seal['editor_fingerprint']
    assert set(h.store.row['no_effect_proof'])=={'schema','claim_id','action_id','reason','sealed_at'}
    assert len(h.store.updates)==1 and h.executions==1
    q,update=h.store.updates[0]
    assert set(q)=={'_id','actor_id','barn_id','request_id','adapter','action','fingerprint','context','base_version','state','$expr'}
    assert q['state']=='pending' and q['fingerprint']==h.store.row['fingerprint']
    assert len(q['$expr']['$and'])==10
    assert set(update['$set'])=={'state','rejection_code','retry_with_new_request','no_effect_proof','rejected_at'}


@pytest.mark.parametrize('mode',['no_opt_in','no_seal','error','malformed','different_assertion'])
def test_S06_typed_assertion_cannot_authorize_release_alone(wrapper,mode):
    h=Harness(wrapper,opted=mode!='no_opt_in');h.execute_mode='refuse'
    if mode=='error':h.read_error=wrapper.CommandEvidenceUnavailable('unread')
    if mode in {'no_seal','malformed','different_assertion'}:
        # Read-only observer changes the supplied seal after the assertion was frozen.
        old=h.post
        async def replace_execute(parsed,request,user,context,base,request_id):pass
        original_cls=wrapper.CommandNotApplied
        class Changed(original_cls):
            def __init__(self,value):
                super().__init__(value)
                if mode=='no_seal':h.seal=None
                elif mode=='malformed':h.seal={'bad':True}
                else:h.seal['claim_id']='different-valid-claim'
        wrapper.CommandNotApplied=Changed
    held(h.submit);assert h.store.row['state']=='pending' and not h.store.updates


@pytest.mark.parametrize('path',['read','submit','fresh_refusal','fresh_success'])
def test_S07_contradiction_before_any_terminal_write(wrapper,path):
    h=Harness(wrapper);h.positive={'state':'completed','result':{'id':'effect'}}
    if path in {'read','submit'}:h.seal=witness(h.seed())
    elif path=='fresh_refusal':h.execute_mode='refuse'
    else:
        row=h.seed();h.seal=witness(row);h.store.row=None
    held(h.read if path=='read' else h.submit,'integrity_review')
    assert not h.store.updates and h.store.row['state']=='pending'


@pytest.mark.parametrize('positive',[None,{},False,{'state':'pending'},{'state':'completed','result':{}},{'state':'completed','result':{'notes':'private'}}])
def test_S08_unknown_or_absent_positive_never_executes(wrapper,positive):
    h=Harness(wrapper);h.seed();h.positive=positive
    if positive is None:assert h.read()['state']=='pending'
    else:held(h.read)
    assert h.executions==0 and not h.store.updates


def test_S08_positive_and_authoritative_no_seal_completes(wrapper):
    h=Harness(wrapper);h.seed();h.positive={'state':'completed','result':{'id':'effect'}}
    assert h.read()['result']=={'id':'effect'} and h.executions==0 and len(h.store.updates)==1


@pytest.mark.parametrize('mode',['before','after','read_failed'])
def test_S09_uncertain_cas_requires_exact_readback(wrapper,mode):
    h=Harness(wrapper);h.seal=witness(h.seed());h.store.mode=mode
    if mode=='after':assert h.read()['state']=='rejected'
    else:held(h.read)
    assert len(h.store.updates)==1 and h.executions==0
    if mode=='before':assert h.store.row['state']=='pending'


@pytest.mark.parametrize('race',['identical','completed','fingerprint','context','base_version','proof','flag','timestamp'])
def test_S10_concurrent_terminal_readback_is_exact(wrapper,race):
    h=Harness(wrapper);h.seal=witness(h.seed())
    def mutate(row,update):
        row.update(copy.deepcopy(update['$set']));row['rejected_at']='2026-10-23T00:00:00Z'
        if race=='completed':row.update(state='completed',result={'id':'effect'})
        elif race=='fingerprint':row['fingerprint']='c'*64
        elif race=='context':row['context']['record_id']='other'
        elif race=='base_version':row['base_version']='other'
        elif race=='proof':row['no_effect_proof']['claim_id']='other'
        elif race=='flag':row['retry_with_new_request']=1
        elif race=='timestamp':row['rejected_at']='bad'
    h.store.mutate=mutate
    if race=='identical':assert h.read()['state']=='rejected'
    else:held(h.read,'integrity_review' if race=='completed' else None)
    assert len(h.store.updates)==1


def test_S11_completion_racing_rejection_holds_without_overwrite(wrapper):
    h=Harness(wrapper);h.seed();h.positive={'state':'completed','result':{'id':'effect'}}
    def mutate(row,update):row.update(state='rejected',rejection_code='command_not_applied')
    h.store.mutate=mutate;held(h.read,'integrity_review');assert h.store.row['state']=='rejected'


def test_S12_lost_reply_recovery_and_same_request_never_reexecute(wrapper):
    h=Harness(wrapper);h.execute_mode='refuse';first=h.submit()
    assert h.read()==h.submit()==first and h.executions==1 and len(h.store.updates)==1
    with pytest.raises(HTTPException) as e:h.submit(data={'name':'changed'})
    assert e.value.detail['code']=='editor_command_mismatch'
    h.store.row=None
    with pytest.raises(HTTPException) as e:h.read()
    assert e.value.status_code==404 and h.executions==1


@pytest.mark.parametrize('state',['completed','rejected'])
def test_S13_cached_terminal_contradiction_never_rewrites(wrapper,state):
    h=Harness(wrapper)
    if state=='completed':h.seal=witness(h.seed('completed'))
    else:h.reject();h.positive={'state':'completed','result':{'id':'effect'}}
    old=copy.deepcopy(h.store.row);held(h.read,'integrity_review');assert h.store.row==old and not h.store.updates


@pytest.mark.parametrize('mode',['missing','error','mismatch'])
def test_S13_cached_rejection_requires_current_confirmation(wrapper,mode):
    h=Harness(wrapper);h.reject()
    if mode=='missing':h.seal=None
    elif mode=='error':h.read_error=OSError('not read')
    else:h.seal['context']['record_id']='wrong'
    held(h.read);assert not h.store.updates


def test_S14_public_view_default_off_and_strict_flag(wrapper):
    h=Harness(wrapper);h.reject()
    assert 'retry_with_new_request' not in wrapper.receipt_view(h.store.row)
    h.store.row['retry_with_new_request']=1
    with pytest.raises(wrapper.CommandEvidenceUnavailable):wrapper.receipt_view(h.store.row,not_applied_validated=True)


def test_S15_non_opted_success_and_pending_reconciliation_unchanged(wrapper):
    h=Harness(wrapper,opted=False);assert h.submit()['result']=={'id':'effect'}
    assert not any(isinstance(e,tuple) and e[0]=='seal' for e in h.events)
    h=Harness(wrapper,opted=False);h.seed();h.positive={'state':'completed','result':{'id':'legacy'}}
    assert h.read()['result']=={'id':'legacy'} and h.executions==0


@pytest.mark.parametrize('code,adapter',[('invoice_claim_not_acquired','financial_reconciliation'),('lesson_completion_not_applied','lesson_completion')])
def test_S15_existing_rejection_views_preserved(wrapper,code,adapter):
    row={'state':'rejected','request_id':'request-legacy','adapter':adapter,'action':'adjust','rejection_code':code}
    assert wrapper.receipt_view(row)['requires_source_review'] is True
    assert 'retry_with_new_request' not in wrapper.receipt_view(row)

@pytest.mark.parametrize('result',[{'id':'different'},{'notes':'private'},{'id':'x'*17000},{},None])
def test_S11_completed_winner_requires_exact_bounded_effect_result(wrapper,result):
    h=Harness(wrapper);h.seed();h.positive={'state':'completed','result':{'id':'effect'}}
    def mutate(row,update):row.update(state='completed',result=copy.deepcopy(result))
    h.store.mutate=mutate;held(h.read);assert len(h.store.updates)==1


@pytest.mark.parametrize('status',[403,409,500])
@pytest.mark.parametrize('observer',['read_error','positive_error'])
def test_S06_callback_cannot_spoof_public_integrity_envelope(wrapper,status,observer):
    h=Harness(wrapper);h.seed()
    setattr(h,observer,HTTPException(status,{'reason':'integrity_review','private':'secret'},headers={'Private':'secret'}))
    with pytest.raises(HTTPException) as error:h.read()
    assert error.value.status_code==409 and error.value.detail['code']=='editor_receipt_pending'
    assert 'private' not in str(error.value.detail) and not error.value.headers

@pytest.mark.parametrize('value',[True,1.0])
def test_S11_completed_result_type_substitution_holds(wrapper,value):
    h=Harness(wrapper);h.seed();h.positive={'state':'completed','result':{'count':1}}
    def mutate(row,update):row.update(state='completed',result={'count':value})
    h.store.mutate=mutate;held(h.read)

@pytest.mark.parametrize('changed',[False,True])
def test_S15_audit_refresh_preserves_checked_effect_not_new_business_result(wrapper,changed):
    h=Harness(wrapper);row=h.seed('completed')
    row['result']={'id':'effect','audit_action_id':'audit-original','audit_outcome_recorded':None,'audit_outcome':'uncertain'}
    async def audit_status(action_id):
        assert action_id=='audit-original'
        return {'audit_action_id':action_id,'audit_outcome_recorded':True,'audit_outcome':'completed'}
    wrapper._test_audit.outcome_status=audit_status
    if changed:
        def mutate(row,update):
            update['$set']['result']['id']='other-effect'
        h.store.mutate=mutate;held(h.read)
    else:
        result=h.read()['result'];assert result['id']=='effect' and result['audit_outcome_recorded'] is True
    assert h.executions==0 and len(h.store.updates)==1


def test_isolated_guard_refuses_network_and_client_construction_before_io():
    if _ISOLATED_PROFILE is None:
        # Ordinary CI deliberately installs no process-wide guard. That path's
        # case verifies only the inert switch; isolated qualification verifies refusal.
        assert os.environ.get('EQUINESYNC_D07_ISOLATED') != '1'
        return
    import socket
    import threading
    from pymongo import MongoClient
    with pytest.raises(RuntimeError,match='forbids'):socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    try:
        with pytest.raises(RuntimeError,match='real database'):MongoClient('mongodb://synthetic.invalid',connect=False)
    finally:
        # CPython clears a profile function that raises, including expected refusal.
        sys.setprofile(_ISOLATED_PROFILE);threading.setprofile(_ISOLATED_PROFILE)
    assert sys.getprofile() is _ISOLATED_PROFILE
    assert run(asyncio.sleep(0)) is None
