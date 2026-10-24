"""Canonical admin action identity, proof and reconciliation (P01-E2, R-487-01).

The Founder-approved D-08a contract for a fail-closed action reads: persist
intent before a mutation, link its outcome by stable action identity, preserve
safe before/after evidence and reconcile uncertainty; aliases use the same
contract; a retry must not repeat an effect (FOUNDER_DECISIONS_APPROVED.md,
18 Oct 2026). The editor aliases meet it through ``core.editor_commands``.
This module gives the canonical routes the same guarantees without changing
their request bodies.

Identity
    A request names its action with an ``Idempotency-Key`` header (6 to 128
    of A-Z a-z 0-9 ``_`` ``-``). Without one the server mints a key and
    returns it on every answer, including an uncertain one, so the caller
    confirms the action with it instead of repeating it. An alias passes its
    editor receipt id instead (``alias_key``). The claim id is a digest of the
    actor, the action, the target and the key. The same key with different
    input is refused (409 ``admin_action_mismatch``). One claim carries one
    ``action_id`` for every attempt.

Proof
    Each single-record write stamps
    ``_editor_command_proofs["admin_action:<claim>"]`` in the same atomic
    update as the effect (under an alias, the alias's own receipt key, which
    the alias already writes in that update). That field is the one every read serializer already
    strips (``core.helpers.clean``, ``USER_SECRET_FIELDS``, the facility
    response). Whether an uncertain write landed is read from the record,
    never inferred from a missing row.

Retry under the same identity
    * completed: the receipt is rebuilt by the idempotent ``complete`` step and
      returned with ``replayed``; the effect never runs again. A lost outcome
      row is settled then by a resolution row.
    * another attempt holds the lease: 409 ``admin_action_in_progress``,
      nothing done.
    * an earlier attempt was uncertain or never finished: the proof is read.
      Landed: ``complete`` (ledger row keyed to the claim, receipt) and a
      ``resolution`` audit row on the same ``action_id``. Unreadable: 409
      ``admin_action_unresolved``, held. Absent: the write runs again under
      the same ``action_id``; it is keyed to the claim, so it cannot apply twice.

    A request under a new identity first settles any earlier uncertain claim
    on the same target whose proof is present, so a desired-state no-op never
    hides a landed write that still lacks its ledger row and outcome.

Re-derivations
    Payout backfill, Stripe resync, recovery rewrap and the starter reset have
    no single-record proof. Their effect is an idempotent re-derivation (the
    same Stripe read, the same payout ids, keys already current, an empty
    workspace), so a retry runs it again under the same ``action_id`` and their
    ledger rows are keyed to the claim.

Ordering between two different identities on one record is unchanged: each
applies or is refused on its own terms.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from fastapi import HTTPException, Request
from pymongo.errors import DuplicateKeyError

from core import audit

logger = logging.getLogger(__name__)

HEADER = "Idempotency-Key"
COLLECTION = "admin_action_claims"
PROOF_FIELD = "_editor_command_proofs"
LEASE_SECONDS = 120
_KEY = re.compile(r"^[A-Za-z0-9_-]{6,128}$")

RUNNING, OPEN, UNCERTAIN, COMPLETED = "running", "open", "uncertain", "completed"

# Set by the editor alias around its call into the canonical handler: the
# alias's own receipt id is the identity, so both contracts name one action.
alias_key: ContextVar[Optional[str]] = ContextVar("admin_action_alias_key", default=None)


class NoEffect(Exception):
    """Raised by ``prepare`` when the target already holds the desired state.
    Nothing is applied, no audit row is written (unchanged behaviour), and the
    claim is released, so a later request under the same key evaluates again."""

    def __init__(self, receipt: Dict[str, Any]):
        super().__init__("no effect")
        self.receipt = receipt


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat()


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _storable(value: Any) -> Any:
    """A plan or evidence value round-trips through JSON (no ids, no objects)."""
    return json.loads(json.dumps(value, default=str))


def request_key(request: Optional[Request]) -> Tuple[str, bool]:
    """The caller's identity for this action and whether the caller supplied it."""
    supplied = alias_key.get()
    if supplied:
        return supplied, True
    raw = request.headers.get(HEADER) if request is not None else None
    if raw is not None:
        raw = raw.strip()
        if not _KEY.match(raw):
            raise HTTPException(422, {"code": "admin_action_key_invalid",
                                      "message": f"{HEADER} must be 6 to 128 letters, digits, '-' or '_'."})
        return raw, True
    return "srv_" + uuid.uuid4().hex, False


