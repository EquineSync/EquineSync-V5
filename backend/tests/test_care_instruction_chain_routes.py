"""Dormant W0 only: fixed fakes, no app/auth/provider imports or live storage.

These tests establish wrapper dispatch/CAS/no-replay contracts, not MongoDB
transaction durability, current authority, or Care family acceptance.
"""
import asyncio
import builtins
import copy
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import importlib.util
from pathlib import Path
import socket
import sys
import types
import uuid

import pytest
from fastapi import APIRouter, HTTPException, Request, Response
from pymongo.errors import DuplicateKeyError


MISSING = object()
USER = {"id": "actor-a", "barn_id": "barn-a"}
ADAPTER = "synthetic_care"
ACTION = "assign"


class Receipts:
    def __init__(self):
        self.rows = {}
        self.calls = []
        self.lock = asyncio.Lock()
        self.fail_update = None
        self.unacknowledged = False
        self.fail_reads = False
        self.duplicate_on_insert = None
        self.after_update = None

    @staticmethod
    def matches(row, query):
        for name, expected in query.items():
            actual = row.get(name, MISSING)
            if isinstance(expected, dict) and "$exists" in expected:
                if (actual is not MISSING) != expected["$exists"]:
                    return False
            elif actual is MISSING or actual != expected:
                return False
        return True

    async def find_one(self, query, **kwargs):
        self.calls.append(("find", copy.deepcopy(query), kwargs))
        await asyncio.sleep(0)
        if self.fail_reads:
            raise OSError("synthetic unreadable receipt")
        return next((copy.deepcopy(r) for r in self.rows.values()
                     if self.matches(r, query)), None)

    async def insert_one(self, row, **kwargs):
        self.calls.append(("insert", copy.deepcopy(row), kwargs))
        if self.duplicate_on_insert:
            self.rows[row["_id"]] = self.duplicate_on_insert(copy.deepcopy(row))
            raise DuplicateKeyError("synthetic insert race")
        if row["_id"] in self.rows:
            raise DuplicateKeyError("synthetic existing claim")
        self.rows[row["_id"]] = copy.deepcopy(row)
        return types.SimpleNamespace(acknowledged=True)

    async def update_one(self, query, update, **kwargs):
        self.calls.append(("update", copy.deepcopy(query), kwargs))
        if self.fail_update and self.fail_update(update):
            raise OSError("synthetic uncertain write")
        async with self.lock:
            match = next((r for r in self.rows.values() if self.matches(r, query)), None)
            if match is not None:
                match.update(copy.deepcopy(update["$set"]))
                if self.after_update:
                    self.after_update(match, update)
            return types.SimpleNamespace(matched_count=int(match is not None),
                                         acknowledged=not self.unacknowledged)


class DB:
    def __init__(self):
        self.receipts = Receipts()

    def __getitem__(self, name):
        assert name == "registered_editor_command_receipts"
        return self.receipts


# Only direct imports made by the unchanged private wrapper are admitted here.
# Imported libraries and the session app retain their own import/network state;
# this is not a process-wide or OS-level no-network guarantee.
_ALLOWED_WRAPPER_IMPORTS = frozenset({
    ("hashlib", (), 0),
    ("json", (), 0),
    ("datetime", ("datetime", "timezone"), 0),
    ("weakref", ("WeakKeyDictionary",), 0),
    ("bson.int64", ("Int64",), 0),
    ("fastapi", ("Depends", "HTTPException", "Request", "Response"), 0),
    ("pydantic", ("BaseModel", "ConfigDict", "Field", "ValidationError"), 0),
    ("pymongo.errors", ("DuplicateKeyError",), 0),
})


def _private_importer(real_import):
    tenancy = types.ModuleType("_care_w0_private_tenancy")
    tenancy.resolve_barn_id = lambda user: user.get("barn_id")

    def import_private(name, globals=None, locals=None, fromlist=(), level=0):
        request = (name, tuple(fromlist or ()), level)
        if request == ("core.tenancy", ("resolve_barn_id",), 0):
            return tenancy
        if request not in _ALLOWED_WRAPPER_IMPORTS:
            raise ImportError(f"W0 private loader rejected direct import: {request!r}")
        return real_import(name, globals, locals, fromlist, level)

    return import_private


