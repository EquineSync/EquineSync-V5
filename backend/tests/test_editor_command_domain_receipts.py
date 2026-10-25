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
if os.environ.get("EQUINESYNC_P0_ISOLATED") == "1":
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
    original_import = builtins.__import__

    def local_import(name, globals=None, locals=None, fromlist=(), level=0):
        key = (name, tuple(fromlist or ()), level)
        if key == ("core.tenancy", ("resolve_barn_id",), 0):
            return tenancy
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


def body(module, **changes):
    data = {"request_id": "operation-a", "base_version": "review-a",
            "context": {"subject_id": "business-request-a", "record_id": ACTION,
                        "source_version": "synthetic:v1"},
            "original_scope": {"actor_id": USER["id"], "barn_id": USER["barn_id"]},
            "data": {"horse_ids": ["horse-a"]}}
    data.update(changes)
    return module.DomainCommand.model_validate(data)


def original(module, command=None):
    command = command or body(module)
    context = {"adapter": ADAPTER, **command.context.model_dump()}
    key = module.domain_receipt_locator(original_scope=command.original_scope,
                                       adapter=ADAPTER, action=ACTION, request_id=command.request_id)
    return {"receipt_key": key, "context": context, "base_version": command.base_version,
            "fingerprint": module.version({"context": context, "data": command.data,
                                           "base_version": command.base_version})}


class Rows:
    def __init__(self):
        self.rows = {}
        self.calls = []
        self.insert_mode = "acknowledged"
        self.read_failure = False
        self.first_read_failure = False
        self.promotions = 0
        self.promotion_mode = "acknowledged"

    @staticmethod
    def matches(row, query):
        for key, expected in query.items():
            actual = row.get(key, MISSING)
            if isinstance(expected, dict) and "$exists" in expected:
                if (actual is not MISSING) != expected["$exists"]:
                    return False
            elif actual != expected:
                return False
        return True

    async def find_one(self, query, **kwargs):
        self.calls.append(("find", copy.deepcopy(query), kwargs))
        if self.read_failure or self.first_read_failure:
            self.first_read_failure = False
            raise OSError("synthetic unavailable row")
        return next((copy.deepcopy(r) for r in self.rows.values() if self.matches(r, query)), None)

    async def insert_one(self, row):
        self.calls.append(("insert", copy.deepcopy(row), {}))
        if self.insert_mode == "absent_lost":
            raise OSError("synthetic absent claim acknowledgement")
        if row["_id"] in self.rows:
            raise DuplicateKeyError("synthetic existing claim")
        self.rows[row["_id"]] = copy.deepcopy(row)
        if self.insert_mode == "duplicate":
            raise DuplicateKeyError("synthetic race winner")
        if self.insert_mode == "landed_lost":
            raise OSError("synthetic landed claim acknowledgement lost")
        if self.insert_mode == "missing_ack":
            return None
        return types.SimpleNamespace(
            acknowledged=self.insert_mode != "false_ack",
            inserted_id="wrong-id" if self.insert_mode == "wrong_id" else row["_id"])

    async def update_one(self, query, update, **kwargs):
        self.calls.append(("update", copy.deepcopy(query), kwargs))
        found = next((r for r in self.rows.values() if self.matches(r, query)), None)
        promotion = update["$set"].get("state") == "completed"
        if promotion and self.promotion_mode == "unmatched":
            return types.SimpleNamespace(acknowledged=True, matched_count=0)
        if found is not None:
            found.update(copy.deepcopy(update["$set"]))
            self.promotions += int(update["$set"].get("state") == "completed")
        if promotion and self.promotion_mode == "landed_lost":
            raise OSError("synthetic cache write landed without acknowledgement")
        if promotion and self.promotion_mode == "missing_ack":
            return None
        if promotion and self.promotion_mode == "false_ack":
            return types.SimpleNamespace(acknowledged=False, matched_count=int(found is not None))
        return types.SimpleNamespace(acknowledged=True, matched_count=int(found is not None))


class DB:
    def __init__(self):
        self.receipts = Rows()

    def __getitem__(self, name):
        assert name == "registered_editor_command_receipts"
        return self.receipts


