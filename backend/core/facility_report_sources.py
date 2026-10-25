"""Dormant Item02 source producers; no route, DDL, native binding or factory.

Pure projections are data only. Private writes stage one original source change
in the caller's transaction. Current observation, action, proof-read and report
guard purposes remain distinct. Shared claims, Identity, tasks, equipment writes
and public receipt finalization retain their existing owners.
"""
import copy
from dataclasses import dataclass
from functools import wraps
from weakref import WeakKeyDictionary, WeakSet

from bson.int64 import Int64
from fastapi import HTTPException
from core import editor_commands as commands
from core import facility_issues as intake

ADAPTER = "facility_report_source"
MAX_COUNTER = 2**63 - 1
MAX_DOCUMENT_BYTES = 256 * 1024
KINDS = {
    "physical_location": ("facility_physical_locations", "fl_", "flr_"),
    "maintenance_team": ("facility_maintenance_teams", "fmt_", "fmtr_"),
    "maintenance_responsibility": ("facility_maintenance_responsibilities", "fmr_", "fmrr_"),
}
ACTIONS = {prefix + suffix: kind for prefix, kind in (
    ("physical_", "physical_location"), ("team_", "maintenance_team"),
    ("responsibility_", "maintenance_responsibility")) for suffix in ("create", "update")}
_SEMANTIC = frozenset({"schema_version", "barn_id", "kind", "entity_id", "revision", "data", "archived",
                       "created_at", "created_by", "updated_at", "updated_by"})
_TARGET = frozenset({"target_kind", "target_id"})
_HEAD = frozenset({"_id", "record_type", "slot", "source_version", "operation_id", "history_id", "_source_guard_revision"})
_REVISION = frozenset({"_id", "record_type", "schema_version", "entity_id", "barn_id", "kind", "slot", "revision",
    "operation_id", "operation", "plan_digest", "predecessor", "before", "after", "reference_observations", "proof"})
_PLAN = frozenset({"schema_version", "receipt_id", "proof_id", "action", "source_kind", "entity_id", "barn_id",
                   "predecessor", "before", "after", "reference_observations"})
_CONTRACTS = frozenset({"driver", "indexes", "participants", "retention", "sources", "current_policy", "fresh_admission"})


def _text(value, maximum=256):
    return type(value) is str and bool(value.strip()) and len(value) <= maximum


def _digest(value):
    return type(value) is str and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _json(value, limit=65536):
    # Strict JSON admission precedes the shared serializer; no BSON/stringify
    # fallback, arbitrary scalar subclasses, NaN or recursive/unbounded input.
    nodes = 0
    def visit(item, depth=0):
        nonlocal nodes
        nodes += 1
        if depth > 32 or nodes > 4096 or type(item) not in {dict, list, str, int, float, bool, type(None)}:
            raise intake.held()
        if type(item) is dict:
            if any(type(key) is not str for key in item): raise intake.held()
            for child in item.values(): visit(child, depth + 1)
        elif type(item) is list:
            for child in item: visit(child, depth + 1)
    visit(value)
    return commands._bounded_json(value, limit)


def _same(left, right):
    return _json(left, MAX_DOCUMENT_BYTES)[1] == _json(right, MAX_DOCUMENT_BYTES)[1]


def _scope(scope):
    if type(scope) is not dict or set(scope) != {"receipt_key", "fingerprint", "context", "base_version"}:
        raise intake.held()
    commands._operation_scope(**scope)
    return _json(scope)[0]


def _entity(kind, barn_id, operation_id=None, *, target_kind=None, target_id=None):
    if kind == "maintenance_responsibility":
        return "fmr_" + commands.version({"barn_id": barn_id, "target_kind": target_kind, "target_id": target_id})
    return KINDS[kind][1] + operation_id


def _semantic(snapshot):
    if type(snapshot) is not dict or snapshot.get("kind") not in KINDS:
        raise intake.held()
    kind = snapshot["kind"]
    extra = _TARGET if kind == "maintenance_responsibility" else frozenset()
    if (set(snapshot) != _SEMANTIC | extra or type(snapshot["schema_version"]) is not int
            or snapshot["schema_version"] != 1 or type(snapshot["revision"]) is not int
            or not 1 <= snapshot["revision"] <= MAX_COUNTER or type(snapshot["archived"]) is not bool
            or any(not _text(snapshot[key]) for key in ("barn_id", "entity_id", "created_by", "updated_by"))
            or any(not intake._instant(snapshot[key]) for key in ("created_at", "updated_at"))
            or type(snapshot["data"]) is not dict):
        raise intake.held()
    if kind == "maintenance_responsibility":
        if (snapshot["target_kind"] not in intake.TARGET_KINDS or not _text(snapshot["target_id"])
                or set(snapshot["data"]) != {"team_id"} or not _text(snapshot["data"]["team_id"])
                or snapshot["entity_id"] != _entity(kind, snapshot["barn_id"],
                    target_kind=snapshot["target_kind"], target_id=snapshot["target_id"])):
            raise intake.held()
    else:
        if (set(snapshot["data"]) != {"label"} or not _text(snapshot["data"]["label"], 120)
                or snapshot["data"]["label"] != snapshot["data"]["label"].strip()
                or not snapshot["entity_id"].startswith(KINDS[kind][1])
                or not _digest(snapshot["entity_id"][len(KINDS[kind][1]):])):
            raise intake.held()
    return _json(snapshot)[0]


