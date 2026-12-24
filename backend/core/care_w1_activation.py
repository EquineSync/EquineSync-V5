"""W1 hay assignment: the activation path, off unless CARE_W1_ENABLED=1.

The dormant W1 core (core/care_instruction_versions.py) stages a versioned hay
instruction and its planned occurrences in a caller-owned transaction. This
module is that caller, plus everything W1 needs before it may run, and the
two reads a screen needs (core/care_hay_view.py):

* **Transport.** The editor-command domain protocol claims the operation
  (``pending``, guard revision ``Int64(0)``). ``execute`` freezes the plan
  outside the transaction, then opens one native Motor transaction:
  ``stage_hay_assignment``, commit, and ``resolve_hay_decision`` inside the
  same ``start_session`` block. Any failure aborts. An unknown commit result
  is kept as unknown and never retried; the receipt reads the result back
  under the reader's current authority (R1).
* **Indexes.** The unique indexes W1 relies on (``INDEXES``), installed at
  startup only while the switch is on.
* **Readiness.** ``bind`` checks every W1 readiness contract against facts it
  can observe (replica set, the pinned driver, installed indexes, Identity's
  registered A1/R1 policies and principal readiness) and against reviewed
  participant evidence. Only when all hold does it register the shared
  domain-guard binding and W1's readiness binding for this database.
  Otherwise W1 stays held and ``status`` says which contract is missing.

Nothing here grants permission: Identity's A1/R1 policies decide every
assignment and every receipt read.
"""
from __future__ import annotations

import hashlib
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Response

from core import care_instruction_versions as w1
from core import editor_commands as commands

logger = logging.getLogger(__name__)

ENV = "CARE_W1_ENABLED"
SOURCE_VERSION = "care-hay:v1"
# The client's as_of must be the server's present within this tolerance; the
# window itself is bounded by the W1 core (at most 14 days, 15 occurrences).
AS_OF_TOLERANCE = timedelta(minutes=5)
DRIVER = {"motor": "3.3.1", "pymongo": "4.5.0"}


def _transaction_options():
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    return {"read_concern": ReadConcern("snapshot"), "write_concern": WriteConcern("majority")}


# Explicit, so a connection string cannot weaken what W1's guards rely on.
TRANSACTION_OPTIONS = _transaction_options()
# What an active W1 still cannot do; shown with readiness and in the matrix.
LIMITS = (
    "Test horses only. No writer yet revises or retires an assignment, so its template stays active for good: "
    "every move or ownership transfer of that horse away from that barn, and retiring that meal, is refused "
    "until one exists.",
    "Each assignment plans at most 14 days (15 occurrences) and is not extended: after its horizon the "
    "horse's hay tasks for that meal stop, and a second assignment for the same horse and meal is refused.",
    "A save that wrote nothing answers rejected to its sender, and its request id is finished: send a new one. A 409 is "
    "not known yet: its sender asks for its receipt again. Anyone else, or a sender no longer barn management or a "
    "trainer, gets 409.",
    "New assignments are closed (CREATE_OPEN): each is refused before it is claimed, because an instruction cannot "
    "yet be changed, ended or planned past 14 days. An assignment made earlier still reads back through its receipt.",
)
# FF-08-R003/R004: closed until an instruction can be changed, ended and planned past its first 14 days. Without those,
# a horse's hay tasks for the meal stop after the last planned day, and the meal can neither be switched on the
# ordinary way nor given another instruction. Not an environment switch: only the change that adds them opens it.
CREATE_OPEN = False

# (collection, keys, options). Every W1 record also has a deterministic _id.
INDEXES: Tuple[Tuple[str, Tuple[Tuple[str, int], ...], Dict[str, Any]], ...] = (
    # One feed task template per horse and meal, legacy or W1. A concurrent
    # legacy switch-on and a W1 assignment cannot both commit.
    ("task_templates", (("tenant_id", 1), ("barn_id", 1), ("feed_horse_id", 1), ("feed_template_id", 1)),
     {"name": "care_w1_feed_assignment_unique", "unique": True,
      "partialFilterExpression": {"category": "feed", "feed_horse_id": {"$type": "string"},
                                  "feed_template_id": {"$type": "string"}}}),
    # One planned occurrence per W1 template and instant.
    ("tasks", (("tenant_id", 1), ("barn_id", 1), ("template_id", 1), ("scheduled_at", 1)),
     {"name": "care_w1_occurrence_unique", "unique": True,
      "partialFilterExpression": {w1.MARKER: {"$type": "string"}}}),
    # One assignment binding per horse and meal.
    ("care_instruction_bindings", (("tenant_id", 1), ("barn_id", 1), ("horse_id", 1), ("feed_template_id", 1)),
     {"name": "care_w1_binding_unique", "unique": True}),
)