class Harness:
    """Explicit synthetic policy/proof fixture; never mounted in the app."""
    def __init__(self, module, *, custom_handler=None, preflight=None):
        self.m = module
        self.db = DB()
        self.events = []
        self.proofs = {}
        self.read_allowed = True
        self.write_allowed = True
        self.commit_effect = True
        self.execute_error = None
        self.handler_error = None
        self.after_authorized_view = None
        self.session = object()
        self.executions = 0
        self.request_scope = None
        self.router = APIRouter()

        async def principal():
            return copy.deepcopy(USER)

        async def authorize(db, user, context):
            self.events.append("authorize")
            if not self.write_allowed:
                raise HTTPException(403, "synthetic mutation denied")

        async def prepare(parsed, user, context, base):
            self.events.append("preflight")
            if preflight:
                await preflight(parsed, user, context, base)

        async def execute(parsed, req, user, context, base, operation):
            self.events.append("execute")
            self.executions += 1
            scope = module.command_operation(req)
            self.request_scope = copy.deepcopy(scope)
            if self.commit_effect:
                frozen = await module.freeze_operation_plan(
                    self.db, **scope, candidate_plan={"schema_version": 1,
                        "receipt_id": scope["receipt_key"]["_id"], "proof_id": "domain-proof-a",
                        "original_business_request": scope["context"]["subject_id"]})
                self.proofs[scope["receipt_key"]["_id"]] = {
                    "scope": copy.deepcopy(scope), "plan_digest": frozen["digest"],
                    "proof_id": frozen["plan"]["proof_id"]}
            if self.execute_error:
                raise self.execute_error
            return {"token": "raw-execute-must-not-leak", "wrong": "unprojected"}

        self.execute_callback = execute
        self.authorize_callback = authorize
        self.prepare_callback = prepare
        module.register_editor_command(
            self.router, db=self.db, get_current_user=principal, adapter=ADAPTER, action=ACTION,
            model=dict, data_fields={"horse_ids"}, authorize=authorize, execute=execute,
            preflight=prepare, receipt_handler=custom_handler or self.handler)
        self.post = next(r.endpoint for r in self.router.routes if "POST" in r.methods)
        self.get = next(r.endpoint for r in self.router.routes if "GET" in r.methods)

    def seed(self, state="pending", command=None, with_proof=False):
        scope = original(self.m, command)
        row = {**scope["receipt_key"], **{k: scope[k] for k in ("context", "fingerprint", "base_version")},
               "state": state}
        self.db.receipts.rows[row["_id"]] = row
        if with_proof:
            frozen = run(self.m.freeze_operation_plan(
                self.db, **scope, candidate_plan={"schema_version": 1,
                    "receipt_id": row["_id"], "proof_id": "domain-proof-a"}))
            self.proofs[row["_id"]] = {"scope": copy.deepcopy(scope),
                "plan_digest": frozen["digest"], "proof_id": frozen["plan"]["proof_id"]}
        return scope

    async def handler(self, db, user, locator, *, expected_fingerprint=None):
        self.events.append("receipt")
        if not self.read_allowed:
            raise HTTPException(403, "synthetic proof access denied")
        if self.handler_error:
            raise self.handler_error
        op = await self.m.read_domain_operation(db, locator=locator,
            expected_fingerprint=expected_fingerprint, session=self.session)
        proof = self.proofs.get(locator["_id"])
        if proof is None:
            return {"operation": op["scope"], "response": {"state": "pending"}}
        frozen = await self.m.read_operation_plan(db, **op["scope"])
        if (proof["scope"] != op["scope"] or proof["plan_digest"] != frozen["digest"]
                or proof["proof_id"] != frozen["plan"]["proof_id"]):
            raise self.m._held()
        result = {"request_id": "business-request-a", "decision_status": "committed",
                  "audit_status": "failed", "notice_status": "admission_unknown"}
        # Synthetic acknowledged promotion under the fixture's read attempt.
        # This does not model/claim a native Mongo transaction or real policy.
        acknowledgement = await db.receipts.update_one(
            {**locator, "fingerprint": op["scope"]["fingerprint"]},
            {"$set": {"state": "completed", "result": result}}, session=self.session)
        if not acknowledgement.acknowledged or acknowledgement.matched_count != 1:
            raise self.m._held()
        envelope = {"operation": op["scope"], "response": {"state": "completed", "result": result}}
        if self.after_authorized_view:
            self.after_authorized_view(db, locator)
        return envelope

    def submit(self, command=None, user=None, req=None):
        return run(self.post(command or body(self.m), req or request(), Response(),
                             copy.deepcopy(USER) if user is None else user))

    def receipt(self, *, user=None, actor=USER["id"], barn=USER["barn_id"]):
        return run(self.get("operation-a", Response(), actor, barn,
                            copy.deepcopy(USER) if user is None else user))


def held(call):
    with pytest.raises(HTTPException) as exc:
        call()
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "editor_receipt_pending"


def test_fresh_uses_proof_handler_and_hides_raw_and_internal_fields(wrapper):
    h = Harness(wrapper)
    value = h.submit()
    assert h.events == ["authorize", "preflight", "execute", "receipt"]
    assert value == {"state": "completed", "result": {"request_id": "business-request-a",
        "decision_status": "committed", "audit_status": "failed", "notice_status": "admission_unknown"}}
    assert h.executions == 1
    assert h.request_scope == original(wrapper)
    assert "operation-a" not in repr(value) and h.request_scope["receipt_key"]["_id"] not in repr(value)


@pytest.mark.parametrize("state", ["pending", "completed", "rejected"])
def test_existing_post_is_read_without_mutation_authorization(wrapper, state):
    h = Harness(wrapper)
    h.seed(state)
    h.write_allowed = False
    assert h.submit() == {"state": "pending"}
    assert h.events == ["receipt"] and h.executions == 0


@pytest.mark.parametrize("delivery", ["fresh", "prior", "get", "duplicate"])
def test_current_read_denial_hides_every_result(wrapper, delivery):
    h = Harness(wrapper)
    if delivery in {"prior", "get"}:
        h.seed()
    if delivery == "duplicate":
        h.db.receipts.insert_mode = "duplicate"
    h.read_allowed = False
    with pytest.raises(HTTPException) as exc:
        h.receipt() if delivery == "get" else h.submit()
    assert exc.value.status_code == 403
    assert h.events.count("receipt") == 1
    assert h.executions == int(delivery == "fresh")


def test_fresh_mutation_denial_prevents_claim_even_if_read_allowed(wrapper):
    h = Harness(wrapper)
    h.write_allowed = False
    with pytest.raises(HTTPException) as exc:
        h.submit()
    assert exc.value.status_code == 403
    assert not h.db.receipts.rows and h.events == ["authorize"]


@pytest.mark.parametrize("mode", ["duplicate", "landed_lost", "false_ack", "missing_ack", "wrong_id"])
def test_uncertain_or_duplicate_claim_never_executes(wrapper, mode):
    h = Harness(wrapper)
    h.db.receipts.insert_mode = mode
    assert h.submit() == {"state": "pending"}
    assert h.executions == 0 and h.events.count("receipt") == 1


def test_absent_lost_claim_is_held_not_rejected(wrapper):
    h = Harness(wrapper)
    h.db.receipts.insert_mode = "absent_lost"
    held(h.submit)
    assert h.executions == 0 and h.events.count("receipt") == 1