@contextmanager
def _load_wrapper(*, private_name=None, execute_module=None):
    # A unique owned registration supports Pydantic's module introspection.
    # No real core package, global importer, or transport function is replaced.
    name = private_name or f"_care_w0_private_{uuid.uuid4().hex}"
    if not name.startswith("_care_w0_private_"):
        raise ValueError("W0 private module name required")
    path = Path(__file__).parents[1] / "core" / "editor_commands.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    module.__builtins__ = dict(vars(builtins))
    module.__builtins__["__import__"] = _private_importer(builtins.__import__)
    if sys.modules.setdefault(name, module) is not module:
        raise RuntimeError("W0 private module name already owned")
    try:
        # The optional executor is only a synthetic load-failure injection seam.
        # Every behavioral case executes the exact unchanged wrapper file.
        (execute_module or spec.loader.exec_module)(module)
        yield module
    finally:
        if sys.modules.get(name) is module:
            del sys.modules[name]


@pytest.fixture
def wrapper():
    with _load_wrapper() as module:
        yield module


def command(module, **changes):
    data = dict(request_id="request-a", base_version="new",
                context={"subject_id": "horse-a", "record_id": "meal-a", "source_version": "v1"},
                data={"on": True})
    data.update(changes)
    return module.Command.model_validate(data)


def scope(module, body=None, user=None):
    body = body or command(module)
    user = USER if user is None else user
    context = {"adapter": ADAPTER, **body.context.model_dump()}
    return dict(receipt_key=module.identity(user, ADAPTER, ACTION, body.request_id),
                fingerprint=module.version({"context": context, "data": body.data,
                                            "base_version": body.base_version}),
                context=context, base_version=body.base_version)


def seed(module, db, state="pending"):
    expected = scope(module)
    row = {**expected["receipt_key"], **{k: v for k, v in expected.items() if k != "receipt_key"},
           "state": state}
    db.receipts.rows[row["_id"]] = copy.deepcopy(row)
    return expected


def plan(expected, **changes):
    value = {"schema_version": 1, "receipt_id": expected["receipt_key"]["_id"],
             "proof_id": "proof-a", "source_ref": "meal-a", "binding_ref": "binding-a",
             "version_ref": "version-a", "template_ref": "template-a",
             "zone": "America/Chicago", "effective_at": "2026-11-01T08:00:00Z",
             "as_of": "2026-11-01T08:00:00Z", "horizon": "2026-11-02T08:00:00Z",
             "occurrences": ["2026-11-01T14:00:00Z"]}
    value.update(changes)
    return value


def result(expected, frozen):
    return {"receipt_id": expected["receipt_key"]["_id"], "proof_id": "proof-a",
            "plan_digest": frozen["digest"], "binding_id": "binding-a",
            "version_id": "version-a", "template_id": "template-a", "created": 1, "count": 1,
            "audit_action_id": "audit-a", "audit_outcome": "success", "audit_outcome_recorded": True}


def envelope(row):
    view = {k: row[k] for k in ("state", "request_id", "adapter", "action")}
    if row["state"] == "completed":
        view["result"] = copy.deepcopy(row["result"])
    return view


def routes(module, db, *, protected=True, execute_override=None, handler_override=None,
           project=None, reconcile=None):
    events = []
    router = APIRouter()

    async def principal():
        return USER

    async def authorize(db, user, context):
        events.append("mutation-authorize")
        if user.get("mutation_denied"):
            raise HTTPException(403, "synthetic mutation denied")

    async def execute(*args):
        assert len(args) == 6
        events.append("execute")
        if execute_override:
            return await execute_override(*args)
        return {"id": "legacy-a", "private_unused": "not projected"}

    async def handler(db, user, locator, expected_fingerprint=None):
        events.append(("protected-read", expected_fingerprint))
        if handler_override:
            return await handler_override(db, user, locator, expected_fingerprint)
        if user.get("read_denied"):
            raise HTTPException(403, "synthetic read denied")
        row = await db.receipts.find_one(locator, session="synthetic-read-session")
        if row is None:
            raise HTTPException(404, "synthetic unknown receipt")
        if expected_fingerprint is not None and row["fingerprint"] != expected_fingerprint:
            raise HTTPException(409, "synthetic input mismatch")
        return envelope(row)

    kwargs = dict(db=db, get_current_user=principal, adapter=ADAPTER, action=ACTION,
                  model=dict, authorize=authorize, execute=execute, reconcile=reconcile)
    if protected:
        kwargs.update(protected_receipt_handler=handler,
                      project_result=project or (lambda value: value))
    elif project:
        kwargs["project_result"] = project
    module.register_editor_command(router, **kwargs)
    post = next(r.endpoint for r in router.routes if "POST" in r.methods)
    get = next(r.endpoint for r in router.routes if "GET" in r.methods)
    return post, get, events