# ---------------------------------------------------------------------------
# Claim store. Production always uses the application database. A test double
# that is not a Motor database gets an in-process store, only under APP_ENV=test.
# ---------------------------------------------------------------------------

class _Result:
    def __init__(self, matched: int):
        self.matched_count = matched
        self.acknowledged = True


class _Cursor:
    def __init__(self, rows: List[Dict[str, Any]]):
        self.rows = rows

    async def to_list(self, length=None):
        return [dict(r) for r in self.rows[: length or len(self.rows)]]


class _MemoryClaims:
    def __init__(self):
        self.rows: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def _match(row: Dict[str, Any], query: Dict[str, Any]) -> bool:
        return all(row.get(k) == v for k, v in query.items())

    async def find_one(self, query, projection=None):
        row = next((r for r in self.rows.values() if self._match(r, query)), None)
        return dict(row) if row else None

    async def insert_one(self, doc):
        if doc["_id"] in self.rows:
            raise DuplicateKeyError("duplicate claim")
        self.rows[doc["_id"]] = json.loads(json.dumps(doc, default=str))
        return _Result(1)

    async def update_one(self, query, update):
        for row in self.rows.values():
            if self._match(row, query):
                row.update(_storable(update.get("$set") or {}))
                for k, v in (update.get("$inc") or {}).items():
                    row[k] = int(row.get(k) or 0) + v
                return _Result(1)
        return _Result(0)

    def find(self, query, projection=None):
        return _Cursor([r for r in self.rows.values() if self._match(r, query)])


_MEMORY: Dict[int, Tuple[Any, _MemoryClaims]] = {}


def _unwrap(db: Any) -> Any:
    """The database behind ``core.admin_editor_commands.GuardedDB``. Read from the
    instance dict only: a Motor database answers ANY attribute with a collection
    of that name, so ``getattr(db, "raw")`` would return a collection."""
    return (getattr(db, "__dict__", None) or {}).get("raw", db)


def _store(db: Any):
    raw = _unwrap(db)
    try:
        from motor.motor_asyncio import AsyncIOMotorDatabase
        is_motor = isinstance(raw, AsyncIOMotorDatabase)
    except ImportError:  # pragma: no cover
        is_motor = False
    if not is_motor and (os.environ.get("APP_ENV") or "").strip().lower() == "test":
        held = _MEMORY.get(id(raw))
        if held is None or held[0] is not raw:
            held = _MEMORY[id(raw)] = (raw, _MemoryClaims())
        return held[1]
    return raw[COLLECTION]


# ---------------------------------------------------------------------------
# What a handler's callbacks see
# ---------------------------------------------------------------------------

class _Resolution:
    """Stands in for the audit handle while a landed action is completed."""

    def __init__(self, action_id: str):
        self.action_id = action_id
        self.operation_id = None
        self.metadata: Dict[str, Any] = {}
        self.external_started_at = None

    def note(self, **metadata: Any) -> None:
        self.metadata.update(metadata)