@pytest.mark.parametrize("commit", [True, False])
@pytest.mark.parametrize("kind", ["http", "ordinary", "legacy_lesson", "legacy_payment"])
def test_post_claim_errors_resolve_only_through_proof(wrapper, commit, kind):
    h = Harness(wrapper)
    h.commit_effect = commit
    errors = {"http": HTTPException(409, "unsafe no-effect text"),
              "ordinary": OSError("synthetic lost acknowledgement"),
              "legacy_lesson": wrapper.LessonCompletionNotApplied({}, "unsafe legacy rejection"),
              "legacy_payment": wrapper.ManualPaymentNotApplied({})}
    h.execute_error = errors[kind]
    value = h.submit()
    assert value["state"] == ("completed" if commit else "pending")
    assert h.executions == 1 and h.events.count("receipt") == 1
    assert "rejection" not in repr(value) and "unsafe" not in repr(value)
    assert h.submit()["state"] == value["state"]
    assert h.executions == 1


def test_cancellation_preserves_original_claim_for_later_read(wrapper):
    h = Harness(wrapper)
    h.execute_error = asyncio.CancelledError()
    req = request()
    with pytest.raises(asyncio.CancelledError):
        h.submit(req=req)
    assert h.events.count("receipt") == 0
    held(lambda: wrapper.command_operation(req))
    assert h.receipt()["state"] == "completed"
    assert h.executions == 1


def test_completed_cache_without_domain_proof_is_not_success(wrapper):
    h = Harness(wrapper)
    scope = h.seed("completed")
    h.db.receipts.rows[scope["receipt_key"]["_id"]]["result"] = {"decision_status": "committed"}
    assert h.receipt() == {"state": "pending"}
    assert h.executions == 0


def test_no_late_generic_read_replaces_authorized_result(wrapper):
    h = Harness(wrapper)
    def replace_cache(db, locator):
        db.receipts.rows[locator["_id"]]["result"] = {"token": "late forbidden value"}
        db.receipts.read_failure = True
    h.after_authorized_view = replace_cache
    assert h.submit()["result"]["decision_status"] == "committed"
    assert h.events.count("receipt") == 1


@pytest.mark.parametrize("user", [{"id": "actor-a", "barn_id": "barn-b"},
                                  {"id": "other-reader", "barn_id": "other-barn"}])
def test_explicit_original_scope_retained_for_current_reader(wrapper, user):
    h = Harness(wrapper)
    original_scope = h.seed()
    h.write_allowed = False
    assert h.submit(user=user) == {"state": "pending"}
    assert h.receipt(user=user) == {"state": "pending"}
    assert list(h.db.receipts.rows) == [original_scope["receipt_key"]["_id"]]
    assert h.events == ["receipt", "receipt"] and h.executions == 0


def test_missing_original_scope_after_barn_change_cannot_create_replacement(wrapper):
    h = Harness(wrapper)
    held(lambda: h.submit(user={"id": "actor-a", "barn_id": "barn-b"}))
    assert not h.db.receipts.rows and h.events == ["receipt"]


def test_same_operation_string_distinct_scope_is_not_original_proof(wrapper):
    h = Harness(wrapper)
    first = h.seed()
    other = body(wrapper, original_scope={"actor_id": "actor-a", "barn_id": "barn-b"})
    second = h.seed(command=other)
    assert first["receipt_key"]["_id"] != second["receipt_key"]["_id"]
    assert h.submit() == {"state": "pending"}
    queries = [q for op, q, _ in h.db.receipts.calls if op == "find"]
    assert all(q.get("_id") == first["receipt_key"]["_id"] for q in queries)
    assert h.executions == 0


@pytest.mark.parametrize("change", [
    {"data": {"horse_ids": ["horse-a", "horse-a"]}},
    {"base_version": "different-review"},
    {"context": {"subject_id": "other-request", "record_id": ACTION, "source_version": "synthetic:v1"}},
])
def test_changed_raw_input_context_or_base_cannot_reuse_operation(wrapper, change):
    h = Harness(wrapper)
    h.seed()
    held(lambda: h.submit(body(wrapper, **change)))
    assert h.executions == 0 and h.events == ["receipt"]


def test_raw_fingerprint_distinct_from_normalized_values(wrapper):
    first = original(wrapper)
    duplicate = original(wrapper, body(wrapper, data={"horse_ids": ["horse-a", "horse-a"]}))
    assert first["fingerprint"] != duplicate["fingerprint"]
    assert first["receipt_key"] == duplicate["receipt_key"]


@pytest.mark.parametrize("field", ["actor_id", "barn_id", "adapter", "action", "request_id"])
def test_stored_original_identity_corruption_is_held(wrapper, field):
    h = Harness(wrapper)
    scope = h.seed()
    h.db.receipts.rows[scope["receipt_key"]["_id"]][field] = "corrupted"
    held(h.receipt)
    assert h.executions == 0


@pytest.mark.parametrize("field", ["scope", "proof_id", "plan_digest"])
def test_original_proof_plan_association_mismatch_is_held(wrapper, field):
    h = Harness(wrapper)
    scope = h.seed(with_proof=True)
    proof = h.proofs[scope["receipt_key"]["_id"]]
    proof[field] = {} if field == "scope" else "different"
    held(h.receipt)
    assert h.db.receipts.promotions == 0 and h.executions == 0


def test_scope_passes_exact_session_and_is_a_copy(wrapper):
    h = Harness(wrapper)
    scope = h.seed()
    operation = run(wrapper.read_domain_operation(h.db, locator=scope["receipt_key"],
        session=h.session, expected_fingerprint=scope["fingerprint"]))
    assert h.db.receipts.calls[-1][2]["session"] is h.session
    operation["scope"]["context"]["subject_id"] = "mutated-copy"
    assert h.db.receipts.rows[scope["receipt_key"]["_id"]]["context"]["subject_id"] == "business-request-a"


def test_preflight_context_mutation_cannot_replace_frozen_command_context(wrapper):
    async def mutate(parsed, user, context, base):
        context["subject_id"] = "other-business-request"
    h = Harness(wrapper, preflight=mutate)
    assert h.submit()["state"] == "completed"
    assert h.request_scope == original(wrapper)


