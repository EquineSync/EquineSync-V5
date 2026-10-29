"""FAC-I1 offline domain/refusal checks, not native or end-to-end acceptance.

Private imports of exact source, in-memory receipt rows and synthetic current
readers. No server/auth/DB/provider imports, global core replacement, network,
real clients or existing suite execution. Refusal setup is adapted unchanged
from the pinned shared domain-receipt test harness, not a production engine.
"""
import asyncio
import builtins
import copy
from contextlib import asynccontextmanager, contextmanager
from contextvars import Context, ContextVar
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

USER = {"id": "Jo", "barn_id": "barn-a"}
NOW = "2026-10-24T12:34:56+00:00"
BASE = Path(__file__).parents[1]
DIRECT_IMPORTS = {
    "editor_commands": {
        ("hashlib", (), 0), ("json", (), 0),
        ("datetime", ("datetime", "timezone"), 0),
        ("weakref", ("WeakKeyDictionary",), 0),
        ("bson.int64", ("Int64",), 0),
        ("fastapi", ("Depends", "HTTPException", "Request", "Response"), 0),
        ("pydantic", ("BaseModel", "ConfigDict", "Field", "ValidationError"), 0),
        ("pymongo.errors", ("DuplicateKeyError",), 0)},
    "facility_issues": {("copy", (), 0), ("datetime", ("datetime", "timezone"), 0),
                        ("fastapi", ("HTTPException",), 0)},
    "recovery_facility_issues": {("json", (), 0), ("re", (), 0),
                                 ("fastapi", ("HTTPException",), 0)},
}
FORBIDDEN_IMPORTS = ("server", "core.auth", "core.database", "motor", "core.task_engine")
_IMPORT_OBSERVER = ContextVar("fac_i1_import_observer", default=None)


class ImportBoundary:
    """Observe attempted imports, including cache hits, only in this loader.

    The short synchronous scopes surround source execution or a private
    module's import statement. Other contexts use the exact previous importer.
    No forbidden name is imported to probe the boundary, and no process module
    cache entries are added, removed or replaced by this observer.
    """
    def __init__(self):
        self.attempts = []

    def record(self, owner, mechanism, name, fromlist=(), level=0, package=None):
        absolute = importlib.util.resolve_name("." * level + name, package) if level else name
        targets = (absolute, *(absolute + "." + part for part in (fromlist or ()) if part != "*"))
        blocked = any(target == denied or target.startswith(denied + ".")
                      for target in targets for denied in FORBIDDEN_IMPORTS)
        self.attempts.append({"owner": owner, "mechanism": mechanism,
                              "targets": targets, "blocked": blocked})
        if blocked:
            raise ImportError("Forbidden Facilities import attempt: " + repr(targets))

    @contextmanager
    def observe(self, owner, *, import_delegate=None, module_delegate=None):
        previous_import = builtins.__import__
        previous_module = importlib.import_module
        token = _IMPORT_OBSERVER.set((self, owner))

        def observed_import(name, globals=None, locals=None, fromlist=(), level=0):
            active = _IMPORT_OBSERVER.get()
            if active is not None and active[0] is self:
                self.record(active[1], "builtin", name, fromlist, level,
                            (globals or {}).get("__package__"))
                delegate = previous_import if import_delegate is None else import_delegate
                return delegate(name, globals, locals, fromlist, level)
            return previous_import(name, globals, locals, fromlist, level)

        def observed_module(name, package=None):
            active = _IMPORT_OBSERVER.get()
            if active is not None and active[0] is self:
                absolute = importlib.util.resolve_name(name, package) if name.startswith(".") else name
                self.record(active[1], "importlib", absolute)
                delegate = previous_module if module_delegate is None else module_delegate
                return delegate(name, package)
            return previous_module(name, package)

        builtins.__import__ = observed_import
        importlib.import_module = observed_module
        try:
            yield
        finally:
            # Do not clobber another context's replacement. A displaced wrapper
            # is inert once its context token is reset, even if retained in a
            # replacement's delegate chain. Restore each still-owned slot.
            conflicts = []
            if builtins.__import__ is observed_import:
                builtins.__import__ = previous_import
            else:
                conflicts.append("builtins.__import__")
            if importlib.import_module is observed_module:
                importlib.import_module = previous_module
            else:
                conflicts.append("importlib.import_module")
            _IMPORT_OBSERVER.reset(token)
            if conflicts:
                raise RuntimeError("Facilities import observer displaced: " + ", ".join(conflicts))