class Attempt:
    def __init__(self, claim: Dict[str, Any], key: str):
        self.claim_id: str = claim["_id"]
        # An alias names the action by its receipt id and already stamps
        # _editor_command_proofs[<receipt id>] in the same update, so the
        # canonical proof uses that key: one record, one proof (R-420-03).
        self.proof_key: str = claim.get("proof_key") or f"admin_action:{claim['_id']}"
        self.action_id: str = claim["action_id"]
        self.key = key
        self.plan: Dict[str, Any] = dict(claim.get("plan") or {})
        self.evidence: Dict[str, Any] = dict(claim.get("evidence") or {})
        self.handle: Any = None

    @property
    def proof_path(self) -> str:
        return f"{PROOF_FIELD}.{self.proof_key}"

    def stamp(self, update: Dict[str, Any]) -> Dict[str, Any]:
        """The update with this action's proof added to its ``$set``."""
        out = dict(update)
        out["$set"] = {**(update.get("$set") or {}),
                       self.proof_path: {"action_id": self.action_id, "at": _iso(_now())}}
        return out

    def absent(self) -> Dict[str, Any]:
        """Filter clause: this action has not been applied to the record yet."""
        return {self.proof_path: {"$exists": False}}

    def entry_id(self, prefix: str) -> str:
        """A deterministic row id for a ledger or review row of this action."""
        return f"{prefix}_{self.claim_id[:32]}"

    def note(self, **metadata: Any) -> None:
        if self.handle is not None:
            self.handle.note(**metadata)


def matched(result: Any) -> Optional[bool]:
    """False only when the store acknowledged an update that matched nothing."""
    count = getattr(result, "matched_count", None)
    return None if count is None else count > 0


async def insert_once(collection: Any, doc: Dict[str, Any]) -> bool:
    """Insert a row with a deterministic ``_id``; True when it is (now) stored.
    A duplicate key is the earlier attempt's row, not a second row."""
    try:
        await collection.insert_one(dict(doc))
    except DuplicateKeyError:
        pass
    return True


async def exists(collection: Any, query: Dict[str, Any]) -> Optional[bool]:
    try:
        return await collection.find_one(query, {"_id": 1}) is not None
    except Exception:
        logger.exception("admin action row read failed")
        return None


async def landed_on(collection: Any, query: Dict[str, Any], attempt: Attempt) -> Optional[bool]:
    """Read the record's proof: True landed, False absent, None unreadable."""
    try:
        return await collection.find_one({**query, attempt.proof_path: {"$exists": True}}, {"_id": 1}) is not None
    except Exception:
        logger.exception("admin action proof read failed claim=%s", attempt.claim_id)
        return None


# ---------------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------------

def _detail(code: str, message: str, claim: Optional[Dict[str, Any]], key: str, **extra: Any) -> Dict[str, Any]:
    return {"code": code, "message": message, "action_id": (claim or {}).get("action_id"),
            "idempotency_key": key, **extra}


def _mismatch(key):
    return HTTPException(409, _detail("admin_action_mismatch",
                                      "This Idempotency-Key belongs to a different request. Use a new key.", None, key))


def _in_progress(claim, key):
    return HTTPException(409, _detail("admin_action_in_progress",
                                      "This action is still being applied. Repeat it with the same Idempotency-Key "
                                      "in a moment; it will not be applied twice.", claim, key))


def _unresolved(claim, key):
    return HTTPException(409, _detail("admin_action_unresolved",
                                      "Whether this action was applied could not be read yet. Repeat it with the same "
                                      "Idempotency-Key later; do not use a new key.", claim, key))


def _uncertain(claim, key):
    return HTTPException(503, _detail("admin_action_uncertain",
                                      "This action may have been applied; its confirmation was lost. Repeat it with the "
                                      "same Idempotency-Key to confirm it. It will not be applied twice.",
                                      claim, key, audit_outcome="uncertain"))


def _store_unavailable(key):
    return HTTPException(503, {"code": "admin_action_store_unavailable",
                               "message": "The action record could not be saved, so nothing was applied. Try again.",
                               "idempotency_key": key})


