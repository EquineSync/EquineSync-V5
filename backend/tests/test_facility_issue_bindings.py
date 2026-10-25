"""FAC-B2 synthetic same-attempt composition checks; no native/E2E acceptance.

Loads the actual shared, Identity-consumer, S1 and B1 sources under private
module names with an exact direct-import allowlist. Fake collections and
explicitly synthetic bindings exercise the real consumers; nothing here
qualifies a production driver, index, participant or permission mapping.
"""
import ast
import asyncio
import builtins
import copy
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
import importlib.util
from pathlib import Path
import sys
import types
import uuid

import pytest
from bson.int64 import Int64
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

BASE = Path(__file__).parents[1]
NOW = "2026-10-25T08:00:00+00:00"
LATER = "2026-10-25T09:00:00+00:00"


class HarnessSafetyViolation(BaseException):
    """Unexpected harness effects bypass product Exception-to-held handling."""


_SAFETY_FAILURES = []


def safety_violation(message):
    _SAFETY_FAILURES.append(message)
    raise HarnessSafetyViolation(message)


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
    "facility_report_sources": {
        ("copy", (), 0), ("dataclasses", ("dataclass",), 0), ("functools", ("wraps",), 0),
        ("weakref", ("WeakKeyDictionary", "WeakSet"), 0), ("bson.int64", ("Int64",), 0),
        ("fastapi", ("HTTPException",), 0)},
    "facility_issue_bindings": {
        ("copy", (), 0), ("dataclasses", ("dataclass",), 0),
        ("weakref", ("WeakKeyDictionary", "WeakSet"), 0), ("fastapi", ("HTTPException",), 0)},
}
_PRINCIPAL = ("core.recovery_care_editors", ("require_principal_evaluation",), 0)
SPECIAL = {
    "editor_commands": {("core.tenancy", ("resolve_barn_id",), 0)},
    "facility_issues": {("core", ("editor_commands",), 0)},
    "account_memberships": {("core.tenancy", ("PRIMARY_BARN_ID", "resolve_barn_id"), 0)},
    "recovery_care_editors": {
        ("core", ("community_help",), 0), ("core.horse_scope", ("horse_read_filter",), 0),
        ("core.permissions", ("require",), 0), ("core.tenancy", ("resolve_barn_id", "barn_filter"), 0),
        ("core.recovery_access_editors", ("FORMS",), 0),
        ("core.recovery_transition_editors", ("FORMS",), 0), ("core", ("account_memberships",), 0)},
    "facility_issue_store": {("core", ("editor_commands",), 0), ("core", ("facility_issues",), 0), _PRINCIPAL},
    "facility_report_sources": {("core", ("editor_commands",), 0), ("core", ("facility_issues",), 0), _PRINCIPAL},
    "facility_issue_bindings": {
        ("core", ("editor_commands",), 0), ("core", ("facility_issues",), 0),
        ("core", ("facility_issue_store",), 0), ("core", ("facility_report_sources",), 0), _PRINCIPAL},
}
FORBIDDEN_IMPORTS = ("server", "core.auth", "core.database", "motor", "core.task_engine", "routes")


def forbidden_stub(*args, **kwargs):
    safety_violation("Unrelated application dependency called")


@contextmanager
def private_sources():
    loaded, names, attempts = {}, [], []
    start = len(_SAFETY_FAILURES)
    stubs = {
        "core.tenancy": types.SimpleNamespace(PRIMARY_BARN_ID="unused-primary",
            resolve_barn_id=lambda user: user.get("barn_id"), barn_filter=forbidden_stub),
        "core.horse_scope": types.SimpleNamespace(horse_read_filter=forbidden_stub),
        "core.permissions": types.SimpleNamespace(require=forbidden_stub),
        "core.recovery_access_editors": types.SimpleNamespace(FORMS={}),
        "core.recovery_transition_editors": types.SimpleNamespace(FORMS={}),
    }
    try:
        for stem in DIRECT_IMPORTS:
            name = "_fac_b2_" + stem + "_" + uuid.uuid4().hex
            spec = importlib.util.spec_from_file_location(name, BASE / "core" / (stem + ".py"))
            module = importlib.util.module_from_spec(spec)

            def local_import(name, globals=None, locals=None, fromlist=(), level=0, owner=stem):
                key = (name, tuple(fromlist or ()), level)
                attempts.append((owner, key))
                if any(name == denied or name.startswith(denied + ".") for denied in FORBIDDEN_IMPORTS):
                    safety_violation("Forbidden Facilities import: " + repr(key))
                if key in SPECIAL[owner]:
                    if name in stubs:
                        return stubs[name]
                    if name == "core.recovery_care_editors":
                        return loaded["recovery_care_editors"]
                    item = fromlist[0]
                    return types.SimpleNamespace(**{item: types.SimpleNamespace() if item == "community_help"
                                                   else loaded[item]})
                if key not in DIRECT_IMPORTS[owner]:
                    safety_violation("Unadmitted direct FAC-B2 import: " + repr((owner, key)))
                return builtins.__import__(name, globals, locals, fromlist, level)

            module.__builtins__ = dict(vars(builtins), __import__=local_import)
            if name in sys.modules:
                safety_violation("Private module collision")
            sys.modules[name] = module
            names.append(name)
            spec.loader.exec_module(module)
            loaded[stem] = module
        yield types.SimpleNamespace(shared=loaded["editor_commands"], domain=loaded["facility_issues"],
            memberships=loaded["account_memberships"], principal=loaded["recovery_care_editors"],
            store=loaded["facility_issue_store"], source=loaded["facility_report_sources"],
            bindings=loaded["facility_issue_bindings"], import_attempts=attempts)
    finally:
        for name in names:
            sys.modules.pop(name, None)
        assert len(_SAFETY_FAILURES) == start, _SAFETY_FAILURES[start:]


@pytest.fixture
def modules():
    with private_sources() as values:
        yield values


@pytest.fixture(autouse=True)
def refusal_integrity():
    start = len(_SAFETY_FAILURES)
    yield
    assert len(_SAFETY_FAILURES) == start, _SAFETY_FAILURES[start:]