@contextmanager
def private_sources():
    """No global core packages replaced; direct import growth fails closed."""
    loaded, names = {}, []
    boundary = ImportBoundary()
    tenancy = types.SimpleNamespace(resolve_barn_id=lambda user: user.get("barn_id"))
    try:
        for stem in ("editor_commands", "facility_issues", "recovery_facility_issues"):
            name = "_fac_i1_" + stem + "_" + uuid.uuid4().hex
            spec = importlib.util.spec_from_file_location(name, BASE / "core" / (stem + ".py"))
            mod = importlib.util.module_from_spec(spec)

            def local_import(name, globals=None, locals=None, fromlist=(), level=0, owner=stem):
                key = (name, tuple(fromlist or ()), level)
                with boundary.observe(owner):
                    boundary.record(owner, "private", name, fromlist, level,
                                    (globals or {}).get("__package__"))
                    if owner == "editor_commands" and key == ("core.tenancy", ("resolve_barn_id",), 0):
                        return tenancy
                    if owner == "facility_issues" and key == ("core", ("editor_commands",), 0):
                        return types.SimpleNamespace(editor_commands=loaded["editor_commands"])
                    if owner == "recovery_facility_issues" and key == ("core", ("facility_issues",), 0):
                        return types.SimpleNamespace(facility_issues=loaded["facility_issues"])
                    if key not in DIRECT_IMPORTS[owner]:
                        raise ImportError("Unadmitted direct Facilities test import: " + repr(key))
                    return builtins.__import__(name, globals, locals, fromlist, level)

            mod.__builtins__ = dict(vars(builtins), __import__=local_import)
            if name in sys.modules:
                raise RuntimeError("Private test module collision")
            sys.modules[name] = mod
            names.append(name)
            with boundary.observe(stem):
                spec.loader.exec_module(mod)
            loaded[stem] = mod
        yield types.SimpleNamespace(shared=loaded["editor_commands"],
                                    domain=loaded["facility_issues"],
                                    recovery=loaded["recovery_facility_issues"],
                                    import_attempts=boundary.attempts)
    finally:
        for name in names:
            sys.modules.pop(name, None)


@pytest.fixture
def modules():
    with private_sources() as values:
        yield values


@pytest.fixture(autouse=True)
def refusal_integrity():
    if os.environ.get("EQUINESYNC_P0_ISOLATED") == "1":
        import threading
        assert _ISOLATED_PROFILE is not None
        assert sys.getprofile() is _ISOLATED_PROFILE
        assert threading.getprofile() is _ISOLATED_PROFILE
    yield
    if _ISOLATED_PROFILE is not None:
        assert sys.getprofile() is _ISOLATED_PROFILE


def run(value):
    return asyncio.run(value)


def report(**changes):
    data = {"target_kind": "equipment_item", "target_id": "T7", "target_version": "target-v1",
            "description": "  Worn girth  ", "observed_at": None, "photo_refs": []}
    data.update(changes)
    return data


def observations(data):
    return {"target": {"kind": data["target_kind"], "id": data["target_id"], "barn_id": "barn-a",
                       "source_version": data["target_version"], "archived": False},
            "responsibility": {"team_id": "maintenance-a", "barn_id": "barn-a",
                               "target_kind": data["target_kind"], "target_id": data["target_id"],
                               "source_version": "routing-v1"},
            "attachments": [{**x, "barn_id": "barn-a", "target_kind": data["target_kind"],
                             "target_id": data["target_id"], "state": "available"} for x in data["photo_refs"]]}


def command(m, data=None, **changes):
    data = report() if data is None else data
    raw = {"request_id": "report-one", "base_version": "review-v1",
           "context": {"subject_id": data["target_id"], "record_id": "new", "source_version": data["target_version"]},
           "original_scope": {"actor_id": USER["id"], "barn_id": USER["barn_id"]}, "data": data}
    raw.update(changes)
    return m.shared.DomainCommand.model_validate(raw)


def original(m, body):
    locator = m.shared.domain_receipt_locator(original_scope=body.original_scope,
        adapter=m.domain.ADAPTER, action=m.domain.ACTION, request_id=body.request_id)
    context = {"adapter": m.domain.ADAPTER, **body.context.model_dump()}
    return {"receipt_key": locator, "context": context, "base_version": body.base_version,
            "fingerprint": m.shared.version({"context": context, "data": body.data, "base_version": body.base_version})}


