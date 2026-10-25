"""FAC-S1 synthetic private-store checks; no native/E2E acceptance.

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
DIRECT_IMPORTS["facility_report_sources"] = {
    ("copy", (), 0), ("dataclasses", ("dataclass",), 0), ("functools", ("wraps",), 0),
    ("weakref", ("WeakKeyDictionary", "WeakSet"), 0), ("bson.int64", ("Int64",), 0),
    ("fastapi", ("HTTPException",), 0)}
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
    special["facility_report_sources"] = {
        ("core", ("editor_commands",), 0), ("core", ("facility_issues",), 0),
        ("core.recovery_care_editors", ("require_principal_evaluation",), 0)}
    try:
        for stem in DIRECT_IMPORTS:
            name = "_fac_s1_" + stem + "_" + uuid.uuid4().hex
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
                        safety_violation("Unadmitted direct FAC-S1 import: " + repr(key))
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
            store=loaded["facility_issue_store"], source=loaded["facility_report_sources"], import_attempts=boundary.attempts)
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


class Rows:
    """Bounded fake storage: no native isolation, index or rollback claim."""
    def __init__(self, db, name):
        self.db, self.name, self.rows, self.calls = db, name, {}, []
        self.mode, self.hook = "ack", None
        self.safety_trace = None

    def __getattr__(self, name):
        safety_violation("Unexpected collection operation: " + self.name + "." + name)

    def refuse(self, message):
        safety_violation("Unexpected fake-storage contract: " + message, trace=self.safety_trace)

    def field(self, value):
        return type(value) is str and bool(value) and not value.startswith("$") and "." not in value

    def literal(self, value, depth=0):
        if depth > 32: self.refuse("literal nesting")
        if type(value) is dict:
            if any(not self.field(key) for key in value): self.refuse("literal object keys")
            for child in value.values(): self.literal(child, depth + 1)
        elif type(value) is list:
            for child in value: self.literal(child, depth + 1)
        elif type(value) not in {str, int, Int64, float, bool, type(None)}:
            self.refuse("unsupported literal type")

    def validate_query(self, query):
        # Validate the whole grammar even with no rows or an early mismatch.
        # Malformed stored row values may simply fail equality/type matching;
        # unexpected caller grammar is a harness violation, never a hold.
        if type(query) is not dict or not query: self.refuse("query must be a nonempty object")
        for field, expected in query.items():
            if field == "$expr":
                if type(expected) is not dict or set(expected) != {"$and"}:
                    self.refuse("expression must contain only $and")
                clauses = expected["$and"]
                if type(clauses) is not list or not clauses: self.refuse("$and must be a nonempty list")
                for clause in clauses:
                    if type(clause) is not dict or set(clause) != {"$eq"}: self.refuse("type clause must use $eq")
                    pair = clause["$eq"]
                    if type(pair) is not list or len(pair) != 2: self.refuse("type equality requires two operands")
                    expression, kind = pair
                    if (type(expression) is not dict or set(expression) != {"$type"}
                            or type(expression["$type"]) is not str or not expression["$type"].startswith("$")
                            or not self.field(expression["$type"][1:])):
                        self.refuse("type expression must name one whole field")
                    if type(kind) is not str or kind not in {"string", "object", "long", "int", "bool"}:
                        self.refuse("unsupported BSON type predicate")
            else:
                if not self.field(field): self.refuse("unsupported query field/operator")
                if type(expected) is dict and any(type(key) is str and key.startswith("$") for key in expected):
                    if set(expected) == {"$exists"}:
                        if type(expected["$exists"]) is not bool: self.refuse("$exists must be Boolean")
                    elif set(expected) == {"$eq"}:
                        self.literal(expected["$eq"])
                    else: self.refuse("unsupported field operator")
                else: self.literal(expected)

    def matches(self, row, query):
        self.validate_query(query)
        if type(row) is not dict: return False
        for field, expected in query.items():
            if field == "$expr":
                types_by_name = {"string": str, "object": dict, "long": Int64, "int": int, "bool": bool}
                for clause in expected["$and"]:
                    expression, kind = clause["$eq"]
                    if type(row.get(expression["$type"][1:])) is not types_by_name[kind]:
                        return False
            elif isinstance(expected, dict) and "$exists" in expected:
                if (field in row) != expected["$exists"]: return False
            elif isinstance(expected, dict) and "$eq" in expected:
                if row.get(field) != expected["$eq"]: return False
            elif row.get(field) != expected:
                return False
        return True

    def event(self, operation, payload, session):
        event = (self.name, operation, copy.deepcopy(payload), session)
        self.calls.append(event)
        self.db.events.append(event)
        return event

    def after(self, event):
        if self.hook: self.hook(event)
        if self.db.hook: self.db.hook(event)

    async def find_one(self, query, session=None):
        self.validate_query(query)
        event = self.event("find", query, session)
        result = next((copy.deepcopy(row) for row in self.rows.values() if self.matches(row, query)), None)
        self.after(event)
        return result

    def find(self, query, session=None):
        self.validate_query(query)
        collection = self
        class Cursor:
            def limit(self, count):
                if type(count) is not int or count != 2: collection.refuse("cursor limit must be exactly two")
                return self

            async def to_list(self, *, length):
                if type(length) is not int or length != 2: collection.refuse("cursor length must be exactly two")
                event = collection.event("find_many", query, session)
                result = [copy.deepcopy(row) for row in collection.rows.values() if collection.matches(row, query)][:2]
                collection.after(event)
                return result
        return Cursor()

    async def update_one(self, query, update, session=None):
        self.validate_query(query)
        if type(update) is not dict or set(update) != {"$set"}: self.refuse("update must contain only $set")
        fields = update["$set"]
        if type(fields) is not dict or not fields: self.refuse("$set must be a nonempty object")
        if any(not self.field(key) for key in fields): self.refuse("unsupported update field")
        for value in fields.values(): self.literal(value)
        event = self.event("update", {"query": query, "update": update}, session)
        if self.mode == "timeout": raise TimeoutError("synthetic unknown write")
        if self.mode == "cancel": raise asyncio.CancelledError()
        found = next((row for row in self.rows.values() if self.matches(row, query)), None)
        if found is not None and self.mode != "stale":
            found.update(copy.deepcopy(update["$set"]))
        matched = int(found is not None and self.mode != "stale")
        self.after(event)
        return types.SimpleNamespace(acknowledged=self.mode != "unacknowledged",
            matched_count=True if self.mode == "boolean_count" else matched,
            modified_count=0 if self.mode == "zero_modified" else matched)

    async def insert_one(self, document, session=None):
        kinds = {"facility_physical_locations": "physical_location", "facility_maintenance_teams": "maintenance_team",
                 "facility_maintenance_responsibilities": "maintenance_responsibility"}
        if (type(document) is not dict or type(document.get("_id")) is not str or not document["_id"]
                or type(document.get("record_type")) is not str or document["record_type"] not in {"head", "revision"}
                or self.name not in kinds or document.get("kind") != kinds[self.name]
                or any(key not in document for key in ("barn_id", "entity_id", "slot", "operation_id"))):
            self.refuse("insert must be a complete source head/revision envelope")
        self.literal(document)
        event = self.event("insert", document, session)
        if self.mode == "timeout": raise TimeoutError("synthetic unknown write")
        if self.mode == "cancel": raise asyncio.CancelledError()
        def collision(row):
            if type(row) is not dict: return False
            if row.get("_id") == document["_id"]: return True
            keys = [("barn_id", "record_type", "entity_id", "slot"), ("record_type", "operation_id")]
            if document["kind"] == "maintenance_responsibility":
                keys.append(("barn_id", "record_type", "target_kind", "target_id", "slot"))
            return any(all(row.get(key) == document.get(key) for key in fields) for fields in keys)
        if self.mode == "duplicate" or any(collision(row) for row in self.rows.values()):
            raise DuplicateKeyError("synthetic unique catalog conflict")
        self.rows[document["_id"]] = copy.deepcopy(document)
        self.after(event)
        return types.SimpleNamespace(acknowledged=self.mode != "unacknowledged",
            inserted_id="wrong" if self.mode == "wrong_id" else document["_id"])


class Client:
    def __getattr__(self, name):
        safety_violation("Unexpected native client operation: " + name)


class Database:
    def __init__(self):
        self.client, self.events, self.hook = Client(), [], None
        self.tables = {name: Rows(self, name) for name in (
            "registered_editor_command_receipts", "facility_physical_locations",
            "facility_maintenance_teams", "facility_maintenance_responsibilities", "equipment_items")}
        self.receipts = self.tables["registered_editor_command_receipts"]

    def __getitem__(self, name):
        if name not in self.tables: safety_violation("Cross-domain collection access: " + name)
        return self.tables[name]

    def __getattr__(self, name):
        safety_violation("Unexpected database attribute: " + name)


class Session:
    def __init__(self, client):
        self.client, self.in_transaction, self.has_ended = client, True, False
        self._server_session = types.SimpleNamespace(transaction_id=1)


class Harness:
    """Only synthetic fixture registration; real shared/Identity consumers."""
    def __init__(self, m):
        self.m, self.db, self.sequence = m, Database(), 0
        self.session = Session(self.db.client)
        self.view = types.SimpleNamespace(_db=self.db, _session=self.session)
        self.allowed, self.sources_current, self.fresh, self.on_check = True, True, set(), None
        m.shared._DOMAIN_GUARD_BINDINGS = (m.shared._DomainGuardBinding(db=self.db,
            session_type=Session, attempt_id=lambda db, session, view: self.token(),
            contracts={key: "a" * 64 for key in m.shared._DOMAIN_GUARD_CONTRACTS}),)
        self.binding = m.source._Binding(self.db, self.db.client, Session, self.check,
                                        {key: "b" * 64 for key in m.source._CONTRACTS})
        m.source._BINDINGS = (self.binding,)
        readiness = m.memberships._PrincipalReadiness(self.db, m.memberships.PRINCIPAL_STORAGE_VERSION,
            "synthetic-identity", "synthetic-index", "synthetic-driver")
        m.memberships._PRINCIPAL_BINDINGS = m.memberships._PrincipalMap(
            {m.memberships.PRINCIPAL_STORAGE_VERSION: readiness})

    def token(self):
        return ("synthetic-source-attempt-" + str(self.session._server_session.transaction_id)).encode()

    def check(self, attempt, *, purpose, scope, **parameters):
        if not self.allowed: raise HTTPException(403, "Synthetic current policy denial")
        if purpose in {"source_action", "report_guard"} and (attempt not in self.fresh or not self.sources_current):
            raise self.m.domain.held()
        if self.on_check: self.on_check(attempt)
        return self.token()

    def scope(self, adapter, action, context, base, data):
        self.sequence += 1
        locator = self.m.shared.domain_receipt_locator(original_scope={"actor_id": "Jo", "barn_id": "barn-a"},
            adapter=adapter, action=action, request_id="source-test-" + str(self.sequence))
        return {"receipt_key": locator, "context": context, "base_version": base,
            "fingerprint": self.m.shared.version({"context": context, "data": data, "base_version": base})}

    def freeze(self, scope, plan):
        # Native shared producer remains unbound: this Int64 claim is explicitly synthetic.
        self.db.receipts.rows[scope["receipt_key"]["_id"]] = {
            **self.m.shared._operation_scope(**scope), "state": "pending", "_domain_guard_revision": Int64(0)}
        return run(self.m.shared.freeze_operation_plan(self.db, **scope, candidate_plan=plan))

    def prepare(self, action, payload, *, before=None, references=None):
        s = self.m.source
        kind, create = s.ACTIONS[action], action.endswith("_create")
        context = {"adapter": s.ADAPTER, "subject_id": kind, "record_id": "new" if create else before["entity_id"],
                   "source_version": "frs1:create" if create else before["source_version"]}
        scope = self.scope(s.ADAPTER, action, context, "new" if create else before["source_version"], payload)
        plan = s.build_source_change_plan(scope, {"action": action, "payload": payload},
            before=before, references={} if references is None else references, entered_at=NOW)
        return types.SimpleNamespace(scope=scope, frozen=self.freeze(scope, plan))

    def attempt(self, operation, purpose="source_action", *, actor=None, fresh=True):
        return run(self.make_attempt(operation, purpose, actor=actor, fresh=fresh))

    async def make_attempt(self, operation, purpose, *, actor=None, fresh=True):
        m = self.m
        actor = actor or ("Jo" if purpose in {"source_action", "report_guard"} else "Pat")
        scope = operation.scope
        guard = None
        if purpose != "report_observation":
            guard = await m.shared.guard_domain_operation(self.db, locator=scope["receipt_key"], expected_scope=scope,
                expected_plan_digest=operation.frozen["digest"], session=self.session, view=self.view)
        context = m.principal.PrincipalContext(actor, "barn-a", "barn-a", "staff", "barn-a", "staff")
        canonical = m.principal.CanonicalPrincipal(context, "physical-" + actor, {}, None, {}, False,
            m.memberships._principal_attempt(self.db, self.session))
        evaluation = object.__new__(m.principal.PrincipalEvaluation)
        m.principal._PRINCIPAL_EVALUATIONS[evaluation] = m.principal._PrincipalEvaluationRecord(
            self.db, self.session, self.view, context, canonical)
        handle = object.__new__(m.source._SourceAttempt)
        common = dict(binding=self.binding, session=self.session, view=self.view, token=self.token(),
            actor_id=actor, barn_id="barn-a", scope_digest=m.source._json(scope)[1],
            principal_evaluation=evaluation, qualification=self.binding.contracts)
        if purpose == "report_observation":
            record = m.source._ObservationRecord(**common, selection_digest=m.source._json(operation.selection)[1])
        else:
            record = m.source._PURPOSE_TYPES[purpose](**common, plan_digest=operation.frozen["digest"], guard=guard)
        m.source._ATTEMPTS[handle] = record
        if fresh and purpose in {"source_action", "report_guard"}: self.fresh.add(handle)
        return handle

    def stage(self, operation, attempt=None):
        return self.m.source._stage_source_change_in_session(self.db,
            attempt=self.attempt(operation) if attempt is None else attempt, scope=operation.scope, frozen=operation.frozen)

    def read(self, operation, attempt=None):
        return self.m.source._read_source_change_proof_in_session(self.db,
            attempt=self.attempt(operation, "source_proof_read") if attempt is None else attempt,
            scope=operation.scope, frozen=operation.frozen)

    def collection(self, kind):
        return self.db[self.m.source.KINDS[kind][0]]

    def head(self, kind, identifier):
        return copy.deepcopy(self.collection(kind).rows[identifier])

    def create(self, action, payload, *, references=None):
        operation = self.prepare(action, payload, references=references)
        result = run(self.stage(operation))
        return operation, self.head(operation.frozen["plan"]["source_kind"], result.entity_id)

    def refs(self, physical, team):
        s = self.m.source
        return {"target": s._target(physical, "physical_location", "barn-a", physical["entity_id"]),
                "team": s._target(team, "maintenance_team", "barn-a", team["entity_id"])}

    def bootstrap(self):
        physical_op, physical = self.create("physical_create", {"label": "North gate"})
        team_op, team = self.create("team_create", {"label": "Maintenance"})
        mapping_op, mapping = self.create("responsibility_create",
            {"target_kind": "physical_location", "target_id": physical["entity_id"], "team_id": team["entity_id"]},
            references=self.refs(physical, team))
        return types.SimpleNamespace(physical=physical, team=team, mapping=mapping,
                                     physical_op=physical_op, team_op=team_op, mapping_op=mapping_op)

    def observe_operation(self, selection):
        data = {"target_kind": selection["kind"], "target_id": selection["id"],
            "target_version": selection["source_version"], "description": "Broken latch",
            "observed_at": None, "photo_refs": []}
        context = {"adapter": self.m.domain.ADAPTER, "subject_id": selection["id"],
                   "record_id": "new", "source_version": selection["source_version"]}
        scope = self.scope(self.m.domain.ADAPTER, self.m.domain.ACTION, context, "review-v1", data)
        return types.SimpleNamespace(scope=scope, selection=selection, data=data)

    def observations(self, operation, attempt=None, photos=None):
        return self.m.source._read_report_observations_in_session(self.db,
            attempt=self.attempt(operation, "report_observation") if attempt is None else attempt,
            scope=operation.scope, selection=operation.selection, photo_refs=[] if photos is None else photos)

    def report(self, source):
        selection = {"kind": "physical_location", "id": source.physical["entity_id"],
                     "source_version": source.physical["source_version"]}
        operation = self.observe_operation(selection)
        operation.observed = run(self.observations(operation))
        plan = self.m.domain.build_report_plan(operation.data, operation.scope, **operation.observed, entered_at=NOW)
        operation.frozen = self.freeze(operation.scope, plan)
        return operation

    def guard(self, operation, attempt=None):
        return self.m.source._guard_report_sources_in_session(self.db,
            attempt=self.attempt(operation, "report_guard") if attempt is None else attempt,
            scope=operation.scope, frozen=operation.frozen, expected_observations=operation.observed)

    def require(self, evidence, operation, attempt):
        self.m.source._require_report_source_evidence(evidence, db=self.db, attempt=attempt,
            session=self.session, view=self.view, scope=operation.scope, frozen=operation.frozen,
            expected_observations=operation.observed)

    def replace_record(self, attempt):
        self.m.source._ATTEMPTS[attempt] = replace(self.m.source._ATTEMPTS[attempt])

    def changed(self, source, kind, payload):
        head = self.head(kind, getattr(source, {"physical_location": "physical", "maintenance_team": "team",
                                               "maintenance_responsibility": "mapping"}[kind])["entity_id"])
        action = {"physical_location": "physical_update", "maintenance_team": "team_update",
                  "maintenance_responsibility": "responsibility_update"}[kind]
        refs = None
        if kind == "maintenance_responsibility":
            refs = self.refs(self.head("physical_location", source.physical["entity_id"]),
                            self.head("maintenance_team", payload.get("team_id", head["data"]["team_id"])))
        operation = self.prepare(action, payload, before=head, references=refs)
        return operation

    def install_equipment_fixture(self):
        """Read fixture only: deliberately cannot use native equipment producer."""
        _, team = self.create("team_create", {"label": "Equipment team"})
        row = {"_id": object(), "id": "equipment-7", "barn_id": "barn-a", "name": "Gate", "location": "unconfirmed"}
        self.db["equipment_items"].rows["physical-key"] = row
        target = self.m.source.project_equipment_target({key: value for key, value in row.items() if key != "_id"},
                                                        barn_id="barn-a", target_id=row["id"])
        refs = {"target": target, "team": self.m.source._target(team, "maintenance_team", "barn-a", team["entity_id"])}
        mapping = self.prepare("responsibility_create",
            {"target_kind": "equipment_item", "target_id": row["id"], "team_id": team["entity_id"]}, references=refs)
        head, revision = self.m.source._documents(mapping.scope, mapping.frozen)
        collection = self.collection("maintenance_responsibility")
        collection.rows[head["_id"]], collection.rows[revision["_id"]] = head, revision
        operation = self.observe_operation({key: target[key] for key in ("kind", "id", "source_version")})
        return operation, mapping


def selection(source):
    return {"kind": "physical_location", "id": source.physical["entity_id"],
            "source_version": source.physical["source_version"]}


def source_writes(h):
    return [event for event in h.db.events if event[0] != "registered_editor_command_receipts"
            and event[1] in {"insert", "update"}]


def reject(call):
    with pytest.raises(HTTPException) as caught:
        call()
    assert caught.value.status_code in {403, 409, 503}
    assert not isinstance(caught.value.detail, dict) or caught.value.detail.get("state") != "not_applied"

@pytest.mark.parametrize("action", ["physical_create", "team_create"], ids=["physical", "team"])
def test_s01_closed_creation_and_stable_identity(modules, action):
    h = Harness(modules)
    first = h.prepare(action, {"label": "  North  "})
    second = h.prepare(action, {"label": "North"})
    head, history = modules.source._documents(first.scope, first.frozen)
    assert head["data"] == {"label": "North"}
    assert head["entity_id"] != second.frozen["plan"]["entity_id"]
    assert head["created_by"] == head["updated_by"] == "Jo"
    assert head["created_at"] == head["updated_at"] == NOW
    assert type(head["slot"]) is Int64 and type(history["slot"]) is Int64
    assert history["operation"] == first.scope and history["proof"]["operation"] == first.scope
    assert history["before"] is None and history["predecessor"] is None
    head["data"]["label"] = "Detached"
    assert first.frozen["plan"]["after"]["data"] == {"label": "North"}
    assert not source_writes(h)


@pytest.mark.parametrize("field", ["barn_id", "actor_id", "revision", "proof", "entity_id", "archived", "condition"],
                         ids=["barn", "actor", "revision", "proof", "identity", "archive-on-create", "condition"])
def test_s01_forged_create_fields_rejected(modules, field):
    h = Harness(modules)
    reject(lambda: h.prepare("physical_create", {"label": "Gate", field: "forged"}))
    assert not source_writes(h)


@pytest.mark.parametrize("case", ["valid", "neighbor", "missing", "null", "archive", "null_archive", "wrong_barn",
                                  "wrong_id", "array_id", "nonfinite", "bson", "physical_key"],
    ids=["valid-complete-row", "same-name-neighbor", "missing-id", "null-id", "archived", "null-archive",
         "cross-barn", "wrong-id", "array-id", "nonfinite", "unsupported-bson", "physical-key"])
def test_s02_equipment_exact_logical_identity(modules, case):
    row = {"id": "equipment-7", "barn_id": "barn-a", "name": "Gate", "assigned_to": "Jo", "location": None}
    if case == "neighbor": row["id"] = "equipment-8"
    elif case == "missing": del row["id"]
    elif case == "null": row["id"] = None
    elif case == "archive": row["archived_at"] = NOW
    elif case == "null_archive": row["archived_at"] = None
    elif case == "wrong_barn": row["barn_id"] = "barn-b"
    elif case == "wrong_id": row["id"] = "Gate"
    elif case == "array_id": row["id"] = ["equipment-7"]
    elif case == "nonfinite": row["unknown"] = float("nan")
    elif case == "bson": row["unknown"] = Int64(3)
    elif case == "physical_key": row["_id"] = "native-row"
    call = lambda: modules.source.project_equipment_target(row, barn_id="barn-a", target_id="equipment-7")
    if case == "valid":
        result = call()
        assert result == {"kind": "equipment_item", "id": "equipment-7", "barn_id": "barn-a",
                          "source_version": modules.shared.version(row), "archived": False}
        changed = {**row, "location": "changed but not confirmed"}
        assert modules.source.project_equipment_target(changed, barn_id="barn-a",
            target_id="equipment-7")["source_version"] != result["source_version"]
    else:
        reject(call)


@pytest.mark.parametrize("case", ["unknown", "schedule", "wrong_kind", "missing_history"],
                         ids=["unknown-physical", "schedule-is-not-source", "wrong-kind", "missing-history"])
def test_s03_physical_observation_never_fabricates_location(modules, case):
    h = Harness(modules)
    source = h.bootstrap()
    chosen = selection(source)
    if case == "unknown": chosen["id"] = "P1"
    elif case == "schedule":
        h.collection("physical_location").rows[source.physical["entity_id"]] = {"id": source.physical["entity_id"],
            "barn_id": "barn-a", "scheduled_location": "North", "horse_id": "horse-stable-id"}
    elif case == "wrong_kind": chosen["kind"] = "stall_schedule"
    else:
        del h.collection("physical_location").rows[source.physical["history_id"]]
    operation = h.observe_operation(chosen)
    before = len(source_writes(h))
    held(h.observations(operation))
    assert len(source_writes(h)) == before


@pytest.mark.parametrize("case", ["target_missing", "team_missing", "target_archived", "team_archived",
                                  "target_barn", "team_barn", "target_kind", "target_stale", "team_stale"],
    ids=["missing-target", "missing-team", "archived-target", "archived-team", "target-barn", "team-barn",
         "target-kind", "target-version", "team-version"])
def test_s04_responsibility_requires_real_current_sources(modules, case):
    h = Harness(modules)
    _, physical = h.create("physical_create", {"label": "Gate"})
    _, team = h.create("team_create", {"label": "Crew"})
    refs = h.refs(physical, team)
    payload = {"target_kind": "physical_location", "target_id": physical["entity_id"], "team_id": team["entity_id"]}
    if case == "target_missing": del h.collection("physical_location").rows[physical["entity_id"]]
    elif case == "team_missing": del h.collection("maintenance_team").rows[team["entity_id"]]
    elif case == "target_archived": refs["target"]["archived"] = True
    elif case == "team_archived": refs["team"]["archived"] = True
    elif case == "target_barn": refs["target"]["barn_id"] = "barn-b"
    elif case == "team_barn": refs["team"]["barn_id"] = "barn-b"
    elif case == "target_kind": refs["target"]["kind"] = "equipment_item"
    elif case == "target_stale": refs["target"]["source_version"] = "stale"
    else: refs["team"]["source_version"] = "stale"
    writes = len(source_writes(h))
    if case in {"target_archived", "team_archived", "target_barn", "team_barn", "target_kind"}:
        reject(lambda: h.prepare("responsibility_create", payload, references=refs))
    else:
        operation = h.prepare("responsibility_create", payload, references=refs)
        held(h.stage(operation))
    assert len(source_writes(h)) == writes


@pytest.mark.parametrize("kind", ["physical_location", "maintenance_team", "maintenance_responsibility"],
                         ids=["physical", "team", "responsibility"])
def test_s05_create_stages_exact_history_and_head_only(modules, kind):
    h = Harness(modules)
    if kind == "maintenance_responsibility":
        _, physical = h.create("physical_create", {"label": "Gate"})
        _, team = h.create("team_create", {"label": "Crew"})
        operation = h.prepare("responsibility_create",
            {"target_kind": "physical_location", "target_id": physical["entity_id"], "team_id": team["entity_id"]},
            references=h.refs(physical, team))
    else:
        operation = h.prepare("physical_create" if kind == "physical_location" else "team_create", {"label": "Same name"})
    attempt = h.attempt(operation)
    h.db.events.clear()
    staged = run(h.stage(operation, attempt))
    head, revision = modules.source._documents(operation.scope, operation.frozen)
    assert type(staged) is modules.source._StagedSourceChange
    assert not hasattr(staged, "response") and not hasattr(staged, "state")
    assert h.collection(kind).rows[head["_id"]] == head
    assert h.collection(kind).rows[revision["_id"]] == revision
    inserts = [event for event in source_writes(h) if event[1] == "insert"]
    assert [event[2]["record_type"] for event in inserts] == ["revision", "head"]
    assert all(event[3] is h.session for event in h.db.events)
    assert h.db.receipts.rows[operation.scope["receipt_key"]["_id"]]["state"] == "pending"
    count = len(source_writes(h))
    held(h.stage(operation, attempt))
    assert len(source_writes(h)) == count


@pytest.mark.parametrize("kind", ["physical_location", "maintenance_team", "maintenance_responsibility"],
                         ids=["physical", "team", "responsibility"])
def test_s06_update_preserves_identity_and_original_history(modules, kind):
    h = Harness(modules)
    source = h.bootstrap()
    if kind == "maintenance_responsibility":
        _, other = h.create("team_create", {"label": "Other crew"})
        payload = {"team_id": other["entity_id"]}
    else: payload = {"label": "Renamed"}
    operation = h.changed(source, kind, payload)
    old = copy.deepcopy(operation.frozen["plan"]["before"])
    before = h.head(kind, old["entity_id"])
    original_history = copy.deepcopy(h.collection(kind).rows[before["history_id"]])
    result = run(h.stage(operation))
    current = h.head(kind, result.entity_id)
    assert current["revision"] == before["revision"] + 1
    assert current["_source_guard_revision"] == before["_source_guard_revision"] + 1
    for field in ("entity_id", "barn_id", "kind", "created_at", "created_by"):
        assert current[field] == before[field]
    assert h.collection(kind).rows[before["history_id"]] == original_history
    revision = h.collection(kind).rows[current["history_id"]]
    assert revision["before"] == old
    assert revision["predecessor"] == {"history_id": before["history_id"],
        "revision": int(before["revision"]), "source_version": before["source_version"]}
    assert run(h.read(operation)) == revision["proof"]


@pytest.mark.parametrize("case", ["stale", "cross_entity", "skipped"], ids=["stale-head", "cross-entity", "skipped-predecessor"])
def test_s06_update_rejects_stale_or_broken_predecessor(modules, case):
    h = Harness(modules)
    source = h.bootstrap()
    operation = h.changed(source, "physical_location", {"label": "First"})
    if case == "stale":
        other = h.changed(source, "physical_location", {"label": "Concurrent"})
        run(h.stage(other))
        held(h.stage(operation))
    else:
        plan = copy.deepcopy(operation.frozen["plan"])
        if case == "cross_entity": plan["entity_id"] = source.team["entity_id"]
        else: plan["predecessor"]["revision"] += 1
        operation.frozen = modules.shared._plan_snapshot(plan, operation.scope["receipt_key"])
        reject(lambda: modules.source._documents(operation.scope, operation.frozen))


@pytest.mark.parametrize("case", ["reassign", "team_rename"], ids=["mapping-reassignment", "team-version-independent"])
def test_s07_mapping_provenance_and_current_routing(modules, case):
    h = Harness(modules)
    source = h.bootstrap()
    before_report = h.report(source)
    original_mapping = copy.deepcopy(h.collection("maintenance_responsibility").rows[source.mapping["history_id"]])
    if case == "reassign":
        _, other = h.create("team_create", {"label": "New crew"})
        operation = h.changed(source, "maintenance_responsibility", {"team_id": other["entity_id"]})
    else:
        operation = h.changed(source, "maintenance_team", {"label": "Renamed crew"})
    run(h.stage(operation))
    after_report = h.report(source)
    assert after_report.observed["responsibility"]["source_version"] != before_report.observed["responsibility"]["source_version"]
    assert h.collection("maintenance_responsibility").rows[source.mapping["history_id"]] == original_mapping
    if case == "team_rename":
        assert h.head("maintenance_responsibility", source.mapping["entity_id"])["source_version"] == source.mapping["source_version"]
        assert original_mapping["reference_observations"]["team"]["source_version"] != h.head(
            "maintenance_team", source.team["entity_id"])["source_version"]
    else:
        assert after_report.observed["responsibility"]["team_id"] == other["entity_id"]
    assert run(h.read(source.mapping_op)) == original_mapping["proof"]
    # Original report remains immutable data; no later source version substituted.
    assert modules.store.report_document(before_report.scope, before_report.frozen)["report"] == before_report.frozen["plan"]


@pytest.mark.parametrize("kind", ["physical_location", "maintenance_team", "maintenance_responsibility"],
                         ids=["physical", "team", "responsibility"])
def test_s08_archive_closes_new_reports_but_retains_history(modules, kind):
    h = Harness(modules)
    source = h.bootstrap()
    operation = h.changed(source, kind, {"archived": True})
    run(h.stage(operation))
    held(h.observations(h.observe_operation(selection(source))))
    assert run(h.read(operation))["revision"] == 2
    current = h.head(kind, operation.frozen["plan"]["entity_id"])
    action = operation.frozen["plan"]["action"]
    reject(lambda: h.prepare(action, {"archived": False}, before=current,
                            references=operation.frozen["plan"]["reference_observations"]))
    assert all(event[0] in h.db.tables for event in source_writes(h))


@pytest.mark.parametrize("payload", [{"archived": False}, {"label": "North gate"}],
                         ids=["unarchive-not-admitted", "no-op-rejected"])
def test_s08_no_restoration_or_noop_revision(modules, payload):
    h = Harness(modules)
    source = h.bootstrap()
    reject(lambda: h.changed(source, "physical_location", payload))


@pytest.mark.parametrize("collision", ["id", "entity_slot", "operation", "target_slot"],
                         ids=["physical-id", "entity-revision-slot", "original-operation", "responsibility-target-slot"])
def test_s09_declared_uniqueness_and_duplicate_hold(modules, collision):
    h = Harness(modules)
    source = h.bootstrap()
    operation = h.changed(source, "maintenance_responsibility", {"archived": True}) if collision == "target_slot" else h.prepare(
        "physical_create", {"label": "Distinct entity"})
    head, revision = modules.source._documents(operation.scope, operation.frozen)
    conflict = copy.deepcopy(revision)
    if collision != "id": conflict["_id"] = "fixture-conflict"
    if collision == "entity_slot": conflict["operation_id"] = "d" * 64
    if collision == "operation":
        conflict["entity_id"], conflict["slot"] = "other-entity", Int64(99)
    if collision == "target_slot":
        conflict["entity_id"], conflict["operation_id"] = "other-mapping", "c" * 64
    h.collection(head["kind"]).rows[conflict["_id"]] = conflict
    before = len(source_writes(h))
    attempt = h.attempt(operation)
    held(h.stage(operation, attempt))
    after = len(source_writes(h))
    assert after > before
    held(h.stage(operation, attempt))
    assert len(source_writes(h)) == after
    catalog = modules.source.source_index_catalog()
    indexes = catalog[h.m.source.KINDS[head["kind"]][0]]["indexes"]
    assert all(index["unique"] is True for index in indexes)
    assert all("expireAfterSeconds" not in index and index.get("sparse") is not True for index in indexes)
    catalog.clear()
    assert len(modules.source.source_index_catalog()) == 3


@pytest.mark.parametrize("field,value", [
    ("slot", 0), ("slot", True), ("slot", [0]), ("revision", 1), ("revision", None),
    ("revision", Int64(0)), ("revision", Int64(2**63)), ("_source_guard_revision", 0),
    ("_source_guard_revision", None), ("_source_guard_revision", Int64(-1)),
    ("_source_guard_revision", Int64(2**63)),
    ("schema_version", Int64(1)), ("data", {"label": None})],
    ids=["int32-slot", "boolean-slot", "array-slot", "int32-revision", "null-revision", "zero-revision",
         "overflow-revision", "int32-guard", "null-guard", "negative-guard", "overflow-guard", "long-schema", "null-label"])
def test_s10_exact_native_counter_types(modules, field, value):
    h = Harness(modules)
    operation = h.prepare("physical_create", {"label": "Gate"})
    head, _ = modules.source._documents(operation.scope, operation.frozen)
    head[field] = value
    reject(lambda: modules.source._head(head))


def test_s10_semantic_hash_and_guard_separation(modules):
    h = Harness(modules)
    source = h.bootstrap()
    before = h.head("physical_location", source.physical["entity_id"])
    changed = copy.deepcopy(before)
    changed["_source_guard_revision"] += Int64(1)
    # Python Int64 arithmetic returns int; native storage must retain exact type.
    changed["_source_guard_revision"] = Int64(changed["_source_guard_revision"])
    assert modules.source._head(changed) == modules.source._head(before)
    assert changed["source_version"] == before["source_version"]
    snapshot = modules.source._head(before)
    for field, value in (("updated_by", "Pat"), ("updated_at", "2026-10-24T12:35:56+00:00"),
                         ("revision", 2), ("archived", True), ("data", {"label": "Changed"})):
        other = {**snapshot, field: value}
        assert modules.source._version(other) != before["source_version"]
    current = h.collection("physical_location").rows[before["_id"]]
    current["_source_guard_revision"] = Int64(modules.source.MAX_COUNTER)
    operation = h.changed(source, "physical_location", {"label": "Overflow held"})
    held(h.stage(operation))


@pytest.mark.parametrize("case", ["missing_guard", "max_revision"], ids=["absent-guard", "business-revision-exhausted"])
def test_s10_absence_and_business_revision_exhaustion(modules, case):
    h = Harness(modules)
    operation = h.prepare("physical_create", {"label": "Gate"})
    head, _ = modules.source._documents(operation.scope, operation.frozen)
    if case == "missing_guard":
        del head["_source_guard_revision"]
        reject(lambda: modules.source._head(head))
    else:
        semantic = modules.source._head(head)
        semantic["revision"] = modules.source.MAX_COUNTER
        head.update(revision=Int64(modules.source.MAX_COUNTER), source_version=modules.source._version(semantic))
        reject(lambda: h.prepare("physical_update", {"label": "Overflow"}, before=head))
    assert not source_writes(h)


@pytest.mark.parametrize("case", ["unminted", "dictionary", "session", "ended", "view", "transaction", "guard",
    "principal", "actor", "barn", "scope", "digest", "purpose", "fresh", "binding", "policy", "shared", "identity"],
    ids=["unminted", "dictionary", "foreign-session", "ended-session", "foreign-view", "changed-transaction",
         "forged-shared-guard", "forged-principal", "wrong-action-actor", "wrong-barn", "wrong-scope",
         "wrong-plan", "read-is-not-action", "no-fresh-admission", "unbound-source", "policy-revoked",
         "unbound-shared", "unbound-identity"])
def test_s11_actual_native_and_authority_consumers(modules, case):
    h = Harness(modules)
    operation = h.prepare("physical_create", {"label": "Gate"})
    attempt = h.attempt(operation, "source_proof_read" if case == "purpose" else "source_action",
                        actor="Pat" if case == "actor" else None, fresh=case != "fresh")
    record = modules.source._ATTEMPTS[attempt]
    if case == "unminted": attempt = object.__new__(modules.source._SourceAttempt)
    elif case == "dictionary": attempt = {"scope": operation.scope}
    elif case == "session": modules.source._ATTEMPTS[attempt] = replace(record, session=Session(h.db.client))
    elif case == "ended": h.session.has_ended = True
    elif case == "view": modules.source._ATTEMPTS[attempt] = replace(record, view=object())
    elif case == "transaction": h.session._server_session.transaction_id += 1
    elif case == "guard": modules.source._ATTEMPTS[attempt] = replace(record, guard=object())
    elif case == "principal": modules.source._ATTEMPTS[attempt] = replace(record, principal_evaluation=object())
    elif case == "barn": modules.source._ATTEMPTS[attempt] = replace(record, barn_id="barn-b")
    elif case == "scope": modules.source._ATTEMPTS[attempt] = replace(record, scope_digest="f" * 64)
    elif case == "digest": modules.source._ATTEMPTS[attempt] = replace(record, plan_digest="e" * 64)
    elif case == "binding": modules.source._BINDINGS = ()
    elif case == "policy": h.allowed = False
    elif case == "shared": modules.shared._DOMAIN_GUARD_BINDINGS = ()
    elif case == "identity": modules.memberships._PRINCIPAL_BINDINGS = modules.memberships._PrincipalMap({})
    held(h.stage(operation, attempt))
    assert not source_writes(h)


@pytest.mark.parametrize("purpose,await_count", [
    ("source_action", 5), ("source_proof_read", 5), ("report_observation", 6), ("report_guard", 11)],
    ids=["action-every-await", "proof-every-await", "observation-every-await", "guard-every-await"])
def test_s12_equivalent_record_replacement_at_every_await(modules, purpose, await_count):
    for replaced_at in range(1, await_count + 1):
        h = Harness(modules)
        if purpose in {"report_observation", "report_guard"}:
            source = h.bootstrap()
            operation = h.observe_operation(selection(source)) if purpose == "report_observation" else h.report(source)
        else:
            operation = h.prepare("physical_create", {"label": "Gate"})
            if purpose == "source_proof_read": run(h.stage(operation))
        attempt = h.attempt(operation, purpose)
        hits = []
        def replace_after(event):
            hits.append(event)
            if len(hits) == replaced_at: h.replace_record(attempt)
        h.db.hook = replace_after
        if purpose == "source_action": coroutine = h.stage(operation, attempt)
        elif purpose == "source_proof_read": coroutine = h.read(operation, attempt)
        elif purpose == "report_observation": coroutine = h.observations(operation, attempt)
        else: coroutine = h.guard(operation, attempt)
        held(coroutine)
        assert len(hits) == replaced_at
        assert not modules.source._EVIDENCE


@pytest.mark.parametrize("case", ["record", "qualification", "registry", "token"],
                         ids=["callback-record", "valid-hash-drift", "binding-replaced", "token-replaced"])
def test_s12_synchronous_callback_ownership_rechecked(modules, case):
    h = Harness(modules)
    operation = h.prepare("physical_create", {"label": "Gate"})
    attempt = h.attempt(operation)
    def drift(handle):
        h.on_check = None
        if case == "record": h.replace_record(handle)
        elif case == "qualification":
            object.__setattr__(h.binding, "contracts", tuple((key, "c" * 64) for key, value in h.binding.contracts))
        elif case == "registry":
            modules.source._BINDINGS = (modules.source._Binding(h.db, h.db.client, Session, h.check,
                                         {key: "b" * 64 for key in modules.source._CONTRACTS}),)
        else:
            modules.source._ATTEMPTS[handle] = replace(modules.source._ATTEMPTS[handle], token=b"other-valid-token")
    h.on_check = drift
    held(h.stage(operation, attempt))
    assert not source_writes(h)


@pytest.mark.parametrize("fail", ["none", "finalize", "exit"], ids=["current-reader", "finalization-denied", "exit-denied"])
def test_s12_future_disclosure_requires_finalization_and_exit(modules, fail):
    # Synthetic outer-reader ordering only. No source public response route is added.
    h = Harness(modules)
    operation = h.prepare("physical_create", {"label": "Gate"})
    run(h.stage(operation))
    delivered = []
    @asynccontextmanager
    async def boundary():
        handle = await h.make_attempt(operation, "source_proof_read", actor="Pat")
        yield handle
        if fail == "exit": raise HTTPException(403, "Synthetic exit denial")
    async def disclosure():
        async with boundary() as handle:
            proof = await h.read(operation, handle)
            if fail == "finalize": h.allowed = False
            modules.source._require(h.db, handle, "source_proof_read", operation.scope, {"frozen": operation.frozen})
        delivered.append(proof)
        return proof
    if fail == "none":
        proof = run(disclosure())
        assert proof["operation"]["receipt_key"]["actor_id"] == "Jo"
        assert len(delivered) == 1
    else:
        held(disclosure())
        assert delivered == []


@pytest.mark.parametrize("mode", ["ack", "unacknowledged", "boolean_count", "zero_modified", "stale"],
                         ids=["three-fences", "unacknowledged", "boolean-count", "zero-modified", "stale-CAS"])
def test_s13_exact_ordered_source_fences(modules, mode):
    h = Harness(modules)
    source = h.bootstrap()
    operation = h.report(source)
    attempt = h.attempt(operation, "report_guard")
    before = {name: copy.deepcopy(table.rows) for name, table in h.db.tables.items()}
    # Lexical order is responsibilities, teams, physical locations. Inject
    # failure at the second fence, after the first acknowledged touch.
    expected_order = [
        ("facility_maintenance_responsibilities", source.mapping["entity_id"]),
        ("facility_maintenance_teams", source.team["entity_id"]),
        ("facility_physical_locations", source.physical["entity_id"]),
    ]
    h.collection("maintenance_team").mode = mode
    h.db.events.clear()
    if mode == "ack":
        evidence = run(h.guard(operation, attempt))
        h.require(evidence, operation, attempt)
        assert type(evidence) is modules.source._SourceEvidence
        updates = [event for event in source_writes(h) if event[1] == "update"]
        assert [(event[0], event[2]["query"]["_id"]) for event in updates] == expected_order
        assert len(updates) == 3
        for name, _, payload, session in updates:
            query, update = payload["query"], payload["update"]
            assert session is h.session
            assert query["record_type"] == "head" and type(query["slot"]) is Int64
            assert "$expr" in query and len(query["$expr"]["$and"]) == len(query) - 1
            assert update == {"$set": {"_source_guard_revision": Int64(query["_source_guard_revision"] + 1)}}
            current = h.db[name].rows[query["_id"]]
            assert current["source_version"] == before[name][query["_id"]]["source_version"]
        count = len(source_writes(h))
        held(h.guard(operation, attempt))
        assert len(source_writes(h)) == count
        h.allowed = False
        reject(lambda: h.require(evidence, operation, attempt))
    else:
        held(h.guard(operation, attempt))
        assert not modules.source._EVIDENCE
        updates = [event for event in source_writes(h) if event[1] == "update"]
        assert [(event[0], event[2]["query"]["_id"]) for event in updates] == expected_order[:2]


@pytest.mark.parametrize("purpose", ["source_action", "report_guard"], ids=["equipment-producer", "equipment-report-fence"])
def test_s14_equipment_native_participation_stays_unbound(modules, purpose):
    h = Harness(modules)
    observed, mapping = h.install_equipment_fixture()
    observations = run(h.observations(observed))
    if purpose == "source_action":
        h.collection("maintenance_responsibility").rows.clear()
        operation = mapping
        coroutine = h.stage(operation)
    else:
        observed.observed = observations
        plan = modules.domain.build_report_plan(observed.data, observed.scope, **observations, entered_at=NOW)
        observed.frozen = h.freeze(observed.scope, plan)
        coroutine = h.guard(observed)
    count = len(source_writes(h))
    held(coroutine)
    assert len(source_writes(h)) == count
    assert not modules.source._EVIDENCE


@pytest.mark.parametrize("mode,update", [
    ("timeout", False), ("cancel", False), ("unacknowledged", False), ("wrong_id", False),
    ("duplicate", False), ("stale", True), ("boolean_count", True), ("zero_modified", True)],
    ids=["head-timeout", "head-cancel", "head-unacknowledged", "head-wrong-ID", "head-duplicate",
         "head-stale-CAS", "head-boolean-count", "head-zero-modified"])
def test_s15_partial_write_outcome_never_retries_or_repairs(modules, mode, update):
    h = Harness(modules)
    if update:
        source = h.bootstrap()
        operation = h.changed(source, "physical_location", {"label": "New label"})
    else:
        operation = h.prepare("physical_create", {"label": "Gate"})
    attempt = h.attempt(operation)
    table = h.collection("physical_location")
    def fault_after_revision(event):
        if event[1] == "insert" and event[2]["record_type"] == "revision":
            table.mode = mode
    table.hook = fault_after_revision
    if mode == "cancel":
        with pytest.raises(asyncio.CancelledError): run(h.stage(operation, attempt))
    else:
        held(h.stage(operation, attempt))
    expected_head, expected_revision = modules.source._documents(operation.scope, operation.frozen)
    assert expected_revision["_id"] in table.rows
    assert h.db.receipts.rows[operation.scope["receipt_key"]["_id"]]["state"] == "pending"
    count = len(source_writes(h))
    held(h.stage(operation, attempt))
    assert len(source_writes(h)) == count
    assert not modules.source._EVIDENCE
    assert all(event[1] in {"find", "update", "insert"} for event in table.calls)
    # Staged fake rows deliberately remain: no native rollback assertion.
    if mode in {"timeout", "cancel", "duplicate"} and not update:
        assert expected_head["_id"] not in table.rows


@pytest.mark.parametrize("case", ["later", "missing_original", "missing_current", "wrong_head", "scope", "digest",
                                  "oversize", "predecessor_missing", "predecessor_corrupt", "missing_plan"],
    ids=["later-head-original-proof", "missing-original-history", "missing-current-history", "wrong-current-identity",
         "corrupt-original-scope", "corrupt-plan-digest", "oversize-history", "missing-predecessor",
         "corrupt-predecessor", "missing-shared-plan"])
def test_s16_current_reader_requires_original_immutable_proof(modules, case):
    h = Harness(modules)
    source = h.bootstrap()
    original = source.physical_op
    update = h.changed(source, "physical_location", {"label": "Changed"})
    run(h.stage(update))
    table = h.collection("physical_location")
    original_id = source.physical["history_id"]
    current = table.rows[source.physical["entity_id"]]
    operation = update if case.startswith("predecessor") else original
    if case == "missing_original": del table.rows[original_id]
    elif case == "missing_current": del table.rows[current["history_id"]]
    elif case == "wrong_head": current["_id"] = source.team["entity_id"]
    elif case == "scope": table.rows[original_id]["operation"]["fingerprint"] = "e" * 64
    elif case == "digest": table.rows[original_id]["plan_digest"] = "c" * 64
    elif case == "oversize": table.rows[original_id]["after"]["data"]["label"] = "x" * 300000
    elif case == "predecessor_missing": del table.rows[original_id]
    elif case == "predecessor_corrupt": table.rows[original_id]["proof"]["source_version"] = "corrupt"
    attempt = h.attempt(operation, "source_proof_read", actor="Pat")
    if case == "missing_plan":
        row = h.db.receipts.rows[operation.scope["receipt_key"]["_id"]]
        # Delete the exact real frozen fields; retain original receipt identity.
        for key in list(row):
            if key.startswith("operation_plan"): del row[key]
    writes = len(source_writes(h))
    if case == "later":
        proof = run(h.read(operation, attempt))
        assert proof == table.rows[original_id]["proof"]
        assert proof["revision"] == 1 and current["revision"] == 2
        assert proof["source_version"] != current["source_version"]
    else:
        held(h.read(operation, attempt))
    assert len(source_writes(h)) == writes


@pytest.mark.parametrize("case", ["preplan", "wrong_purpose", "photos", "plain_projection", "equipment_duplicate"],
    ids=["preplan-without-claim", "observation-not-guard", "photos-unbound", "projection-not-B1-authority", "duplicate-equipment"])
def test_s17_observation_and_report_contracts_remain_distinct(modules, case):
    h = Harness(modules)
    source = h.bootstrap()
    operation = h.observe_operation(selection(source))
    attempt = h.attempt(operation, "report_observation")
    record = modules.source._ATTEMPTS[attempt]
    assert type(record) is modules.source._ObservationRecord
    assert not hasattr(record, "guard") and not hasattr(record, "plan_digest")
    assert operation.scope["receipt_key"]["_id"] not in h.db.receipts.rows
    if case == "photos":
        held(h.observations(operation, attempt, photos=[{"id": "photo", "source_version": "v1"}]))
    elif case == "equipment_duplicate":
        equipment, _ = h.install_equipment_fixture()
        table = h.db["equipment_items"]
        table.rows["neighbor"] = dict(table.rows["physical-key"], _id="other-physical-key")
        held(h.observations(equipment))
    else:
        observed = run(h.observations(operation, attempt))
        plan = modules.domain.build_report_plan(operation.data, operation.scope, **observed, entered_at=NOW)
        operation.frozen, operation.observed = h.freeze(operation.scope, plan), observed
        document = modules.store.report_document(operation.scope, operation.frozen)
        assert document["report"]["target"] == observed["target"]
        assert document["report"]["responsibility"] == observed["responsibility"]
        assert document["report"]["photo_refs"] == []
        if case == "wrong_purpose":
            held(h.guard(operation, attempt))
        elif case == "plain_projection":
            held(modules.store._stage_report_in_session(h.db, attempt=observed, scope=operation.scope, frozen=operation.frozen))
        else:
            guard = h.attempt(operation, "report_guard")
            evidence = run(h.guard(operation, guard))
            h.require(evidence, operation, guard)
            assert modules.store._BINDINGS == () and not modules.store._ATTEMPTS
            assert not modules.store._STAGE_STARTED
            assert modules.store.COLLECTION not in h.db.tables
            assert all(event[0] != modules.store.COLLECTION for event in h.db.events)
        observed["responsibility"]["team_id"] = "mutated projection"
        assert document["report"]["responsibility"]["team_id"] == source.team["entity_id"]


def test_s18_default_closure_and_import_boundary(modules):
    assert modules.source._BINDINGS == ()
    assert not modules.source._ATTEMPTS and not modules.source._EVIDENCE and not modules.source._STARTED
    reject(modules.source._SourceAttempt)
    reject(modules.source._SourceEvidence)
    assert not any(event["blocked"] for event in modules.import_attempts)
    assert {"facility_report_sources", "editor_commands", "account_memberships", "recovery_care_editors",
            "facility_issues", "facility_issue_store"} <= {event["owner"] for event in modules.import_attempts}
    _assert_import_boundary_controls()


@pytest.mark.parametrize("point", ["binding", "storage"], ids=["policy-safety-sentinel", "storage-safety-sentinel"])
def test_s18_safety_violation_cannot_be_masked_as_hold(modules, point):
    h = Harness(modules)
    operation = h.prepare("physical_create", {"label": "Gate"})
    attempt = h.attempt(operation)
    intentional_trace = []
    def deliberate(*args):
        safety_violation("deliberate non-maskable control", trace=intentional_trace)
    if point == "binding": h.on_check = deliberate
    else: h.db.hook = deliberate
    with pytest.raises(HarnessSafetyViolation, match="deliberate non-maskable"):
        run(h.stage(operation, attempt))
    assert intentional_trace == ["deliberate non-maskable control"]
    assert not source_writes(h)


@pytest.mark.parametrize("case", ["empty_query_operator", "empty_query_shape", "after_mismatch", "expr_shape",
    "type_pair", "type_name", "exists_type", "literal_type", "cursor_limit", "cursor_length",
    "update_operator", "update_payload", "update_field", "insert_missing_id", "insert_shape"],
    ids=["empty-table-unsupported-query", "empty-table-invalid-query", "grammar-after-row-mismatch",
         "invalid-expression", "invalid-type-pair", "unsupported-type-name", "invalid-exists-type",
         "unsupported-literal", "cursor-Boolean-limit", "cursor-wrong-length", "unsupported-update-operator",
         "invalid-update-payload", "unsupported-update-field", "insert-missing-ID", "insert-invalid-shape"])
def test_s18_storage_contract_refusals_bypass_product_hold(modules, case):
    h = Harness(modules)
    table = h.collection("physical_location")
    intentional_trace = []
    table.safety_trace = intentional_trace
    assert table.rows == {}

    @modules.source._held_async
    async def actual_product_wrapper():
        if case == "empty_query_operator": return await table.find_one({"$where": "forbidden"}, session=h.session)
        if case == "empty_query_shape": return await table.find_one([], session=h.session)
        if case == "after_mismatch":
            table.rows["row"] = {"_id": "different"}
            return await table.find_one({"_id": "absent", "later": {"$gt": 1}}, session=h.session)
        if case == "expr_shape": return await table.find_one({"$expr": []}, session=h.session)
        if case == "type_pair":
            return await table.find_one({"$expr": {"$and": [{"$eq": [{"$type": "$_id"}]}]}}, session=h.session)
        if case == "type_name":
            return await table.find_one({"$expr": {"$and": [{"$eq": [{"$type": "$_id"}, "unknown"]}]}}, session=h.session)
        if case == "exists_type": return await table.find_one({"_id": {"$exists": 1}}, session=h.session)
        if case == "literal_type": return await table.find_one({"_id": object()}, session=h.session)
        if case == "cursor_limit": return table.find({"_id": "absent"}, session=h.session).limit(True)
        if case == "cursor_length": return await table.find({"_id": "absent"}, session=h.session).limit(2).to_list(length=3)
        if case == "update_operator": return await table.update_one({"_id": "absent"}, {"$inc": {"slot": 1}}, session=h.session)
        if case == "update_payload": return await table.update_one({"_id": "absent"}, {"$set": []}, session=h.session)
        if case == "update_field": return await table.update_one({"_id": "absent"}, {"$set": {"bad.field": 1}}, session=h.session)
        if case == "insert_missing_id": return await table.insert_one({"record_type": "head"}, session=h.session)
        return await table.insert_one([], session=h.session)

    with pytest.raises(HarnessSafetyViolation, match="Unexpected fake-storage contract"):
        run(actual_product_wrapper())
    assert len(intentional_trace) == 1
    assert table.calls == [] and h.db.events == []


def test_s18_malformed_stored_rows_are_mismatches_not_harness_faults(modules):
    h = Harness(modules)
    table = h.collection("physical_location")
    table.rows.update(nondict=None, absent={"_id": "row"}, null={"_id": "row", "revision": None},
                      boolean={"_id": "row", "revision": True}, array={"_id": "row", "revision": [1]})
    query = {"_id": "row", "$expr": {"$and": [{"$eq": [{"$type": "$revision"}, "long"]}]}}
    assert run(table.find_one(query, session=h.session)) is None
    assert table.safety_trace is None