def run(coroutine):
    return asyncio.run(coroutine)


def held(coroutine):
    with pytest.raises(HTTPException) as caught:
        run(coroutine)
    assert caught.value.status_code in {403, 409, 503}
    assert not isinstance(caught.value.detail, dict) or (
        caught.value.detail.get("state") != "not_applied" and "result" not in caught.value.detail)
    return caught.value


SOURCE_COLLECTIONS = {"facility_physical_locations": "physical_location",
                      "facility_maintenance_teams": "maintenance_team",
                      "facility_maintenance_responsibilities": "maintenance_responsibility"}


class Rows:
    """Bounded fake storage: no native isolation, index or rollback claim."""
    def __init__(self, db, name):
        self.db, self.name, self.rows, self.mode = db, name, {}, "ack"

    def __getattr__(self, name):
        safety_violation("Unexpected collection operation: " + self.name + "." + name)

    def matches(self, row, query):
        for field, expected in query.items():
            if field == "$expr":
                kinds = {"string": str, "object": dict, "long": Int64, "int": int, "bool": bool}
                for clause in expected["$and"]:
                    expression, kind = clause["$eq"]
                    if type(row.get(expression["$type"][1:])) is not kinds[kind]:
                        return False
            elif isinstance(expected, dict) and set(expected) == {"$exists"}:
                if (field in row) != expected["$exists"]:
                    return False
            elif isinstance(expected, dict) and set(expected) == {"$eq"}:
                if row.get(field) != expected["$eq"]:
                    return False
            elif row.get(field) != expected:
                return False
        return True

    def event(self, operation, payload, session):
        event = (self.name, operation, copy.deepcopy(payload), session)
        self.db.events.append(event)
        return event

    async def find_one(self, query, session=None):
        event = self.event("find", query, session)
        result = next((copy.deepcopy(row) for row in self.rows.values() if self.matches(row, query)), None)
        self.db.after(event)
        return result

    def find(self, query, session=None):
        collection = self

        class Cursor:
            def limit(self, count):
                assert count == 2
                return self

            async def to_list(self, *, length):
                event = collection.event("find_many", query, session)
                rows = [copy.deepcopy(row) for row in collection.rows.values() if collection.matches(row, query)]
                collection.db.after(event)
                return rows[:length]
        return Cursor()

    async def update_one(self, query, update, session=None):
        if type(update) is not dict or set(update) != {"$set"}:
            safety_violation("Update must contain only $set")
        event = self.event("update", {"query": query, "update": update}, session)
        found = next((row for row in self.rows.values() if self.matches(row, query)), None)
        stale = self.mode == "stale"
        if found is not None and not stale:
            found.update(copy.deepcopy(update["$set"]))
        matched = int(found is not None and not stale)
        self.db.after(event)
        return types.SimpleNamespace(acknowledged=True, matched_count=matched, modified_count=matched)

    async def insert_one(self, document, session=None):
        if self.name not in SOURCE_COLLECTIONS and self.name != "facility_issues":
            safety_violation("Unexpected insert into " + self.name)
        event = self.event("insert", document, session)
        if self.mode == "timeout":
            raise TimeoutError("synthetic lost acknowledgement")
        if self.mode == "cancel":
            raise asyncio.CancelledError()
        if self.name == "facility_issues":
            keys = [("_id",), ("operation_id",)]
        else:
            keys = [("_id",), ("barn_id", "record_type", "entity_id", "slot"), ("record_type", "operation_id")]
        if self.mode == "duplicate" or any(all(row.get(key) == document.get(key) for key in fields)
                                           for row in self.rows.values() for fields in keys):
            raise DuplicateKeyError("synthetic unique catalog conflict")
        self.rows[document["_id"]] = copy.deepcopy(document)
        self.db.after(event)
        return types.SimpleNamespace(acknowledged=self.mode != "unacknowledged",
                                     inserted_id="wrong" if self.mode == "wrong_id" else document["_id"])


class Client:
    def __getattr__(self, name):
        safety_violation("Unexpected native client operation: " + name)


class Database:
    def __init__(self):
        self.client, self.events, self.hook = Client(), [], None
        self.tables = {name: Rows(self, name) for name in (
            "registered_editor_command_receipts", *SOURCE_COLLECTIONS, "equipment_items", "facility_issues")}
        self.receipts, self.issues = self.tables["registered_editor_command_receipts"], self.tables["facility_issues"]

    def __getitem__(self, name):
        if name not in self.tables:
            safety_violation("Cross-domain collection access: " + name)
        return self.tables[name]

    def __getattr__(self, name):
        safety_violation("Unexpected database attribute: " + name)

    def after(self, event):
        if self.hook:
            self.hook(event)


class Session:
    def __init__(self, client):
        self.client, self.in_transaction, self.has_ended = client, True, False
        self._server_session = types.SimpleNamespace(transaction_id=1)