def _version(snapshot):
    return "frs1:" + commands.version(_semantic(snapshot))


def _head(head):
    if type(head) is not dict or head.get("kind") not in KINDS:
        raise intake.held()
    fields = _SEMANTIC | (_TARGET if head["kind"] == "maintenance_responsibility" else frozenset())
    if (set(head) != fields | _HEAD or head["record_type"] != "head"
            or type(head["slot"]) is not Int64 or head["slot"] != 0
            or type(head["revision"]) is not Int64 or not 1 <= head["revision"] <= MAX_COUNTER
            or type(head["_source_guard_revision"]) is not Int64
            or not 0 <= head["_source_guard_revision"] <= MAX_COUNTER
            or type(head["_id"]) is not str or head["_id"] != head["entity_id"]
            or not _digest(head["operation_id"])
            or head["history_id"] != KINDS[head["kind"]][2] + head["operation_id"]):
        raise intake.held()
    snapshot = {key: copy.deepcopy(head[key]) for key in fields}
    snapshot["revision"] = int(head["revision"])
    snapshot = _semantic(snapshot)
    if head["source_version"] != _version(snapshot): raise intake.held()
    return snapshot


def _selection(selection):
    if (type(selection) is not dict or set(selection) != {"kind", "id", "source_version"}
            or selection["kind"] not in intake.TARGET_KINDS
            or any(not _text(value) for value in selection.values())):
        raise intake.held()
    return copy.deepcopy(selection)


def _references(references, snapshot):
    if snapshot["kind"] != "maintenance_responsibility":
        if type(references) is not dict or references: raise intake.held()
        return {}
    if type(references) is not dict or set(references) != {"target", "team"}: raise intake.held()
    target, team = references["target"], references["team"]
    if (type(target) is not dict or set(target) != {"kind", "id", "barn_id", "source_version", "archived"}
            or target["kind"] != snapshot["target_kind"] or target["id"] != snapshot["target_id"]
            or target["barn_id"] != snapshot["barn_id"] or target["archived"] is not False
            or any(not _text(target[key]) for key in ("kind", "id", "barn_id", "source_version"))
            or type(team) is not dict or set(team) != {"id", "barn_id", "source_version", "archived"}
            or team["id"] != snapshot["data"]["team_id"] or team["barn_id"] != snapshot["barn_id"]
            or team["archived"] is not False or any(not _text(team[key]) for key in ("id", "barn_id", "source_version"))):
        raise intake.held()
    return _json(references)[0]