MISSING = object()


class Rows:
    """Only the real wrapper's receipt protocol is modelled; no issue store."""
    def __init__(self):
        self.rows, self.calls = {}, []
        self.mode = "ack"

    def matches(self, row, query):
        for key, value in query.items():
            actual = row.get(key, MISSING)
            if isinstance(value, dict) and "$exists" in value:
                if (actual is not MISSING) != value["$exists"]:
                    return False
            elif actual != value:
                return False
        return True

    async def find_one(self, query, **kwargs):
        self.calls.append(("find", copy.deepcopy(query)))
        return next((copy.deepcopy(r) for r in self.rows.values() if self.matches(r, query)), None)

    async def insert_one(self, row):
        self.calls.append(("insert", copy.deepcopy(row)))
        if self.mode == "absent_lost":
            raise OSError("synthetic missing acknowledgement")
        if row["_id"] in self.rows:
            raise DuplicateKeyError("synthetic duplicate")
        self.rows[row["_id"]] = copy.deepcopy(row)
        if self.mode in {"landed_lost", "duplicate"}:
            raise DuplicateKeyError("synthetic unacknowledged winner")
        return types.SimpleNamespace(acknowledged=True, inserted_id=row["_id"])

    async def update_one(self, query, update, **kwargs):
        self.calls.append(("update", copy.deepcopy(query)))
        found = next((r for r in self.rows.values() if self.matches(r, query)), None)
        if found is not None:
            found.update(copy.deepcopy(update["$set"]))
        return types.SimpleNamespace(acknowledged=True, matched_count=int(found is not None))


class DB:
    def __init__(self):
        self.receipts = Rows()

    def __getitem__(self, name):
        assert name == "registered_editor_command_receipts", "No domain store or cross-domain effects allowed"
        return self.receipts


class Sources:
    def __init__(self):
        self.observations = 0
        self.allowed = True
        self.override = None
        self.error = None

    async def authorize_report(self, db, user, context):
        if not self.allowed or user != USER:
            raise HTTPException(403, "synthetic current write denied")

    async def observe(self, db, user, data, scope):
        self.observations += 1
        if self.error is not None:
            raise self.error
        return self.override if self.override is not None else observations(data)


class Harness:
    """Synthetic complete read attempt, never a native Identity qualification."""
    def __init__(self, m, *, bound=True):
        self.m, self.db, self.sources = m, DB(), Sources()
        self.proof = None
        self.read_allowed = True
        self.finalize_allowed = True
        self.exit_allowed = True
        self.current_readers = {"Jo", "Manager"}
        self.session = object()
        self.adapter = m.domain.FacilityIssueAdapter(
            sources=self.sources if bound else None,
            read_attempt=self.read_attempt if bound else None)
        self.router = APIRouter()

        async def current_user():
            raise AssertionError("Endpoint callbacks receive explicit synthetic users; no auth call")

        m.domain.register_facility_issue_command(self.router, db=self.db,
                                                get_current_user=current_user, adapter=self.adapter)
        self.post = next(r.endpoint for r in self.router.routes if "POST" in r.methods)
        self.get = next(r.endpoint for r in self.router.routes if "GET" in r.methods)

    @asynccontextmanager
    async def read_attempt(self, db, user, locator):
        assert db is self.db
        owner = self

        class Attempt:
            session = owner.session

            async def authorize_read(self, key):
                if (not owner.read_allowed or user.get("id") not in owner.current_readers
                        or user.get("barn_id") != key["barn_id"]):
                    raise HTTPException(403, "synthetic current read denied")

            async def read_issue_proof(self, scope, frozen):
                return copy.deepcopy(owner.proof)

            async def finalize_read(self, scope, frozen, proof):
                if not owner.finalize_allowed:
                    raise HTTPException(403, "synthetic authority changed during read")

        yield Attempt()
        if not self.exit_allowed:
            raise OSError("synthetic failed protected read exit")

    def submit(self, body=None, user=None):
        req = Request({"type": "http", "method": "POST", "path": "/not-mounted", "headers": []})
        return run(self.post(body or command(self.m), req, Response(), copy.deepcopy(USER if user is None else user)))

    def receipt(self, user=None):
        return run(self.get("report-one", Response(), "Jo", "barn-a", copy.deepcopy(USER if user is None else user)))

    def seed(self, body=None, *, proof=True):
        body = body or command(self.m)
        scope = original(self.m, body)
        self.db.receipts.rows[scope["receipt_key"]["_id"]] = {
            **scope["receipt_key"], **{k: scope[k] for k in ("context", "fingerprint", "base_version")}, "state": "pending"}
        plan = self.m.domain.build_report_plan(body.data, scope, **observations(body.data), entered_at=NOW)
        frozen = run(self.m.shared.freeze_operation_plan(self.db, **scope, candidate_plan=plan))
        if proof:
            self.proof = {"operation": copy.deepcopy(scope), "proof_id": plan["proof_id"],
                          "plan_digest": frozen["digest"], "issue_id": "W1", "issue_version": "issue-v1",
                          "issue_status": "reported"}
        return scope, frozen


