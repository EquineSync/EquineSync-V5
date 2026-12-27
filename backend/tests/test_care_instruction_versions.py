"""W1 synthetic contracts: no app, policy activation or real database.

The private loader executes exact source with explicit unavailable dependencies.
Positive policies/readiness below exist only in newly loaded test modules.
Synthetic storage demonstrates contracts, not Mongo isolation or real policy.
"""
import asyncio
import ast
import builtins
import copy
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace, MappingProxyType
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

_PROFILE = None
if os.environ.get("EQUINESYNC_W1_ISOLATED") == "1":
    _PROFILE = _install_isolated_refusal_guard()

import pytest
from bson.int64 import Int64
from fastapi import HTTPException
from pydantic import ValidationError


def unavailable(*args, **kwargs):
    raise AssertionError("Unadmitted application/authority dependency")


@contextmanager
def private_sources():
    root = Path(__file__).resolve().parents[1]
    deps = Path(os.environ.get("EQUINESYNC_W1_DEPENDENCIES", str(root)))
    prefix = "_w1_private_" + uuid.uuid4().hex
    cache, names = {}, []
    real_import = builtins.__import__
    # Explicit unreachable imports. No generic success fallback or global core replacement.
    seams = {
        "core.tenancy": SimpleNamespace(PRIMARY_BARN_ID="primary", resolve_barn_id=lambda u: u["barn_id"], barn_filter=unavailable),
        "core.community_help": SimpleNamespace(),
        "core.horse_scope": SimpleNamespace(horse_read_filter=unavailable),
        "core.permissions": SimpleNamespace(require=unavailable),
        "core.recovery_access_editors": SimpleNamespace(FORMS={}),
        "core.recovery_transition_editors": SimpleNamespace(FORMS={}),
        "core.barn_scope": SimpleNamespace(require_barn_lead=unavailable),
        "core.account_route_context": SimpleNamespace(resolve_read_facility_barn_id=unavailable),
        "core.barn_clock": SimpleNamespace(barn_zone=unavailable, local_day_bounds=unavailable),
        "core.schedule_conflict": SimpleNamespace(classify_schedule_conflict=unavailable),
        "core.provider_access": SimpleNamespace(is_provider_user=unavailable),
        "core.helpers": SimpleNamespace(iso=lambda d:d.isoformat(), new_id=lambda:str(uuid.uuid4()), now_utc=lambda:datetime.now(timezone.utc)),
    }
    files = {"core."+n: "core/"+n+".py" for n in (
        "care_instruction_versions", "care_editor_commands", "feed_schedule",
        "editor_commands", "recovery_care_editors", "account_memberships", "audit")}
    files.update({"task_engine":"task_engine.py", "routes.horse_feed":"routes/horse_feed.py"})
    external = {"__future__", "asyncio", "hashlib", "json", "copy", "dataclasses", "datetime", "math",
                "zoneinfo", "weakref", "types", "typing", "uuid", "logging", "re", "collections",
                "contextlib", "contextvars", "fastapi", "pydantic", "bson", "pymongo", "dateutil"}

    def load(name):
        if name in seams: return seams[name]
        if name in cache: return cache[name]
        if name not in files: raise ImportError("Unadmitted source: " + name)
        path = root / files[name]
        if not path.exists(): path = deps / files[name]
        if getattr(path.lstat(), 'st_flags', 0) & 0x40000000: raise RuntimeError("Dataless source")
        private = prefix + "_" + name.replace(".", "_")
        module = ModuleType(private); module.__file__ = str(path)
        module.__builtins__ = dict(vars(builtins), __import__=local_import)
        if private in sys.modules: raise RuntimeError("Private collision")
        sys.modules[private] = module; names.append(private); cache[name] = module
        source = path.read_text()
        if name == "core.audit":
            # Only the already-authorized pure factory and its redaction helpers.
            # Exclude core.db, background tasks, record/required_action and every later body.
            tree = ast.parse(source, filename=str(path)); kept = []
            boundary = next(n.end_lineno for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="build_entry")
            funcs = {"_collapse_key", "_is_sensitive_key", "_redact", "_client_meta", "build_entry",
                     # FF-43-R004: the typed context's pure helpers, which build_entry reads with audit_context on.
                     "context_enabled", "_text", "_reference_problem", "context_problem", "_typed_context"}
            constants = {"_SENSITIVE_FRAGMENTS", "_SENSITIVE_EXACT", "_MAX_STR", "_MAX_LIST", "_MAX_DEPTH", "PLATFORM_AUDIT_BARN_ID",
                         "CONTEXT_ENV_VAR", "CONTEXT_FEATURE", "AUTHORITY_KINDS", "_GIVEN_PARTS", "_REFERENCE_KEYS", "logger"}
            # FF-43-R004: the factory reads IDENTITY_FEATURES and the request's correlation id. Those two imports are
            # replaced for this module alone (no other loaded module is admitted os): an empty environment keeps
            # audit_context off, so the factory builds exactly the row it built before.
            module.os = SimpleNamespace(environ={})
            module.audit_correlation_var = ContextVar("_w1_audit_correlation", default=None)
            module.platform_gated = lambda: False   # no platform gate passes here
            replaced = lambda n: ((isinstance(n, ast.Import) and [a.name for a in n.names] == ["os"])
                                  or (isinstance(n, ast.ImportFrom) and n.module == "core.logging_config"))
            for node in tree.body:
                if node.lineno > boundary: continue
                if replaced(node): continue
                if isinstance(node, (ast.Import, ast.ImportFrom)) and not (isinstance(node,ast.ImportFrom) and node.module=="core.db"):
                    kept.append(node)
                elif isinstance(node,ast.FunctionDef) and node.name in funcs: kept.append(node)
                elif isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id in constants for t in node.targets): kept.append(node)
            tree.body = kept
            code = compile(tree,str(path),"exec")
        else: code = compile(source,str(path),"exec")
        exec(code,module.__dict__)
        return module

    def local_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level: raise ImportError("Relative source import not admitted")
        if name == "core": return SimpleNamespace(**{n:load("core."+n) for n in fromlist})
        if name in files or name in seams: return load(name)
        if name.split('.')[0] not in external: raise ImportError("Unadmitted direct import: "+name)
        return real_import(name,globals,locals,fromlist,level)

    try:
        yield SimpleNamespace(load=load, care=load("core.care_instruction_versions"),
            commands=load("core.editor_commands"), identity=load("core.recovery_care_editors"),
            memberships=load("core.account_memberships"), feed=load("core.feed_schedule"),
            engine=load("task_engine"), editors=load("core.care_editor_commands"), route=load("routes.horse_feed"))
    finally:
        for name in reversed(names): sys.modules.pop(name,None)