@pytest.mark.parametrize("error", [OSError("synthetic read failed"), RuntimeError("synthetic finalize failed")])
def test_handler_failure_holds_without_disclosure_or_reexecution(wrapper, error):
    h = Harness(wrapper)
    h.handler_error = error
    held(h.submit)
    assert h.executions == 1
    h.handler_error = None
    assert h.receipt()["state"] == "completed"
    assert h.executions == 1


@pytest.mark.parametrize("mode", ["landed_lost", "false_ack", "missing_ack", "unmatched"])
def test_uncertain_cache_promotion_keeps_domain_proof_for_read_only_recovery(wrapper, mode):
    h = Harness(wrapper)
    h.db.receipts.promotion_mode = mode
    held(h.submit)
    assert h.executions == 1 and len(h.proofs) == 1
    h.db.receipts.promotion_mode = "acknowledged"
    assert h.receipt()["state"] == "completed"
    assert h.executions == 1


@pytest.mark.parametrize("status", [401, 403, 404, 409, 422, 500])
def test_handler_http_error_cannot_bypass_public_response_boundary(wrapper, status):
    h = Harness(wrapper)
    h.handler_error = HTTPException(status,
        {"result": {"token": "private-handler-detail"}, "oversized": "x" * 20000},
        headers={"X-Private-Detail": "must-not-escape"})
    with pytest.raises(HTTPException) as exc:
        h.submit()
    assert exc.value.status_code == (status if status in {401, 403, 404} else 409)
    assert exc.value.headers is None
    assert len(repr(exc.value.detail)) < 512
    assert "private-handler-detail" not in repr(exc.value.detail)
    assert "oversized" not in repr(exc.value.detail)
    assert h.executions == 1
    h.handler_error = None
    assert h.receipt()["state"] == "completed"
    assert h.executions == 1


def test_uncertain_initial_lookup_never_enters_mutation_path(wrapper):
    h = Harness(wrapper)
    h.seed()
    h.db.receipts.first_read_failure = True
    assert h.submit() == {"state": "pending"}
    assert h.events == ["receipt"] and h.executions == 0


@pytest.mark.parametrize("failure", ["preflight", "extra_field"])
def test_preclaim_validation_failure_does_not_create_an_operation(wrapper, failure):
    async def refuse(parsed, user, context, base):
        if failure == "preflight":
            raise ValueError("synthetic stale reviewed source")
    h = Harness(wrapper, preflight=refuse)
    command = body(wrapper, data={"unadmitted": True}) if failure == "extra_field" else body(wrapper)
    with pytest.raises(HTTPException) as exc:
        h.submit(command)
    assert exc.value.status_code == 422
    assert exc.value.detail["code"] == "editor_command_rejected"
    assert not h.db.receipts.rows and h.executions == 0


@pytest.mark.parametrize("mutation", [
    "wrong_key", "wrong_fingerprint", "wrong_context", "wrong_base", "missing_scope", "extra_internal", "extra_public",
    "missing_completed_result", "private_result", "oversized_result", "not_json", "nan_result",
])
def test_malformed_or_mismatched_handler_output_fails_closed(wrapper, mutation):
    scope = original(wrapper)
    async def broken(db, user, locator, *, expected_fingerprint=None):
        value = {"operation": copy.deepcopy(scope),
                 "response": {"state": "completed", "result": {"ok": True}}}
        if mutation == "wrong_key": value["operation"]["receipt_key"]["_id"] = "0" * 64
        elif mutation == "wrong_fingerprint": value["operation"]["fingerprint"] = "0" * 64
        elif mutation == "wrong_context": value["operation"]["context"]["subject_id"] = "different-request"
        elif mutation == "wrong_base": value["operation"]["base_version"] = "different-base"
        elif mutation == "missing_scope": value.pop("operation")
        elif mutation == "extra_internal": value["unreviewed"] = True
        elif mutation == "extra_public": value["response"]["operation_id"] = locator["_id"]
        elif mutation == "missing_completed_result": value["response"].pop("result")
        elif mutation == "private_result": value["response"]["result"] = {"nested": {"token": "secret"}}
        elif mutation == "oversized_result": value["response"]["result"] = {"value": "x" * 20000}
        elif mutation == "not_json": value["response"]["result"] = {"value": object()}
        elif mutation == "nan_result": value["response"]["result"] = {"value": float("nan")}
        return value
    h = Harness(wrapper, custom_handler=broken)
    h.seed()
    held(h.submit)
    assert h.executions == 0


@pytest.mark.parametrize("state", ["pending", "unknown", "conflict", "rejected"])
def test_noncompleted_authorized_states_do_not_imply_domain_success(wrapper, state):
    scope = original(wrapper)
    async def handler(db, user, locator, *, expected_fingerprint=None):
        return {"operation": scope, "response": {"state": state}}
    h = Harness(wrapper, custom_handler=handler)
    h.seed()
    assert h.submit() == {"state": state}
    assert h.executions == 0


@pytest.mark.parametrize("extra", ["reconcile", "protected_receipt_handler", "project_result", "not_callable", "dependencies", "router_dependencies"])
def test_incompatible_registration_rejected_before_routes(wrapper, extra):
    router = APIRouter()
    async def unused(*args, **kwargs):
        raise AssertionError("Registration must not execute callbacks")
    kwargs = {"receipt_handler": unused}
    if extra == "not_callable": kwargs["receipt_handler"] = True
    elif extra == "dependencies": kwargs["dependencies"] = [wrapper.Depends(unused)]
    elif extra == "router_dependencies": router.dependencies.append(wrapper.Depends(unused))
    else: kwargs[extra] = unused
    with pytest.raises(ValueError):
        wrapper.register_editor_command(router, db=DB(), get_current_user=unused,
            adapter=ADAPTER, action=ACTION, model=dict, authorize=unused, execute=unused, **kwargs)
    assert router.routes == []


def test_opt_in_route_has_only_principal_dependency_not_mutation_gate(wrapper):
    h = Harness(wrapper)
    for route in h.router.routes:
        assert len(route.dependant.dependencies) == 1
        dependency = route.dependant.dependencies[0].call
        assert dependency is not h.authorize_callback
        assert dependency is not h.prepare_callback