async def post_call(endpoint, module, user=None, body=None):
    request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})
    return await endpoint(body or command(module), request, Response(), USER if user is None else user)


def test_cc_w01_plan_survives_recreated_caller_and_domain_abort(wrapper):
    async def check():
        db = DB(); expected = seed(wrapper, db); candidate = plan(expected)
        frozen = await wrapper.freeze_operation_plan(db, **expected, candidate_plan=candidate)
        candidate["occurrences"].append("2026-11-02T14:00:00Z")
        # Simulated domain abort has no access to the already acknowledged claim.
        reloaded = await wrapper.read_operation_plan(db, **copy.deepcopy(expected))
        assert reloaded == frozen and reloaded["plan"]["occurrences"] == ["2026-11-01T14:00:00Z"]
        assert all(call[2].get("session", MISSING) is None for call in db.receipts.calls)
        again = await wrapper.freeze_operation_plan(db, **expected, candidate_plan=plan(expected))
        assert again == frozen
        assert sum(call[0] == "update" for call in db.receipts.calls) == 1
    asyncio.run(check())


@pytest.mark.parametrize("changed", ["fingerprint", "context", "base_version", "receipt_key"])
def test_cc_w01_wrong_operation_scope_cannot_freeze(wrapper, changed):
    async def check():
        db = DB(); expected = seed(wrapper, db); wrong = copy.deepcopy(expected)
        if changed == "context": wrong[changed]["record_id"] = "other-meal"
        elif changed == "receipt_key": wrong[changed]["barn_id"] = "other-barn"
        else: wrong[changed] = "0" * 64 if changed == "fingerprint" else "different"
        with pytest.raises((HTTPException, ValueError)):
            await wrapper.freeze_operation_plan(db, **wrong, candidate_plan=plan(expected))
        assert not any(c[0] == "update" for c in db.receipts.calls)
    asyncio.run(check())


@pytest.mark.parametrize("fault", ["nonfinite", "numeric_key", "tuple", "oversize", "depth", "schema"])
def test_cc_w01_invalid_or_lossy_plan_json_is_rejected_before_storage(wrapper, fault):
    async def check():
        db = DB(); expected = seed(wrapper, db); candidate = plan(expected)
        if fault == "nonfinite": candidate["extra"] = float("nan")
        if fault == "numeric_key": candidate["extra"] = {1: "would change key type"}
        if fault == "tuple": candidate["extra"] = ("would change sequence type",)
        if fault == "oversize": candidate["extra"] = "x" * 65537
        if fault == "depth":
            candidate["extra"] = nested = []
            for unused in range(40):
                child = []; nested.append(child); nested = child
        if fault == "schema": candidate["schema_version"] = True
        with pytest.raises(HTTPException):
            await wrapper.freeze_operation_plan(db, **expected, candidate_plan=candidate)
        assert not any(call[0] == "update" for call in db.receipts.calls)
    asyncio.run(check())


@pytest.mark.parametrize("malformed", [None, {}, {"schema_version": 1}])
def test_cc_w01_present_invalid_plan_is_not_absence(wrapper, malformed):
    async def check():
        db = DB(); expected = seed(wrapper, db)
        db.receipts.rows[expected["receipt_key"]["_id"]]["operation_plan"] = malformed
        with pytest.raises((HTTPException, ValueError)):
            await wrapper.freeze_operation_plan(db, **expected, candidate_plan=plan(expected))
        assert not any(c[0] == "update" for c in db.receipts.calls)
    asyncio.run(check())


def test_cc_w02_different_concurrent_candidates_have_one_winner(wrapper):
    async def check():
        db = DB(); expected = seed(wrapper, db)
        values = await asyncio.gather(*[
            wrapper.freeze_operation_plan(db, **expected, candidate_plan=plan(expected, version_ref=v))
            for v in ("version-a", "version-b")], return_exceptions=True)
        assert sum(isinstance(v, dict) for v in values) == 1
        assert sum(isinstance(v, HTTPException) for v in values) == 1
        winner = next(v for v in values if isinstance(v, dict))
        assert await wrapper.read_operation_plan(db, **expected) == winner
    asyncio.run(check())


