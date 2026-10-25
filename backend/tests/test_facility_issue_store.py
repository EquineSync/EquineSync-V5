"""FAC-B1 synthetic private-store checks; no native/E2E acceptance.

Full private source loaders; fake collections and explicitly synthetic witness
registration exercise actual shared/principal consumers. No app/auth/DB/client
imports, old test suite import, global core replacement or native qualification.
"""
import asyncio
import builtins
import copy
from contextlib import asynccontextmanager, contextmanager
from contextvars import Context, ContextVar
from dataclasses import replace
import importlib.util
import os
from pathlib import Path
import sys
import types
import uuid


class HarnessSafetyViolation(BaseException):
    """Unexpected harness effects must bypass product Exception-to-held logic."""


_SAFETY_FAILURES = []


def safety_violation(message, *, trace=None):
    (_SAFETY_FAILURES if trace is None else trace).append(message)
    raise HarnessSafetyViolation(message)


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
        safety_violation("P0 isolated run requires an unused profile slot")
    enabled = True

    def refuse(operation):
        safety_violation("P0 isolated run forbids " + operation)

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
from bson.int64 import Int64
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

BASE = Path(__file__).parents[1]
NOW = "2026-10-24T12:34:56+00:00"
DIRECT_IMPORTS = {
    "editor_commands": {
        ("hashlib", (), 0), ("json", (), 0), ("datetime", ("datetime", "timezone"), 0),
        ("weakref", ("WeakKeyDictionary",), 0), ("bson.int64", ("Int64",), 0),
        ("fastapi", ("Depends", "HTTPException", "Request", "Response"), 0),
        ("pydantic", ("BaseModel", "ConfigDict", "Field", "ValidationError"), 0),
        ("pymongo.errors", ("DuplicateKeyError",), 0)},
    "facility_issues": {("copy", (), 0), ("datetime", ("datetime", "timezone"), 0),
                        ("fastapi", ("HTTPException",), 0)},
    "account_memberships": {
        ("__future__", ("annotations",), 0), ("hashlib", (), 0), ("uuid", (), 0),
        ("datetime", ("datetime", "timezone"), 0), ("typing", ("Any", "Dict", "Iterable", "Optional"), 0),
        ("copy", ("deepcopy",), 0), ("dataclasses", ("dataclass",), 0),
        ("types", ("MappingProxyType",), 0), ("bson.int64", ("Int64",), 0)},
    "recovery_care_editors": {
        ("fastapi", ("HTTPException",), 0), ("copy", ("deepcopy",), 0),
        ("dataclasses", ("dataclass",), 0), ("datetime", ("datetime", "timezone"), 0),
        ("types", ("MappingProxyType",), 0), ("weakref", ("WeakKeyDictionary",), 0),
        ("bson.int64", ("Int64",), 0)},
    "facility_issue_store": {
        ("copy", (), 0), ("dataclasses", ("dataclass",), 0),
        ("weakref", ("WeakKeyDictionary", "WeakSet"), 0), ("fastapi", ("HTTPException",), 0)},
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
    def __init__(self, *, fatal=False):
        self.attempts = []
        self.fatal = fatal

    def record(self, owner, mechanism, name, fromlist=(), level=0, package=None):
        absolute = importlib.util.resolve_name("." * level + name, package) if level else name
        targets = (absolute, *(absolute + "." + part for part in (fromlist or ()) if part != "*"))
        blocked = any(target == denied or target.startswith(denied + ".")
                      for target in targets for denied in FORBIDDEN_IMPORTS)
        self.attempts.append({"owner": owner, "mechanism": mechanism,
                              "targets": targets, "blocked": blocked})
        if blocked:
            if self.fatal:
                safety_violation("Forbidden actual-source import: " + repr(targets))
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
                if self.fatal:
                    safety_violation("Actual-source import observer displaced: " + ", ".join(conflicts))
                raise RuntimeError("Facilities import observer displaced: " + ", ".join(conflicts))



def forbidden_stub(*args, **kwargs):
    safety_violation("Unrelated application dependency called")


@contextmanager
def private_sources():
    loaded, names, boundary = {}, [], ImportBoundary(fatal=True)
    safety_start = len(_SAFETY_FAILURES)
    tenancy = types.SimpleNamespace(PRIMARY_BARN_ID="unused-primary",
        resolve_barn_id=lambda user: user.get("barn_id"), barn_filter=forbidden_stub)
    stubs = {
        "core.tenancy": tenancy,
        "core.horse_scope": types.SimpleNamespace(horse_read_filter=forbidden_stub),
        "core.permissions": types.SimpleNamespace(require=forbidden_stub),
        "core.recovery_access_editors": types.SimpleNamespace(FORMS={}),
        "core.recovery_transition_editors": types.SimpleNamespace(FORMS={}),
    }
    special = {
        "editor_commands": {("core.tenancy", ("resolve_barn_id",), 0)},
        "facility_issues": {("core", ("editor_commands",), 0)},
        "account_memberships": {("core.tenancy", ("PRIMARY_BARN_ID", "resolve_barn_id"), 0)},
        "recovery_care_editors": {
            ("core", ("community_help",), 0), ("core.horse_scope", ("horse_read_filter",), 0),
            ("core.permissions", ("require",), 0), ("core.tenancy", ("resolve_barn_id", "barn_filter"), 0),
            ("core.recovery_access_editors", ("FORMS",), 0),
            ("core.recovery_transition_editors", ("FORMS",), 0), ("core", ("account_memberships",), 0)},
        "facility_issue_store": {
            ("core", ("editor_commands",), 0), ("core", ("facility_issues",), 0),
            ("core.recovery_care_editors", ("require_principal_evaluation",), 0)},
    }
    try:
        for stem in DIRECT_IMPORTS:
            name = "_fac_b1_" + stem + "_" + uuid.uuid4().hex
            spec = importlib.util.spec_from_file_location(name, BASE / "core" / (stem + ".py"))
            mod = importlib.util.module_from_spec(spec)

            def local_import(name, globals=None, locals=None, fromlist=(), level=0, owner=stem):
                key = (name, tuple(fromlist or ()), level)
                with boundary.observe(owner):
                    boundary.record(owner, "private", name, fromlist, level, (globals or {}).get("__package__"))
                    if key in special[owner]:
                        if name in stubs:
                            return stubs[name]
                        if name == "core.recovery_care_editors":
                            return loaded["recovery_care_editors"]
                        item = fromlist[0]
                        return types.SimpleNamespace(**{item: types.SimpleNamespace() if item == "community_help"
                                                       else loaded[item]})
                    if key not in DIRECT_IMPORTS[owner]:
                        boundary.attempts.append({"owner": owner, "mechanism": "unadmitted",
                                                  "targets": (name,), "blocked": True})
                        safety_violation("Unadmitted direct FAC-B1 import: " + repr(key))
                    return builtins.__import__(name, globals, locals, fromlist, level)

            mod.__builtins__ = dict(vars(builtins), __import__=local_import)
            if name in sys.modules:
                safety_violation("Private module collision")
            sys.modules[name] = mod
            names.append(name)
            with boundary.observe(stem):
                spec.loader.exec_module(mod)
            loaded[stem] = mod
        yield types.SimpleNamespace(shared=loaded["editor_commands"], domain=loaded["facility_issues"],
            memberships=loaded["account_memberships"], principal=loaded["recovery_care_editors"],
            store=loaded["facility_issue_store"], import_attempts=boundary.attempts)
    finally:
        for name in names:
            sys.modules.pop(name, None)
        # Outside product exception handling. A source that swallowed even the
        # safety sentinel cannot turn a forbidden effect/import into a pass.
        assert not any(event["blocked"] for event in boundary.attempts), boundary.attempts
        assert len(_SAFETY_FAILURES) == safety_start, _SAFETY_FAILURES[safety_start:]


@pytest.fixture
def modules():
    with private_sources() as values:
        yield values


@pytest.fixture(autouse=True)
def refusal_integrity():
    safety_start = len(_SAFETY_FAILURES)
    if os.environ.get("EQUINESYNC_P0_ISOLATED") == "1":
        import threading
        assert _ISOLATED_PROFILE is not None
        assert sys.getprofile() is _ISOLATED_PROFILE
        assert threading.getprofile() is _ISOLATED_PROFILE
    yield
    if _ISOLATED_PROFILE is not None:
        assert sys.getprofile() is _ISOLATED_PROFILE
    assert len(_SAFETY_FAILURES) == safety_start, _SAFETY_FAILURES[safety_start:]


def run(coroutine):
    return asyncio.run(coroutine)


def held(coroutine):
    with pytest.raises(HTTPException) as caught:
        run(coroutine)
    assert caught.value.status_code in {403, 409, 503}
    if isinstance(caught.value.detail, dict):
        assert caught.value.detail.get("state") != "not_applied"
        assert "result" not in caught.value.detail


class Rows:
    """Fake storage only; native BSON/index/transaction behavior is unproven."""
    def __init__(self, issues=False):
        self.rows, self.calls = {}, []
        self.issues, self.mode = issues, "ack"
        self.after_find = self.after_insert = None

    def __getattr__(self, name):
        safety_violation("Unexpected fake collection operation: " + name)

    def matches(self, row, query):
        for field, expected in query.items():
            if field == "$expr":
                kinds = {"string": str, "object": dict, "long": Int64}
                for clause in expected["$and"]:
                    expression, kind = clause["$eq"]
                    if type(row.get(expression["$type"][1:])) is not kinds[kind]:
                        return False
            elif isinstance(expected, dict) and "$exists" in expected:
                if (field in row) != expected["$exists"]:
                    return False
            elif isinstance(expected, dict) and "$eq" in expected:
                if row.get(field) != expected["$eq"]:
                    return False
            elif row.get(field) != expected:
                return False
        return True

    async def find_one(self, query, session=None):
        self.calls.append(("find", copy.deepcopy(query), session))
        result = next((copy.deepcopy(row) for row in self.rows.values() if self.matches(row, query)), None)
        if self.after_find:
            self.after_find()
        return result

    async def update_one(self, query, update, session=None):
        self.calls.append(("update", copy.deepcopy(query), session))
        found = next((row for row in self.rows.values() if self.matches(row, query)), None)
        if found is not None:
            found.update(copy.deepcopy(update["$set"]))
        return types.SimpleNamespace(acknowledged=True, matched_count=int(found is not None),
                                     modified_count=int(found is not None))

    async def insert_one(self, document, session=None):
        self.calls.append(("insert", copy.deepcopy(document), session))
        if self.mode == "timeout":
            raise TimeoutError("synthetic lost acknowledgement")
        if self.mode == "cancel":
            raise asyncio.CancelledError()
        if self.mode == "duplicate" or document["_id"] in self.rows or any(
                row["operation_id"] == document["operation_id"] for row in self.rows.values()):
            raise DuplicateKeyError("synthetic duplicate operation")
        self.rows[document["_id"]] = copy.deepcopy(document)
        if self.after_insert:
            self.after_insert()
        return types.SimpleNamespace(acknowledged=False if self.mode == "unacknowledged" else True,
            inserted_id="wrong" if self.mode == "wrong_id" else document["_id"])


class Client:
    def __getattr__(self, name):
        safety_violation("Unexpected native client operation: " + name)


class Database:
    def __init__(self):
        self.client = Client()
        self.receipts, self.issues = Rows(), Rows(issues=True)

    def __getitem__(self, name):
        if name == "registered_editor_command_receipts":
            return self.receipts
        if name == "facility_issues":
            return self.issues
        safety_violation("Cross-domain collection access: " + name)

    def __getattr__(self, name):
        safety_violation("Unexpected database attribute: " + name)


class Session:
    def __init__(self, client):
        self.client, self.in_transaction, self.has_ended = client, True, False
        self._server_session = types.SimpleNamespace(transaction_id=1)


class Harness:
    """Synthetic evidence records only; actual shared consumers remain intact."""
    def __init__(self, m, *, request_id="report-one", kind="equipment_item", db=None, photos=False):
        self.m, self.db = m, db or Database()
        self.session = Session(self.db.client)
        self.view = types.SimpleNamespace(_db=self.db, _session=self.session)
        self.allowed = self.sources_current = True
        self.fresh = set()
        self.on_check = None
        self.data = {"target_kind": kind, "target_id": "P1" if kind == "physical_location" else "T7",
            "target_version": "target-v1", "description": "  Broken latch  ", "observed_at": None, "photo_refs": []}
        if photos:
            self.data["photo_refs"] = [{"id": "private-photo", "source_version": "photo-v1"}]
        locator = m.shared.domain_receipt_locator(original_scope={"actor_id": "Jo", "barn_id": "barn-a"},
            adapter=m.domain.ADAPTER, action=m.domain.ACTION, request_id=request_id)
        context = {"adapter": m.domain.ADAPTER, "subject_id": self.data["target_id"],
                   "record_id": "new", "source_version": self.data["target_version"]}
        self.scope = {"receipt_key": locator, "context": context, "base_version": "review-v1",
            "fingerprint": m.shared.version({"context": context, "data": self.data, "base_version": "review-v1"})}
        self.target = {"kind": kind, "id": self.data["target_id"], "barn_id": "barn-a",
                       "source_version": "target-v1", "archived": False}
        self.responsibility = {"team_id": "maintenance-a", "barn_id": "barn-a", "target_kind": kind,
                               "target_id": self.data["target_id"], "source_version": "team-v1"}
        self.plan = m.domain.build_report_plan(self.data, self.scope, target=self.target,
            responsibility=self.responsibility, attachments=[{**ref, "barn_id": "barn-a",
                "target_kind": kind, "target_id": self.data["target_id"], "state": "available"}
                for ref in self.data["photo_refs"]], entered_at=NOW)
        # Int64 is explicit synthetic fixture state, not a shared producer fix.
        self.db.receipts.rows[locator["_id"]] = {**m.shared._operation_scope(**self.scope),
            "state": "pending", "_domain_guard_revision": Int64(0)}
        self.frozen = run(m.shared.freeze_operation_plan(self.db, **self.scope, candidate_plan=self.plan))
        m.shared._DOMAIN_GUARD_BINDINGS = (m.shared._DomainGuardBinding(db=self.db,
            session_type=Session, attempt_id=lambda db, session, view: self.token(),
            contracts={key: "a" * 64 for key in m.shared._DOMAIN_GUARD_CONTRACTS}),)
        self.binding = m.store._Binding(self.db, self.db.client, Session, self.check,
                                       {key: "b" * 64 for key in m.store._CONTRACTS})
        m.store._BINDINGS = (self.binding,)
        membership_binding = m.memberships._PrincipalReadiness(self.db, m.memberships.PRINCIPAL_STORAGE_VERSION,
            "synthetic-identity", "synthetic-index", "synthetic-driver")
        m.memberships._PRINCIPAL_BINDINGS = m.memberships._PrincipalMap(
            {m.memberships.PRINCIPAL_STORAGE_VERSION: membership_binding})

    def token(self):
        return ("synthetic-attempt-" + str(self.session._server_session.transaction_id)).encode()

    def check(self, attempt, *, purpose, scope, frozen):
        if not self.allowed:
            raise HTTPException(403, "Synthetic current reader/action denial")
        if purpose == "action" and (attempt not in self.fresh or not self.sources_current):
            raise self.m.domain.held()
        if self.on_check:
            self.on_check(attempt)
        return self.token()

    def attempt(self, purpose="action", actor=None, fresh=True):
        return run(self._make_attempt(purpose, actor=actor, fresh=fresh))

    async def _make_attempt(self, purpose="action", actor=None, fresh=True):
        m = self.m
        actor = actor or ("Jo" if purpose == "action" else "Pat")
        guard = await m.shared.guard_domain_operation(self.db, locator=self.scope["receipt_key"],
            expected_scope=self.scope, expected_plan_digest=self.frozen["digest"],
            session=self.session, view=self.view)
        context = m.principal.PrincipalContext(actor, "barn-a", "barn-a", "staff", "barn-a", "staff")
        canonical = m.principal.CanonicalPrincipal(context, "physical-" + actor, {}, None, {}, False,
            m.memberships._principal_attempt(self.db, self.session))
        principal = object.__new__(m.principal.PrincipalEvaluation)
        m.principal._PRINCIPAL_EVALUATIONS[principal] = m.principal._PrincipalEvaluationRecord(
            self.db, self.session, self.view, context, canonical)
        handle = object.__new__(m.store._StoreAttempt)
        m.store._ATTEMPTS[handle] = m.store._AttemptRecord(self.binding, self.session, self.view,
            self.token(), purpose, actor, "barn-a", m.shared._bounded_json(self.scope, 65536)[1],
            self.frozen["digest"], guard, principal, self.binding.contracts)
        if fresh and purpose == "action":
            self.fresh.add(handle)
        return handle

    def stage(self, attempt=None):
        return self.m.store._stage_report_in_session(self.db, attempt=attempt or self.attempt(),
                                                     scope=self.scope, frozen=self.frozen)

    def read(self, attempt=None):
        return self.m.store._read_report_proof_in_session(self.db, attempt=attempt or self.attempt("proof_read"),
                                                          scope=self.scope, frozen=self.frozen)

    def document(self):
        return self.m.store.report_document(self.scope, self.frozen)

    def replace_record(self, attempt):
        # Equivalent valid replacement, not just an obviously malformed record.
        self.m.store._ATTEMPTS[attempt] = replace(self.m.store._ATTEMPTS[attempt])

    def adapter(self, fail=None):
        @asynccontextmanager
        async def reader(db, user, locator):
            assert db is self.db and locator == self.scope["receipt_key"]
            handle = await self._make_attempt("proof_read", actor=user["id"])

            async def authorize(_locator):
                self.m.store._require_attempt(db, handle, "proof_read", self.scope, self.frozen)

            async def proof(scope, frozen):
                return await self.m.store._read_report_proof_in_session(db, attempt=handle, scope=scope, frozen=frozen)

            async def finalize(scope, frozen, evidence):
                if fail == "finalize":
                    raise HTTPException(403, "Synthetic finalization denial")
                self.m.store._require_attempt(db, handle, "proof_read", scope, frozen)

            yield types.SimpleNamespace(session=self.session, authorize_read=authorize,
                                        read_issue_proof=proof, finalize_read=finalize)
            if fail == "exit":
                raise HTTPException(403, "Synthetic context exit denial")
        return self.m.domain.FacilityIssueAdapter(read_attempt=reader)


@pytest.mark.parametrize("kind", ["equipment_item", "physical_location"])
def test_s01_original_document_is_detached_and_exact(modules, kind):
    h = Harness(modules, kind=kind)
    document = h.document()
    assert document["_id"] == "fi_" + h.scope["receipt_key"]["_id"]
    assert document["report"] == h.frozen["plan"]
    assert document["report"]["observed_at"] is None
    assert document["report"]["entered_at"] == NOW and document["report"]["reporter_id"] == "Jo"
    assert document["report"]["responsibility"]["source_version"] == "team-v1"
    assert document["report_effect"] == {"operation": h.scope, "proof_id": h.plan["proof_id"],
        "plan_digest": h.frozen["digest"], "issue_id": document["_id"],
        "issue_version": "faci1:" + h.frozen["digest"], "issue_status": "reported"}
    document["report"]["description"] = "changed"
    document["report_effect"]["operation"]["receipt_key"]["actor_id"] = "forged"
    assert h.plan["description"] == "Broken latch" and h.scope["receipt_key"]["actor_id"] == "Jo"
    unicode_plan = copy.deepcopy(h.plan)
    unicode_plan["description"] = "🐴" * 4000
    frozen = modules.shared._plan_snapshot(unicode_plan, h.scope["receipt_key"])
    assert modules.store.report_document(h.scope, frozen)["report"]["description"] == "🐴" * 4000


@pytest.mark.parametrize("invalid", ["target_missing", "team_missing", "wrong_barn", "wrong_kind", "archived", "stale", "photo_unbound"])
def test_s02_invalid_source_cannot_stage(modules, invalid):
    h = Harness(modules, photos=invalid == "photo_unbound")
    if invalid == "photo_unbound":
        assert h.document()["report"]["photo_refs"] == h.data["photo_refs"]
        h.sources_current = False
        held(h.stage())
    else:
        plan = copy.deepcopy(h.plan)
        if invalid == "target_missing": plan["target"] = None
        elif invalid == "team_missing": plan["responsibility"] = None
        elif invalid == "wrong_barn": plan["target"]["barn_id"] = "other-barn"
        elif invalid == "wrong_kind": plan["target"]["kind"] = "invented_target"
        elif invalid == "archived": plan["target"]["archived"] = True
        else: plan["target"]["source_version"] = "stale"
        frozen = modules.shared._plan_snapshot(plan, h.scope["receipt_key"])
        with pytest.raises(HTTPException): modules.store.report_document(h.scope, frozen)
    assert not h.db.issues.calls


@pytest.mark.parametrize("mode", ["ack", "unacknowledged", "wrong_id", "duplicate", "timeout", "cancel"])
def test_s03_one_insert_is_staged_not_completed(modules, mode):
    h = Harness(modules)
    attempt = h.attempt()
    h.db.issues.mode = mode
    before = copy.deepcopy(h.db.receipts.rows)
    if mode == "ack":
        staged = run(h.stage(attempt))
        assert type(staged) is modules.store._StagedIssue
        assert not hasattr(staged, "response") and not hasattr(staged, "state")
        assert h.db.issues.rows[staged.issue_id] == h.document()
    elif mode == "cancel":
        with pytest.raises(asyncio.CancelledError): run(h.stage(attempt))
    else:
        held(h.stage(attempt))
    assert [call[0] for call in h.db.issues.calls] == ["insert"]
    assert h.db.issues.calls[0][2] is h.session
    held(h.stage(attempt))
    assert len(h.db.issues.calls) == 1 and h.db.receipts.rows == before


@pytest.mark.parametrize("invalid", ["none", "dictionary", "unminted", "session", "ended", "view", "transaction",
    "guard", "principal", "scope", "fingerprint", "base", "digest", "revision", "actor", "purpose"])
def test_s04_exact_native_and_original_evidence_required(modules, invalid):
    h = Harness(modules)
    if invalid == "revision":
        del h.db.receipts.rows[h.scope["receipt_key"]["_id"]]["_domain_guard_revision"]
        with pytest.raises(HTTPException): h.attempt()
        assert not h.db.issues.calls
        return
    attempt = h.attempt("proof_read" if invalid == "purpose" else "action", actor="other" if invalid == "actor" else None)
    if invalid == "none": attempt = None
    elif invalid == "dictionary": attempt = {"authorized": True, "scope": h.scope}
    elif invalid == "unminted": attempt = object.__new__(modules.store._StoreAttempt)
    elif invalid == "session": h.session.client = object()
    elif invalid == "ended": h.session.has_ended = True
    elif invalid == "view": h.view._session = Session(h.db.client)
    elif invalid == "transaction": h.session._server_session.transaction_id += 1
    elif invalid == "guard": modules.store._ATTEMPTS[attempt] = replace(modules.store._ATTEMPTS[attempt], guard=object())
    elif invalid == "principal": modules.store._ATTEMPTS[attempt] = replace(modules.store._ATTEMPTS[attempt], principal_evaluation=object())
    elif invalid == "scope": h.scope["receipt_key"]["barn_id"] = "other-barn"
    elif invalid == "fingerprint": h.scope["fingerprint"] = "f" * 64
    elif invalid == "base": h.scope["base_version"] = "other"
    elif invalid == "digest": h.frozen["digest"] = "f" * 64
    held(modules.store._stage_report_in_session(h.db, attempt=attempt, scope=h.scope, frozen=h.frozen))
    assert not h.db.issues.calls


@pytest.mark.parametrize("boundary", ["callback", "claim_read", "plan_read", "insert", "proof_read"])
def test_s04_valid_record_replacement_cannot_cross_await(modules, boundary):
    h = Harness(modules)
    if boundary == "proof_read": run(h.stage())
    attempt = h.attempt("proof_read" if boundary == "proof_read" else "action")
    replace_record = lambda: h.replace_record(attempt)
    if boundary == "callback": h.on_check = lambda _: replace_record()
    elif boundary in {"claim_read", "plan_read"}:
        calls = 0
        def after_find():
            nonlocal calls
            calls += 1
            if calls == (1 if boundary == "claim_read" else 2): replace_record()
        h.db.receipts.after_find = after_find
    elif boundary == "insert": h.db.issues.after_insert = replace_record
    else: h.db.issues.after_find = replace_record
    held(h.read(attempt) if boundary == "proof_read" else h.stage(attempt))
    assert len([call for call in h.db.issues.calls if call[0] == "insert"]) == int(boundary in {"insert", "proof_read"})


def test_s05_operation_identity_does_not_group_distinct_reports(modules):
    first = Harness(modules)
    original = run(first.stage())
    snapshot = copy.deepcopy(first.db.issues.rows)
    duplicate = first.attempt()
    held(first.stage(duplicate))
    assert first.db.issues.rows == snapshot
    second = Harness(modules, request_id="another-report", db=first.db)
    other = run(second.stage())
    assert original.issue_id != other.issue_id and len(first.db.issues.rows) == 2
    assert {row["report"]["target"]["id"] for row in first.db.issues.rows.values()} == {"T7"}


@pytest.mark.parametrize("corruption", ["missing", "partial", "extra", "id", "scope", "status", "digest", "oversized", "type", "revocation"])
def test_s06_strict_session_bound_proof_lookup(modules, corruption):
    h = Harness(modules)
    staged = run(h.stage())
    reader = h.attempt("proof_read")
    row = h.db.issues.rows[staged.issue_id]
    if corruption == "missing": h.db.issues.rows.clear()
    elif corruption == "partial": del row["report_effect"]
    elif corruption == "extra": row["report_effect"]["private"] = "leak"
    elif corruption == "id": row["_id"] = "wrong"
    elif corruption == "scope": row["report_effect"]["operation"]["receipt_key"]["actor_id"] = "other"
    elif corruption == "status": row["report_effect"]["issue_status"] = "repaired"
    elif corruption == "digest": row["report_effect"]["plan_digest"] = "f" * 64
    elif corruption == "oversized": row["report"]["description"] = "x" * (modules.store.MAX_DOCUMENT_BYTES + 1)
    elif corruption == "type": row["schema_version"] = True
    else: h.db.issues.after_find = lambda: setattr(h, "allowed", False)
    held(h.read(reader))
    assert [call[0] for call in h.db.issues.calls] == ["insert", "find"]
    assert all(call[2] is h.session for call in h.db.issues.calls)


def test_s07_current_reader_receives_original_creation_proof(modules):
    h = Harness(modules)
    staged = run(h.stage())
    row = h.db.issues.rows[staged.issue_id]
    row["lifecycle"] = {"status": "repair_complete", "version": "later-lifecycle-v2"}
    h.target["source_version"], h.responsibility["source_version"] = "later-target", "later-team"
    h.sources_current = False  # Later target/team versions are not original receipt facts.
    proof = run(h.read())
    assert set(proof) == {"operation", "proof_id", "plan_digest", "issue_id", "issue_version", "issue_status"}
    assert proof["operation"]["receipt_key"]["actor_id"] == "Jo"
    assert modules.domain.project_issue_receipt(h.scope, h.frozen, proof) == {
        "issue_id": staged.issue_id, "status": "reported", "version": "faci1:" + h.frozen["digest"]}
    proof["operation"]["receipt_key"]["actor_id"] = "mutated"
    assert row["report_effect"]["operation"]["receipt_key"]["actor_id"] == "Jo"
    envelope = run(h.adapter().receipt_handler(h.db, {"id": "Pat", "barn_id": "barn-a"}, h.scope["receipt_key"]))
    assert envelope == {"operation": h.scope, "response": {"state": "completed", "result": {
        "issue_id": staged.issue_id, "status": "reported", "version": "faci1:" + h.frozen["digest"]}}}


def test_s08_unregistered_default_and_index_declaration(modules):
    _assert_import_boundary_controls()
    assert modules.store._BINDINGS == () and len(modules.store._ATTEMPTS) == 0
    assert modules.shared._DOMAIN_GUARD_BINDINGS == () and len(modules.memberships._PRINCIPAL_BINDINGS) == 0
    with pytest.raises(HTTPException): modules.store._StoreAttempt()
    catalog = modules.store.index_catalog()
    assert catalog == {"collection": "facility_issues", "collation": {"locale": "simple"}, "indexes": [
        {"name": "_id_", "key": [("_id", 1)], "unique": True},
        {"name": "facility_issue_operation_once_v1", "key": [("operation_id", 1)],
         "unique": True, "sparse": False, "collation": {"locale": "simple"}}]}
    catalog["indexes"].clear()
    assert len(modules.store.index_catalog()["indexes"]) == 2
    assert {event["owner"] for event in modules.import_attempts} == set(DIRECT_IMPORTS)
    assert not any(event["blocked"] for event in modules.import_attempts)
    for name in ("execute", "resume", "register", "ensure_indexes", "create_task", "safe_to_use"):
        assert not hasattr(modules.store, name)
    h = Harness(modules)
    attempt = h.attempt()
    modules.store._BINDINGS = ()
    held(h.stage(attempt))
    assert not h.db.issues.calls and set(h.db.__dict__) == {"client", "receipts", "issues"}
    # Deliberate control with a separate trace: exercise the actual store's
    # broad Exception handler, not just the sentinel's inheritance in isolation.
    modules.store._BINDINGS = (h.binding,)
    probe_trace = []
    h.on_check = lambda _: safety_violation("non-maskable control", trace=probe_trace)
    with pytest.raises(HarnessSafetyViolation, match="non-maskable control"):
        run(h.stage(attempt))
    assert probe_trace == ["non-maskable control"] and not h.db.issues.calls


@pytest.mark.parametrize("change", ["binding_removed", "principal_unbound", "contract_drift", "callback_contract_drift"])
def test_s09_real_consumers_and_immutable_qualification(modules, change):
    h = Harness(modules)
    attempt = h.attempt()
    assert type(h.binding.contracts) is tuple
    if change == "binding_removed": modules.shared._DOMAIN_GUARD_BINDINGS = ()
    elif change == "principal_unbound": modules.memberships._PRINCIPAL_BINDINGS = modules.memberships._PrincipalMap({})
    else:
        changed = tuple((key, "c" * 64) for key, value in h.binding.contracts)
        def replace_contract(): object.__setattr__(h.binding, "contracts", changed)
        if change == "contract_drift": replace_contract()
        else: h.on_check = lambda _: replace_contract()
    held(h.stage(attempt))
    assert not h.db.issues.calls


@pytest.mark.parametrize("condition", ["no_fresh", "read_only", "missing_proof", "finalize", "exit"])
def test_s10_recovery_never_replays_and_disclosure_finishes(modules, condition):
    h = Harness(modules)
    if condition in {"no_fresh", "read_only"}:
        attempt = h.attempt("proof_read" if condition == "read_only" else "action", fresh=False)
        before = copy.deepcopy(h.db.receipts.rows)
        held(h.stage(attempt))
        assert h.db.receipts.rows == before and not h.db.issues.calls
    elif condition == "missing_proof":
        reader = h.attempt("proof_read")
        before = copy.deepcopy(h.db.receipts.rows)
        held(h.read(reader))
        assert h.db.receipts.rows == before and [call[0] for call in h.db.issues.calls] == ["find"]
    else:
        run(h.stage())
        adapter = h.adapter(condition)
        held(adapter.receipt_handler(h.db, {"id": "Pat", "barn_id": "barn-a"}, h.scope["receipt_key"]))
        assert len(h.db.issues.rows) == 1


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
                safety_violation("Unobserved import reached clean probe cache: " + name)
            return cache[name]

        def cached_module(name, package=None):
            delegated.append(name)
            if name not in cache:
                safety_violation("Unobserved dynamic import reached clean probe cache: " + name)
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