# ---------------------------------------------------------------------------
# Claim transitions
# ---------------------------------------------------------------------------

async def _read(store, claim_id: str, key: str) -> Optional[Dict[str, Any]]:
    try:
        return await store.find_one({"_id": claim_id})
    except Exception as exc:
        logger.exception("admin action claim read failed")
        raise _store_unavailable(key) from exc


async def _take(store, claim: Dict[str, Any], key: str, now: datetime) -> Dict[str, Any]:
    """Hold an existing, unfinished claim under a new lease, or refuse."""
    if claim.get("state") == RUNNING and (claim.get("lease_until") or "") > _iso(now):
        raise _in_progress(claim, key)
    token = uuid.uuid4().hex
    try:
        await store.update_one(
            {"_id": claim["_id"], "lease": claim.get("lease")},
            {"$set": {"state": RUNNING, "lease": token,
                      "lease_until": _iso(now + timedelta(seconds=LEASE_SECONDS)), "updated_at": _iso(now)},
             "$inc": {"attempts": 1}})
        held = await store.find_one({"_id": claim["_id"]})
    except Exception as exc:
        logger.exception("admin action claim takeover failed")
        raise _store_unavailable(key) from exc
    if not held or held.get("lease") != token:
        raise _in_progress(claim, key)
    return held


async def _set(store, claim: Dict[str, Any], fields: Dict[str, Any]) -> bool:
    """Best-effort update under this attempt's lease; True when stored."""
    try:
        await store.update_one({"_id": claim["_id"], "lease": claim["lease"]},
                               {"$set": {**_storable(fields), "updated_at": _iso(_now())}})
        return True
    except Exception:
        logger.exception("admin action claim update failed claim=%s", claim["_id"])
        return False


async def _release(store, claim, state: str, attempt: Optional[Attempt] = None) -> None:
    fields: Dict[str, Any] = {"state": state, "lease": None, "lease_until": None}
    if attempt is not None:
        fields["evidence"] = attempt.evidence
    await _set(store, claim, fields)


async def _finish(store, claim, attempt: Attempt, *, outcome: Optional[str], recorded: Optional[bool]) -> None:
    await _set(store, claim, {"state": COMPLETED, "lease": None, "lease_until": None, "unresolved": None,
                              "evidence": attempt.evidence, "outcome": outcome, "outcome_recorded": recorded,
                              "completed_at": _iso(_now())})


# ---------------------------------------------------------------------------
# The runner
# ---------------------------------------------------------------------------

Prepare = Callable[[], Awaitable[Dict[str, Any]]]
Effect = Callable[[Attempt], Awaitable[Optional[bool]]]
Complete = Callable[[Attempt], Awaitable[Dict[str, Any]]]
Landed = Optional[Callable[[Attempt], Awaitable[Optional[bool]]]]