@pytest.mark.parametrize("fault", ["write", "unacknowledged", "readback"])
def test_cc_w02_storage_uncertainty_never_returns_local_plan(wrapper, fault):
    async def check():
        db = DB(); expected = seed(wrapper, db)
        if fault == "write": db.receipts.fail_update = lambda update: True
        if fault == "unacknowledged": db.receipts.unacknowledged = True
        if fault == "readback": db.receipts.after_update = lambda row, update: setattr(db.receipts, "fail_reads", True)
        with pytest.raises(HTTPException):
            await wrapper.freeze_operation_plan(db, **expected, candidate_plan=plan(expected))
    asyncio.run(check())


@pytest.mark.parametrize("state", ["pending", "completed", "rejected"])
def test_cc_w03_get_uses_protected_handler_before_lookup_for_every_state(wrapper, state):
    async def check():
        db = DB(); expected = seed(wrapper, db)
        frozen = await wrapper.freeze_operation_plan(db, **expected, candidate_plan=plan(expected))
        row = db.receipts.rows[expected["receipt_key"]["_id"]]
        row.update(state=state, result=result(expected, frozen))
        post, get, events = routes(wrapper, db)
        db.receipts.calls.clear()
        value = await get("request-a", Response(), USER)
        assert value["state"] == state
        assert events == [("protected-read", None)]
        assert len(db.receipts.calls) == 1
        assert db.receipts.calls[0][2] == {"session": "synthetic-read-session"}
    asyncio.run(check())


@pytest.mark.parametrize("fault", ["denied", "exception", "invalid"])
def test_cc_w03_handler_failure_has_no_generic_fallback(wrapper, fault):
    async def check():
        db = DB(); seed(wrapper, db)
        async def handler(*args):
            if fault == "denied": raise HTTPException(403, "synthetic denial")
            if fault == "exception": raise OSError("synthetic read failure")
            return {"state": "completed", "secret": "must not escape"}
        post, get, events = routes(wrapper, db, handler_override=handler)
        with pytest.raises(HTTPException): await get("request-a", Response(), USER)
        assert db.receipts.calls == [] and "execute" not in events
    asyncio.run(check())


def test_cc_w03_prior_post_retains_mutation_gate_and_passes_fingerprint(wrapper):
    async def check():
        db = DB(); expected = seed(wrapper, db); post, get, events = routes(wrapper, db)
        with pytest.raises(HTTPException) as denied:
            await post_call(post, wrapper, {**USER, "mutation_denied": True})
        assert denied.value.status_code == 403 and events == ["mutation-authorize"]
        events.clear()
        assert (await post_call(post, wrapper))["state"] == "pending"
        assert events == ["mutation-authorize", ("protected-read", expected["fingerprint"])]
        with pytest.raises(HTTPException):
            await post_call(post, wrapper, body=command(wrapper, data={"on": False}))
        assert "execute" not in events
    asyncio.run(check())


def test_cc_w03_duplicate_insert_uses_protected_handler_without_execute(wrapper):
    async def check():
        db = DB(); db.receipts.duplicate_on_insert = lambda row: row
        post, get, events = routes(wrapper, db)
        assert (await post_call(post, wrapper))["state"] == "pending"
        assert events == ["mutation-authorize", ("protected-read", scope(wrapper)["fingerprint"])]
    asyncio.run(check())


def test_cc_w03_read_denied_or_changed_barn_reveals_no_result(wrapper):
    async def check():
        db = DB(); seed(wrapper, db); post, get, events = routes(wrapper, db)
        for user in ({**USER, "read_denied": True}, {**USER, "barn_id": "barn-b"}):
            with pytest.raises(HTTPException): await get("request-a", Response(), user)
        assert "execute" not in events
    asyncio.run(check())


def test_cc_w04_fresh_success_uses_local_canonical_projection_without_read_gate(wrapper):
    async def check():
        db = DB(); expected = scope(wrapper); canonical = {}
        async def execute(*args):
            frozen = await wrapper.freeze_operation_plan(db, **expected, candidate_plan=plan(expected))
            canonical.update(result(expected, frozen)); return dict(canonical)
        def append_private(row, update):
            if update["$set"].get("state") == "completed": row["private_field"] = "excluded"
        db.receipts.after_update = append_private
        post, get, events = routes(wrapper, db, execute_override=execute)
        value = await post_call(post, wrapper, {**USER, "read_denied": True})
        assert value["result"] == canonical
        assert set(value) == {"state", "request_id", "adapter", "action", "result"}
        assert events == ["mutation-authorize", "execute"]
    asyncio.run(check())