class Harness:
    """Synthetic fixture registration only; actual shared/Identity consumers."""
    def __init__(self, m):
        self.m, self.db, self.sequence = m, Database(), 0
        self.session = Session(self.db.client)
        self.view = types.SimpleNamespace(_db=self.db, _session=self.session)
        self.allowed = self.read_allowed = True
        self.fresh, self.on_check, self.owner_calls = set(), None, []
        m.shared._DOMAIN_GUARD_BINDINGS = (m.shared._DomainGuardBinding(db=self.db,
            session_type=Session, attempt_id=lambda db, session, view: self.token(),
            contracts={key: "a" * 64 for key in m.shared._DOMAIN_GUARD_CONTRACTS}),)
        self.source_binding = m.source._Binding(self.db, self.db.client, Session, self.source_check,
                                                {key: "b" * 64 for key in m.source._CONTRACTS})
        m.source._BINDINGS = (self.source_binding,)
        self.wrapper = m.bindings._StoreSourceCheck(self.owner)
        self.store_binding = m.store._Binding(self.db, self.db.client, Session, self.wrapper,
                                              {key: "c" * 64 for key in m.store._CONTRACTS})
        m.store._BINDINGS = (self.store_binding,)
        readiness = m.memberships._PrincipalReadiness(self.db, m.memberships.PRINCIPAL_STORAGE_VERSION,
            "synthetic-identity", "synthetic-index", "synthetic-driver")
        m.memberships._PRINCIPAL_BINDINGS = m.memberships._PrincipalMap(
            {m.memberships.PRINCIPAL_STORAGE_VERSION: readiness})

    def token(self):
        return ("synthetic-native-attempt-" + str(self.session._server_session.transaction_id)).encode()

    def source_check(self, attempt, *, purpose, scope, **parameters):
        if not self.allowed:
            raise HTTPException(403, "Synthetic current source policy denial")
        if purpose in {"source_action", "report_guard"} and attempt not in self.fresh:
            raise self.m.domain.held()
        if self.on_check:
            self.on_check("source", purpose)
        return self.token()

    def owner(self, attempt, *, purpose, scope, frozen):
        self.owner_calls.append(purpose)
        if purpose == "action" and (not self.allowed or attempt not in self.fresh):
            raise HTTPException(403, "Synthetic current report action denial")
        if purpose == "proof_read" and not self.read_allowed:
            raise HTTPException(403, "Synthetic current reader denial")
        if self.on_check:
            self.on_check("store", purpose)
        return self.token()

    # Actual S1 source producers create the synthetic current source heads.
    def scope(self, adapter, action, context, base, data):
        self.sequence += 1
        locator = self.m.shared.domain_receipt_locator(original_scope={"actor_id": "Jo", "barn_id": "barn-a"},
            adapter=adapter, action=action, request_id="b2-test-" + str(self.sequence))
        return {"receipt_key": locator, "context": context, "base_version": base,
                "fingerprint": self.m.shared.version({"context": context, "data": data, "base_version": base})}

    def freeze(self, scope, plan):
        # Native shared producer remains unbound: this Int64 claim is explicitly synthetic.
        self.db.receipts.rows[scope["receipt_key"]["_id"]] = {
            **self.m.shared._operation_scope(**scope), "state": "pending", "_domain_guard_revision": Int64(0)}
        return run(self.m.shared.freeze_operation_plan(self.db, **scope, candidate_plan=plan))

    async def witnesses(self, scope, frozen, actor):
        m = self.m
        guard = None
        if frozen is not None:
            guard = await m.shared.guard_domain_operation(self.db, locator=scope["receipt_key"], expected_scope=scope,
                expected_plan_digest=frozen["digest"], session=self.session, view=self.view)
        context = m.principal.PrincipalContext(actor, "barn-a", "barn-a", "staff", "barn-a", "staff")
        canonical = m.principal.CanonicalPrincipal(context, "physical-" + actor, {}, None, {}, False,
            m.memberships._principal_attempt(self.db, self.session))
        evaluation = object.__new__(m.principal.PrincipalEvaluation)
        m.principal._PRINCIPAL_EVALUATIONS[evaluation] = m.principal._PrincipalEvaluationRecord(
            self.db, self.session, self.view, context, canonical)
        return guard, evaluation

    def source_attempt(self, scope, frozen, purpose, *, actor="Jo", guard=None, principal=None, selection=None,
                       record_type=None, token=None, fresh=True, view=None):
        m = self.m
        if guard is None and principal is None:
            guard, principal = run(self.witnesses(scope, frozen if purpose != "report_observation" else None, actor))
        handle = object.__new__(m.source._SourceAttempt)
        common = dict(binding=self.source_binding, session=self.session, view=view or self.view,
            token=token or self.token(), actor_id=actor, barn_id="barn-a", scope_digest=m.source._json(scope)[1],
            principal_evaluation=principal, qualification=self.source_binding.contracts)
        kind = record_type or m.source._PURPOSE_TYPES[purpose]
        if kind is m.source._ObservationRecord:
            record = kind(**common, selection_digest=m.source._json(selection)[1])
        else:
            record = kind(**common, plan_digest=frozen["digest"], guard=guard)
        m.source._ATTEMPTS[handle] = record
        if fresh:
            self.fresh.add(handle)
        return handle

    def store_attempt(self, scope, frozen, purpose="action", *, actor="Jo", guard=None, principal=None,
                      token=None, barn="barn-a", plan_digest=None, session=None, view=None, fresh=True):
        m = self.m
        if guard is None and principal is None:
            guard, principal = run(self.witnesses(scope, frozen, actor))
        handle = object.__new__(m.store._StoreAttempt)
        m.store._ATTEMPTS[handle] = m.store._AttemptRecord(self.store_binding, session or self.session,
            view or self.view, token or self.token(), purpose, actor, barn, m.shared._bounded_json(scope, 65536)[1],
            plan_digest or frozen["digest"], guard, principal, self.store_binding.contracts)
        if fresh and purpose == "action":
            self.fresh.add(handle)
        return handle

    def change_source(self, action, payload, *, before=None, references=None):
        s = self.m.source
        kind, create = s.ACTIONS[action], action.endswith("_create")
        context = {"adapter": s.ADAPTER, "subject_id": kind, "record_id": "new" if create else before["entity_id"],
                   "source_version": "frs1:create" if create else before["source_version"]}
        scope = self.scope(s.ADAPTER, action, context, "new" if create else before["source_version"], payload)
        plan = s.build_source_change_plan(scope, {"action": action, "payload": payload}, before=before,
            references={} if references is None else references, entered_at=LATER if before else NOW)
        frozen = self.freeze(scope, plan)
        staged = run(s._stage_source_change_in_session(self.db,
            attempt=self.source_attempt(scope, frozen, "source_action"), scope=scope, frozen=frozen))
        return self.head(kind, staged.entity_id)

    def head(self, kind, identifier):
        return copy.deepcopy(self.db[self.m.source.KINDS[kind][0]].rows[identifier])

    def refs(self, physical, team):
        s = self.m.source
        return {"target": s._target(physical, "physical_location", "barn-a", physical["entity_id"]),
                "team": s._target(team, "maintenance_team", "barn-a", team["entity_id"])}

    def bootstrap(self):
        physical = self.change_source("physical_create", {"label": "North gate"})
        team = self.change_source("team_create", {"label": "Maintenance"})
        mapping = self.change_source("responsibility_create", {"target_kind": "physical_location",
            "target_id": physical["entity_id"], "team_id": team["entity_id"]}, references=self.refs(physical, team))
        self.sources = types.SimpleNamespace(physical=physical, team=team, mapping=mapping)
        return self.sources

    def report(self, *, photos=False):
        source = self.sources
        selection = {"kind": "physical_location", "id": source.physical["entity_id"],
                     "source_version": source.physical["source_version"]}
        data = {"target_kind": selection["kind"], "target_id": selection["id"],
                "target_version": selection["source_version"], "description": "Broken latch",
                "observed_at": None, "photo_refs": []}
        if photos:
            data["photo_refs"] = [{"id": "private-photo", "source_version": "photo-v1"}]
        context = {"adapter": self.m.domain.ADAPTER, "subject_id": selection["id"],
                   "record_id": "new", "source_version": selection["source_version"]}
        scope = self.scope(self.m.domain.ADAPTER, self.m.domain.ACTION, context, "review-v1", data)
        observed = run(self.m.source._read_report_observations_in_session(self.db,
            attempt=self.source_attempt(scope, None, "report_observation", selection=selection),
            scope=scope, selection=selection, photo_refs=[]))
        attachments = [{**ref, "barn_id": "barn-a", "target_kind": selection["kind"], "target_id": selection["id"],
                        "state": "available"} for ref in data["photo_refs"]]
        plan = self.m.domain.build_report_plan(data, scope, target=observed["target"],
            responsibility=observed["responsibility"], attachments=attachments, entered_at=NOW)
        self.op = types.SimpleNamespace(scope=scope, frozen=self.freeze(scope, plan), observed=observed)
        return self.op

    def pair(self, op=None, **store_overrides):
        op = op or self.op
        guard, principal = run(self.witnesses(op.scope, op.frozen, "Jo"))
        source = self.source_attempt(op.scope, op.frozen, "report_guard", guard=guard, principal=principal)
        store = self.store_attempt(op.scope, op.frozen, guard=guard, principal=principal, **store_overrides)
        return source, store

    def stage(self, source=None, store=None, op=None):
        op = op or self.op
        if source is None:
            source, store = self.pair(op)
        return self.m.bindings._stage_report_with_sources_in_session(self.db, source_attempt=source,
            store_attempt=store, scope=op.scope, frozen=op.frozen)

    def adapter(self, fail=None):
        @asynccontextmanager
        async def reader(db, user, locator):
            assert db is self.db and locator == self.op.scope["receipt_key"]
            guard, principal = await self.witnesses(self.op.scope, self.op.frozen, user["id"])
            handle = self.store_attempt(self.op.scope, self.op.frozen, "proof_read", actor=user["id"],
                                        guard=guard, principal=principal)

            async def authorize(_locator):
                if fail == "revoked":
                    self.read_allowed = False
                self.m.store._require_attempt(db, handle, "proof_read", self.op.scope, self.op.frozen)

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

    def read(self, fail=None):
        return self.adapter(fail).receipt_handler(self.db, {"id": "Pat", "barn_id": "barn-a"},
                                                  self.op.scope["receipt_key"])

    def writes(self, since=0):
        return [(event[0], event[1]) for event in self.db.events[since:]
                if event[0] != "registered_editor_command_receipts" and event[1] in {"insert", "update"}]

    def mark(self):
        return len(self.db.events)