def test_legacy_model_rejects_domain_selector_and_domain_requires_it(wrapper):
    data = body(wrapper).model_dump()
    with pytest.raises(wrapper.ValidationError):
        wrapper.Command.model_validate(data)
    data.pop("original_scope")
    with pytest.raises(wrapper.ValidationError):
        wrapper.DomainCommand.model_validate(data)


def test_default_registration_keeps_legacy_mutation_before_replay(wrapper):
    db = DB()
    calls = []
    router = APIRouter()
    async def principal(): return USER
    async def authorize(db, user, context): calls.append("authorize")
    async def execute(*args): calls.append("execute"); return {"id": "legacy-a"}
    wrapper.register_editor_command(router, db=db, get_current_user=principal, adapter=ADAPTER,
        action=ACTION, model=dict, authorize=authorize, execute=execute)
    post = next(r.endpoint for r in router.routes if "POST" in r.methods)
    payload = body(wrapper).model_dump(); payload.pop("original_scope")
    command = wrapper.Command.model_validate(payload)
    first = run(post(command, request(), Response(), USER))
    second = run(post(command, request(), Response(), USER))
    assert first == second and first["result"] == {"id": "legacy-a"}
    assert calls == ["authorize", "execute", "authorize"]


def test_care_protected_registration_keeps_its_existing_stored_dispatch(wrapper):
    db = DB()
    calls = []
    router = APIRouter()
    async def principal(): return USER
    async def authorize(db, user, context): calls.append("authorize")
    async def execute(*args): raise AssertionError("No fresh Care execution")
    async def care_handler(db, user, locator, *, expected_fingerprint=None):
        calls.append("care_handler")
        return {"state": "pending", **{k: locator[k] for k in ("request_id", "adapter", "action")}}
    scope = original(wrapper)
    db.receipts.rows[scope["receipt_key"]["_id"]] = {**scope["receipt_key"], "state": "pending"}
    wrapper.register_editor_command(router, db=db, get_current_user=principal, adapter=ADAPTER,
        action=ACTION, model=dict, authorize=authorize, execute=execute,
        project_result=lambda value: value, protected_receipt_handler=care_handler)
    post = next(r.endpoint for r in router.routes if "POST" in r.methods)
    payload = body(wrapper).model_dump(); payload.pop("original_scope")
    assert run(post(wrapper.Command.model_validate(payload), request(), Response(), USER))["state"] == "pending"
    assert calls == ["authorize", "care_handler"]


def test_private_loader_keeps_global_core_and_importer_unchanged():
    before = {k: sys.modules.get(k) for k in ("core", "core.tenancy")}
    importer = builtins.__import__
    with load_wrapper() as module:
        assert module.__name__.startswith("_editor_domain_private_")
        assert builtins.__import__ is importer
        assert {k: sys.modules.get(k) for k in before} == before
    assert module.__name__ not in sys.modules
    assert builtins.__import__ is importer


def test_plan_read_keeps_the_original_scope_and_winner_in_the_selected_session(wrapper):
    h = Harness(wrapper)
    scope = h.seed(with_proof=True)
    key = scope["receipt_key"]["_id"]
    snapshot = copy.deepcopy(h.db.receipts.rows[key])
    live = h.db.receipts.rows[key]
    live["operation_plan"]["proof_id"] = "different-live-winner"
    live["operation_plan_digest"] = wrapper.version(live["operation_plan"])
    observed = []

    async def read(query, *, session=None):
        observed.append((copy.deepcopy(query), session))
        row = snapshot if session is h.session else live
        return copy.deepcopy(row) if Rows.matches(row, query) else None

    h.db.receipts.find_one = read

    async def protected_reads():
        operation = await wrapper.read_domain_operation(
            h.db, locator=scope["receipt_key"], session=h.session,
            expected_fingerprint=scope["fingerprint"])
        return await wrapper.read_operation_plan(h.db, **operation["scope"], session=h.session)

    frozen = run(protected_reads())
    assert frozen["plan"]["proof_id"] == "domain-proof-a"
    assert frozen["digest"] == snapshot["operation_plan_digest"]
    assert len(observed) == 2 and all(session is h.session for _, session in observed)
    # Legacy default still reads with explicit None, rather than adopting a
    # session or a newer winner from any ambient transaction context.
    legacy = run(wrapper.read_operation_plan(h.db, **scope))
    assert legacy["plan"]["proof_id"] == "different-live-winner"
    assert observed[-1][1] is None
    assert h.executions == 0


@pytest.mark.parametrize("field", ["fingerprint", "context", "base_version"])
def test_plan_read_holds_mismatched_original_scope_in_an_explicit_session(wrapper, field):
    h = Harness(wrapper)
    scope = h.seed(with_proof=True)
    mismatched = copy.deepcopy(scope)
    if field == "context":
        mismatched[field]["subject_id"] = "different-original-subject"
    else:
        mismatched[field] = "f" * 64 if field == "fingerprint" else "different-reviewed-base"
    h.db.receipts.calls.clear()
    with pytest.raises(HTTPException) as caught:
        run(wrapper.read_operation_plan(h.db, **mismatched, session=h.session))
    assert caught.value.status_code == 409
    assert len(h.db.receipts.calls) == 1
    assert h.db.receipts.calls[0][0] == "find"
    assert h.db.receipts.calls[0][2]["session"] is h.session
    assert h.executions == 0


def test_plan_read_rejects_changed_frozen_digest_without_repair_or_replay(wrapper):
    h = Harness(wrapper)
    scope = h.seed(with_proof=True)
    row = h.db.receipts.rows[scope["receipt_key"]["_id"]]
    row["operation_plan"]["proof_id"] = "tampered-without-new-digest"
    before = copy.deepcopy(row)
    h.db.receipts.calls.clear()
    with pytest.raises(HTTPException) as caught:
        run(wrapper.read_operation_plan(h.db, **scope, session=h.session))
    assert caught.value.status_code == 409
    assert row == before
    assert [call[0] for call in h.db.receipts.calls] == ["find"]
    assert h.db.receipts.calls[0][2]["session"] is h.session
    assert h.executions == 0