@pytest.mark.parametrize("fault", ["missing_plan", "wrong_digest", "wrong_proof", "private_result", "bad_count"])
def test_cc_w04_partial_or_mismatched_fresh_linkage_holds(wrapper, fault):
    async def check():
        db = DB(); expected = scope(wrapper)
        async def execute(*args):
            frozen = await wrapper.freeze_operation_plan(db, **expected, candidate_plan=plan(expected))
            value = result(expected, frozen)
            if fault == "missing_plan": del db.receipts.rows[expected["receipt_key"]["_id"]]["operation_plan"]
            if fault == "wrong_digest": value["plan_digest"] = "0" * 64
            if fault == "wrong_proof": value["proof_id"] = "other-proof"
            if fault == "private_result": value["notes"] = "private"
            if fault == "bad_count": value["count"] = True
            return value
        post, get, events = routes(wrapper, db, execute_override=execute)
        with pytest.raises(HTTPException): await post_call(post, wrapper)
        assert db.receipts.rows[expected["receipt_key"]["_id"]]["state"] == "pending"
    asyncio.run(check())


@pytest.mark.parametrize("identical", [True, False])
def test_cc_w04_concurrent_completed_cache_requires_identical_proof_and_result(wrapper, identical):
    async def check():
        db = DB(); expected = scope(wrapper)
        async def execute(*args):
            frozen = await wrapper.freeze_operation_plan(db, **expected, candidate_plan=plan(expected))
            value = result(expected, frozen); cached = copy.deepcopy(value)
            if not identical: cached["count"] = 9
            db.receipts.rows[expected["receipt_key"]["_id"]].update(state="completed", result=cached)
            return value
        post, get, events = routes(wrapper, db, execute_override=execute)
        if identical: assert (await post_call(post, wrapper))["result"]["count"] == 1
        else:
            with pytest.raises(HTTPException): await post_call(post, wrapper)
        assert events.count("execute") == 1
    asyncio.run(check())


def test_cc_w05_cache_failure_recovers_exact_proof_without_effect_replay(wrapper):
    async def check():
        db = DB(); expected = scope(wrapper); proofs = {}
        async def execute(*args):
            frozen = await wrapper.freeze_operation_plan(db, **expected, candidate_plan=plan(expected))
            value = result(expected, frozen); proofs[expected["receipt_key"]["_id"]] = value
            return value
        async def handler(db, user, locator, fingerprint):
            assert fingerprint == expected["fingerprint"]
            row = await db.receipts.find_one(locator, session="synthetic-read-session")
            assert row["fingerprint"] == fingerprint
            return {**envelope(row), "state": "completed", "result": proofs[locator["_id"]]}
        db.receipts.fail_update = lambda update: update["$set"].get("state") == "completed"
        post, get, events = routes(wrapper, db, execute_override=execute, handler_override=handler)
        with pytest.raises(HTTPException): await post_call(post, wrapper)
        assert (await post_call(post, wrapper))["result"] == proofs[expected["receipt_key"]["_id"]]
        assert events.count("execute") == 1
    asyncio.run(check())


def test_cc_w05_historical_pending_plan_never_reexecutes_or_moves_horizon(wrapper):
    async def check():
        db = DB(); expected = seed(wrapper, db)
        frozen = await wrapper.freeze_operation_plan(db, **expected, candidate_plan=plan(expected))
        post, get, events = routes(wrapper, db)
        assert (await post_call(post, wrapper))["state"] == "pending"
        assert await wrapper.read_operation_plan(db, **expected) == frozen
        assert "execute" not in events
    asyncio.run(check())


def test_cc_w05_partial_opt_in_registration_fails_closed(wrapper):
    async def noop(*args, **kwargs): pass
    with pytest.raises(ValueError):
        wrapper.register_editor_command(APIRouter(), db=DB(), get_current_user=noop,
            adapter=ADAPTER, action=ACTION, model=dict, authorize=noop, execute=noop,
            protected_receipt_handler=noop)
    with pytest.raises(ValueError):
        routes(wrapper, DB(), reconcile=noop)