# Reviewed participant evidence that no runtime check can observe. A missing
# entry keeps W1 held; each names the change that made the participant safe.
PARTICIPANT_EVIDENCE: Dict[str, Optional[str]] = {
    # Legacy writers that could change a W1 template or its tasks.
    "feed_view_and_switch": "routes/horse_feed + core/feed_schedule hold marked templates with 409 (PR #505)",
    "task_template_patch_delete": "task_engine PATCH/DELETE /task-templates hold marked templates (PR #505)",
    "rolling_materializer": "task_engine skips marked templates before the batch cap (PR #505)",
    "wizard_meal_delete": "routes/onboarding holds before deleting a meal a W1 template uses (PR #505)",
    "horse_move_release": "core/horse_moves holds a facility move with 409 while a marked template is active "
                          "(require_schedule_releasable, before any write), and _release_schedule never selects "
                          "a marked template (PR #531)",
}
SOURCE_RETIREMENT_EVIDENCE: Dict[str, Optional[str]] = {
    "meal_retirement": "core/feed_schedule.retire_meal and require_meal_retirable hold (PR #505)",
    "horse_departure": "No Horse lifecycle path other than the held facility move writes task_templates, so "
                       "nothing retires a W1 template's source underneath it (PR #531)",
}


def switch_on(env: Optional[Mapping[str, str]] = None) -> bool:
    return (os.environ if env is None else env).get(ENV) == "1"


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """For the capability matrix: open, switched on AND bound for a database here."""
    return CREATE_OPEN and switch_on(env) and bool(w1._W1_BINDINGS)


def _ref(statement: str) -> str:
    return hashlib.sha256(statement.encode()).hexdigest()


# ---------------------------------------------------------------- attempts

class AttemptView:
    """One transaction attempt's view: the guard and Identity see the same one."""
    __slots__ = ("_db", "_session", "ended", "__weakref__")

    def __init__(self, db, session):
        self._db, self._session, self.ended = db, session, False


def attempt_id(db, session, view) -> bytes:
    """Stable for one native transaction, different for every later one.

    The logical session id plus PyMongo's server-session transaction number,
    the same driver bridge Identity's care contract reads.
    """
    from bson import BSON

    if (type(view) is not AttemptView or view.ended or view._db is not db or view._session is not session
            or session.in_transaction is not True or session.has_ended is not False):
        raise RuntimeError("w1_attempt_view_mismatch")
    native = getattr(session, "delegate", session)
    number = getattr(getattr(native, "_server_session", None), "transaction_id", None)
    if not isinstance(number, int) or isinstance(number, bool) or number < 0:
        raise RuntimeError("w1_unbound_driver_transaction_identity")
    return bytes(BSON.encode({"lsid": session.session_id, "txn": number}))  # exactly bytes, not bson.BSON


@asynccontextmanager
async def transaction(db):
    """One native transaction attempt; yields (session, view).

    The caller resolves its decision inside this block, after the inner
    transaction block has committed, because the driver releases the server
    session when the session closes.
    """
    async with await db.client.start_session() as session:
        view = AttemptView(db, session)
        try:
            yield session, view
        finally:
            view.ended = True


# ---------------------------------------------------------------- readiness

async def install_indexes(db) -> List[str]:
    """Create the W1 indexes; returns the names that could not be created."""
    failed = []
    for collection, keys, options in INDEXES:
        try:
            await db[collection].create_index(list(keys), **options)
        except Exception:  # duplicates in existing data, or a conflicting index
            logger.exception("W1 index %s on %s could not be created", options["name"], collection)
            failed.append(options["name"])
    return failed