def test_freeze_stays_outside_the_domain_session_and_preserves_its_first_winner(wrapper):
    h = Harness(wrapper)
    scope = h.seed()
    plan = {"schema_version": 1, "receipt_id": scope["receipt_key"]["_id"],
            "proof_id": "first-proof"}
    first = run(wrapper.freeze_operation_plan(h.db, **scope, candidate_plan=plan))
    competing = {**plan, "proof_id": "second-proof"}
    with pytest.raises(HTTPException) as caught:
        run(wrapper.freeze_operation_plan(h.db, **scope, candidate_plan=competing))
    assert caught.value.status_code == 409
    assert all(call[2]["session"] is None for call in h.db.receipts.calls)
    frozen = run(wrapper.read_operation_plan(h.db, **scope, session=h.session))
    assert frozen == first
    assert h.executions == 0


class GuardSession:
    def __init__(self, client):
        self.client = client
        self.in_transaction = True
        self.has_ended = False
        self.epoch = 1


class GuardView:
    def __init__(self, session):
        self.session = session
        self.active = True


class GuardRows(Rows):
    """Finite CAS model, not a Mongo transaction/conflict implementation."""
    def __init__(self, module, rows):
        super().__init__()
        self.module, self.rows = module, rows
        self.before_write = None
        self.ack_mode = "ok"
        self.updates = []

    def matches(self, row, query):
        query = dict(query)
        expression = query.pop("$expr", MISSING)
        if expression is not MISSING:
            # Aggregation expression $type describes the entire value. In
            # contrast, a scalar query equality can also match array items.
            for clause in expression["$and"]:
                operand, wanted = clause["$eq"]
                value = row.get(operand["$type"][1:], MISSING)
                kind = {self.module.Int64: "long", int: "int", bool: "bool", str: "string",
                        float: "double", dict: "object", list: "array", type(None): "null"}.get(type(value), "missing")
                if kind != wanted:
                    return False
        condition = query.pop(self.module._DOMAIN_GUARD_REVISION, MISSING)
        if condition is not MISSING:
            value = row.get(self.module._DOMAIN_GUARD_REVISION, MISSING)
            if value != condition["$eq"] and not (isinstance(value, list) and condition["$eq"] in value):
                return False
        for key, expected in query.items():
            actual = row.get(key, MISSING)
            if isinstance(expected, dict) and "$exists" in expected:
                if (actual is not MISSING) != expected["$exists"]:
                    return False
            elif actual != expected and not (isinstance(actual, list) and expected in actual):
                return False
        return True

    async def update_one(self, query, update, *, session):
        self.calls.append(("update", copy.deepcopy(query), {"session": session}))
        self.updates.append(copy.deepcopy(update))
        if self.before_write:
            self.before_write()
        if self.ack_mode == "conflict":
            raise OSError("synthetic native transaction write conflict")
        row = next((r for r in self.rows.values() if self.matches(r, query)), None)
        if row is not None:
            row.update(copy.deepcopy(update["$set"]))
        if self.ack_mode == "lost":
            raise OSError("synthetic write acknowledged only by storage; reply lost")
        if self.ack_mode == "missing":
            return None
        ack = types.SimpleNamespace(acknowledged=True, matched_count=int(row is not None),
                                    modified_count=int(row is not None))
        overrides = {"false_ack": ("acknowledged", False), "numeric_ack": ("acknowledged", 1),
                     "zero_match": ("matched_count", 0), "multi_match": ("matched_count", 2),
                     "bool_match": ("matched_count", True), "zero_modified": ("modified_count", 0),
                     "multi_modified": ("modified_count", 2), "bool_modified": ("modified_count", True)}
        if self.ack_mode in overrides:
            name, value = overrides[self.ack_mode]
            setattr(ack, name, value)
        return ack


class GuardHarness:
    def __init__(self, module):
        self.m = module
        self.h = Harness(module)
        self.scope = self.h.seed(with_proof=True)
        self.db = self.h.db
        self.db.client = object()
        self.db.receipts = GuardRows(module, self.db.receipts.rows)
        self.row = self.db.receipts.rows[self.scope["receipt_key"]["_id"]]
        self.row[module._DOMAIN_GUARD_REVISION] = module.Int64(0)
        self.session = GuardSession(self.db.client)
        self.view = GuardView(self.session)
        self.digest = self.row["operation_plan_digest"]

        def observe_attempt(db, session, view):
            assert db is self.db and view.session is session and view.active is True
            return str(session.epoch).encode("ascii")

        # Explicitly synthetic qualification only. No production binding is
        # added by the product module or inferred from these references.
        self.binding = module._DomainGuardBinding(
            db=self.db, session_type=GuardSession, attempt_id=observe_attempt,
            contracts={k: module.version({"synthetic_contract": k}) for k in module._DOMAIN_GUARD_CONTRACTS})
        module._DOMAIN_GUARD_BINDINGS = (self.binding,)

    def kwargs(self):
        return dict(locator=copy.deepcopy(self.scope["receipt_key"]),
                    expected_scope=copy.deepcopy(self.scope), expected_plan_digest=self.digest,
                    session=self.session, view=self.view)

    def issue(self, **changes):
        return run(self.m.guard_domain_operation(self.db, **{**self.kwargs(), **changes}))

    def consume(self, witness, **changes):
        args = {"db": self.db, **self.kwargs(), **changes}
        return self.m.require_domain_operation_guard(witness, **args)


def test_shared_guard_default_readiness_is_empty_and_performs_no_io(wrapper):
    g = GuardHarness(wrapper)
    wrapper._DOMAIN_GUARD_BINDINGS = ()
    before = copy.deepcopy(g.row)
    with pytest.raises(HTTPException):
        g.issue()
    assert g.db.receipts.calls == [] and g.row == before
    assert len(wrapper._DOMAIN_GUARD_WITNESSES) == 0


