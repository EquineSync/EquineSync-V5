"""Dormant Item02 issue/proof mechanics, not a native execution binding.

No production attempt factory, registration, transaction runner or DDL exists
here. Source owners must separately qualify fresh admission, current policy,
target/team/attachment fences, native participants, indexes and retention.
Staging is not commit proof; disclosure still requires FAC-I1 finalization and
successful reader-context exit. Historical unknown operations never execute.
"""
import copy
from dataclasses import dataclass
from weakref import WeakKeyDictionary, WeakSet

from fastapi import HTTPException
from core import editor_commands as commands
from core import facility_issues as domain

COLLECTION = "facility_issues"
MAX_DOCUMENT_BYTES = 256 * 1024
_DOCUMENT_FIELDS = frozenset({"_id", "schema_version", "barn_id", "operation_id",
                              "report", "report_effect", "lifecycle"})
_CONTRACTS = frozenset({"driver", "indexes", "participants", "retention",
                        "current_policy", "sources", "fresh_admission"})


def index_catalog():
    """Detached declaration only; does not inspect/install/qualify a catalog."""
    return {"collection": COLLECTION, "collation": {"locale": "simple"},
            "indexes": [
                {"name": "_id_", "key": [("_id", 1)], "unique": True},
                {"name": "facility_issue_operation_once_v1", "key": [("operation_id", 1)],
                 "unique": True, "sparse": False, "collation": {"locale": "simple"}}]}


def _validated(scope, frozen):
    if (type(scope) is not dict or set(scope) != {
            "receipt_key", "fingerprint", "context", "base_version"}
            or type(frozen) is not dict or set(frozen) != {"plan", "digest"}):
        raise domain.held()
    commands._operation_scope(**scope)
    detached, _ = commands._bounded_json(scope, 65536)
    snapshot = commands._plan_snapshot(frozen["plan"], detached["receipt_key"])
    if snapshot != frozen:
        raise domain.held()
    domain._validate_frozen_plan(detached, snapshot)
    return detached, snapshot


def report_document(scope, frozen):
    """Pure exact-plan projection, never authority or committed evidence."""
    try:
        scope, frozen = _validated(scope, frozen)
        plan = frozen["plan"]
        identifier, revision = "fi_" + plan["receipt_id"], "faci1:" + frozen["digest"]
        proof = {"operation": scope, "proof_id": plan["proof_id"],
                 "plan_digest": frozen["digest"], "issue_id": identifier,
                 "issue_version": revision, "issue_status": "reported"}
        domain.project_issue_receipt(scope, frozen, proof)
        document = {"_id": identifier, "schema_version": 1, "barn_id": plan["barn_id"],
                    "operation_id": plan["receipt_id"], "report": plan, "report_effect": proof,
                    "lifecycle": {"status": "reported", "version": revision}}
        return commands._bounded_json(document, MAX_DOCUMENT_BYTES)[0]
    except HTTPException:
        raise
    except Exception as error:
        raise domain.held() from error


class _StoreAttempt:
    """No factory in this slice; reconstructed or serialized values never admit."""
    __slots__ = ("__weakref__",)

    def __new__(cls):
        raise domain.unbound()

    def __copy__(self):
        raise TypeError("Store attempts cannot be copied")

    def __deepcopy__(self, memo):
        raise TypeError("Store attempts cannot be copied")

    def __reduce_ex__(self, protocol):
        raise TypeError("Store attempts cannot be serialized")