def ready(modules, *, photos=False):
    h = Harness(modules)
    h.bootstrap()
    h.report(photos=photos)
    return h


def issue_inserts(h, since=0):
    return [write for write in h.writes(since) if write == ("facility_issues", "insert")]


# B2-01 default closure ---------------------------------------------------

def test_b2_01_default_registries_empty_and_unpaired_bridge_closed(modules):
    m = modules
    assert m.store._BINDINGS == () and m.source._BINDINGS == () and m.shared._DOMAIN_GUARD_BINDINGS == ()
    assert len(m.bindings._LINKS) == 0 and len(m.bindings._CONSUMED) == 0
    assert len(m.memberships._PRINCIPAL_BINDINGS) == 0
    db = Database()
    for source, store in ((None, None), (object(), object())):
        with pytest.raises(HTTPException):
            run(m.bindings._stage_report_with_sources_in_session(db, source_attempt=source, store_attempt=store,
                scope={}, frozen={}))
    assert db.events == []


@pytest.mark.parametrize("probe", ["not_callable", "nested", "setattr", "copy", "deepcopy", "pickle"])
def test_b2_01_store_source_check_is_immutable(modules, probe):
    check = modules.bindings._StoreSourceCheck(lambda *args, **kwargs: b"token")
    if probe == "not_callable":
        with pytest.raises(ValueError):
            modules.bindings._StoreSourceCheck("not-a-checker")
    elif probe == "nested":
        with pytest.raises(ValueError):
            modules.bindings._StoreSourceCheck(check)
    elif probe == "setattr":
        with pytest.raises(AttributeError):
            check._owner = lambda *args, **kwargs: b"other"
    elif probe == "copy":
        with pytest.raises(TypeError):
            copy.copy(check)
    elif probe == "deepcopy":
        with pytest.raises(TypeError):
            copy.deepcopy(check)
    else:
        import pickle
        with pytest.raises(TypeError):
            pickle.dumps(check)


# B2-02 one qualified composition -------------------------------------------