def held(call):
    with pytest.raises(HTTPException) as exc:
        call()
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "editor_receipt_pending"


def test_report_input_and_original_scope(modules):
    m = modules
    body = command(m)
    before = copy.deepcopy(body.data)
    scope = original(m, body)
    plan = m.domain.build_report_plan(body.data, scope, **observations(body.data), entered_at=NOW)
    assert body.data == before
    assert plan["description"] == "Worn girth"
    assert plan["observed_at"] is None and plan["entered_at"] == NOW
    assert plan["photo_refs"] == []
    assert plan["reporter_id"] == "Jo" and plan["receipt_id"] == scope["receipt_key"]["_id"]
    assert scope["fingerprint"] != original(m, command(m, report(description="Worn girth")))["fingerprint"]


@pytest.mark.parametrize("change", [
    {"permission_handle": "fake"}, {"status": "reported"}, {"description": " "},
    {"observed_at": "2026-10-24T10:00:00"}, {"photo_refs": ["public-url"]},
    {"target_kind": "stall_assignment"}, {"target_id": True}, {"reporter_id": "someone-else"},
])
def test_closed_report_input(modules, change):
    with pytest.raises(ValueError):
        modules.domain.validate_report(report(**change))


@pytest.mark.parametrize("field,value", [("id", "other"), ("kind", "physical_location"),
    ("barn_id", "other-barn"), ("source_version", "stale"), ("archived", True)])
def test_wrong_target_holds(modules, field, value):
    data = report()
    obs = observations(data)
    obs["target"][field] = value
    with pytest.raises(HTTPException):
        modules.domain.build_report_plan(data, original(modules, command(modules)), **obs, entered_at=NOW)


@pytest.mark.parametrize("replacement", [None, {"assigned_to": "Lee"},
    {"team_id": "maintenance-a", "barn_id": "wrong", "target_kind": "equipment_item", "target_id": "T7", "source_version": "v1"}])
def test_responsibility_requires_current_source(modules, replacement):
    data = report()
    obs = observations(data)
    obs["responsibility"] = replacement
    with pytest.raises(HTTPException):
        modules.domain.build_report_plan(data, original(modules, command(modules)), **obs, entered_at=NOW)


def test_physical_location_fixture_and_unknown_draft(modules):
    m = modules
    data = report(target_kind="physical_location", target_id="P1", description="Broken latch")
    plan = m.domain.build_report_plan(data, original(m, command(m, data)), **observations(data), entered_at=NOW)
    assert plan["target"]["id"] == "P1"
    obs = observations(data)
    obs["target"] = None
    with pytest.raises(HTTPException):
        m.domain.build_report_plan(data, original(m, command(m, data)), **obs, entered_at=NOW)
    draft = {"baseVersion": "unknown-source", "form": {"target_kind": "physical_location", "target_id": "", "description": "Latch near north gate"}}
    before = copy.deepcopy(draft)
    m.recovery.validate_payload(m.domain.ADAPTER, draft)
    assert draft == before  # synthetic P1 does not prove a production topology producer


def test_no_display_name_identity_collapse(modules):
    plans = []
    for target in ("T7", "T8"):
        data = report(target_id=target)
        plans.append(modules.domain.build_report_plan(data, original(modules, command(modules, data)),
                                                      **observations(data), entered_at=NOW))
    assert plans[0]["description"] == plans[1]["description"]
    assert plans[0]["target"]["id"] != plans[1]["target"]["id"]