async def run(db: Any, *, request: Optional[Request], user: Optional[Dict[str, Any]], action: str,
              resource_type: str, resource_id: Optional[str], payload: Any,
              prepare: Prepare, effect: Effect, complete: Complete, landed: Landed) -> Dict[str, Any]:
    """Run one canonical fail-closed action under a durable identity.

    ``prepare()`` checks the current state and returns the plan: ``intent`` is
    the intent row's safe before evidence; the rest is stored on the claim so a
    retry writes exactly the same values (no free text). It raises
    ``HTTPException`` to refuse or ``NoEffect`` when nothing is needed.
    ``effect(attempt)`` performs the domain write, stamped with
    ``attempt.stamp``; it returns False when the write was acknowledged and
    matched nothing. ``complete(attempt)`` runs the idempotent remainder
    (ledger rows keyed with ``attempt.entry_id``) and returns the receipt; it
    also rebuilds the receipt on a replay. ``landed(attempt)`` reads the
    record's proof; None marks a re-derivation action.
    """
    key, supplied = request_key(request)
    actor_id = (user or {}).get("id")
    claim_id = _digest({"actor": actor_id, "action": action, "type": resource_type, "id": resource_id, "key": key})
    fingerprint = _digest(payload)
    store = _store(db)
    target = f"{action}|{resource_type}|{resource_id}"
    now = _now()
    ctx = {"db": db, "store": store, "user": user, "request": request, "action": action,
           "resource_type": resource_type, "resource_id": resource_id, "complete": complete, "key": key}

    claim = await _read(store, claim_id, key)
    fresh = claim is None
    if fresh:
        claim = {"_id": claim_id, "action": action, "resource_type": resource_type, "resource_id": resource_id,
                 "actor_id": actor_id, "fingerprint": fingerprint, "key_supplied": supplied,
                 "proof_key": alias_key.get() or f"admin_action:{claim_id}",
                 "action_id": uuid.uuid4().hex, "state": RUNNING, "lease": uuid.uuid4().hex,
                 "lease_until": _iso(now + timedelta(seconds=LEASE_SECONDS)), "attempts": 1,
                 "unresolved": target, "plan": None, "evidence": {}, "created_at": _iso(now)}
        try:
            await store.insert_one(dict(claim))
        except DuplicateKeyError:
            fresh = False
            claim = await _read(store, claim_id, key)
        except Exception as exc:
            logger.exception("admin action claim insert failed")
            raise _store_unavailable(key) from exc
    if not fresh:
        if claim.get("fingerprint") != fingerprint:
            raise _mismatch(key)
        if claim.get("state") == COMPLETED:
            return await _replay(ctx, claim)
        claim = await _take(store, claim, key, now)
    attempt = Attempt(claim, key)

    if not fresh and landed is not None:
        found = await landed(attempt)
        if found is None:
            await _release(store, claim, UNCERTAIN)
            raise _unresolved(claim, key)
        if found:
            return await _settle(ctx, claim, attempt)

    if landed is not None:
        await _settle_siblings(ctx, target, claim_id, landed)

    try:
        plan = await prepare()
    except NoEffect as done:
        await _release(store, claim, OPEN)
        return {**done.receipt, "idempotency_key": key}
    except HTTPException:
        if not fresh and landed is not None and await landed(attempt):
            return await _settle(ctx, claim, attempt)
        await _release(store, claim, OPEN)
        raise
    if attempt.plan:
        plan = {**plan, **attempt.plan}  # a retry writes the first attempt's values
    else:
        attempt.plan = _storable(plan)
        if not await _set(store, claim, {"plan": attempt.plan}):
            raise _store_unavailable(key)

    intent = {**(attempt.plan.get("intent") or {}), "claim_id": claim_id, "idempotency_key_supplied": supplied,
              "attempt": int(claim.get("attempts") or 1)}
    try:
        async with audit.required_action(action=action, user=user, request=request, resource_type=resource_type,
                                         resource_id=resource_id, metadata=intent,
                                         action_id=attempt.action_id) as act:
            attempt.handle = act
            act.effect_started()
            try:
                applied = await effect(attempt)
            except HTTPException:
                # A refusal raised by the write itself (a provider read refused, an
                # acknowledged compare-and-set that matched nothing) applied nothing.
                act.no_effect()
                raise
            if applied is False:
                if not (landed is not None and await landed(attempt)):
                    act.no_effect()
                    raise HTTPException(409, _detail(
                        "admin_action_target_changed",
                        "The record changed before this action could be saved; nothing was applied. "
                        "Review the current record and try again.", claim, key))
                act.note(applied_by_earlier_attempt=True)
            receipt = await complete(attempt)
    except Exception as exc:
        started = attempt.handle is not None and attempt.handle.external_started_at
        if not started:  # the intent was refused, or the refusal came before any effect
            await _release(store, claim, OPEN, attempt)
            raise
        await _release(store, claim, UNCERTAIN, attempt)
        raise _uncertain(claim, key) from exc
    await _finish(store, claim, attempt, outcome=act.outcome, recorded=act.outcome_recorded)
    return {**receipt, **act.summary(), "idempotency_key": key}