def test_b2_02_qualified_pair_fences_three_heads_then_one_insert(modules):
    h = ready(modules)
    start = h.mark()
    receipt = copy.deepcopy(h.db.receipts.rows[h.op.scope["receipt_key"]["_id"]])
    staged = run(h.stage())
    assert type(staged) is modules.store._StagedIssue
    assert h.writes(start) == [("facility_maintenance_responsibilities", "update"),
                               ("facility_maintenance_teams", "update"),
                               ("facility_physical_locations", "update"), ("facility_issues", "insert")]
    assert all(event[3] is h.session for event in h.db.events[start:])
    expected = modules.store.report_document(h.op.scope, h.op.frozen)
    assert h.db.issues.rows == {expected["_id"]: expected}
    assert (staged.operation_id, staged.issue_id, staged.proof_id) == (
        expected["operation_id"], expected["_id"], expected["report_effect"]["proof_id"])
    # Staging is not completion: the original claim stays pending and unchanged.
    after = h.db.receipts.rows[h.op.scope["receipt_key"]["_id"]]
    assert after["state"] == "pending" and after == {**receipt, "_domain_guard_revision": after["_domain_guard_revision"]}
    assert len(modules.bindings._LINKS) == 0
    assert h.owner_calls.count("action") >= 4  # preflight plus every B1 action check


def test_b2_02_every_b1_action_check_consumes_live_source_evidence(modules):
    h = ready(modules)
    consumed = []
    original = modules.source._require_report_source_evidence

    def observed(evidence, **kwargs):
        consumed.append(evidence)
        return original(evidence, **kwargs)
    modules.source._require_report_source_evidence = observed
    try:
        run(h.stage())
    finally:
        modules.source._require_report_source_evidence = original
    store_action_checks = h.owner_calls.count("action") - 1  # less the preflight
    assert len(consumed) == store_action_checks + 1  # plus the bridge's final check
    assert len({id(evidence) for evidence in consumed}) == 1


# B2-03 exact pair -----------------------------------------------------------

PAIR_MISMATCHES = ["source_observation_upcast", "source_action_upcast", "source_proof_upcast",
                   "store_proof_read", "store_actor", "store_barn", "store_session", "store_view", "store_token",
                   "store_guard", "store_principal", "store_plan", "other_scope"]


@pytest.mark.parametrize("mismatch", PAIR_MISMATCHES)
def test_b2_03_pair_mismatch_rejected_before_effects(modules, mismatch):
    h = ready(modules)
    op, m = h.op, modules
    guard, principal = run(h.witnesses(op.scope, op.frozen, "Jo"))
    source_kwargs, store_kwargs = {}, {}
    if mismatch == "source_observation_upcast":
        source_kwargs = dict(record_type=m.source._ObservationRecord, selection={"kind": "physical_location",
            "id": h.sources.physical["entity_id"], "source_version": h.sources.physical["source_version"]})
    elif mismatch == "source_action_upcast":
        source_kwargs = dict(record_type=m.source._SourceActionRecord)
    elif mismatch == "source_proof_upcast":
        source_kwargs = dict(record_type=m.source._SourceProofRecord)
    elif mismatch == "store_proof_read":
        store_kwargs = dict(purpose="proof_read")
    elif mismatch == "store_actor":
        store_kwargs = dict(actor="Pat")
    elif mismatch == "store_barn":
        store_kwargs = dict(barn="barn-b")
    elif mismatch == "store_session":
        other = Session(h.db.client)
        store_kwargs = dict(session=other, view=types.SimpleNamespace(_db=h.db, _session=other))
    elif mismatch == "store_view":
        store_kwargs = dict(view=types.SimpleNamespace(_db=h.db, _session=h.session))
    elif mismatch == "store_token":
        store_kwargs = dict(token=b"another-native-attempt")
    elif mismatch == "store_guard":
        store_kwargs = dict(guard=run(h.witnesses(op.scope, op.frozen, "Jo"))[0])
    elif mismatch == "store_principal":
        store_kwargs = dict(principal=run(h.witnesses(op.scope, None, "Jo"))[1])
    elif mismatch == "store_plan":
        store_kwargs = dict(plan_digest="f" * 64)
    source = h.source_attempt(op.scope, op.frozen, "report_guard", guard=guard, principal=principal, **source_kwargs)
    store_kwargs.setdefault("guard", guard)
    store_kwargs.setdefault("principal", principal)
    purpose = store_kwargs.pop("purpose", "action")
    store = h.store_attempt(op.scope, op.frozen, purpose, **store_kwargs)
    start = h.mark()
    if mismatch == "other_scope":
        other = copy.deepcopy(op.scope)
        other["fingerprint"] = "0" * 64
        held(m.bindings._stage_report_with_sources_in_session(h.db, source_attempt=source, store_attempt=store,
             scope=other, frozen=op.frozen))
    else:
        held(h.stage(source, store))
    assert h.writes(start) == [] and h.db.issues.rows == {}


# B2-04 no unwrapped checker or manufactured evidence -----------------------

@pytest.mark.parametrize("case", ["unwrapped_checker", "direct_b1_stage", "forged_evidence_link", "hash_only_evidence"])
def test_b2_04_b1_cannot_stage_without_real_source_link(modules, case):
    h = ready(modules)
    m = modules
    if case == "unwrapped_checker":
        h.store_binding = m.store._Binding(h.db, h.db.client, Session, h.owner,
                                           {key: "c" * 64 for key in m.store._CONTRACTS})
        m.store._BINDINGS = (h.store_binding,)
        source, store = h.pair()
        start = h.mark()
        assert held(h.stage(source, store)).status_code == 503
        assert h.writes(start) == []  # refused before any source fence
    else:
        source, store = h.pair()
        start = h.mark()
        if case == "direct_b1_stage":
            call = m.store._stage_report_in_session(h.db, attempt=store, scope=h.op.scope, frozen=h.op.frozen)
        else:
            pair = m.bindings._pair(h.db, source, store, h.op.scope, h.op.frozen)
            evidence = object.__new__(m.source._SourceEvidence) if case == "forged_evidence_link" else "a" * 64
            observations = {"target": h.op.frozen["plan"]["target"],
                            "responsibility": h.op.frozen["plan"]["responsibility"], "attachments": []}
            record = pair.store_record
            m.bindings._LINKS[store] = m.bindings._Link(pair, pair.check, h.db, source, record.session, record.view,
                record.scope_digest, record.plan_digest, observations, m.source._json(observations)[1], evidence)
            call = m.store._stage_report_in_session(h.db, attempt=store, scope=h.op.scope, frozen=h.op.frozen)
        held(call)
    assert issue_inserts(h, start) == [] and h.db.issues.rows == {}