@pytest.fixture
def bundle():
    with private_sources() as modules: yield modules


@pytest.fixture(autouse=True)
def guard_integrity():
    import threading
    if _PROFILE is not None:
        assert sys.getprofile() is _PROFILE
        assert threading.getprofile() is _PROFILE
    yield
    if _PROFILE is not None:
        assert sys.getprofile() is _PROFILE
        assert threading.getprofile() is _PROFILE


def run(awaitable): return asyncio.run(awaitable)


def raw(**changes):
    # Authored nonclinical fixture. A copied hay amount is not clinical guidance.
    data = {"on":True,"horse_id":"horse-a","meal_id":"meal-a","horse_source_version":"a"*64,
        "producer":{"actor_id":"producer-a","request_id":"save-meal-a","base_version":"new"},
        "producer_input":{"meal":"morning","hay_type":"synthetic hay","hay_lbs":2.0},
        "effective_from":"2026-10-24T00:00:00Z","effective_until":"2026-10-27T00:00:00Z",
        "zone":"America/Chicago","local_time":"07:00","window_minutes_before":0,"window_minutes_after":15,
        "as_of":"2026-10-24T00:00:00Z","horizon":"2026-10-27T00:00:00Z"}
    data.update(changes);return data


MISSING = object()

def matches(row, query):
    # Deliberately model scalar array-element matches, the reviewed resolver hazard.
    for key, expected in query.items():
        if key == "$and":
            if not all(matches(row,q) for q in expected): return False
            continue
        if key == "$expr":
            types = {str:"string",dict:"object",Int64:"long"}
            for clause in expected["$and"]:
                left,right = clause["$eq"]
                assert set(left)=={"$type"}
                if types.get(type(row.get(left["$type"][1:]))) != right: return False
            continue
        value = row.get(key,MISSING)
        if isinstance(expected,dict) and any(k.startswith('$') for k in expected):
            for op,target in expected.items():
                if op == "$exists":
                    if (value is not MISSING) != target:return False
                elif op == "$eq":
                    if value != target:return False
                elif op == "$type":
                    assert target == "long"
                    if type(value) is not Int64:return False
                else: raise AssertionError("Unmodeled query operator "+op)
        elif value != expected and not (isinstance(value,list) and expected in value): return False
    return True