def test_cc_w04_opt_in_cannot_return_legacy_no_effect_receipt(wrapper):
    async def check():
        db = DB(); router = APIRouter(); reads = []
        async def principal(): return USER
        async def authorize(*args): pass
        async def execute(parsed, request, user, context, base_version, request_id):
            raise wrapper.LessonCompletionNotApplied(
                {"actor_id": user["id"], "barn_id": user["barn_id"], "request_id": request_id,
                 "lesson_id": context["record_id"], "action": "complete", "effect": "not_recorded"},
                {"message": "Synthetic unsupported legacy witness"})
        async def handler(*args, **kwargs): reads.append("unexpected")
        wrapper.register_editor_command(router, db=db, get_current_user=principal,
            adapter="lesson_completion", action="complete", model=dict, authorize=authorize,
            execute=execute, project_result=lambda value: value, protected_receipt_handler=handler)
        post = next(r.endpoint for r in router.routes if "POST" in r.methods)
        with pytest.raises(HTTPException) as error:
            await post_call(post, wrapper)
        assert error.value.status_code == 409
        assert next(iter(db.receipts.rows.values()))["state"] == "pending" and reads == []
    asyncio.run(check())


def test_non_opt_in_fresh_default_projection_and_six_argument_execute(wrapper):
    async def check():
        db = DB(); post, get, events = routes(wrapper, db, protected=False)
        value = await post_call(post, wrapper)
        assert value["result"] == {"id": "legacy-a"}
        assert events == ["mutation-authorize", "execute"]
        assert (await get("request-a", Response(), USER)) == value
    asyncio.run(check())


def test_non_opt_in_prior_pending_does_not_execute(wrapper):
    async def check():
        db = DB(); seed(wrapper, db); post, get, events = routes(wrapper, db, protected=False)
        value = await post_call(post, wrapper)
        assert value["state"] == "pending" and "do not repeat" in value["message"]
        assert events == ["mutation-authorize"]
        with pytest.raises(HTTPException) as error:
            await post_call(post, wrapper, body=command(wrapper, data={"on": False}))
        assert error.value.status_code == 409
    asyncio.run(check())


def test_non_opt_in_pending_reconcile_preserves_legacy_behavior(wrapper):
    async def check():
        db = DB(); seed(wrapper, db)
        async def reconcile(user, context, row): return {"state": "completed", "result": {"id": "legacy-proof"}}
        post, get, events = routes(wrapper, db, protected=False, reconcile=reconcile)
        assert (await get("request-a", Response(), USER))["result"] == {"id": "legacy-proof"}
        assert events == ["mutation-authorize"]
    asyncio.run(check())


# CI-V3/V4/V5: observe only shared identities; never patch application modules,
# the global importer, or sockets to manufacture an isolation result.
def _shared_state():
    core = sys.modules.get("core", MISSING)
    tenancy = sys.modules.get("core.tenancy", MISSING)
    path = getattr(core, "__path__", MISSING)
    return {
        "core": core,
        "tenancy": tenancy,
        "core_path": path,
        "core_tenancy": getattr(core, "tenancy", MISSING),
        "resolver": getattr(tenancy, "resolve_barn_id", MISSING),
        "importer": builtins.__import__,
        "connect": socket.socket.connect,
        "connect_ex": socket.socket.connect_ex,
        "create_connection": socket.create_connection,
        "getaddrinfo": socket.getaddrinfo,
    }, None if path is MISSING else tuple(path)


def _assert_shared_state(before, after):
    assert before[0].keys() == after[0].keys()
    assert all(after[0][key] is value for key, value in before[0].items())
    assert before[1] == after[1]


def test_ci_v3_private_loader_preserves_globals_for_unrelated_observer():
    before = _shared_state()
    with _load_wrapper() as module:
        name = module.__name__
        assert sys.modules[name] is module
        assert module.__builtins__ is not vars(builtins)
        assert module.__builtins__["__import__"] is not builtins.__import__
        assert command(module).request_id == "request-a"
        assert module.identity(USER, ADAPTER, ACTION, "request-a")["barn_id"] == "barn-a"
        _assert_shared_state(before, _shared_state())
        with ThreadPoolExecutor(max_workers=1) as observer:
            _assert_shared_state(before, observer.submit(_shared_state).result(timeout=2))
    assert name not in sys.modules
    _assert_shared_state(before, _shared_state())