def test_original_proof_same_result_and_private_projection(modules):
    h = Harness(modules)
    h.seed()
    expected = {"state": "completed", "result": {"issue_id": "W1", "status": "reported", "version": "issue-v1"}}
    assert h.submit() == h.submit() == h.receipt() == expected
    assert h.receipt({"id": "Manager", "barn_id": "barn-a"}) == expected
    assert h.sources.observations == 0
    assert len(h.db.receipts.rows) == 1


@pytest.mark.parametrize("change", ["payload", "base", "context"])
def test_changed_original_binding_conflicts_without_execution(modules, change):
    h = Harness(modules)
    h.seed()
    if change == "payload":
        body = command(modules, report(description="Changed"))
    elif change == "base":
        body = command(modules, base_version="changed-review")
    else:
        body = command(modules, context={"subject_id": "T8", "record_id": "new", "source_version": "target-v1"})
    held(lambda: h.submit(body))
    assert h.sources.observations == 0
    assert len(h.db.receipts.rows) == 1


@pytest.mark.parametrize("mode", ["absent_lost", "landed_lost", "duplicate"])
def test_unknown_claim_ack_never_executes(modules, mode):
    h = Harness(modules)
    h.db.receipts.mode = mode
    held(h.submit)
    held(h.submit)
    assert h.sources.observations == 0
    assert len(h.db.receipts.rows) <= 1


def test_prepare_freezes_once_but_does_not_create_issue(modules):
    h = Harness(modules)
    held(h.submit)
    first = copy.deepcopy(h.db.receipts.rows)
    held(h.submit)
    assert h.sources.observations == 1
    assert first == h.db.receipts.rows
    row = next(iter(first.values()))
    assert row["state"] == "pending" and row["operation_plan"]["observed_at"] is None
    assert h.proof is None


@pytest.mark.parametrize("corruption", ["claim", "plan", "digest", "proof", "proof_scope", "proof_digest", "proof_private", "status"])
def test_missing_or_inconsistent_evidence_stays_held(modules, corruption):
    h = Harness(modules)
    scope, frozen = h.seed()
    row = h.db.receipts.rows[scope["receipt_key"]["_id"]]
    row["state"] = "completed"
    row["result"] = {"issue_id": "cached-must-not-authorize"}
    if corruption == "claim": h.db.receipts.rows.clear()
    elif corruption == "plan": row.pop("operation_plan")
    elif corruption == "digest": row["operation_plan_digest"] = "0" * 64
    elif corruption == "proof": h.proof = None
    elif corruption == "proof_scope": h.proof["operation"]["receipt_key"]["actor_id"] = "other"
    elif corruption == "proof_digest": h.proof["plan_digest"] = "0" * 64
    elif corruption == "proof_private": h.proof["description"] = "must not leak"
    else: h.proof["issue_status"] = "safe"
    held(h.receipt)


@pytest.mark.parametrize("stage", ["initial", "finalize", "exit", "wrong_barn", "unknown_reader"])
def test_current_read_denial_never_releases_result(modules, stage):
    h = Harness(modules)
    h.seed()
    user = dict(USER)
    if stage == "initial": h.read_allowed = False
    elif stage == "finalize": h.finalize_allowed = False
    elif stage == "exit": h.exit_allowed = False
    elif stage == "wrong_barn": user["barn_id"] = "other"
    else: user["id"] = "revoked"
    with pytest.raises(HTTPException) as exc:
        h.receipt(user)
    assert exc.value.status_code in {403, 409}
    assert "result" not in exc.value.detail


def test_default_binding_refuses_before_database_access(modules):
    h = Harness(modules, bound=False)
    with pytest.raises(HTTPException): h.submit()
    assert not h.db.receipts.rows
    # Shared POST must look for an existing claim; default owner authorization
    # prevents claim acquisition. Direct owner read/recovery does no DB access.
    calls = len(h.db.receipts.calls)
    with pytest.raises(HTTPException): run(h.adapter.receipt_handler(h.db, USER, original(modules, command(modules))["receipt_key"]))
    with pytest.raises(HTTPException): run(modules.recovery.authorize(h.db, USER, {}))
    assert len(h.db.receipts.calls) == calls