class Cursor:
    def __init__(self,rows): self.rows=rows;self.cap=None
    def limit(self,n):self.cap=n;return self
    async def to_list(self,length=None):return copy.deepcopy(self.rows[:min(length or len(self.rows),self.cap or len(self.rows))])


class Collection:
    def __init__(self,db,name):self.db=db;self.name=name;self.rows=[]
    def find(self,query,projection=None,*,session=None):
        self.db.calls.append((self.name,"find",copy.deepcopy(query),session))
        return Cursor([r for r in self.rows if matches(r,query)])
    async def find_one(self,query,projection=None,*,session=None):
        rows=await self.find(query,projection,session=session).limit(1).to_list(1)
        return rows[0] if rows else None
    async def insert_one(self,row,*,session=None):
        self.db.calls.append((self.name,"insert",copy.deepcopy(row),session))
        if self.db.fail_insert==self.name:raise RuntimeError("synthetic insert failure")
        assert not any(r.get('_id')==row['_id'] for r in self.rows),"duplicate canonical id"
        self.rows.append(copy.deepcopy(row))
        return SimpleNamespace(acknowledged=self.db.insert_ack,inserted_id=row['_id'])
    async def update_one(self,query,update,*,session=None,upsert=False):
        assert not upsert
        self.db.calls.append((self.name,"update",copy.deepcopy(query),session))
        for row in self.rows:
            if matches(row,query):
                before=copy.deepcopy(row)
                for k,v in update.get('$set',{}).items():row[k]=copy.deepcopy(v)
                for k,v in update.get('$inc',{}).items():row[k]=Int64(row.get(k,0)+v)
                return SimpleNamespace(acknowledged=True,matched_count=1,modified_count=int(before!=row))
        return SimpleNamespace(acknowledged=True,matched_count=0,modified_count=0)


class Database:
    def __init__(self):self.client=object();self.collections={};self.calls=[];self.fail_insert=None;self.insert_ack=True
    def __getitem__(self,name):
        if name not in self.collections:self.collections[name]=Collection(self,name)
        return self.collections[name]
    def __getattr__(self,name):
        if name.startswith('_'):raise AttributeError(name)
        return self[name]


class Session:
    def __init__(self,db):self.client=db.client;self.in_transaction=True;self.has_ended=False;self._server_session=SimpleNamespace(transaction_id=1)
class View:
    def __init__(self,session):self.session=session