# B2-05 drift at every await / callback --------------------------------------

DRIFTS = ["source_record_in_owner_callback", "store_record_in_owner_callback",
          "source_record_during_b1_claim_read", "store_record_during_b1_plan_read",
          "source_record_after_insert", "token_during_fence", "store_qualification_during_b1",
          "source_qualification_during_b1"]


@pytest.mark.parametrize("drift", DRIFTS)
def test_b2_05_record_token_or_qualification_drift_fails(modules, drift):
    h = ready(modules)
    m = modules
    source, store = h.pair()
    linked = lambda: len(m.bindings._LINKS) == 1
    state = {"done": False, "finds": 0}

    def once(action):
        if not state["done"]:
            state["done"] = True
            action()
    replace_source = lambda: m.source._ATTEMPTS.__setitem__(source, replace(m.source._ATTEMPTS[source]))
    replace_store = lambda: m.store._ATTEMPTS.__setitem__(store, replace(m.store._ATTEMPTS[store]))

    if drift == "source_record_in_owner_callback":
        h.on_check = lambda who, purpose: once(replace_source) if who == "store" and linked() else None
    elif drift == "store_record_in_owner_callback":
        h.on_check = lambda who, purpose: once(replace_store) if who == "store" and linked() else None
    elif drift in {"source_record_during_b1_claim_read", "store_record_during_b1_plan_read"}:
        def hook(event):
            if event[0] == "registered_editor_command_receipts" and event[1] == "find" and linked():
                state["finds"] += 1
                if drift == "source_record_during_b1_claim_read" and state["finds"] == 1:
                    once(replace_source)
                if drift == "store_record_during_b1_plan_read" and state["finds"] == 2:
                    once(replace_store)
        h.db.hook = hook
    elif drift == "source_record_after_insert":
        h.db.hook = lambda event: once(replace_source) if event[:2] == ("facility_issues", "insert") else None
    elif drift == "token_during_fence":
        def bump(event):
            if event[0] in SOURCE_COLLECTIONS and event[1] == "update":
                h.session._server_session.transaction_id = 2
        h.db.hook = bump
    else:
        def requalify():
            if drift == "store_qualification_during_b1":
                m.store._BINDINGS = (replace(h.store_binding, contracts={key: "c" * 64 for key in m.store._CONTRACTS}),)
            else:
                m.source._BINDINGS = (replace(h.source_binding, contracts={key: "b" * 64 for key in m.source._CONTRACTS}),)
        h.db.hook = lambda event: once(requalify) if event[0] == "registered_editor_command_receipts" and linked() else None
    start = h.mark()
    held(h.stage(source, store))
    assert len(issue_inserts(h, start)) == int(drift == "source_record_after_insert")
    assert len(m.bindings._LINKS) == 0


# B2-06 current action authority ---------------------------------------------

@pytest.mark.parametrize("case", ["revoked_before", "revoked_during_fence", "revoked_during_b1",
                                  "principal_unbound", "not_freshly_admitted", "guard_binding_removed"])
def test_b2_06_current_action_authority_required_throughout(modules, case):
    h = ready(modules)
    m = modules
    source, store = h.pair()
    if case == "revoked_before":
        h.allowed = False
    elif case == "revoked_during_fence":
        h.db.hook = lambda event: setattr(h, "allowed", False) if event[0] in SOURCE_COLLECTIONS and event[1] == "update" else None
    elif case == "revoked_during_b1":
        h.db.hook = lambda event: setattr(h, "allowed", False) if (
            event[0] == "registered_editor_command_receipts" and len(m.bindings._LINKS) == 1) else None
    elif case == "principal_unbound":
        m.memberships._PRINCIPAL_BINDINGS = m.memberships._PrincipalMap({})
    elif case == "not_freshly_admitted":
        h.fresh.clear()
    else:
        m.shared._DOMAIN_GUARD_BINDINGS = ()
    start = h.mark()
    held(h.stage(source, store))
    assert issue_inserts(h, start) == [] and h.db.issues.rows == {}
    if case in {"revoked_before", "principal_unbound", "not_freshly_admitted", "guard_binding_removed"}:
        assert h.writes(start) == []


# B2-07 source fences --------------------------------------------------------

SOURCE_FAULTS = ["physical_archived", "team_archived", "mapping_archived", "mapping_reassigned",
                 "physical_missing", "guard_counter_mistyped", "typed_cas_stale"]


@pytest.mark.parametrize("fault", SOURCE_FAULTS)
def test_b2_07_stale_or_invalid_sources_hold_before_issue(modules, fault):
    h = ready(modules)
    s = h.sources
    physical_rows = h.db["facility_physical_locations"].rows
    if fault == "physical_archived":
        h.change_source("physical_update", {"archived": True}, before=h.head("physical_location", s.physical["entity_id"]))
    elif fault == "team_archived":
        h.change_source("team_update", {"archived": True}, before=h.head("maintenance_team", s.team["entity_id"]))
    elif fault in {"mapping_archived", "mapping_reassigned"}:
        mapping = h.head("maintenance_responsibility", s.mapping["entity_id"])
        if fault == "mapping_archived":
            payload, team = {"archived": True}, h.head("maintenance_team", s.team["entity_id"])
        else:
            team = h.change_source("team_create", {"label": "Second crew"})
            payload = {"team_id": team["entity_id"]}
        h.change_source("responsibility_update", payload, before=mapping,
            references=h.refs(h.head("physical_location", s.physical["entity_id"]), team))
    elif fault == "physical_missing":
        del physical_rows[s.physical["entity_id"]]
    elif fault == "guard_counter_mistyped":
        physical_rows[s.physical["entity_id"]]["_source_guard_revision"] = 0
    else:
        h.db["facility_maintenance_teams"].mode = "stale"
    source, store = h.pair()
    start = h.mark()
    held(h.stage(source, store))
    assert issue_inserts(h, start) == [] and h.db.issues.rows == {}
    assert len(modules.bindings._LINKS) == 0