def build_source_change_plan(scope, change, *, before, references, entered_at):
    """Closed pure plan; head/reference dictionaries do not establish freshness."""
    try:
        scope = _scope(scope)
        if type(change) is not dict or set(change) != {"action", "payload"} or change["action"] not in ACTIONS:
            raise intake.held()
        action, payload = change["action"], change["payload"]
        kind, create = ACTIONS[action], action.endswith("_create")
        locator = scope["receipt_key"]
        if locator["adapter"] != ADAPTER or locator["action"] != action or not intake._instant(entered_at):
            raise intake.held()
        old = None if before is None else _head(before)
        if (create and old is not None) or (not create and (old is None or old["archived"] is not False)):
            raise intake.held()
        if old is not None and (old["kind"] != kind or old["barn_id"] != locator["barn_id"] or old["revision"] == MAX_COUNTER):
            raise intake.held()
        required = {"target_kind", "target_id", "team_id"} if kind == "maintenance_responsibility" else {"label"}
        allowed = required if create else ({"team_id", "archived"} if kind == "maintenance_responsibility" else {"label", "archived"})
        if type(payload) is not dict or not payload or set(payload) - allowed or (create and set(payload) != required):
            raise intake.held()
        if "archived" in payload and payload["archived"] is not True: raise intake.held()
        if create:
            target = {key: payload[key] for key in _TARGET} if kind == "maintenance_responsibility" else {}
            if target and (target["target_kind"] not in intake.TARGET_KINDS or not _text(target["target_id"])):
                raise intake.held()
            identifier = _entity(kind, locator["barn_id"], locator["_id"], **target)
            after = {"schema_version": 1, "barn_id": locator["barn_id"], "kind": kind, "entity_id": identifier,
                     "revision": 1, "data": {}, "archived": False, "created_at": entered_at,
                     "created_by": locator["actor_id"], "updated_at": entered_at, "updated_by": locator["actor_id"], **target}
            predecessor = None
        else:
            identifier = old["entity_id"]
            after = copy.deepcopy(old)
            after.update(revision=old["revision"] + 1, updated_at=entered_at, updated_by=locator["actor_id"])
            predecessor = {"history_id": before["history_id"], "revision": old["revision"], "source_version": before["source_version"]}
        for key, value in payload.items():
            if key == "archived": after["archived"] = value
            elif key not in _TARGET: after["data"][key] = value.strip() if key == "label" and type(value) is str else value
        after = _semantic(after)
        if old is not None and old["data"] == after["data"] and old["archived"] == after["archived"]: raise intake.held()
        expected_context = {"adapter": ADAPTER, "subject_id": kind, "record_id": "new" if create else identifier,
                            "source_version": "frs1:create" if create else before["source_version"]}
        if scope["context"] != expected_context or scope["base_version"] != ("new" if create else before["source_version"]):
            raise intake.held()
        plan = {"schema_version": 1, "receipt_id": locator["_id"], "proof_id": "facility-source-change:" + locator["_id"],
                "action": action, "source_kind": kind, "entity_id": identifier, "barn_id": locator["barn_id"],
                "predecessor": predecessor, "before": old, "after": after,
                "reference_observations": _references(references, after)}
        return commands._plan_snapshot(plan, locator)["plan"]
    except HTTPException:
        raise
    except Exception as error:
        raise intake.held() from error


def _plan(scope, frozen):
    scope = _scope(scope)
    if type(frozen) is not dict or set(frozen) != {"plan", "digest"}: raise intake.held()
    value = frozen["plan"]
    if type(value) is not dict or set(value) != _PLAN or value.get("action") not in ACTIONS: raise intake.held()
    snapshot = commands._plan_snapshot(value, scope["receipt_key"])
    if not _same(snapshot, frozen): raise intake.held()
    action, after = value["action"], _semantic(value["after"])
    create = action.endswith("_create")
    if create:
        before = None
        if value["before"] is not None or value["predecessor"] is not None: raise intake.held()
        payload = copy.deepcopy(after["data"])
        if after["kind"] == "maintenance_responsibility": payload.update({key: after[key] for key in _TARGET})
    else:
        old, predecessor = _semantic(value["before"]), value["predecessor"]
        if (type(predecessor) is not dict or set(predecessor) != {"history_id", "revision", "source_version"}
                or type(predecessor["revision"]) is not int or predecessor["revision"] != old["revision"]
                or predecessor["source_version"] != _version(old) or not _text(predecessor["history_id"])):
            raise intake.held()
        # Validation reconstruction only, never storage or native evidence. No
        # stale guard counter enters the frozen plan or the real mutation path.
        prefix = KINDS[old["kind"]][2]
        if not predecessor["history_id"].startswith(prefix): raise intake.held()
        before = {**old, "revision": Int64(old["revision"]), "_id": old["entity_id"], "record_type": "head",
                  "slot": Int64(0), "source_version": _version(old), "operation_id": predecessor["history_id"][len(prefix):],
                  "history_id": predecessor["history_id"], "_source_guard_revision": Int64(0)}
        payload = {key: value for key, value in after["data"].items() if old["data"].get(key) != value}
        if after["archived"] != old["archived"]: payload["archived"] = after["archived"]
    rebuilt = build_source_change_plan(scope, {"action": action, "payload": payload}, before=before,
        references=value["reference_observations"], entered_at=after["updated_at"])
    if not _same(rebuilt, value): raise intake.held()
    return scope, snapshot


def _documents(scope, frozen):
    scope, frozen = _plan(scope, frozen)
    plan, operation_id = frozen["plan"], scope["receipt_key"]["_id"]
    after, kind = plan["after"], plan["source_kind"]
    history_id = KINDS[kind][2] + operation_id
    version = _version(after)
    proof = {"operation": scope, "proof_id": plan["proof_id"], "plan_digest": frozen["digest"], "source_kind": kind,
             "entity_id": after["entity_id"], "source_version": version, "revision": after["revision"], "history_id": history_id}
    revision = {"_id": history_id, "record_type": "revision", "schema_version": 1, "entity_id": after["entity_id"],
        "barn_id": after["barn_id"], "kind": kind, "slot": Int64(after["revision"]), "revision": Int64(after["revision"]),
        "operation_id": operation_id, "operation": scope, "plan_digest": frozen["digest"],
        "predecessor": plan["predecessor"], "before": plan["before"], "after": after,
        "reference_observations": plan["reference_observations"], "proof": proof,
        **({key: after[key] for key in _TARGET} if kind == "maintenance_responsibility" else {})}
    head = {**copy.deepcopy(after), "revision": Int64(after["revision"]), "_id": after["entity_id"], "record_type": "head",
            "slot": Int64(0), "source_version": version, "operation_id": operation_id, "history_id": history_id,
            "_source_guard_revision": Int64(0)}
    commands._bounded_json(revision, MAX_DOCUMENT_BYTES)
    return copy.deepcopy(head), copy.deepcopy(revision)