def test_shared_native_guard_cannot_be_fabricated(modules):
    h = Harness(modules)
    scope, frozen = h.seed()
    before = copy.deepcopy(h.db.receipts.rows)
    assert modules.shared._DOMAIN_GUARD_BINDINGS == ()
    held(lambda: run(modules.shared.guard_domain_operation(h.db, locator=scope["receipt_key"],
        expected_scope=scope, expected_plan_digest=frozen["digest"], session=object(), view=object())))
    assert before == h.db.receipts.rows


def test_private_recovery_marker_preserved_and_authority_unrestored(modules):
    data = {"form": report(), "baseVersion": "review-v1", "pendingCreate": {
        "request_id": "report-one", "action": "report", "state": "unknown",
        "original_scope": {"actor_id": "Jo", "barn_id": "barn-a"}}}
    before = copy.deepcopy(data)
    modules.recovery.validate_payload(modules.domain.ADAPTER, data)
    assert data == before
    data["pendingCreate"]["original_scope"]["permission_handle"] = "fake"
    with pytest.raises(HTTPException): modules.recovery.validate_payload(modules.domain.ADAPTER, data)
    assert modules.recovery.ORIGINAL_SCOPE_ADAPTERS == frozenset({modules.domain.ADAPTER})


def test_optional_photo_requires_exact_private_source_observation(modules):
    data = report(photo_refs=[{"id": "photo-one", "source_version": "photo-v1"}])
    obs = observations(data)
    scope = original(modules, command(modules, data))
    plan = modules.domain.build_report_plan(data, scope, **obs, entered_at=NOW)
    assert plan["photo_refs"] == data["photo_refs"]
    obs["attachments"][0]["state"] = "pending"
    with pytest.raises(HTTPException):
        modules.domain.build_report_plan(data, scope, **obs, entered_at=NOW)


def _assert_import_boundary_controls():
    """Real import statements, private cache models; never app/module imports.

    The delegates represent an empty or already populated import cache without
    mutating sys.modules. Every forbidden attempt must fail before its delegate,
    including attempts inside an otherwise admitted dependency.
    """
    previous_import, previous_module = builtins.__import__, importlib.import_module
    previous_context = _IMPORT_OBSERVER.get()
    safe = types.SimpleNamespace(probe=True)
    for preexisting in (False, True):
        cache = {"fac_i1_probe_safe": safe}
        if preexisting:
            cache.update({name: types.SimpleNamespace(preexisting=True) for name in (
                "server", "core.auth", "core.database", "motor.motor_asyncio", "core.task_engine")})
        before = dict(cache)
        delegated = []
        boundary = ImportBoundary()

        def cached_import(name, globals=None, locals=None, fromlist=(), level=0):
            delegated.append(name)
            if name == "fac_i1_probe_dependency":
                exec("from core import auth", {"__builtins__": vars(builtins)})
            if name not in cache:
                raise AssertionError("Unobserved import reached clean probe cache: " + name)
            return cache[name]

        def cached_module(name, package=None):
            delegated.append(name)
            if name not in cache:
                raise AssertionError("Unobserved dynamic import reached clean probe cache: " + name)
            return cache[name]

        with boundary.observe("control", import_delegate=cached_import, module_delegate=cached_module):
            assert builtins.__import__("fac_i1_probe_safe") is safe
            assert importlib.import_module("fac_i1_probe_safe") is safe
            # Other execution contexts pass through the exact previous importer
            # and are neither recorded nor sent to the private cache model.
            observed = len(boundary.attempts)
            assert Context().run(builtins.__import__, "json") is sys.modules["json"]
            assert Context().run(importlib.import_module, "json") is sys.modules["json"]
            assert len(boundary.attempts) == observed
            for source in ("import server", "from core import auth", "from . import database",
                           "import motor.motor_asyncio", "from core import task_engine",
                           "import fac_i1_probe_dependency"):
                with pytest.raises(ImportError, match="Forbidden Facilities import attempt"):
                    exec(source, {"__builtins__": vars(builtins), "__package__": "core"})
            for name, package in (("core.database", None), (".auth", "core")):
                with pytest.raises(ImportError, match="Forbidden Facilities import attempt"):
                    importlib.import_module(name, package)
            with pytest.raises(ValueError, match="nested observer control"):
                with boundary.observe("nested"):
                    assert builtins.__import__("fac_i1_probe_safe") is safe
                    raise ValueError("nested observer control")
            assert _IMPORT_OBSERVER.get() == (boundary, "control")
        assert builtins.__import__ is previous_import and importlib.import_module is previous_module
        assert _IMPORT_OBSERVER.get() is previous_context
        assert set(delegated) == {"fac_i1_probe_safe", "fac_i1_probe_dependency"}
        assert cache.keys() == before.keys() and all(cache[key] is value for key, value in before.items())
        assert sum(event["blocked"] for event in boundary.attempts) == 8
        assert {event["mechanism"] for event in boundary.attempts if event["blocked"]} == {"builtin", "importlib"}

    # Simulate another owner's hook replacement. The observer must report the
    # conflict without overwriting either slot; cleanup touches only our probes.
    def replacement_import(*args, **kwargs):
        return previous_import(*args, **kwargs)

    def replacement_module(*args, **kwargs):
        return previous_module(*args, **kwargs)

    try:
        with pytest.raises(RuntimeError, match="Facilities import observer displaced"):
            with ImportBoundary().observe("replacement-control"):
                builtins.__import__ = replacement_import
                importlib.import_module = replacement_module
        assert builtins.__import__ is replacement_import
        assert importlib.import_module is replacement_module
        assert _IMPORT_OBSERVER.get() is previous_context
    finally:
        if builtins.__import__ is replacement_import:
            builtins.__import__ = previous_import
        if importlib.import_module is replacement_module:
            importlib.import_module = previous_module