@dataclass(frozen=True)
class _Binding:
    """Private source registration, empty in product defaults.

    check(attempt, purpose, scope, frozen) is a synchronous, write-free consumer
    of the current owning-domain evidence. It must reject revoked policy,
    stale/unfenced target/team/attachments and stale native attempts. Action
    additionally requires this original freshly admitted wrapper invocation;
    neither a claim, guard, actor match nor retained plan establishes that.
    It returns stable bytes unique to this native callback attempt, changing on
    retries. A reference/hash or test registration does not qualify production.
    """
    db: object
    client: object
    session_type: type
    check: object
    contracts: object

    def __post_init__(self):
        # Detach the caller's mapping and retain only immutable key/digest pairs.
        if type(self.contracts) is not dict or set(self.contracts) != _CONTRACTS:
            raise ValueError("Incomplete Facilities binding contracts")
        if any(type(value) is not str or len(value) != 64 or
               any(c not in "0123456789abcdef" for c in value) for value in self.contracts.values()):
            raise ValueError("Invalid Facilities binding contract digest")
        object.__setattr__(self, "contracts", tuple(sorted(self.contracts.items())))


@dataclass(frozen=True)
class _AttemptRecord:
    binding: object
    session: object
    view: object
    token: bytes
    purpose: str
    actor_id: str
    barn_id: str
    scope_digest: str
    plan_digest: str
    guard: object
    principal_evaluation: object
    qualification: tuple


_BINDINGS = ()
_ATTEMPTS = WeakKeyDictionary()
_STAGE_STARTED = WeakSet()


@dataclass(frozen=True)
class _StagedIssue:
    """Caller transaction still owns commit; not accepted by the proof reader."""
    operation_id: str
    issue_id: str
    proof_id: str


def _record(db, attempt, purpose, scope, frozen, *, expected_record=None):
    if type(attempt) is not _StoreAttempt:
        raise domain.unbound()
    record = _ATTEMPTS.get(attempt)
    if type(record) is not _AttemptRecord:
        raise domain.unbound()
    if expected_record is not None and record is not expected_record:
        raise domain.held()
    binding = record.binding
    matches = [entry for entry in _BINDINGS if type(entry) is _Binding and entry.db is db]
    if len(matches) != 1 or matches[0] is not binding:
        raise domain.unbound()
    if (binding.client is None or db.client is not binding.client
            or type(record.session) is not binding.session_type
            or record.session.client is not binding.client
            or record.session.in_transaction is not True or record.session.has_ended is not False
            or record.view is None or getattr(record.view, "_db", None) is not db
            or getattr(record.view, "_session", None) is not record.session
            or record.purpose != purpose or purpose not in {"action", "proof_read"}
            or type(record.token) is not bytes or not 1 <= len(record.token) <= 256
            or not callable(binding.check)
            or type(binding.contracts) is not tuple or binding.contracts is not record.qualification
            or record.scope_digest != commands._bounded_json(scope, 65536)[1]
            or record.plan_digest != frozen["digest"]
            or record.barn_id != scope["receipt_key"]["barn_id"]
            or (purpose == "action" and record.actor_id != scope["receipt_key"]["actor_id"])):
        raise domain.held()
    return record


def _require_attempt(db, attempt, purpose, scope, frozen, *, expected_record=None):
    record = _record(db, attempt, purpose, scope, frozen, expected_record=expected_record)
    binding = record.binding
    token = binding.check(attempt, purpose=purpose, scope=copy.deepcopy(scope), frozen=copy.deepcopy(frozen))
    if type(token) is not bytes or token != record.token or _ATTEMPTS.get(attempt) is not record:
        raise domain.held()
    # Actual shared opaque witness contracts, not substitute predicates.
    commands.require_domain_operation_guard(record.guard, db=db, locator=scope["receipt_key"],
        expected_scope=scope, expected_plan_digest=frozen["digest"], session=record.session, view=record.view)
    from core.recovery_care_editors import require_principal_evaluation
    require_principal_evaluation(record.principal_evaluation, db=db, view=record.view,
        session=record.session, actor_id=record.actor_id, barn_id=record.barn_id)
    _record(db, attempt, purpose, scope, frozen, expected_record=record)
    return record