def _stored_semantic(snapshot):
    # BSON may deserialize a large JSON snapshot integer as Int64. Admit only
    # this named revision counter, never coerce Boolean/string/other BSON data.
    if type(snapshot) is not dict: raise intake.held()
    snapshot = copy.deepcopy(snapshot)
    if type(snapshot.get("revision")) is Int64: snapshot["revision"] = int(snapshot["revision"])
    return _semantic(snapshot)


def _revision(row):
    if type(row) is not dict or row.get("kind") not in KINDS: raise intake.held()
    extra = _TARGET if row["kind"] == "maintenance_responsibility" else frozenset()
    if (set(row) != _REVISION | extra or row["record_type"] != "revision" or type(row["schema_version"]) is not int
            or row["schema_version"] != 1 or type(row["slot"]) is not Int64 or type(row["revision"]) is not Int64
            or not 1 <= row["revision"] <= MAX_COUNTER or row["slot"] != row["revision"]): raise intake.held()
    scope = _scope(row["operation"])
    predecessor = copy.deepcopy(row["predecessor"])
    if type(predecessor) is dict and type(predecessor.get("revision")) is Int64:
        predecessor["revision"] = int(predecessor["revision"])
    value = {"schema_version": 1, "receipt_id": scope["receipt_key"]["_id"],
        "proof_id": "facility-source-change:" + scope["receipt_key"]["_id"], "action": scope["receipt_key"]["action"],
        "source_kind": row["kind"], "entity_id": row["entity_id"], "barn_id": row["barn_id"],
        "predecessor": predecessor, "before": None if row["before"] is None else _stored_semantic(row["before"]),
        "after": _stored_semantic(row["after"]),
        "reference_observations": row["reference_observations"]}
    frozen = {"plan": value, "digest": row["plan_digest"]}
    _, expected = _documents(scope, frozen)
    # Native slot/revision types were checked above; compare the remaining
    # exact closed stored representation with the real plan reconstruction.
    if commands._bounded_json(row, MAX_DOCUMENT_BYTES)[1] != commands._bounded_json(expected, MAX_DOCUMENT_BYTES)[1]:
        raise intake.held()
    return frozen


def source_index_catalog():
    result = {}
    for kind, (collection, _, _) in KINDS.items():
        indexes = [{"name": "_id_", "key": [("_id", 1)], "unique": True},
            {"name": "source_entity_slot_v1", "key": [(key, 1) for key in ("barn_id", "record_type", "entity_id", "slot")],
             "unique": True, "sparse": False, "collation": {"locale": "simple"}},
            {"name": "source_operation_once_v1", "key": [("record_type", 1), ("operation_id", 1)],
             "unique": True, "sparse": False, "collation": {"locale": "simple"}}]
        if kind == "maintenance_responsibility":
            indexes.append({"name": "responsibility_target_slot_v1", "key": [(key, 1) for key in
                ("barn_id", "record_type", "target_kind", "target_id", "slot")], "unique": True,
                "sparse": False, "collation": {"locale": "simple"}})
        result[collection] = {"collation": {"locale": "simple"}, "indexes": indexes}
    return result


def project_equipment_target(row, *, barn_id, target_id):
    """Strict finite legacy-row projection; not an equipment native fence."""
    try:
        if (type(row) is not dict or "_id" in row or "archived_at" in row or not _text(barn_id) or not _text(target_id)
                or type(row.get("id")) is not str or row["id"] != target_id
                or type(row.get("barn_id")) is not str or row["barn_id"] != barn_id): raise intake.held()
        detached = _json(row)[0]
        return {"kind": "equipment_item", "id": target_id, "barn_id": barn_id,
                "source_version": commands.version(detached), "archived": False}
    except HTTPException:
        raise
    except Exception as error:
        raise intake.held() from error


def _target(head, kind, barn_id, identifier):
    snapshot = _head(head)
    if (snapshot["kind"] != kind or snapshot["barn_id"] != barn_id or snapshot["entity_id"] != identifier
            or snapshot["archived"] is not False): raise intake.held()
    if kind == "maintenance_team":
        return {"id": identifier, "barn_id": barn_id, "source_version": head["source_version"], "archived": False}
    return {"kind": kind, "id": identifier, "barn_id": barn_id, "source_version": head["source_version"], "archived": False}