def environment(b, **changes):
    db=Database();session=Session(db);view=View(session);data=raw(**changes)
    user={"_id":"physical-actor","id":"actor-a","barn_id":"barn-a","role":"synthetic-role","_care_authority_guard_rev":Int64(0)}
    horse={"_id":"physical-horse","id":"horse-a","barn_id":"barn-a","name":"Synthetic horse"}
    db.users.rows=[user];db.horses.rows=[horse]
    data['horse_source_version']=b.editors.hay_horse_source_version(horse)
    content=b.care._ProducerMeal.model_validate(data['producer_input']).model_dump()
    db.feed_templates.rows=[{"_id":"physical-meal","id":"meal-a","barn_id":"barn-a",**content}]
    scope={"actor_id":"producer-a","barn_id":"barn-a","action":"feed_templates","request_id":"save-meal-a"}
    receipt={"_id":b.commands.version(scope),**scope,"state":"completed","source_version":"new",
             "fingerprint":b.commands.version({"data":data['producer_input'],"base_version":"new"}),"result":{"id":"meal-a"}}
    db.onboarding_command_receipts.rows=[receipt]
    source=run(b.care.resolve_confirmed_hay_source(db,barn_id="barn-a",meal_id="meal-a",reference=data['producer'],original_input=data['producer_input'],session=session))
    key=b.commands.domain_receipt_locator(original_scope={"actor_id":"actor-a","barn_id":"barn-a"},adapter=b.care.ADAPTER,action=b.care.ACTION,request_id="assign-a")
    context={"adapter":b.care.ADAPTER,"subject_id":"horse-a","record_id":"meal-a","source_version":"care-hay:v1"}
    op={"receipt_key":key,"context":context,"base_version":"new","fingerprint":b.commands.version({"context":context,"data":data,"base_version":"new"})}
    plan=b.care.build_hay_plan(operation=op,raw_data=data,source=source);frozen=b.commands._plan_snapshot(plan,key)
    db[b.commands.COLLECTION].rows=[{**key,**{k:op[k] for k in ['context','base_version','fingerprint']},"state":"pending","operation_plan":plan,"operation_plan_digest":frozen['digest'],"_domain_guard_revision":Int64(0)}]
    original=b.identity.PrincipalContext("actor-a",None,"barn-a","synthetic-role","barn-a","synthetic-role")
    return SimpleNamespace(db=db,session=session,view=view,data=data,source=source,op=op,plan=plan,frozen=frozen,original=original)


def witness(b,e):
    return b.care.resolve_confirmed_hay_source(e.db,barn_id="barn-a",meal_id="meal-a",reference=e.data['producer'],original_input=e.data['producer_input'],session=e.session)


def test_half_open_daily_local_clock_and_actual_not_claimed(bundle):
    e=environment(bundle)
    assert e.plan['occurrences']==['2026-10-24T12:00:00.000000Z','2026-10-25T12:00:00.000000Z','2026-10-26T12:00:00.000000Z']
    rows=bundle.feed.build_w1_hay_records(e.plan,e.frozen['digest'],e.op,staged_at='2026-10-23T18:00:00.000000Z')
    tasks=[r for c,r in rows if c=='tasks'];events=[r for c,r in rows if c=='task_events']
    assert len(tasks)==len(events)==3
    assert all(t['status']=='scheduled' and t['client_completion_id'] is None for t in tasks)
    assert all(t['instruction_version_id']==e.plan['version_id'] for t in tasks)
    assert tasks[0]['window_end']=='2026-10-24T12:15:00.000000Z'
    assert all(x['occurred_at']=='2026-10-23T18:00:00.000000Z' for x in events)
    assert all(x['event_type']=='task.created' for x in events)
    e.plan['source']['content']['hay_type']='changed';e.op['context']['subject_id']='other'
    assert next(r for c,r in rows if c=='care_instruction_versions')['source']['content']['hay_type']=='synthetic hay'
    assert next(r for c,r in rows if c=='care_assignment_proofs')['operation']['context']['subject_id']=='horse-a'


def test_future_interval_does_not_create_today_or_claim_current_selection(bundle):
    e=environment(bundle,effective_from='2026-10-26T00:00:00Z')
    assert e.plan['occurrences']==['2026-10-26T12:00:00.000000Z']
    later=copy.deepcopy(e.op);later['receipt_key']=bundle.commands.domain_receipt_locator(original_scope={'actor_id':'actor-a','barn_id':'barn-a'},adapter=bundle.care.ADAPTER,action=bundle.care.ACTION,request_id='assign-b')
    plan=bundle.care.build_hay_plan(operation=later,raw_data=e.data,source=e.source)
    assert plan['version_id']!=e.plan['version_id']
    assert plan['occurrence_keys']==e.plan['occurrence_keys']