# B2-08 uncertain B1 outcomes --------------------------------------------------

@pytest.mark.parametrize("mode", ["duplicate", "unacknowledged", "timeout", "wrong_id", "cancel"])
def test_b2_08_uncertain_insert_retains_original_and_forbids_replay(modules, mode):
    h = ready(modules)
    source, store = h.pair()
    h.db.issues.mode = mode
    receipt_id = h.op.scope["receipt_key"]["_id"]
    if mode == "cancel":
        with pytest.raises(asyncio.CancelledError):
            run(h.stage(source, store))
    else:
        held(h.stage(source, store))
    assert len(modules.bindings._LINKS) == 0
    assert h.db.receipts.rows[receipt_id]["state"] == "pending"
    h.db.issues.mode = "ack"
    start = h.mark()
    held(h.stage(source, store))  # same handles: never a replay
    assert h.writes(start) == []


# B2-09 genuine new callback attempt -----------------------------------------

@pytest.mark.parametrize("case", ["new_handles_after_uncertain", "new_handles_reevaluate_authority",
                                  "duplicate_after_success", "same_handles_after_preflight_refusal"])
def test_b2_09_only_new_owner_qualified_handles_retry(modules, case):
    h = ready(modules)
    if case == "same_handles_after_preflight_refusal":
        source, store = h.pair()
        h.allowed = False
        held(h.stage(source, store))
        h.allowed = True  # authority restored, but these handles were consumed
        start = h.mark()
        held(h.stage(source, store))
        assert h.writes(start) == [] and h.db.issues.rows == {}
        return
    if case == "duplicate_after_success":
        run(h.stage())
        snapshot = copy.deepcopy(h.db.issues.rows)
        h.session._server_session.transaction_id = 2
        held(h.stage())
        assert h.db.issues.rows == snapshot
        return
    first_source, first_store = h.pair()
    h.db.issues.mode = "timeout"
    held(h.stage(first_source, first_store))
    h.db.issues.mode = "ack"
    h.session._server_session.transaction_id = 2  # the owning driver's genuinely new callback
    if case == "new_handles_reevaluate_authority":
        h.allowed = False
        held(h.stage())
        assert h.db.issues.rows == {}
    else:
        staged = run(h.stage())
        assert list(h.db.issues.rows) == [staged.issue_id]
        held(h.stage(first_source, first_store))


# B2-10 historical proof reads ---------------------------------------------

LATER_CHANGES = ["physical_archived", "team_archived", "mapping_archived", "mapping_reassigned", "lifecycle_changed"]


@pytest.mark.parametrize("change", LATER_CHANGES)
def test_b2_10_current_reader_gets_original_proof_after_source_changes(modules, change):
    h = ready(modules)
    staged = run(h.stage())
    s = h.sources
    if change == "physical_archived":
        h.change_source("physical_update", {"archived": True}, before=h.head("physical_location", s.physical["entity_id"]))
    elif change == "team_archived":
        h.change_source("team_update", {"archived": True}, before=h.head("maintenance_team", s.team["entity_id"]))
    elif change in {"mapping_archived", "mapping_reassigned"}:
        mapping = h.head("maintenance_responsibility", s.mapping["entity_id"])
        team = h.head("maintenance_team", s.team["entity_id"])
        if change == "mapping_reassigned":
            team = h.change_source("team_create", {"label": "Second crew"})
            payload = {"team_id": team["entity_id"]}
        else:
            payload = {"archived": True}
        h.change_source("responsibility_update", payload, before=mapping,
            references=h.refs(h.head("physical_location", s.physical["entity_id"]), team))
    else:
        h.db.issues.rows[staged.issue_id]["lifecycle"] = {"status": "repair_complete", "version": "later-v2"}
    # No fresh report action and no current source fence are required to read.
    h.fresh.clear()
    calls = len(h.owner_calls)
    envelope = run(h.read())
    assert envelope == {"operation": h.op.scope, "response": {"state": "completed", "result": {
        "issue_id": staged.issue_id, "status": "reported", "version": "faci1:" + h.op.frozen["digest"]}}}
    assert set(h.owner_calls[calls:]) == {"proof_read"}


def test_b2_10_mismatched_original_proof_stays_held(modules):
    h = ready(modules)
    staged = run(h.stage())
    h.db.issues.rows[staged.issue_id]["report_effect"]["plan_digest"] = "f" * 64
    held(h.read())


# B2-11 disclosure gates -----------------------------------------------------

@pytest.mark.parametrize("fail", ["revoked", "finalize", "exit", "proof_missing"])
def test_b2_11_no_disclosure_without_current_read_and_clean_exit(modules, fail):
    h = ready(modules)
    run(h.stage())
    if fail == "proof_missing":
        h.db.issues.rows.clear()
        held(h.read())
    else:
        held(h.read(fail))


# B2-12 closed scope ---------------------------------------------------------