def test_ci_v4_private_registration_cleans_up_after_load_failure():
    before = _shared_state()
    names = []

    def fail_load(module):
        names.append(module.__name__)
        assert sys.modules[module.__name__] is module
        _assert_shared_state(before, _shared_state())
        raise RuntimeError("synthetic loader failure before yield")

    with pytest.raises(RuntimeError, match="synthetic loader failure before yield"):
        with _load_wrapper(execute_module=fail_load):
            pytest.fail("failed loader must not yield")
    assert len(names) == 1 and names[0] not in sys.modules
    _assert_shared_state(before, _shared_state())


def test_ci_v4_private_registration_cleans_up_after_test_exception():
    before = _shared_state()
    with pytest.raises(RuntimeError, match="synthetic test failure"):
        with _load_wrapper() as module:
            name = module.__name__
            raise RuntimeError("synthetic test failure")
    assert name not in sys.modules
    _assert_shared_state(before, _shared_state())


def test_ci_v4_private_collision_preserves_existing_owner():
    before = _shared_state()
    with _load_wrapper() as owner:
        name = owner.__name__
        with pytest.raises(RuntimeError, match="already owned"):
            with _load_wrapper(private_name=name):
                pytest.fail("colliding loader must not yield")
        assert sys.modules[name] is owner
        assert command(owner).request_id == "request-a"
    assert name not in sys.modules
    _assert_shared_state(before, _shared_state())


def test_ci_v4_repeated_private_loads_have_distinct_owned_names():
    before = _shared_state()
    with _load_wrapper() as first:
        first_name = first.__name__
    assert first_name not in sys.modules
    with _load_wrapper() as second:
        second_name = second.__name__
        assert second_name != first_name and first_name not in sys.modules
        assert sys.modules[second_name] is second
    assert second_name not in sys.modules
    _assert_shared_state(before, _shared_state())


def test_ci_v5_exact_tenancy_import_is_private_and_never_delegated():
    before = _shared_state()
    calls = []

    def forbidden_delegate(*args):
        calls.append(args)
        raise AssertionError("tenancy must not reach the real importer")

    importer = _private_importer(forbidden_delegate)
    tenancy = importer("core.tenancy", {}, {}, ("resolve_barn_id",), 0)
    assert tenancy.resolve_barn_id(USER) == "barn-a"
    assert tenancy.resolve_barn_id({"barn_id": "barn-b"}) == "barn-b"
    assert tenancy.resolve_barn_id({}) is None
    assert calls == []
    _assert_shared_state(before, _shared_state())


def test_ci_v5_approved_imports_preserve_all_delegation_arguments():
    before = _shared_state()
    calls = []
    sentinel = object()

    def record(*args):
        calls.append(args)
        return sentinel

    importer = _private_importer(record)
    globals_arg, locals_arg = {}, {}
    for name, fromlist, level in sorted(_ALLOWED_WRAPPER_IMPORTS):
        assert importer(name, globals_arg, locals_arg, fromlist, level) is sentinel
        actual = calls[-1]
        assert actual[0] == name and actual[1] is globals_arg and actual[2] is locals_arg
        assert actual[3] is fromlist and actual[4] == level
    assert len(calls) == len(_ALLOWED_WRAPPER_IMPORTS)
    _assert_shared_state(before, _shared_state())


@pytest.mark.parametrize("name,fromlist,level", [
    ("core", ("audit",), 0),
    ("core.tenancy", ("*",), 0),
    ("core.other", ("unexpected",), 0),
    ("socket", (), 0),
    ("httpx", (), 0),
    ("pymongo", ("MongoClient",), 0),
    ("datetime", ("datetime", "timezone"), 1),
], ids=["core", "tenancy-wildcard", "other-core", "socket", "httpx", "mongo-client", "relative"])
def test_ci_v5_unapproved_imports_fail_locally_without_real_target(name, fromlist, level):
    before = _shared_state()
    calls = []

    def forbidden_delegate(*args):
        calls.append(args)
        raise AssertionError("unapproved target must not reach the real importer")

    with pytest.raises(ImportError, match="W0 private loader rejected"):
        _private_importer(forbidden_delegate)(name, {}, {}, fromlist, level)
    assert calls == []
    _assert_shared_state(before, _shared_state())