def test_shared_guard_writes_one_real_revision_and_returns_only_opaque_witness(wrapper):
    g = GuardHarness(wrapper)
    before = copy.deepcopy(g.row)
    token = g.issue()
    assert type(token) is wrapper._DomainOperationGuard
    assert g.consume(token) is None
    assert g.consume(token) is None  # validation is not another row write
    assert [x[0] for x in g.db.receipts.calls] == ["find", "find", "find", "update"]
    assert all(x[2]["session"] is g.session for x in g.db.receipts.calls)
    query = g.db.receipts.calls[-1][1]
    assert query["_id"] == g.scope["receipt_key"]["_id"] and type(query["_id"]) is str
    assert query["operation_plan"] == before["operation_plan"]
    assert query["operation_plan_digest"] == g.digest
    assert query[wrapper._DOMAIN_GUARD_REVISION] == {"$eq": wrapper.Int64(0)}
    type_checks = {item["$eq"][0]["$type"]: item["$eq"][1] for item in query["$expr"]["$and"]}
    assert type_checks == {"$_id": "string", "$actor_id": "string", "$barn_id": "string",
                          "$adapter": "string", "$action": "string", "$request_id": "string",
                          "$fingerprint": "string", "$base_version": "string", "$state": "string",
                          "$operation_plan_digest": "string", "$context": "object", "$operation_plan": "object",
                          "$" + wrapper._DOMAIN_GUARD_REVISION: "long"}
    assert g.db.receipts.updates == [{"$set": {wrapper._DOMAIN_GUARD_REVISION: wrapper.Int64(1)}}]
    assert type(g.row[wrapper._DOMAIN_GUARD_REVISION]) is wrapper.Int64
    assert {k: v for k, v in g.row.items() if k != wrapper._DOMAIN_GUARD_REVISION} == {
        k: v for k, v in before.items() if k != wrapper._DOMAIN_GUARD_REVISION}
    with pytest.raises(TypeError):
        vars(token)
    assert g.h.executions == 0 and g.h.events == [] and g.db.receipts.promotions == 0


@pytest.mark.parametrize("revision", [MISSING, None, False, True, 0, 1.0, "0", -1, 2**63 - 1])
def test_shared_guard_holds_uninitialized_null_wrong_type_or_exhausted_revision(wrapper, revision):
    g = GuardHarness(wrapper)
    if revision is MISSING:
        del g.row[wrapper._DOMAIN_GUARD_REVISION]
    else:
        g.row[wrapper._DOMAIN_GUARD_REVISION] = wrapper.Int64(revision) if type(revision) is int and revision != 0 else revision
    before = copy.deepcopy(g.row)
    with pytest.raises(HTTPException):
        g.issue()
    assert g.row == before and not g.db.receipts.updates
    assert len(wrapper._DOMAIN_GUARD_WITNESSES) == 0


def test_shared_guard_last_revision_is_real_and_cannot_overflow(wrapper):
    g = GuardHarness(wrapper)
    g.row[wrapper._DOMAIN_GUARD_REVISION] = wrapper.Int64(2**63 - 2)
    token = g.issue()
    assert g.consume(token) is None
    assert g.row[wrapper._DOMAIN_GUARD_REVISION] == 2**63 - 1
    with pytest.raises(HTTPException):
        g.issue()
    assert len(g.db.receipts.updates) == 1


@pytest.mark.parametrize("kind", ["new", "copy", "deepcopy", "boolean", "mapping"])
def test_shared_guard_rejects_forged_or_copied_witness(wrapper, kind):
    g = GuardHarness(wrapper)
    valid = g.issue()
    tokens = {"new": wrapper._DomainOperationGuard(), "copy": copy.copy(valid),
              "deepcopy": copy.deepcopy(valid), "boolean": True, "mapping": {"guarded": True}}
    with pytest.raises(HTTPException):
        g.consume(tokens[kind])
    assert g.consume(valid) is None


@pytest.mark.parametrize("change", ["retry", "ended", "inactive", "ended_view", "new_view",
                                   "new_session", "session_client", "db_client", "readiness", "plan", "scope"])
def test_shared_guard_witness_cannot_cross_attempt_view_scope_or_readiness(wrapper, change):
    g = GuardHarness(wrapper)
    token = g.issue()
    args = {}
    if change == "retry": g.session.epoch += 1
    elif change == "ended": g.session.has_ended = True
    elif change == "inactive": g.session.in_transaction = False
    elif change == "ended_view": g.view.active = False
    elif change == "new_view": args["view"] = GuardView(g.session)
    elif change == "new_session": args["session"] = GuardSession(g.db.client)
    elif change == "session_client": g.session.client = object()
    elif change == "db_client": g.db.client = object()
    elif change == "readiness": wrapper._DOMAIN_GUARD_BINDINGS = ()
    elif change == "plan": args["expected_plan_digest"] = "0" * 64
    elif change == "scope":
        args["expected_scope"] = copy.deepcopy(g.scope)
        args["expected_scope"]["base_version"] = "other-review"
    with pytest.raises(HTTPException):
        g.consume(token, **args)
    assert len(g.db.receipts.updates) == 1


@pytest.mark.parametrize("field", ["_id", "actor_id", "barn_id", "adapter", "action", "request_id",
                                   "fingerprint", "context", "base_version", "digest"])
def test_shared_guard_rejects_wrong_original_identity_or_frozen_basis(wrapper, field):
    g = GuardHarness(wrapper)
    args = g.kwargs()
    if field in args["locator"]:
        args["locator"][field] = 42 if field == "_id" else "other"
    elif field == "digest": args["expected_plan_digest"] = "f" * 64
    elif field == "context": args["expected_scope"][field]["subject_id"] = "another-horse"
    else: args["expected_scope"][field] = "f" * 64 if field == "fingerprint" else "other-base"
    with pytest.raises(HTTPException):
        g.issue(**args)
    assert not g.db.receipts.updates and g.h.executions == 0