def project_report_observations(target_head, responsibility_head, team_head, *, barn_id, selection):
    try:
        selection = _selection(selection)
        target = (project_equipment_target(target_head, barn_id=barn_id, target_id=selection["id"])
                  if selection["kind"] == "equipment_item" else _target(target_head, "physical_location", barn_id, selection["id"]))
        if target["source_version"] != selection["source_version"]: raise intake.held()
        mapping = _head(responsibility_head)
        if (mapping["kind"] != "maintenance_responsibility" or mapping["barn_id"] != barn_id or mapping["archived"] is not False
                or mapping["target_kind"] != selection["kind"] or mapping["target_id"] != selection["id"]): raise intake.held()
        team = _target(team_head, "maintenance_team", barn_id, mapping["data"]["team_id"])
        routing = "frs1-routing:" + commands.version({"mapping_id": mapping["entity_id"],
            "mapping_version": responsibility_head["source_version"], "team_id": team["id"], "team_version": team["source_version"]})
        return {"target": target, "responsibility": {"team_id": team["id"], "barn_id": barn_id,
            "target_kind": selection["kind"], "target_id": selection["id"], "source_version": routing}, "attachments": []}
    except HTTPException:
        raise
    except Exception as error:
        raise intake.held() from error


class _Opaque:
    __slots__ = ("__weakref__",)

    def __new__(cls): raise intake.unbound()
    def __copy__(self): raise TypeError("Source evidence cannot be copied")
    def __deepcopy__(self, memo): raise TypeError("Source evidence cannot be copied")
    def __reduce_ex__(self, protocol): raise TypeError("Source evidence cannot be serialized")


class _SourceAttempt(_Opaque):
    __slots__ = ()


class _SourceEvidence(_Opaque):
    __slots__ = ()


@dataclass(frozen=True)
class _Binding:
    """Source-owned, empty by default; hashes/fixture registrations are not qualification.

    check consumes purpose-specific current policy/source/admission evidence and
    returns exact native-attempt bytes. It is synchronous and write-free. Action
    and report-guard purposes require fresh original invocation admission; read
    purposes independently authorize the current reader. Observation check gets
    selection, never fabricated frozen-plan/shared-guard parameters.
    """
    db: object
    client: object
    session_type: type
    check: object
    contracts: object

    def __post_init__(self):
        if type(self.contracts) is not dict or set(self.contracts) != _CONTRACTS or any(not _digest(x) for x in self.contracts.values()):
            raise ValueError("Incomplete source qualification contracts")
        object.__setattr__(self, "contracts", tuple(sorted(self.contracts.items())))


@dataclass(frozen=True)
class _ObservationRecord:
    binding: object
    session: object
    view: object
    token: bytes
    actor_id: str
    barn_id: str
    scope_digest: str
    selection_digest: str
    principal_evaluation: object
    qualification: tuple


@dataclass(frozen=True)
class _OperationRecord:
    binding: object
    session: object
    view: object
    token: bytes
    actor_id: str
    barn_id: str
    scope_digest: str
    plan_digest: str
    guard: object
    principal_evaluation: object
    qualification: tuple


@dataclass(frozen=True)
class _SourceActionRecord(_OperationRecord):
    pass


@dataclass(frozen=True)
class _SourceProofRecord(_OperationRecord):
    pass


@dataclass(frozen=True)
class _ReportGuardRecord(_OperationRecord):
    pass


_PURPOSE_TYPES = {"report_observation": _ObservationRecord, "source_action": _SourceActionRecord,
                  "source_proof_read": _SourceProofRecord, "report_guard": _ReportGuardRecord}
_BINDINGS = ()
_ATTEMPTS = WeakKeyDictionary()
_STARTED = WeakSet()
_EVIDENCE = WeakKeyDictionary()


@dataclass(frozen=True)
class _Call:
    """Private call data, not an admission certificate."""
    db: object
    attempt: object
    purpose: str
    scope: dict
    parameters: dict
    record: object


@dataclass(frozen=True)
class _EvidenceRecord:
    call: object
    observation_digest: str
    touched: tuple


@dataclass(frozen=True)
class _StagedSourceChange:
    operation_id: str
    entity_id: str
    history_id: str
    source_version: str