@pytest.mark.parametrize('change',[
 {'effective_until':'2026-10-24T00:00:00Z'}, {'as_of':'2026-10-24'},
 {'horizon':'2026-11-20T00:00:00Z'}, {'zone':'not/a/zone'},
 {'effective_from':'2026-11-01T00:00:00Z','effective_until':'2026-11-02T00:00:00Z','as_of':'2026-11-01T00:00:00Z','horizon':'2026-11-02T00:00:00Z','local_time':'01:30'},
 {'effective_from':'2026-03-08T00:00:00Z','effective_until':'2026-03-09T00:00:00Z','as_of':'2026-03-08T00:00:00Z','horizon':'2026-03-09T00:00:00Z','local_time':'02:30'},
])
def test_invalid_or_ambiguous_schedule_holds(bundle,change):
    with pytest.raises(bundle.care.CareAssignmentHeld):bundle.care.due_instants(bundle.care.HayAssignmentIn.model_validate(raw(**change)))


@pytest.mark.parametrize('field',['zone','local_time','window_minutes_before','effective_from','horizon'])
def test_no_implicit_schedule_defaults(bundle,field):
    value=raw();del value[field]
    with pytest.raises(ValidationError):bundle.care.HayAssignmentIn.model_validate(value)


@pytest.mark.parametrize('collection,field',[("onboarding_command_receipts",k) for k in ('_id','actor_id','barn_id','action','request_id')]+[("feed_templates",k) for k in ('id','barn_id')])
def test_array_scope_match_is_not_a_witness(bundle,collection,field):
    e=environment(bundle);row=e.db[collection].rows[0];row[field]=[row[field]]
    with pytest.raises(bundle.care.CareAssignmentHeld):run(witness(bundle,e))


@pytest.mark.parametrize('change',[{'state':'pending'},{'state':'unknown'},{'fingerprint':'b'*64},{'result':{'id':'other'}},{'source_version':'old'}])
def test_unconfirmed_or_wrong_receipt_holds(bundle,change):
    e=environment(bundle);e.db.onboarding_command_receipts.rows[0].update(change)
    with pytest.raises(bundle.care.CareAssignmentHeld):run(witness(bundle,e))


def test_missing_duplicate_changed_content_and_original_fingerprint(bundle):
    for mode in ['missing','duplicate','content','input']:
        e=environment(bundle)
        if mode=='missing':e.db.feed_templates.rows=[]
        elif mode=='duplicate':e.db.feed_templates.rows.append(copy.deepcopy(e.db.feed_templates.rows[0]))
        elif mode=='content':e.db.feed_templates.rows[0]['hay_type']='other'
        else:e.data['producer_input']['hay_lbs']='2'
        with pytest.raises(bundle.care.CareAssignmentHeld):run(witness(bundle,e))


@pytest.mark.parametrize('field,value',[('grain_type','grain'),('grain_lbs',1),('supplements','x'),('med_timing','x'),('instructions','x'),('hay_lbs',None),('hay_lbs',0),('hay_lbs',float('nan'))])
def test_non_hay_or_unusable_content_is_not_silently_dropped(bundle,field,value):
    e=environment(bundle);e.data['producer_input'][field]=value
    with pytest.raises(bundle.care.CareAssignmentHeld):run(witness(bundle,e))


def test_horse_hash_keeps_business_missing_null_but_excludes_exact_technical_guard(bundle):
    horse={'_id':'physical-a','id':'horse-a'};before=bundle.editors.hay_horse_source_version(horse)
    assert bundle.editors.hay_horse_source_version({**horse,'_id':'physical-b','_care_authority_guard_rev':Int64(8)})==before
    assert bundle.editors.hay_horse_source_version({**horse,'name':None})!=before
    for value in [None,True,1,'1',Int64(-1)]:
        with pytest.raises(ValueError):bundle.editors.hay_horse_source_version({**horse,'_care_authority_guard_rev':value})