async def _read_original(db, attempt, purpose, scope, frozen, record):
    _require_attempt(db, attempt, purpose, scope, frozen, expected_record=record)
    operation = await commands.read_domain_operation(db, locator=scope["receipt_key"],
        expected_fingerprint=scope["fingerprint"], session=record.session)
    _require_attempt(db, attempt, purpose, scope, frozen, expected_record=record)
    if operation["scope"] != scope or (purpose == "action" and operation["state"] != "pending"):
        raise domain.held()
    stored = await commands.read_operation_plan(db, **scope, session=record.session)
    _require_attempt(db, attempt, purpose, scope, frozen, expected_record=record)
    if stored != frozen:
        raise domain.held()
    return record


async def _stage_report_in_session(db, *, attempt, scope, frozen):
    """One private staged insert; no begin/commit/retry/registration or replay."""
    try:
        scope, frozen = _validated(scope, frozen)
        record = _require_attempt(db, attempt, "action", scope, frozen)
        if attempt in _STAGE_STARTED:
            raise domain.held()
        # A failed/uncertain invocation cannot reuse this local admission. A
        # driver retry needs a newly owner-qualified attempt, never an old plan.
        _STAGE_STARTED.add(attempt)
        await _read_original(db, attempt, "action", scope, frozen, record)
        _require_attempt(db, attempt, "action", scope, frozen, expected_record=record)
        document = report_document(scope, frozen)
        result = await db[COLLECTION].insert_one(document, session=record.session)
        _require_attempt(db, attempt, "action", scope, frozen, expected_record=record)
        if (result.acknowledged is not True or type(result.inserted_id) is not str
                or result.inserted_id != document["_id"]):
            raise domain.held()
        return _StagedIssue(document["operation_id"], document["_id"], document["report_effect"]["proof_id"])
    except HTTPException:
        raise
    except Exception as error:
        # Includes duplicate/lost acknowledgement/timeout. Caller aborts or
        # retains unknown commit state; this is not evidence of no effect.
        raise domain.held() from error
    # Cancellation propagates; neither it nor local invalidation is rollback.


def _proof_from_document(row, expected):
    if (type(row) is not dict or set(row) != _DOCUMENT_FIELDS
            or type(row["schema_version"]) is not int or row["schema_version"] != 1
            or any(type(row[key]) is not str for key in ("_id", "barn_id", "operation_id"))
            or type(row["report"]) is not dict or type(row["report_effect"]) is not dict
            or type(row["lifecycle"]) is not dict or set(row["lifecycle"]) != {"status", "version"}
            or any(type(value) is not str or not value.strip() or len(value) > 256
                   for value in row["lifecycle"].values())):
        raise domain.held()
    detached, _ = commands._bounded_json(row, MAX_DOCUMENT_BYTES)
    immutable = {key: value for key, value in detached.items() if key != "lifecycle"}
    original = {key: value for key, value in expected.items() if key != "lifecycle"}
    if commands._bounded_json(immutable, MAX_DOCUMENT_BYTES)[1] != commands._bounded_json(original, MAX_DOCUMENT_BYTES)[1]:
        raise domain.held()
    return detached["report_effect"]


async def _read_report_proof_in_session(db, *, attempt, scope, frozen):
    """Current fenced proof only; caller must finalize before public disclosure."""
    try:
        scope, frozen = _validated(scope, frozen)
        record = _require_attempt(db, attempt, "proof_read", scope, frozen)
        await _read_original(db, attempt, "proof_read", scope, frozen, record)
        _require_attempt(db, attempt, "proof_read", scope, frozen, expected_record=record)
        expected = report_document(scope, frozen)
        row = await db[COLLECTION].find_one(
            {key: expected[key] for key in ("_id", "operation_id", "barn_id")}, session=record.session)
        _require_attempt(db, attempt, "proof_read", scope, frozen, expected_record=record)
        proof = _proof_from_document(row, expected)
        domain.project_issue_receipt(scope, frozen, proof)
        return proof
    except HTTPException:
        raise
    except Exception as error:
        raise domain.held() from error