def _record(db, attempt, purpose, scope, parameters, *, expected=None):
    if type(attempt) is not _SourceAttempt: raise intake.unbound()
    record = _ATTEMPTS.get(attempt)
    if purpose not in _PURPOSE_TYPES or type(record) is not _PURPOSE_TYPES[purpose]: raise intake.unbound()
    if expected is not None and record is not expected: raise intake.held()
    binding = record.binding
    matches = [entry for entry in _BINDINGS if type(entry) is _Binding and entry.db is db]
    if len(matches) != 1 or matches[0] is not binding: raise intake.unbound()
    if (binding.client is None or db.client is not binding.client or type(record.session) is not binding.session_type
            or record.session.client is not binding.client or record.session.in_transaction is not True
            or record.session.has_ended is not False or record.view is None
            or getattr(record.view, "_db", None) is not db or getattr(record.view, "_session", None) is not record.session
            or type(record.token) is not bytes or not 1 <= len(record.token) <= 256 or not callable(binding.check)
            or type(binding.contracts) is not tuple or binding.contracts is not record.qualification
            or not _text(record.actor_id) or not _text(record.barn_id)
            or record.barn_id != scope["receipt_key"]["barn_id"] or record.scope_digest != _json(scope)[1]
            or (purpose in {"source_action", "report_guard"} and record.actor_id != scope["receipt_key"]["actor_id"])):
        raise intake.held()
    if purpose == "report_observation":
        if set(parameters) != {"selection"} or record.selection_digest != _json(parameters["selection"])[1]: raise intake.held()
    elif set(parameters) != {"frozen"} or record.plan_digest != parameters["frozen"]["digest"]:
        raise intake.held()
    return record


def _require(db, attempt, purpose, scope, parameters, *, expected=None):
    record = _record(db, attempt, purpose, scope, parameters, expected=expected)
    token = record.binding.check(attempt, purpose=purpose, scope=copy.deepcopy(scope), **copy.deepcopy(parameters))
    if type(token) is not bytes or token != record.token: raise intake.held()
    _record(db, attempt, purpose, scope, parameters, expected=record)
    if purpose != "report_observation":
        commands.require_domain_operation_guard(record.guard, db=db, locator=scope["receipt_key"], expected_scope=scope,
            expected_plan_digest=parameters["frozen"]["digest"], session=record.session, view=record.view)
    from core.recovery_care_editors import require_principal_evaluation
    require_principal_evaluation(record.principal_evaluation, db=db, view=record.view, session=record.session,
        actor_id=record.actor_id, barn_id=record.barn_id)
    _record(db, attempt, purpose, scope, parameters, expected=record)
    return record


def _check(call):
    return _require(call.db, call.attempt, call.purpose, call.scope, call.parameters, expected=call.record)


def _call(db, attempt, purpose, scope, parameters):
    record = _require(db, attempt, purpose, scope, parameters)
    return _Call(db, attempt, purpose, scope, parameters, record)


def _held_async(function):
    @wraps(function)
    async def guarded(*args, **kwargs):
        try: return await function(*args, **kwargs)
        except HTTPException: raise
        except Exception as error: raise intake.held() from error
        # Cancellation/harness BaseException is not swallowed or no-effect proof.
    return guarded


async def _find(call, collection, query):
    _check(call)
    row = await call.db[collection].find_one(query, session=call.record.session)
    _check(call)
    return row


async def _original(call):
    _check(call)
    operation = await commands.read_domain_operation(call.db, locator=call.scope["receipt_key"],
        expected_fingerprint=call.scope["fingerprint"], session=call.record.session)
    _check(call)
    if not _same(operation["scope"], call.scope) or (call.purpose in {"source_action", "report_guard"} and operation["state"] != "pending"):
        raise intake.held()
    frozen = await commands.read_operation_plan(call.db, **call.scope, session=call.record.session)
    _check(call)
    if not _same(frozen, call.parameters["frozen"]): raise intake.held()


async def _read_revision(call, kind, entity_id, history_id):
    row = await _find(call, KINDS[kind][0], {"_id": history_id, "record_type": "revision",
        "barn_id": call.record.barn_id, "kind": kind, "entity_id": entity_id})
    _revision(row)
    if (row["_id"] != history_id or row["entity_id"] != entity_id or row["kind"] != kind
            or row["barn_id"] != call.record.barn_id): raise intake.held()
    return row


async def _read_head(call, kind, entity_id):
    head = await _find(call, KINDS[kind][0], {"_id": entity_id, "record_type": "head", "barn_id": call.record.barn_id, "kind": kind})
    semantic = _head(head)
    if semantic["entity_id"] != entity_id or semantic["kind"] != kind or semantic["barn_id"] != call.record.barn_id: raise intake.held()
    revision = await _read_revision(call, kind, entity_id, head["history_id"])
    if (revision["operation_id"] != head["operation_id"] or revision["revision"] != head["revision"]
            or not _same(_stored_semantic(revision["after"]), semantic) or revision["proof"]["source_version"] != head["source_version"]): raise intake.held()
    return head