def test_b2_12_equipment_target_stays_closed(modules):
    h = Harness(modules)
    s = modules.source
    team = h.change_source("team_create", {"label": "Equipment team"})
    row = {"_id": "physical-key", "id": "equipment-7", "barn_id": "barn-a", "name": "Gate", "location": "unconfirmed"}
    h.db["equipment_items"].rows["physical-key"] = row
    target = s.project_equipment_target({key: value for key, value in row.items() if key != "_id"},
                                        barn_id="barn-a", target_id=row["id"])
    refs = {"target": target, "team": s._target(team, "maintenance_team", "barn-a", team["entity_id"])}
    payload = {"target_kind": "equipment_item", "target_id": row["id"], "team_id": team["entity_id"]}
    context = {"adapter": s.ADAPTER, "subject_id": "maintenance_responsibility", "record_id": "new",
               "source_version": "frs1:create"}
    mapping_scope = h.scope(s.ADAPTER, "responsibility_create", context, "new", payload)
    mapping_plan = s.build_source_change_plan(mapping_scope, {"action": "responsibility_create", "payload": payload},
                                              before=None, references=refs, entered_at=NOW)
    head, revision = s._documents(mapping_scope, h.freeze(mapping_scope, mapping_plan))
    rows = h.db["facility_maintenance_responsibilities"].rows
    rows[head["_id"]], rows[revision["_id"]] = head, revision
    selection = {key: target[key] for key in ("kind", "id", "source_version")}
    data = {"target_kind": "equipment_item", "target_id": row["id"], "target_version": target["source_version"],
            "description": "Broken latch", "observed_at": None, "photo_refs": []}
    report_context = {"adapter": modules.domain.ADAPTER, "subject_id": row["id"], "record_id": "new",
                      "source_version": target["source_version"]}
    scope = h.scope(modules.domain.ADAPTER, modules.domain.ACTION, report_context, "review-v1", data)
    observed = run(s._read_report_observations_in_session(h.db,
        attempt=h.source_attempt(scope, None, "report_observation", selection=selection),
        scope=scope, selection=selection, photo_refs=[]))
    plan = modules.domain.build_report_plan(data, scope, target=observed["target"],
        responsibility=observed["responsibility"], attachments=[], entered_at=NOW)
    h.op = types.SimpleNamespace(scope=scope, frozen=h.freeze(scope, plan), observed=observed)
    source, store = h.pair()
    start = h.mark()
    error = held(h.stage(source, store))
    assert error.status_code == 503
    assert h.writes(start) == []


def test_b2_12_nonempty_attachments_stay_closed(modules):
    h = ready(modules, photos=True)
    source, store = h.pair()
    start = h.mark()
    held(h.stage(source, store))
    assert h.writes(start) == []


def test_b2_12_no_side_effects_outside_sources_and_issue(modules):
    h = ready(modules)
    start = h.mark()
    run(h.stage())
    touched = {event[0] for event in h.db.events[start:]}
    assert touched <= {"registered_editor_command_receipts", "facility_issues", *SOURCE_COLLECTIONS}
    assert h.db["equipment_items"].rows == {}


# B2-13 loader and non-maskable safety --------------------------------------

def test_b2_13_exact_direct_imports_and_actual_consumers(modules):
    run(ready(modules).stage())  # includes the preflight's deferred principal import
    bindings = {key for owner, key in modules.import_attempts if owner == "facility_issue_bindings"}
    assert bindings == DIRECT_IMPORTS["facility_issue_bindings"] | SPECIAL["facility_issue_bindings"]
    assert modules.bindings.store is modules.store and modules.bindings.sources is modules.source
    assert modules.bindings.commands is modules.shared and modules.bindings.domain is modules.domain
    assert not any(name.startswith(("server", "routes", "core.auth")) for name in sys.modules
                   if name.startswith("_fac_b2_"))


def test_b2_13_unexpected_storage_is_non_maskable(modules):
    h = ready(modules)
    start = len(_SAFETY_FAILURES)
    h.on_check = lambda who, purpose: h.db["tasks"] if who == "store" and modules.bindings._LINKS else None
    with pytest.raises(HarnessSafetyViolation):
        run(h.stage())
    assert _SAFETY_FAILURES[start:] == ["Cross-domain collection access: tasks"]
    del _SAFETY_FAILURES[start:]
    assert h.db.issues.rows == {}


# B2-14 static lease ---------------------------------------------------------

INVENTORY = {
    "test_b2_01_default_registries_empty_and_unpaired_bridge_closed": 1,
    "test_b2_01_store_source_check_is_immutable": 6,
    "test_b2_02_qualified_pair_fences_three_heads_then_one_insert": 1,
    "test_b2_02_every_b1_action_check_consumes_live_source_evidence": 1,
    "test_b2_03_pair_mismatch_rejected_before_effects": len(PAIR_MISMATCHES),
    "test_b2_04_b1_cannot_stage_without_real_source_link": 4,
    "test_b2_05_record_token_or_qualification_drift_fails": len(DRIFTS),
    "test_b2_06_current_action_authority_required_throughout": 6,
    "test_b2_07_stale_or_invalid_sources_hold_before_issue": len(SOURCE_FAULTS),
    "test_b2_08_uncertain_insert_retains_original_and_forbids_replay": 5,
    "test_b2_09_only_new_owner_qualified_handles_retry": 4,
    "test_b2_10_current_reader_gets_original_proof_after_source_changes": len(LATER_CHANGES),
    "test_b2_10_mismatched_original_proof_stays_held": 1,
    "test_b2_11_no_disclosure_without_current_read_and_clean_exit": 4,
    "test_b2_12_equipment_target_stays_closed": 1,
    "test_b2_12_nonempty_attachments_stay_closed": 1,
    "test_b2_12_no_side_effects_outside_sources_and_issue": 1,
    "test_b2_13_exact_direct_imports_and_actual_consumers": 1,
    "test_b2_13_unexpected_storage_is_non_maskable": 1,
    "test_b2_14_dormant_module_surface_and_inventory": 1,
}


def test_b2_14_dormant_module_surface_and_inventory(modules):
    source = (BASE / "core" / "facility_issue_bindings.py").read_text()
    tree = ast.parse(source)
    defined = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    assert defined == {"_StoreSourceCheck", "_Pair", "_Link", "_pair", "_live", "_preflight",
                       "_stage_report_with_sources_in_session"}
    # Dormant: no direct storage, transaction, registration or route surface.
    for word in ("insert_one", "update_one", "find_one", "start_transaction", "commit_transaction",
                 "register_", "APIRouter", "include_router", "_BINDINGS ="):
        assert word not in source
    used = {(node.value.id, node.attr) for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
            and node.value.id in {"store", "sources", "commands"}}
    targets = {"store": modules.store, "sources": modules.source, "commands": modules.shared}
    assert all(hasattr(targets[owner], name) for owner, name in used), sorted(used)
    module = sys.modules[__name__]
    collected = {}
    for name, function in vars(module).items():
        if name.startswith("test_b2_") and callable(function):
            count = 1
            for mark in getattr(function, "pytestmark", []):
                if mark.name == "parametrize":
                    count *= len(mark.args[1])
            collected[name] = count
    assert collected == INVENTORY
    assert sum(INVENTORY.values()) == 72