def test_a_lesson_completion_or_life_fact_bump_does_not_change_the_horse_hash_but_a_real_field_does(bundle):
    # Training's completion and safety-stop raise bump lesson_completion_authority_revision on the horse row, and
    # every life-fact write bumps life_rev: neither may hold a pending hay assignment as horse_source_changed.
    horse={'_id':'physical-a','id':'horse-a','name':'Bella','life_status':'active','life_status_fact_id':'fact-1'}
    before=bundle.editors.hay_horse_source_version(horse)
    bumped={**horse,'lesson_completion_authority_revision':3,'life_rev':7,'_care_handoff_revision':2}
    assert bundle.editors.hay_horse_source_version(bumped)==before
    assert bundle.editors.hay_horse_source_version(
        {**bumped,'lesson_completion_authority_revision':4,'life_rev':8,'_care_handoff_revision':3})==before
    assert bundle.editors.hay_horse_source_version({**bumped,'life_status_fact_id':'fact-2'})!=before   # a newer fact
    assert bundle.editors.hay_horse_source_version({**bumped,'name':'Bella II'})!=before   # a real field still counts
    assert bundle.editors.hay_horse_source_version({**bumped,'life_status':'retired'})!=before


def test_a_board_move_claim_and_release_do_not_change_the_horse_hash_but_the_board_it_records_does(bundle):
    # Finance claims the horse row with board_move_command while it records a board move or a board charge, and
    # clears it (None) when done: claimed, released or never set, a pending hay assignment is not held by it.
    horse={'_id':'physical-a','id':'horse-a','name':'Bella','board_item_id':'item-1','board_level':'Full board',
           'board_since':'2026-10-01'}
    before=bundle.editors.hay_horse_source_version(horse)
    claim={'id':'move-1','actor_id':'mgr','state':'pending','intent':{'to_item_id':'item-2','proration_cents':1250,
           'recurring_charge_id':'rc-1','effective_date':'2026-11-15'}}
    assert bundle.editors.hay_horse_source_version({**horse,'board_move_command':claim})==before
    assert bundle.editors.hay_horse_source_version({**horse,'board_move_command':None})==before
    charge_claim={'id':'c-1','actor_id':'mgr','kind':'create_charge','recurring_charge_id':'rc-2'}
    assert bundle.editors.hay_horse_source_version({**horse,'board_move_command':charge_claim})==before
    # The move's lasting result is a real change to the horse.
    moved={**horse,'board_item_id':'item-2','board_level':'Pasture board','board_since':'2026-11-15'}
    assert bundle.editors.hay_horse_source_version({**moved,'board_move_command':None})!=before
    for field, value in (('board_item_id','item-2'),('board_level','Pasture board'),('board_since','2026-11-15')):
        assert bundle.editors.hay_horse_source_version({**horse,field:value})!=before, field


def test_readiness_and_route_remain_unbound_without_any_storage(bundle):
    for f in [lambda:bundle.care.require_w1_readiness(object()),lambda:bundle.route.build_w1_router(db=object(),get_current_user=unavailable)]:
        with pytest.raises(bundle.care.CareAssignmentHeld,match='not_activated'):f()
    with pytest.raises(ValidationError):bundle.route.w1_assignment_input({'on':True})


def test_private_loader_preserves_global_core_and_guard_blocks_network():
    before={k:v for k,v in sys.modules.items() if k=='core' or k.startswith('core.')}
    with private_sources():pass
    assert before=={k:v for k,v in sys.modules.items() if k=='core' or k.startswith('core.')}
    if _PROFILE is not None:
        import socket
        from pymongo import MongoClient
        with pytest.raises(RuntimeError,match='forbids'):socket.socket(socket.AF_INET,socket.SOCK_STREAM)
        try:
            with pytest.raises(RuntimeError,match='forbids'):MongoClient('mongodb://invalid',connect=False)
        finally:
            # CPython disables a profile callback when that callback raises.
            # Restore only the exact refusal hook after this expected probe.
            assert sys.getprofile() in (None, _PROFILE)
            sys.setprofile(_PROFILE)
            assert sys.getprofile() is _PROFILE