def _query(head):
    _head(head)
    types = {"schema_version": "int", "revision": "long", "slot": "long", "_source_guard_revision": "long",
             "data": "object", "archived": "bool"}
    return {**copy.deepcopy(head), "$expr": {"$and": [
        {"$eq": [{"$type": "$" + key}, types.get(key, "string")]} for key in head]}}


def _ack(result):
    if (result.acknowledged is not True or type(result.matched_count) is not int or result.matched_count != 1
            or type(result.modified_count) is not int or result.modified_count != 1): raise intake.held()


async def _touch(call, heads):
    unique = {}
    for head in heads:
        _head(head)
        key = (KINDS[head["kind"]][0], head["_id"])
        if key in unique and unique[key] != head: raise intake.held()
        unique[key] = head
    touched = []
    for (collection, identifier), head in sorted(unique.items()):
        _check(call)
        if head["_source_guard_revision"] == MAX_COUNTER: raise intake.held()
        guard = Int64(head["_source_guard_revision"] + 1)
        result = await call.db[collection].update_one(_query(head), {"$set": {"_source_guard_revision": guard}}, session=call.record.session)
        _check(call)
        _ack(result)
        touched.append((collection, identifier, head["history_id"], head["source_version"], int(guard)))
    return tuple(touched)


async def _references_in_session(call, plan):
    if plan["source_kind"] != "maintenance_responsibility": return
    refs = plan["reference_observations"]
    if refs["target"]["kind"] == "equipment_item": raise intake.unbound()
    target = await _read_head(call, "physical_location", refs["target"]["id"])
    team = await _read_head(call, "maintenance_team", refs["team"]["id"])
    observed = {"target": _target(target, "physical_location", call.record.barn_id, refs["target"]["id"]),
                "team": _target(team, "maintenance_team", call.record.barn_id, refs["team"]["id"])}
    if not _same(observed, refs): raise intake.held()
    await _touch(call, [target, team])
    _check(call)


async def _insert(call, collection, document):
    _check(call)
    result = await call.db[collection].insert_one(copy.deepcopy(document), session=call.record.session)
    _check(call)
    if result.acknowledged is not True or type(result.inserted_id) is not str or result.inserted_id != document["_id"]:
        raise intake.held()


@_held_async
async def _stage_source_change_in_session(db, *, attempt, scope, frozen):
    scope, frozen = _plan(scope, frozen)
    call = _call(db, attempt, "source_action", scope, {"frozen": frozen})
    if attempt in _STARTED: raise intake.held()
    _STARTED.add(attempt)
    await _original(call)
    _check(call)
    plan, kind = frozen["plan"], frozen["plan"]["source_kind"]
    collection, entity_id = KINDS[kind][0], plan["entity_id"]
    current = None
    if plan["before"] is None:
        existing = await _find(call, collection, {"_id": entity_id})
        if existing is not None: raise intake.held()
    else:
        current = await _read_head(call, kind, entity_id)
        if (not _same(_head(current), plan["before"]) or current["history_id"] != plan["predecessor"]["history_id"]
                or current["source_version"] != plan["predecessor"]["source_version"]
                or current["_source_guard_revision"] == MAX_COUNTER): raise intake.held()
    await _references_in_session(call, plan)
    _check(call)
    head, revision = _documents(scope, frozen)
    await _insert(call, collection, revision)
    _check(call)
    if current is None:
        await _insert(call, collection, head)
    else:
        # Use the live admitted counter, never the plan's reconstruction value.
        fields = {key: value for key, value in head.items() if key not in {"_id", "slot", "record_type", "_source_guard_revision"}}
        fields["_source_guard_revision"] = Int64(current["_source_guard_revision"] + 1)
        result = await db[collection].update_one(_query(current), {"$set": fields}, session=call.record.session)
        _check(call)
        _ack(result)
    _check(call)
    return _StagedSourceChange(scope["receipt_key"]["_id"], entity_id, head["history_id"], head["source_version"])


@_held_async
async def _read_source_change_proof_in_session(db, *, attempt, scope, frozen):
    scope, frozen = _plan(scope, frozen)
    call = _call(db, attempt, "source_proof_read", scope, {"frozen": frozen})
    await _original(call)
    _check(call)
    expected_head, expected_revision = _documents(scope, frozen)
    kind, entity_id = expected_head["kind"], expected_head["entity_id"]
    current = await _read_head(call, kind, entity_id)
    row = await _read_revision(call, kind, entity_id, expected_revision["_id"])
    if (commands._bounded_json(row, MAX_DOCUMENT_BYTES)[1] != commands._bounded_json(expected_revision, MAX_DOCUMENT_BYTES)[1]
            or current["revision"] < expected_head["revision"]
            or any(current[key] != expected_head[key] for key in ("created_at", "created_by", "entity_id", "barn_id", "kind"))):
        raise intake.held()
    if row["predecessor"] is not None:
        previous = await _read_revision(call, kind, entity_id, row["predecessor"]["history_id"])
        if (not _same(_stored_semantic(previous["after"]), _stored_semantic(row["before"])) or previous["revision"] != row["predecessor"]["revision"]
                or previous["proof"]["source_version"] != row["predecessor"]["source_version"]): raise intake.held()
    _check(call)
    return copy.deepcopy(row["proof"])