@pytest.mark.parametrize("field", ["_id", "actor_id", "barn_id", "adapter", "action", "request_id",
                                   "fingerprint", "context", "base_version", "operation_plan",
                                   "operation_plan_digest", "revision_type", "revision_array", "actor_array",
                                   "context_array", "plan_array", "delete"])
def test_shared_guard_cas_holds_changes_to_consumed_row_or_native_revision_type(wrapper, field):
    g = GuardHarness(wrapper)
    def change():
        if field == "delete": g.db.receipts.rows.clear()
        elif field == "revision_type": g.row[wrapper._DOMAIN_GUARD_REVISION] = 0
        elif field == "revision_array": g.row[wrapper._DOMAIN_GUARD_REVISION] = [wrapper.Int64(0)]
        elif field == "actor_array": g.row["actor_id"] = [g.row["actor_id"]]
        elif field == "context_array": g.row["context"] = [copy.deepcopy(g.row["context"])]
        elif field == "plan_array": g.row["operation_plan"] = [copy.deepcopy(g.row["operation_plan"])]
        elif field == "context": g.row[field] = {**g.row[field], "subject_id": "other-horse"}
        elif field == "operation_plan": g.row[field] = {**g.row[field], "proof_id": "replacement"}
        else: g.row[field] = "changed"
    g.db.receipts.before_write = change
    with pytest.raises(HTTPException):
        g.issue()
    assert len(wrapper._DOMAIN_GUARD_WITNESSES) == 0
    assert g.h.executions == 0 and g.h.events == []


@pytest.mark.parametrize("mode", ["missing", "false_ack", "numeric_ack", "zero_match", "multi_match",
                                  "bool_match", "zero_modified", "multi_modified", "bool_modified", "lost", "conflict"])
def test_shared_guard_failed_or_uncertain_ack_never_mints_witness(wrapper, mode):
    g = GuardHarness(wrapper)
    g.db.receipts.ack_mode = mode
    with pytest.raises(HTTPException) as error:
        g.issue()
    assert error.value.detail["code"] == "editor_receipt_pending"
    assert len(wrapper._DOMAIN_GUARD_WITNESSES) == 0
    assert g.row["state"] == "pending" and g.h.executions == 0


@pytest.mark.parametrize("change", ["retry", "end_view", "change_client"])
def test_shared_guard_rechecks_attempt_after_ack_before_minting(wrapper, change):
    g = GuardHarness(wrapper)
    def mutate():
        if change == "retry": g.session.epoch += 1
        elif change == "end_view": g.view.active = False
        else: g.session.client = object()
    g.db.receipts.before_write = mutate
    with pytest.raises(HTTPException):
        g.issue()
    assert len(wrapper._DOMAIN_GUARD_WITNESSES) == 0


def test_shared_guard_preserves_completed_lifecycle_and_private_cache_without_projection(wrapper):
    g = GuardHarness(wrapper)
    g.row.update(state="completed", result={"private_cache": "must-not-be-returned"}, completed_at="saved-time")
    token = g.issue()
    assert g.consume(token) is None
    assert g.row["result"] == {"private_cache": "must-not-be-returned"}
    assert g.row["completed_at"] == "saved-time" and g.row["state"] == "completed"
    assert g.h.executions == 0


@pytest.mark.parametrize("state", ["rejected", "unknown", "archived"])
def test_shared_guard_nonparticipating_lifecycle_cannot_be_promoted(wrapper, state):
    g = GuardHarness(wrapper)
    g.row["state"] = state
    with pytest.raises(HTTPException):
        g.issue()
    assert g.row["state"] == state and not g.db.receipts.updates


@pytest.mark.parametrize("case", ["missing", "duplicate", "wrong_session_type", "false_attempt", "empty_attempt", "bad_view"])
def test_shared_guard_readiness_and_native_attempt_fail_before_storage(wrapper, case):
    g = GuardHarness(wrapper)
    if case == "missing": wrapper._DOMAIN_GUARD_BINDINGS = ()
    elif case == "duplicate": wrapper._DOMAIN_GUARD_BINDINGS = (g.binding, g.binding)
    elif case == "wrong_session_type": g.binding.session_type = object
    elif case == "false_attempt": g.binding.attempt_id = lambda *a: True
    elif case == "empty_attempt": g.binding.attempt_id = lambda *a: b""
    else: g.view = {"active": True}
    with pytest.raises(HTTPException):
        g.issue()
    assert g.db.receipts.calls == []


def test_shared_guard_default_does_not_initialize_revision_or_change_original_creator(wrapper):
    h = Harness(wrapper)
    assert wrapper._DOMAIN_GUARD_BINDINGS == ()
    assert h.submit()["state"] == "completed"
    assert all(wrapper._DOMAIN_GUARD_REVISION not in r for r in h.db.receipts.rows.values())
    assert h.executions == 1


def test_shared_guard_never_uses_client_equality_as_identity(wrapper):
    class EqualClient:
        def __eq__(self, other): return True
    g = GuardHarness(wrapper)
    old = EqualClient()
    g.db.client = g.session.client = g.binding.client = old
    token = g.issue()
    replacement = EqualClient()
    g.db.client = g.session.client = g.binding.client = replacement
    assert old == replacement and old is not replacement
    with pytest.raises(HTTPException):
        g.consume(token)


def test_shared_guard_never_transfers_to_another_database(wrapper):
    g = GuardHarness(wrapper)
    token = g.issue()
    other = DB()
    other.client = g.db.client
    with pytest.raises(HTTPException):
        g.consume(token, db=other)
    assert other.receipts.calls == []


def test_shared_guard_rejects_tampered_plan_without_repair(wrapper):
    g = GuardHarness(wrapper)
    g.row["operation_plan"]["proof_id"] = "tampered"
    before = copy.deepcopy(g.row)
    with pytest.raises(HTTPException):
        g.issue()
    assert g.row == before and not g.db.receipts.updates