async def _settle(ctx: Dict[str, Any], claim: Dict[str, Any], attempt: Attempt) -> Dict[str, Any]:
    """The effect is proven: finish what the lost attempt did not, and settle it."""
    store, key = ctx["store"], ctx["key"]
    resolution = _Resolution(attempt.action_id)
    attempt.handle = resolution
    try:
        receipt = await ctx["complete"](attempt)
    except Exception as exc:
        await _release(store, claim, UNCERTAIN, attempt)
        raise _uncertain(claim, key) from exc
    recorded = await audit.record_resolution(
        action=ctx["action"], action_id=attempt.action_id, user=ctx["user"], request=ctx["request"],
        resource_type=ctx["resource_type"], resource_id=ctx["resource_id"],
        metadata={**resolution.metadata, "claim_id": attempt.claim_id})
    if recorded:
        await _finish(store, claim, attempt, outcome="success", recorded=True)
    else:
        await _release(store, claim, UNCERTAIN, attempt)
    return {**receipt, "audit_action_id": attempt.action_id, "audit_intent_recorded": True,
            "audit_outcome": "success", "audit_outcome_recorded": recorded, "reconciled": True,
            "idempotency_key": key}


async def _replay(ctx: Dict[str, Any], claim: Dict[str, Any]) -> Dict[str, Any]:
    """A completed action answered again: the receipt, never the effect."""
    attempt = Attempt(claim, ctx["key"])
    attempt.handle = _Resolution(attempt.action_id)
    receipt = await ctx["complete"](attempt)
    recorded = claim.get("outcome_recorded")
    if recorded is not True and claim.get("outcome"):
        # The outcome row was lost after the effect. If it reached the store after
        # all, it is found; otherwise the resolution row (one per action) is written.
        status = await audit.outcome_status(attempt.action_id)
        recorded = status.get("audit_outcome_recorded") is True or await audit.record_resolution(
            action=ctx["action"], action_id=attempt.action_id, user=ctx["user"], request=ctx["request"],
            resource_type=ctx["resource_type"], resource_id=ctx["resource_id"],
            metadata={"claim_id": attempt.claim_id, "outcome_row_lost": True})
        if recorded:
            try:
                await ctx["store"].update_one({"_id": claim["_id"]}, {"$set": {"outcome_recorded": True}})
            except Exception:
                logger.exception("admin action claim update failed claim=%s", claim["_id"])
    return {**receipt, "audit_action_id": attempt.action_id, "audit_intent_recorded": True,
            "audit_outcome": claim.get("outcome"), "audit_outcome_recorded": recorded, "replayed": True,
            "idempotency_key": ctx["key"]}


async def _settle_siblings(ctx: Dict[str, Any], target: str, own_id: str, landed) -> None:
    """Before a new identity acts on a record, settle an earlier uncertain one."""
    store = ctx["store"]
    try:
        rows = await store.find({"unresolved": target}).to_list(20)
    except Exception as exc:
        logger.exception("admin action sibling read failed")
        raise _store_unavailable(ctx["key"]) from exc
    now = _now()
    for row in rows:
        if row["_id"] == own_id or row.get("state") not in (UNCERTAIN, RUNNING):
            continue
        if row.get("state") == RUNNING and (row.get("lease_until") or "") > _iso(now):
            continue
        try:
            held = await _take(store, row, ctx["key"], now)
        except HTTPException:
            continue  # another request is settling it
        sibling = Attempt(held, ctx["key"])
        found = await landed(sibling)
        if found is None:
            await _release(store, held, UNCERTAIN)
            raise _unresolved(held, ctx["key"])
        if found:
            await _settle(ctx, held, sibling)
        else:
            await _release(store, held, UNCERTAIN)