def _report_scope(scope, selection):
    scope, selection = _scope(scope), _selection(selection)
    intake._context({"target_id": selection["id"], "target_version": selection["source_version"]}, scope)
    return scope, selection


def _report_plan(scope, frozen):
    scope = _scope(scope)
    if type(frozen) is not dict or set(frozen) != {"plan", "digest"}: raise intake.held()
    actual = commands._plan_snapshot(frozen["plan"], scope["receipt_key"])
    if not _same(actual, frozen): raise intake.held()
    plan = intake._validate_frozen_plan(scope, actual)
    if plan["photo_refs"] != []: raise intake.unbound()
    selection = {"kind": plan["target"]["kind"], "id": plan["target"]["id"], "source_version": plan["target"]["source_version"]}
    _report_scope(scope, selection)
    return scope, actual, selection


async def _observations(call, selection):
    if selection["kind"] == "equipment_item":
        if call.purpose != "report_observation": raise intake.unbound()
        _check(call)
        query = {"id": selection["id"], "barn_id": call.record.barn_id,
                 "$expr": {"$and": [{"$eq": [{"$type": "$" + key}, "string"]} for key in ("id", "barn_id")]}}
        rows = await call.db["equipment_items"].find(query, session=call.record.session).limit(2).to_list(length=2)
        _check(call)
        if len(rows) != 1 or type(rows[0]) is not dict: raise intake.held()
        # Physical key stays local and is never stringified into a logical ID.
        target = {key: value for key, value in rows[0].items() if key != "_id"}
        project_equipment_target(target, barn_id=call.record.barn_id, target_id=selection["id"])
        heads = []
    else:
        target = await _read_head(call, "physical_location", selection["id"])
        heads = [target]
    mapping_id = _entity("maintenance_responsibility", call.record.barn_id, target_kind=selection["kind"], target_id=selection["id"])
    mapping = await _read_head(call, "maintenance_responsibility", mapping_id)
    team = await _read_head(call, "maintenance_team", mapping["data"]["team_id"])
    observations = project_report_observations(target, mapping, team, barn_id=call.record.barn_id, selection=selection)
    _check(call)
    return observations, heads + [mapping, team]


@_held_async
async def _read_report_observations_in_session(db, *, attempt, scope, selection, photo_refs):
    scope, selection = _report_scope(scope, selection)
    if type(photo_refs) is not list or photo_refs: raise intake.unbound()
    call = _call(db, attempt, "report_observation", scope, {"selection": selection})
    observations, _ = await _observations(call, selection)
    _check(call)
    return observations


@_held_async
async def _guard_report_sources_in_session(db, *, attempt, scope, frozen, expected_observations):
    scope, frozen, selection = _report_plan(scope, frozen)
    call = _call(db, attempt, "report_guard", scope, {"frozen": frozen})
    expected = {"target": frozen["plan"]["target"], "responsibility": frozen["plan"]["responsibility"], "attachments": []}
    if not _same(expected, expected_observations): raise intake.held()
    if attempt in _STARTED: raise intake.held()
    _STARTED.add(attempt)
    await _original(call)
    _check(call)
    observed, heads = await _observations(call, selection)
    if not _same(observed, expected): raise intake.held()
    touched = await _touch(call, heads)
    _check(call)
    evidence = object.__new__(_SourceEvidence)
    _EVIDENCE[evidence] = _EvidenceRecord(call, _json(expected)[1], touched)
    return evidence


def _require_report_source_evidence(evidence, *, db, attempt, session, view, scope, frozen, expected_observations):
    try:
        if type(evidence) is not _SourceEvidence: raise intake.unbound()
        saved = _EVIDENCE.get(evidence)
        if type(saved) is not _EvidenceRecord: raise intake.unbound()
        scope, frozen, _ = _report_plan(scope, frozen)
        call = saved.call
        if (type(call) is not _Call or call.db is not db or call.attempt is not attempt or call.purpose != "report_guard"
                or call.record.session is not session or call.record.view is not view or not _same(call.scope, scope)
                or not _same(call.parameters["frozen"], frozen) or saved.observation_digest != _json(expected_observations)[1]
                or len(saved.touched) != 3): raise intake.held()
        _check(call)
        if _EVIDENCE.get(evidence) is not saved: raise intake.held()
    except HTTPException:
        raise
    except Exception as error:
        raise intake.held() from error