def test_imports_register_nothing_and_no_cross_domain_engine(modules):
    assert APIRouter().routes == []
    assert modules.shared._DOMAIN_GUARD_BINDINGS == ()
    assert {event["owner"] for event in modules.import_attempts} == set(DIRECT_IMPORTS)
    assert all(not event["blocked"] for event in modules.import_attempts)
    _assert_import_boundary_controls()
    h = Harness(modules)
    held(h.submit)
    assert {name for name in h.db.__dict__} == {"receipts"}
    assert h.proof is None
    assert all(not event["blocked"] for event in modules.import_attempts)


def test_cancellation_preserves_original_claim_without_reexecution(modules):
    h = Harness(modules)
    h.sources.error = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        h.submit()
    before = copy.deepcopy(h.db.receipts.rows)
    assert len(before) == 1 and next(iter(before.values()))["state"] == "pending"
    held(h.submit)
    assert before == h.db.receipts.rows
    assert h.sources.observations == 1


def test_current_write_denial_prevents_claim(modules):
    h = Harness(modules)
    h.sources.allowed = False
    with pytest.raises(HTTPException) as exc:
        h.submit()
    assert exc.value.status_code == 403
    assert not h.db.receipts.rows and h.sources.observations == 0


def test_private_recovery_preserves_maximum_unicode_report(modules):
    data = report(description="🐴" * 4000, target_id="T" * 256,
                  target_version="v" * 128, observed_at=NOW,
                  photo_refs=[{"id": str(i) + "图" * 255, "source_version": "版" * 256}
                              for i in range(8)])
    # Confirm these complete fields are accepted by the domain contract first.
    assert modules.domain.validate_report(data) == data
    payload = {"form": data, "baseVersion": "b" * 256, "pendingCreate": {
        "request_id": "r" * 128, "action": "report", "state": "unknown",
        "original_scope": {"actor_id": "a" * 256, "barn_id": "f" * 256}}}
    context = {"adapter": modules.domain.ADAPTER, "subject_id": data["target_id"],
               "record_id": "new", "source_version": data["target_version"]}
    original_payload = copy.deepcopy(payload)
    modules.recovery.validate_payload(modules.domain.ADAPTER, payload, context)
    assert payload == original_payload
    assert payload["pendingCreate"]["state"] == "unknown"


@pytest.mark.parametrize("violation", ["description_length", "authority_field", "payload_budget"])
def test_private_recovery_rejects_out_of_contract_unicode_payload(modules, violation):
    payload = {"form": report(description="🐴" * 4000), "baseVersion": "review-v1"}
    if violation == "description_length":
        payload["form"]["description"] += "🐴"
    elif violation == "authority_field":
        payload["form"]["permission_handle"] = "not-restorable"
    else:
        payload["form"]["description"] = "🐴" * (256 * 1024)
    before = copy.deepcopy(payload)
    with pytest.raises(HTTPException) as exc:
        modules.recovery.validate_payload(modules.domain.ADAPTER, payload)
    assert exc.value.status_code == 422
    assert payload == before