async def _indexes_present(db) -> List[str]:
    missing = []
    for collection, keys, options in INDEXES:
        info = (await db[collection].index_information()).get(options["name"])
        if (not info or [tuple(k) for k in info.get("key", [])] != [tuple(k) for k in keys]
                or info.get("unique") is not True or info.get("sparse")
                or any(info.get(option) is not None for option in ("collation", "expireAfterSeconds"))
                or info.get("partialFilterExpression") != options.get("partialFilterExpression")):
            missing.append(options["name"])
    return missing


def _identity_bound(db) -> Optional[str]:
    from core import account_memberships as memberships
    from core import recovery_care_editors as care

    policies = getattr(care, "_CARE_POLICIES", {}) or {}
    if not {"A1", "R1"} <= set(policies):
        return "identity_a1_r1_unbound"
    bindings = getattr(memberships, "_PRINCIPAL_BINDINGS", {}) or {}
    if not any(getattr(binding, "database", None) is db for binding in dict(bindings).values()):
        return "identity_principal_readiness_unbound"
    return None


async def evaluate(db, env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Every readiness contract with its evidence, or the reason it is missing."""
    import motor
    import pymongo

    contracts: Dict[str, Dict[str, Any]] = {}

    def record(name, evidence=None, missing=None):
        contracts[name] = {"satisfied": missing is None, "evidence": evidence, "missing": missing}

    hello = await db.command("hello")
    replica = hello.get("setName")
    versions = {"motor": motor.version, "pymongo": pymongo.version}
    if not isinstance(replica, str) or not replica:
        record("native_transaction", missing="No replica set, so no multi-document transactions")
    elif versions != DRIVER:
        record("native_transaction", missing=f"Driver {versions} is not the qualified {DRIVER}")
    else:
        record("native_transaction",
               f"Replica set {replica}; Motor {DRIVER['motor']} / PyMongo {DRIVER['pymongo']} native transactions; "
               "attempt identity = logical session id + transaction number")
    identity = _identity_bound(db)
    record("a1_r1", None if identity else "Identity A1/R1 policies registered (CARE_W1_AUTHORITY) and users-row "
           "principal readiness bound (IDENTITY_PRINCIPAL_READINESS)", identity)
    record("producer_receipt_guard",
           "The producer receipt is read in the transaction and is immutable once completed (only pending -> "
           "completed writes exist); the meal row it confirms is guarded by Identity's A1 row guard")
    record("canonical_proof_guard",
           "care_assignment_proofs is written only inside the A1 transaction, under a deterministic _id; "
           "R1 requires its authorization to be this operation's A1 decision")
    missing_indexes = await _indexes_present(db)
    record("g2_uniqueness", None if missing_indexes else
           "Unique indexes installed: " + ", ".join(options["name"] for _, _, options in INDEXES),
           ("Missing W1 indexes: " + ", ".join(missing_indexes)) if missing_indexes else None)
    pending = [k for k, v in PARTICIPANT_EVIDENCE.items() if not v]
    record("legacy_participants", None if pending else "; ".join(PARTICIPANT_EVIDENCE.values()),
           ("Legacy writers not yet participating: " + ", ".join(pending)) if pending else None)
    pending = [k for k, v in SOURCE_RETIREMENT_EVIDENCE.items() if not v]
    record("source_retirement", None if pending else "; ".join(SOURCE_RETIREMENT_EVIDENCE.values()),
           ("Source retirement not yet participating: " + ", ".join(pending)) if pending else None)
    record("shared_claim_guard",
           "W1 claims are inserted with guard revision Int64(0) and fenced by guard_domain_operation in the "
           "same transaction; its sender's check closes a claim only while that revision is still 0; no retention "
           "job deletes registered_editor_command_receipts")
    assert set(contracts) == w1.READINESS_CONTRACTS
    return {"switch_on": switch_on(env), "contracts": contracts,
            "ready": all(c["satisfied"] for c in contracts.values())}


async def bind(db, env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """Register W1 for this database when every contract holds; else the reason."""
    if not switch_on(env):
        return "switch_off"
    report = await evaluate(db, env)
    if not report["ready"]:
        return "; ".join(f"{name}: {c['missing']}" for name, c in report["contracts"].items() if not c["satisfied"])
    import motor.motor_asyncio

    evidence = {name: c["evidence"] for name, c in report["contracts"].items()}
    guard = commands._DomainGuardBinding(
        db=db, session_type=motor.motor_asyncio.AsyncIOMotorClientSession, attempt_id=attempt_id,
        contracts={"driver": _ref(evidence["native_transaction"]), "index": _ref(evidence["g2_uniqueness"]),
                   "participants": _ref(evidence["legacy_participants"]),
                   "retention": _ref(evidence["shared_claim_guard"]),
                   "revision_initialization": _ref(evidence["shared_claim_guard"] + " initialization")})
    commands._DOMAIN_GUARD_BINDINGS = tuple(
        b for b in commands._DOMAIN_GUARD_BINDINGS if getattr(b, "db", None) is not db) + (guard,)
    w1._W1_BINDINGS = tuple(b for b in w1._W1_BINDINGS if getattr(b, "database", None) is not db) + (
        w1._W1Binding(db, db.client, tuple(sorted((name, _ref(text)) for name, text in evidence.items()))),)
    return None


async def startup(db, env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """Startup only, while the switch is on: install the indexes, then bind."""
    if not switch_on(env):
        return "switch_off"
    await install_indexes(db)
    reason = await bind(db, env)
    if reason:
        logger.warning("Care W1 stays held: %s", reason)
    else:
        logger.info("Care W1 hay assignment is active for this database.")
    return reason


def active(db) -> bool:
    return any(getattr(b, "database", None) is db for b in w1._W1_BINDINGS)


# ---------------------------------------------------------------- transport

def _held(reason: str) -> HTTPException:
    # 404 so the editor-command framework answers "not currently available"
    # rather than "receipt pending"; GET /care/w1/readiness says why.
    return HTTPException(404, {"code": "care_w1_unavailable",
                               "message": "Versioned hay assignment is not available here yet.", "reason": reason})


async def _authorize(db, user, context):
    from core import barn_scope

    barn_scope.require_barn_lead(user, "Barn management or a trainer assigns care instructions")
    if not active(db):
        raise _held("w1_not_activated")
    if not CREATE_OPEN:   # before the claim, so an older screen or a direct call writes nothing either
        raise _held("create_not_open")
    if context.get("source_version") != SOURCE_VERSION or not context.get("subject_id") or not context.get("record_id"):
        raise HTTPException(422, "This assignment's context is not a hay assignment.")


async def _preflight(parsed, user, context, base_version):
    data = w1.HayAssignmentIn.model_validate(parsed)
    if (data.on is not True or base_version != "new" or context.get("subject_id") != data.horse_id
            or context.get("record_id") != data.meal_id):
        raise ValueError("The assignment does not match its horse and meal.")
    try:
        as_of = w1.utc(data.as_of)
        w1.due_instants(data)  # the bounded window, before anything is claimed
    except w1.CareAssignmentHeld as error:
        # A naive instant, an unknown zone or an unbounded window is the
        # client's input to fix (422), not a server fault.
        raise ValueError(str(error)) from error
    if abs(as_of - datetime.now(timezone.utc)) > AS_OF_TOLERANCE:
        raise ValueError("as_of must be the present time.")


def _principal(user):
    from core import recovery_care_editors as care
    return care.principal_context_from_authenticated_user(user)


async def _execute(db, parsed, request, user, context, base_version, request_id):
    """Freeze the plan, then one transaction: stage, commit, resolve.

    Every exception is swallowed by the editor-command framework, which then
    reads the original operation back through the receipt handler.
    """
    try:
        await _assign(db, parsed, request, user)
    except BaseException as error:
        # The framework hides this from the client by design; keep the cause.
        logger.warning("Care W1 assignment %s did not complete: %r", request_id, error, exc_info=True)
        raise


async def _assign(db, parsed, request, user):
    scope = commands.command_operation(request)
    data = w1.HayAssignmentIn.model_validate(parsed)
    source = await w1.resolve_confirmed_hay_source(
        db, barn_id=scope["receipt_key"]["barn_id"], meal_id=data.meal_id,
        reference=data.producer.model_dump(), original_input=data.producer_input, session=None)
    plan = w1.build_hay_plan(operation=scope, raw_data=dict(parsed), source=source)
    await commands.freeze_operation_plan(db, **scope, candidate_plan=plan)
    original = _principal(user)
    async with transaction(db) as (session, view):
        pending = None
        try:
            async with session.start_transaction(**TRANSACTION_OPTIONS):
                pending = await w1.stage_hay_assignment(db, original=original, operation=scope,
                                                        raw_data=dict(parsed), session=session, view=view)
        except BaseException as error:
            # Staging failed (the core already discarded its context and the
            # transaction aborted), or the commit itself failed. Neither
            # releases a result or retries; the receipt reads the durable
            # proof, if any, under the reader's fresh R1 authority.
            if pending is not None:
                w1.resolve_hay_decision(db, pending=pending, session=session, outcome=_commit_outcome(error))
            raise
        w1.resolve_hay_decision(db, pending=pending, session=session, outcome="committed")


def _commit_outcome(error) -> str:
    """Aborted only when the driver says the transaction did not commit.

    Anything else after staging (an unknown-commit label, a cancellation or a
    timeout while the commit was in flight) may have landed, so it is unknown.
    """
    labels = getattr(error, "has_error_label", None)
    if callable(labels) and labels("TransientTransactionError") and not labels("UnknownTransactionCommitResult"):
        return "aborted"
    return "unknown"


async def _receipt(db, user, locator, expected_fingerprint=None):
    """The saved assignment, or "rejected" once it is certain this save wrote nothing and never can."""
    try:
        answer = await _saved_receipt(db, user, locator, expected_fingerprint)
    except Exception:
        answer = await _close_unsaved(db, user, locator, expected_fingerprint)
        if answer is None:
            raise
        return answer
    if locator["actor_id"] == user.get("id"):
        from core import care_hay_notices
        version_id = answer["response"]["result"]["version_id"]
        try:
            version = await db.care_instruction_versions.find_one({"id": version_id, "barn_id": locator["barn_id"]},
                                                                  {"_id": 0, "horse_id": 1})
            await care_hay_notices.owe(db, barn_id=locator["barn_id"], version_id=version_id,
                                       horse_id=version["horse_id"], actor=user)
            await care_hay_notices.settle(db, barn_id=locator["barn_id"], version_id=version_id)
        except Exception as error:   # the save stands; what it owes is tried again at the next check or read
            logger.warning("Care W1 owner notice for %s was not written: %r", locator["request_id"], error)
    return answer


NOT_SAVED = "care_hay_not_saved"   # a closed claim's code, so receipt counts can tell it apart


async def _close_unsaved(db, user, locator, expected_fingerprint=None):
    """Settle the sender's own save when it wrote nothing, so their form can be used again; None when that is not certain.

    The transaction that saves an assignment raises its claim's guard revision from 0 together with every record it
    writes. A claim still pending at 0 has saved nothing, and closing it changes the row a save still running must
    raise, so that save fails. A check for a request that never arrived leaves a closed claim, so a late copy fails too.
    """
    from pymongo.errors import DuplicateKeyError
    from pymongo.write_concern import WriteConcern

    from core import barn_scope

    if (locator != commands.identity(user, w1.ADAPTER, w1.ACTION, locator["request_id"])
            or barn_scope.role_of(user) not in barn_scope.BARN_LEAD_ROLES):
        return None
    # Majority: told "nothing was saved", the person sends it again, so a failover must not lose this.
    claims = db[commands.COLLECTION].with_options(write_concern=WriteConcern("majority"))
    if expected_fingerprint is None:   # a check, not the save itself
        try:
            await claims.insert_one({
                **locator, "context": {"adapter": w1.ADAPTER, "subject_id": None, "record_id": None,
                                       "source_version": SOURCE_VERSION},
                "fingerprint": _ref("never arrived"), "base_version": "new", "state": "rejected",
                "rejection_code": NOT_SAVED, "started_at": datetime.now(timezone.utc).isoformat()})
        except DuplicateKeyError:
            pass
    # Read first: the same request id sent with other data settles nothing.
    await commands.read_domain_operation(db, locator=locator, session=None, expected_fingerprint=expected_fingerprint)
    await claims.update_one({**locator, "state": "pending", commands._DOMAIN_GUARD_REVISION: 0},
                            {"$set": {"state": "rejected", "rejection_code": NOT_SAVED,
                                      "closed_at": datetime.now(timezone.utc).isoformat()}})
    found = await commands.read_domain_operation(db, locator=locator, session=None,
                                                 expected_fingerprint=expected_fingerprint)
    return {"operation": found["scope"], "response": {"state": "rejected"}} if found["state"] == "rejected" else None


async def _saved_receipt(db, user, locator, expected_fingerprint=None):
    """R1: the reader's current authority over the original operation's proof."""
    original = _principal(user)
    async with transaction(db) as (session, view):
        pending = None
        try:
            async with session.start_transaction(**TRANSACTION_OPTIONS):
                operation = await commands.read_domain_operation(db, locator=locator, session=session,
                                                                 expected_fingerprint=expected_fingerprint)
                pending = await w1.prepare_hay_receipt(db, original_reader=original, locator=locator,
                                                       session=session, view=view)
        except BaseException as error:
            if pending is not None:
                w1.resolve_hay_decision(db, pending=pending, session=session, outcome=_commit_outcome(error))
            raise
        result = w1.resolve_hay_decision(db, pending=pending, session=session, outcome="committed")
    return {"operation": operation["scope"], "response": {"state": "completed", "result": result}}


def build_router(*, db, get_current_user) -> APIRouter:
    """The W1 command, its receipt and an operator readiness view."""
    router = APIRouter(tags=["care-w1"])
    fields = set(w1.HayAssignmentIn.model_fields)

    async def authorize(db_, user, context):
        await _authorize(db, user, context)

    async def execute(parsed, request, user, context, base_version, request_id):
        await _execute(db, parsed, request, user, context, base_version, request_id)

    async def receipt(db_, user, locator, expected_fingerprint=None):
        return await _receipt(db, user, locator, expected_fingerprint)

    commands.register_editor_command(
        router, db=db, get_current_user=get_current_user, adapter=w1.ADAPTER, action=w1.ACTION,
        model=dict, data_fields=fields, authorize=authorize, preflight=_preflight, execute=execute,
        receipt_handler=receipt, initialize_guard_revision=True)

    async def horse_for_lead(user, horse_id):
        from core import barn_scope
        from core.horse_scope import horse_read_filter

        barn_scope.require_barn_lead(user, "Barn management or a trainer reads care instructions")
        horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}))
        if not horse:
            raise HTTPException(404, "Horse not found")
        return horse

    @router.get("/care/w1/horses/{horse_id}/instructions")
    async def read_instructions(horse_id: str, response: Response, user=Depends(get_current_user)):
        """Each meal's versioned hay instruction for one horse: now, next and before, and whether one can start."""
        from core import care_hay_view

        horse = await horse_for_lead(user, horse_id)
        response.headers["Cache-Control"] = "no-store"
        return await care_hay_view.instructions_view(db, user=user, horse=horse)

    @router.get("/care/w1/horses/{horse_id}/instructions/{meal_id}/preview")
    async def preview_instruction(horse_id: str, meal_id: str, response: Response, start: str = "", end: str = "",
                                  time: str = "", before: str = "30", after: str = "120",
                                  user=Depends(get_current_user)):
        """The exact feedings these dates and time would plan, or the field to change. Saves nothing."""
        from core import care_hay_view

        horse = await horse_for_lead(user, horse_id)
        response.headers["Cache-Control"] = "no-store"
        return await care_hay_view.preview(db, user=user, horse=horse, meal_id=meal_id, start=start, end=end,
                                           local_time=time, before=before, after=after)

    @router.get("/care/w1/readiness")
    async def readiness(response: Response, user=Depends(get_current_user)):
        from core.permissions import require_platform_role

        # Environment detail (replica set, driver, evidence): platform operators
        # on a privileged session only (role, MFA and session windows).
        require_platform_role(user, "super_admin", "platform_admin")
        response.headers["Cache-Control"] = "no-store"
        report = await evaluate(db)
        return {**report, "active": active(db), "limits": list(LIMITS)}

    return router
