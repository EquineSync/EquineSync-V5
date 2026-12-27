"""Canonical admin action identity, proof and reconciliation (P01-E2, R-487 / R-487-D).

The Founder-approved D-08a contract for a fail-closed action reads: persist
intent before a mutation, link its outcome by stable action identity, preserve
safe before/after evidence and reconcile uncertainty; aliases use the same
contract; a retry must not repeat an effect (FOUNDER_DECISIONS_APPROVED.md,
18 Oct 2026). This module gives a canonical route that contract without
changing its request body. A route is under it once core.audit_policy lists it
in ``_D08A_ACTION_SUBTYPE``. An editor alias is to reach it through the
canonical handler and pass its own receipt id as the identity; the support ticket
and facility aliases do (core/admin_editor_commands.ALIAS_MAP), the user aliases not yet.

Identity (R-487-D08)
    ``Idempotency-Key`` (6 to 128 of A-Z a-z 0-9 ``_`` ``-``) names the action and
    is required: the caller holds it before anything happens, so a lost answer
    never strands a retry. A request without one is refused with 428 before any
    claim, audit row or effect. The claim id digests the actor, the action, the
    target and the key; the same key with different input is refused (409
    ``admin_action_mismatch``). One claim has one ``action_id`` for every attempt
    and records the initiating actor.

Authority (R-487-D01)
    The route's own gates run before ``run``; ``authorize`` (the target-level
    check, where a route has one) runs inside ``run`` before ANY other path:
    a replay or a reconciliation is refused exactly as a fresh request would be.

One plan, one owner (R-487-D02, D04)
    The claim is held by a lease. Every transition (storing the plan, marking
    the effect as started, settling) is a compare-and-set on the holder's lease
    token that must match; a holder whose lease was taken over is fenced and
    applies nothing. The first stored plan is immutable and every later attempt
    adopts it; completion reads only the plan and the initiating actor, never
    the request that happens to trigger it.

Proof and fencing (R-487-D03)
    A single-record write is filtered on its own proof being absent and stamps
    ``_editor_command_proofs[<proof key>]`` in the same update (an alias's receipt
    key under an alias). The field is internal: ``core.helpers`` strips it, and a
    route that returns whole records another way must leave it out. A write
    delivered late, after the action already applied, matches nothing,
    whatever else changed in between.

Order between different keys (G2)
    Every claim has a fixed order from the moment it is first stored: its
    ``created_at`` (microseconds always written), then its id. ``stamp`` saves that
    order beside the proof, under the action's order group, in the same update, and
    ``absent`` refuses a record that already carries the same or a later order for
    the group. So an older action whose write arrives after a newer one landed
    matches nothing, whether or not the newer one ever saw the older claim. Proof
    absent and a later order present, in one read, means the action can never land:
    its claim is closed (``superseded``), a resolution row says it was not applied,
    and its key gets 409 ``admin_action_not_applied``. Only a landed write orders: an action that is
    merely admitted, or that fails, cancels nothing.
    The group is the action's own name unless the route names one; routes that
    write the same fields of one record must name one shared group. An action that only
    appends, and so can undo nothing (a ticket note), passes ``ordered=False``: it is
    fenced on its own proof alone, and neither saves an order nor is refused by one.
    Limits: it orders writes made through this runner only, and by the clock of the
    server that stored each claim. Two servers whose clocks disagree by N seconds
    can order two actions less than N seconds apart either way (one still wins
    whole), and after an action stored by the fast one, the slow one's actions on
    that record are refused, new keys included, until its clock has passed it.
    A record whose proof field holds something other than a mapping cannot be
    written or read here, so its actions are held; no code stores that.

Retry under the same identity
    * completed: ``receipt`` rebuilds the answer read-only (no domain write);
      a lost outcome row is settled by a resolution row.
    * held by a live lease: 409 ``admin_action_in_progress``, nothing done.
    * effect never started: the action runs (preconditions checked again).
    * effect possibly started: the record's proof is read. Landed: the bounded
      completion runs from the stored plan and a resolution row links to the
      same ``action_id`` (initiating and resolving actors both recorded).
      Unreadable: 409 ``admin_action_unresolved``, held. Absent: the fenced
      write runs again under the same ``action_id``. Absent with a later order on
      the record: 409 ``admin_action_not_applied``, closed.

Confirmed completion (G2)
    Success is answered only once the claim is known to be stored ``completed``: by
    the acknowledged write, or by reading the exact claim back when the write was
    not confirmed. Otherwise the answer is 503 ``admin_action_uncertain``, carrying
    the audit outcome as it was recorded, and the claim is released once so the same
    key settles it from the record's proof without a second write. A retry whose
    resolution row could not be stored is answered the same way.

Re-derivations (R-487-D06)
    An action with no single-record proof (a re-read from Stripe, say) passes
    ``landed=None``. Its effect awaits ``attempt.begin()`` just before it can change
    something, and returns its result, a mapping, which is saved on the claim under
    the holder's lease. Every answer, the first one included, is built from that
    saved result. ``begin`` renews the lease, so a holder that was taken over while
    it read stops there. Anything raised before or by ``begin`` applied nothing, and
    frees the key while this attempt still holds the claim; a retry that took it over
    has already left it held. From then until the result is saved, any failure (a refusal, a
    result whose save is not confirmed) leaves the action held: 503
    ``admin_action_uncertain`` with the refusal's own words as ``reason``, then
    409 ``admin_action_unresolved`` under the same key, never run again
    automatically; the operator checks the current state and sends a new key to run
    it again. Once the result is saved, the same key completes the action from it.

Siblings (R-487-D05)
    Before a new identity acts on a record it reads every unsettled claim of the
    same action on that record (no page cap) and settles those whose proof is
    present; a claim that cannot be read or taken is an explicit held answer. This
    is for the older action's history, not for order: it passes over a claim whose
    lease is live or whose effect is not marked yet, and the order above covers
    those.
    A route can name other actions on the same record in ``settles`` (a hold and
    its lift), and their claims are then settled too, each under its own stored
    action name. The route's ``complete`` and ``landed`` run for them, so they must
    take what differs between those actions from the plan. An order group alone
    settles nothing: routes that share one can complete differently.

Closing an alias's receipt (issue 1953)
    An editor command never runs a request twice, so an alias's claim that is left
    open is of no use to anyone and its receipt would stay pending. It is sealed
    when nothing was applied and nothing can be:
    - refused before its write, or its one write matched nothing: no effect marker
      and no live lease. The marker is stored under the lease before a write can
      start, so the seal and a late original exclude each other;
    - never recorded: no claim exists, and a sealed one is inserted under the same
      identity. A late original finds it and is refused;
    - superseded: the order on the record already stops the write for good.
    A live lease, a write that started without an answer, and anything unread stay
    as they are. Direct requests are never sealed: their key can be sent again.
    ``NoEffect`` releases a direct request's claim, which would look refused although
    the command succeeded. So an alias's ``NoEffect`` ends its claim in ``NO_CHANGE``
    instead (G6): its write never started, and it is never sealed.

Stored data (N-487-D01)
    The claim keeps the fingerprint, the initiating actor's id and platform
    role, the plan (timestamps, ids, before evidence, and the reason strings a
    financial ledger row records, which the intent audit row already carries)
    and sanitized evidence for a replay. A re-derivation's claim also keeps its
    result (record ids, statuses, amounts and dates). It never keeps a note body, a
    review note or changed contact values: an effect takes those from its own
    request, whose fingerprint the claim pins. No retention rule yet.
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
# R-487-D07-04: who owns an action key, per actor: the editor-alias protocol or
# the direct protocol. One document per (actor, key), inserted under a unique
# _id, so ownership is decided by the server, never by a read-then-write.
KEYS_COLLECTION = "admin_action_keys"
ALIAS_PROTOCOL, DIRECT_PROTOCOL = "editor_alias", "direct"
EDITOR_RECEIPTS = "registered_editor_command_receipts"  # core.editor_commands.COLLECTION
PROOF_FIELD = "_editor_command_proofs"
LEASE_SECONDS = 120
_KEY = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
_GROUP = re.compile(r"^[a-z0-9_]{1,64}$")  # it names a field inside PROOF_FIELD, so no dots

RUNNING, OPEN, UNCERTAIN, COMPLETED = "running", "open", "uncertain", "completed"
# R-487-D07: terminal, an alias's claims only: nothing of the action was applied and nothing
# can be. Written by the runner when the intent is refused, and by ``seal_unapplied`` and
# ``seal_unrecorded`` (see "Closing an alias's receipt"). Every later transition refuses it.
SEALED = "sealed_no_effect"
# G2: a later action on the record landed first, so this one can never apply. Only an alias's moves on, to SEALED.
SUPERSEDED = "superseded"
# G6: terminal, an alias's claims only: the record already held what the action asks for (``NoEffect``), so it
# answered with nothing written and its write never started. It keeps the status it read (``no_change_status``) and
# no other field of the record. No seal takes it, and an alias that asks again is answered the same.
NO_CHANGE = "completed_no_change"
STATES = frozenset({RUNNING, OPEN, UNCERTAIN, COMPLETED, SEALED, SUPERSEDED, NO_CHANGE})
NOT_APPLIED_SCHEMA = "admin_action_not_applied/v1"
NOT_APPLIED_REASON = "intent_refused"
# Why a claim is sealed; its receipt repeats it (core.editor_commands holds the same list).
REFUSED_REASON, UNRECORDED_REASON, SUPERSEDED_REASON = "refused_before_write", "never_recorded", "superseded"
NOT_APPLIED_REASONS = frozenset({NOT_APPLIED_REASON, REFUSED_REASON, UNRECORDED_REASON, SUPERSEDED_REASON})
# The input digest of a claim made by ``seal_unrecorded``: the input is not known there.
UNKNOWN_INPUT = "0" * 64

# Decision 3 of the 17 Dec 2026 admin plan: an action that could not be recorded first is not performed, and the
# person is told what did not happen and why, in the action's own words, then what to do next. One that went
# through and lost only its closing record is said to be done, and not to be repeated.
TRY_AGAIN = ("Wait a minute and try once more. If it is refused again, stop: the audit notice at the top of the "
             "Admin Portal shows recent audit failures.")
DONE_ONCE = "Only its closing record couldn't be saved. It is done: don't run it again."


class Words:
    """An action's own words for decision 3. ``blocked`` says what did not happen and why, for example
    "The account's status wasn't refreshed from Stripe, because we couldn't record the action. Nothing was
    changed."; ``done`` says what did, for example "The account's status was refreshed from Stripe."."""

    def __init__(self, *, blocked: str, done: str):
        self.blocked = f"{blocked} {TRY_AGAIN}"
        self.done = f"{done} {DONE_ONCE}"

# Set by the editor alias around its call into the canonical handler: the
# alias's own receipt id is the identity, so both contracts name one action.
alias_key: ContextVar[Optional[str]] = ContextVar("admin_action_alias_key", default=None)
# R-487-D07: the editor half of the closed association (receipt_id, request_id,
# adapter, action, actor_id, barn_id, editor_fingerprint, context, base_version),
# frozen by the alias from the acknowledged stored receipt row after admission.
alias_binding: ContextVar[Optional[Any]] = ContextVar("admin_action_alias_binding", default=None)

_EDITOR_FIELDS = ("receipt_id", "request_id", "adapter", "action", "actor_id", "barn_id",
                  "editor_fingerprint", "context", "base_version")


class NotAppliedWitness(audit.AuditUnavailable):
    """R-487-D07: the alias's intent was refused before any effect and the claim
    is confirmed sealed (exact readback). Carries the full witness: the stored
    association plus the schema and the exact persisted reason and seal time.
    An ``AuditUnavailable``, so an uncaught one still answers 503."""

    def __init__(self, refused: audit.AuditUnavailable, witness: Dict[str, Any]):
        super().__init__(refused.action, action_id=refused.action_id)
        self.before_effect = True
        self.witness = json.loads(json.dumps(witness))


def _plain(value: Any) -> Any:
    """A frozen binding (mapping proxies) as plain JSON values."""
    if hasattr(value, "items"):
        return {k: _plain(v) for k, v in value.items()}
    return value


def association(binding: Any, claim: Dict[str, Any]) -> Dict[str, Any]:
    """The closed sixteen-field association: the alias's editor half plus the
    canonical half copied from the claim. Fixed key order, so the stored embedded
    document compares exactly."""
    editor = _plain(binding)
    return {**{k: editor[k] for k in _EDITOR_FIELDS},
            "claim_id": claim["_id"], "action_id": claim["action_id"], "canonical_action": claim["action"],
            "resource_type": claim["resource_type"], "resource_id": claim["resource_id"],
            "canonical_fingerprint": claim["fingerprint"], "proof_key": claim["proof_key"]}


def witness_of(claim: Dict[str, Any]) -> Dict[str, Any]:
    """The witness: the unchanged association plus the schema and the exact
    persisted terminal fields (never regenerated)."""
    return {"schema": NOT_APPLIED_SCHEMA, **claim["association"],
            "reason": claim["reason"], "sealed_at": claim["sealed_at"]}


class NoEffect(Exception):
    """Raised by ``prepare`` when the target already holds the desired state.
    Nothing is applied and no audit row is written (unchanged behaviour).
    ``status``: the target's state as ``prepare`` read it; an alias's claim keeps it
    (``NO_CHANGE``), so a replay says what the action found, not what holds now."""

    def __init__(self, receipt: Dict[str, Any], *, status: Optional[str] = None):
        super().__init__("no effect")
        self.receipt = receipt
        self.status = status


class Superseded(Exception):
    """Raised by ``landed_on``: this action's proof is absent and the record already
    carries a later order for its group, so this action can never land."""


class _Unproven(Exception):
    """What was applied is not known: a write matched nothing and the record's proof could
    not be read, or a re-derivation ran and the save of its result was not confirmed."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    """Fixed width: these are compared as text, and a plain isoformat drops a zero fraction."""
    return value.isoformat(timespec="microseconds")


def _group(action: str, named: Optional[str]) -> str:
    """The order group: the route's own name for it, or the action's."""
    group = named if named is not None else re.sub(r"[^a-z0-9_]", "_", action.lower())
    if not _GROUP.match(group):
        raise ValueError(f"order group must be 1 to 64 of a-z 0-9 _: {group!r}")
    return group


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def claim_identity(actor_id: Any, action: str, resource_type: str, resource_id: Any, key: str, *,
                   alias: bool) -> str:
    """The claim id. An editor alias's claims live in their own namespace
    (R-487-D07-04), so a direct request under the same key value can never
    create, take or complete the alias's claim, and the alias never meets a
    direct claim under its receipt id."""
    value = {"actor": actor_id, "action": action, "type": resource_type, "id": resource_id, "key": key}
    if alias:
        value["protocol"] = ALIAS_PROTOCOL
    return _digest(value)


def _storable(value: Any) -> Any:
    """A plan or evidence value round-trips through JSON (no ids, no objects)."""
    return json.loads(json.dumps(value, default=str))


def request_key(request: Optional[Request]) -> Tuple[str, bool]:
    """The caller's identity for this action (R-487-D08).

    The identity must be known to the caller BEFORE anything can happen, so that
    losing the whole answer never leaves a retry without it: an alias passes its
    own editor receipt id; a direct caller sends ``Idempotency-Key``. A request
    without one is refused (428 ``admin_action_key_required``) before any claim,
    audit row or effect; the refusal suggests a fresh key, and losing that answer
    is harmless because nothing was started."""
    supplied = alias_key.get()
    if supplied:
        return supplied, True
    raw = request.headers.get(HEADER) if request is not None else None
    if raw is None:
        raise HTTPException(428, {"code": "admin_action_key_required",
                                  "message": f"Send this action with an {HEADER} header that names it; repeat the same "
                                             "key to confirm it after a lost answer. Nothing was applied.",
                                  "suggested_key": "key_" + uuid.uuid4().hex})
    raw = raw.strip()
    if not _KEY.match(raw):
        raise HTTPException(422, {"code": "admin_action_key_invalid",
                                  "message": f"{HEADER} must be 6 to 128 letters, digits, '-' or '_'."})
    return raw, True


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
        return [dict(r) for r in (self.rows if length is None else self.rows[:length])]


class _MemoryClaims:
    def __init__(self):
        self.rows: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def _match(row: Dict[str, Any], query: Dict[str, Any]) -> bool:
        for k, v in query.items():
            if isinstance(v, dict) and "$in" in v:
                if row.get(k) not in v["$in"]:
                    return False
            elif isinstance(v, dict) and "$ne" in v:
                if row.get(k) == v["$ne"]:
                    return False
            elif row.get(k) != v:
                return False
        return True

    async def find_one(self, query, projection=None):
        row = next((r for r in self.rows.values() if self._match(r, query)), None)
        return dict(row) if row else None

    async def insert_one(self, doc):
        if doc["_id"] in self.rows:
            raise DuplicateKeyError("duplicate claim")
        self.rows[doc["_id"]] = _storable(doc)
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
_MEMORY_KEYS: Dict[int, Tuple[Any, _MemoryClaims]] = {}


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


def _key_store(db: Any):
    """The key-ownership collection, beside the claims (same selection rules)."""
    raw = _unwrap(db)
    try:
        from motor.motor_asyncio import AsyncIOMotorDatabase
        is_motor = isinstance(raw, AsyncIOMotorDatabase)
    except ImportError:  # pragma: no cover
        is_motor = False
    if not is_motor and (os.environ.get("APP_ENV") or "").strip().lower() == "test":
        held = _MEMORY_KEYS.get(id(raw))
        if held is None or held[0] is not raw:
            held = _MEMORY_KEYS[id(raw)] = (raw, _MemoryClaims())
        return held[1]
    return raw[KEYS_COLLECTION]


async def reserve_key(db: Any, actor_id: Any, key: str, protocol: str) -> str:
    """R-487-D07-04: claim ownership of ``key`` for ``actor_id`` under
    ``protocol`` by a unique insert, or read the owner that won. Returns the
    owning protocol; an unreadable or malformed owner raises (held, 503)."""
    store = _key_store(db)
    rid = "key_" + _digest({"actor": actor_id, "key": key})
    try:
        await store.insert_one({"_id": rid, "protocol": protocol, "created_at": _iso(_now())})
        return protocol
    except DuplicateKeyError:
        pass
    except Exception as exc:
        logger.exception("admin action key reservation failed")
        raise _store_unavailable(key) from exc
    try:
        row = await store.find_one({"_id": rid})
    except Exception as exc:
        logger.exception("admin action key reservation read failed")
        raise _store_unavailable(key) from exc
    owner = (row or {}).get("protocol")
    if owner not in (ALIAS_PROTOCOL, DIRECT_PROTOCOL):
        raise _store_unavailable(key)
    return owner


async def _names_editor_receipt(db: Any, key: str) -> bool:
    """Whether ``key`` is the id of a stored editor receipt (64-hex ids only).
    Unreadable: raises (held). A test double without the collection: False."""
    if not (len(key) == 64 and set(key) <= set("0123456789abcdef")):
        return False
    raw = _unwrap(db)
    try:
        receipts = raw[EDITOR_RECEIPTS]
    except Exception:
        if (os.environ.get("APP_ENV") or "").strip().lower() == "test":
            return False
        raise
    try:
        return bool(await receipts.find_one({"_id": key}, {"_id": 1}))
    except Exception as exc:
        logger.exception("admin action editor-receipt read failed")
        raise _store_unavailable(key) from exc


def _key_reserved(key):
    return HTTPException(409, _detail(
        "admin_action_unresolved",
        "This key names an editor action. Confirm it through its editor receipt; nothing was applied "
        "by this request. Use a new key for a direct action.", None, key))


# ---------------------------------------------------------------------------
# What a handler's callbacks see
# ---------------------------------------------------------------------------

class _Resolution:
    """Stands in for the audit handle while a landed action is completed or replayed."""

    def __init__(self, action_id: str):
        self.action_id = action_id
        self.operation_id = None
        self.metadata: Dict[str, Any] = {}
        self.external_started_at = None

    def note(self, **metadata: Any) -> None:
        self.metadata.update(metadata)


class Attempt:
    """One claim as a callback sees it.

    ``plan`` is the first attempt's stored plan; ``actor`` the initiating actor
    (id and platform role); ``same_input`` whether the request now running
    carries the claim's own input (False only while settling a sibling claim,
    whose completion must not read the current request)."""

    def __init__(self, claim: Dict[str, Any], key: str, *, same_input: bool):
        self.claim_id: str = claim["_id"]
        self.action_id: str = claim["action_id"]
        self.key = key
        self.same_input = same_input
        self.actor: Dict[str, Any] = dict(claim.get("actor") or {})
        self.plan: Dict[str, Any] = dict(claim.get("plan") or {})
        self.evidence: Dict[str, Any] = dict(claim.get("evidence") or {})
        self.result: Optional[Dict[str, Any]] = claim.get("result")  # a re-derivation's saved result
        # G6: an alias's claim that ended with nothing to change, and the status its read found.
        self.no_change: bool = claim.get("state") == NO_CHANGE
        self.no_change_status: Optional[str] = claim.get("no_change_status")
        self.begun = False
        # What an effect that returns False says instead of the general line: what changed, and what to do next.
        self.unapplied: Optional[str] = None
        self._renew: Optional[Callable[[], Awaitable[bool]]] = None
        # An alias names the action by its receipt id and already stamps
        # _editor_command_proofs[<receipt id>] in the same update, so the
        # canonical proof uses that key: one record, one proof (R-420-03).
        self.proof_key: str = claim.get("proof_key") or f"admin_action:{claim['_id']}"
        self.order: str = f"{claim['created_at']}|{claim['_id']}"
        self.order_key: Optional[str] = f"order_{claim['order_group']}" if claim["order_group"] else None  # None: unordered
        self.handle: Any = None

    @property
    def proof_path(self) -> str:
        return f"{PROOF_FIELD}.{self.proof_key}"

    @property
    def order_path(self) -> str:
        return f"{PROOF_FIELD}.{self.order_key}"

    def stamp(self, update: Dict[str, Any]) -> Dict[str, Any]:
        """The update with this action's proof and its order added to its ``$set``."""
        out = dict(update)
        out["$set"] = {**(update.get("$set") or {}),
                       self.proof_path: {"action_id": self.action_id, "at": _iso(_now())}}
        if self.order_key:
            out["$set"][self.order_path] = self.order
        return out

    def absent(self) -> Dict[str, Any]:
        """Filter clauses for EVERY single-record write: not applied yet (R-487-D03),
        and nothing later landed on the record in this group."""
        clauses: Dict[str, Any] = {self.proof_path: {"$exists": False}}
        if self.order_key:
            clauses[self.order_path] = {"$not": {"$gte": self.order}}
        return clauses

    async def begin(self) -> None:
        """A re-derivation awaits this just before the first step that can change anything:
        a failure after it no longer means that nothing was applied. It renews the lease, and
        refuses when another attempt has taken the claim."""
        if self._renew is not None and not await self._renew():
            raise _in_progress({"action_id": self.action_id}, self.key)
        self.begun = True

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
    A duplicate key is the earlier attempt's row, never overwritten."""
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
    """Read the record's proof: True landed, False absent, None unreadable or
    not this action's (held). A proof is a mapping that names this action: the
    canonical stamp carries ``action_id``; an alias's proof carries the same id
    as ``audit_action_id``. A present non-mapping (null included) or a proof of
    another action is never taken as landed. Proof absent with a later order for
    the same group, in the same read, raises ``Superseded``."""
    try:
        # Project the whole container: a dotted projection hides a present
        # non-mapping container (MongoDB omits it), which would read as absent.
        row = await collection.find_one(query, {"_id": 1, PROOF_FIELD: 1})
    except Exception:
        logger.exception("admin action proof read failed claim=%s", attempt.claim_id)
        return None
    if row is None or PROOF_FIELD not in row:
        return False
    container = row[PROOF_FIELD]
    if not isinstance(container, dict):
        return None  # a present container that is not a mapping (null included) is malformed
    if attempt.proof_key not in container:
        if attempt.order_key is None or attempt.order_key not in container:
            return False
        saved = container[attempt.order_key]
        if not isinstance(saved, str):
            return None
        if saved >= attempt.order:
            raise Superseded()
        return False
    proof = container[attempt.proof_key]
    if isinstance(proof, dict) and attempt.action_id in (proof.get("action_id"), proof.get("audit_action_id")):
        return True
    return None


# ---------------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------------

def _detail(code: str, message: str, claim: Optional[Dict[str, Any]], key: Optional[str], **extra: Any) -> Dict[str, Any]:
    return {"code": code, "message": message, "action_id": (claim or {}).get("action_id"),
            "idempotency_key": key, **extra}


def _mismatch(key):
    return HTTPException(409, _detail("admin_action_mismatch",
                                      "This Idempotency-Key belongs to a different request. Use a new key.", None, key))


def _not_applied(claim, key):
    return HTTPException(409, _detail("admin_action_not_applied",
                                      "This action was not applied and is closed. Send a new request to try again.",
                                      claim, key))


def _in_progress(claim, key):
    return HTTPException(409, _detail("admin_action_in_progress",
                                      "Another attempt may be applying this action. Repeat it with the same "
                                      "Idempotency-Key in a moment; it will not be applied twice.", claim, key))


def _unresolved(claim, key, message=None):
    return HTTPException(409, _detail("admin_action_unresolved", message or (
        "Whether this action was applied could not be confirmed yet. Repeat it with the same "
        "Idempotency-Key later; do not use a new key."), claim, key))


def _held_rederivation(claim, key):
    return _unresolved(claim, key, "This action may already have run and its result could not be confirmed, so it "
                                   "is not run again automatically. Check the current state; to run it again, send a "
                                   "new Idempotency-Key.")


def _sibling_unresolved(key):
    return HTTPException(409, _detail("admin_action_unresolved",
                                      "An earlier action on this record is still unconfirmed. Try again shortly "
                                      "with the same Idempotency-Key; this request applied nothing.", None, key))


def _uncertain(claim, key):
    return HTTPException(503, _detail("admin_action_uncertain",
                                      "This action may have been applied; its confirmation was lost. Repeat it with the "
                                      "same Idempotency-Key to confirm it. It will not be applied twice.",
                                      claim, key, audit_outcome="uncertain"))


def _stopped_rederivation(claim, key, reason):
    return HTTPException(503, _detail("admin_action_uncertain",
                                      "This action started and its result could not be confirmed, so some of it may have "
                                      "been applied. Repeat it with the same Idempotency-Key: it is not run again, and it "
                                      "answers with the result if that was saved. If it was not, check the current state "
                                      "and send a new key to run it again.",
                                      claim, key, audit_outcome="uncertain", **({"reason": reason} if reason else {})))


def _unconfirmed(claim, key, *, outcome, recorded, words: Optional[Words] = None):
    """The effect was applied and its completion could not be confirmed. The audit
    outcome is reported as it was recorded, not as ``uncertain``. An action with its
    own words (decision 3) says that it is done."""
    return HTTPException(503, _detail("admin_action_uncertain",
                                      words.done if words is not None else
                                      "This action may have been applied; its confirmation was lost. Repeat it with the "
                                      "same Idempotency-Key to confirm it. It will not be applied twice.",
                                      claim, key, audit_outcome=outcome, audit_outcome_recorded=recorded))


def _superseded(claim, key):
    return HTTPException(409, _detail("admin_action_not_applied",
                                      "Not applied. A later action on this record was saved first. Review the current "
                                      "record; to apply this one, send a new key.", claim, key))


def _store_unavailable(key):
    """It cannot say that nothing was applied: an earlier attempt under this key may have
    landed, and the record that would tell is the one that could not be read."""
    return HTTPException(503, {"code": "admin_action_store_unavailable",
                               "message": "The action record could not be read or saved, so this request applied nothing. "
                                          "An earlier attempt may have been applied: repeat it with the same "
                                          "Idempotency-Key, not a new one.",
                               "idempotency_key": key})


# ---------------------------------------------------------------------------
# Claim transitions: every one is a compare-and-set on the holder's lease.
# ---------------------------------------------------------------------------

async def _read(store, claim_id: str, key: str) -> Optional[Dict[str, Any]]:
    try:
        return await store.find_one({"_id": claim_id})
    except Exception as exc:
        logger.exception("admin action claim read failed")
        raise _store_unavailable(key) from exc


async def _cas(store, claim: Dict[str, Any], fields: Dict[str, Any], **conditions: Any) -> bool:
    """Update the claim only while ``claim['lease']`` still holds it (and the extra
    ``conditions`` match); True only for an acknowledged single match."""
    try:
        result = await store.update_one({"_id": claim["_id"], "lease": claim["lease"],
                                         "state": {"$ne": SEALED}, **conditions},
                                        {"$set": {**_storable(fields), "updated_at": _iso(_now())}})
    except Exception:
        logger.exception("admin action claim update failed claim=%s", claim["_id"])
        return False
    if matched(result):
        claim.update(_storable(fields))
        return True
    return False


async def _take(store, claim: Dict[str, Any], key: str, now: datetime) -> Dict[str, Any]:
    """Hold an existing, unfinished claim under a new lease, or refuse."""
    if claim.get("state") == SEALED:
        raise _not_applied(claim, key)
    if claim.get("state") == SUPERSEDED:
        raise _superseded(claim, key)
    if claim.get("state") == RUNNING and (claim.get("lease_until") or "") > _iso(now):
        raise _in_progress(claim, key)
    token = uuid.uuid4().hex
    try:
        result = await store.update_one(
            {"_id": claim["_id"], "lease": claim.get("lease"), "state": claim.get("state")},
            {"$set": {"state": RUNNING, "lease": token,
                      "lease_until": _iso(now + timedelta(seconds=LEASE_SECONDS)), "updated_at": _iso(now)},
             "$inc": {"attempts": 1}})
        held = await store.find_one({"_id": claim["_id"]}) if matched(result) is not False else None
    except Exception as exc:
        logger.exception("admin action claim takeover failed")
        # The new lease may be stored: give it back, or the next retry waits it out.
        await _release(store, {"_id": claim["_id"], "lease": token}, UNCERTAIN)
        raise _store_unavailable(key) from exc
    if not held or held.get("lease") != token:
        raise _in_progress(claim, key)
    return held


async def _release(store, claim, state: str, attempt: Optional[Attempt] = None, *, no_effect: bool = False) -> None:
    fields: Dict[str, Any] = {"state": state, "lease": None, "lease_until": None}
    if attempt is not None:
        fields["evidence"] = attempt.evidence
    if no_effect:  # proven: nothing of this action is on the record
        fields.update(effect_started_at=None, unresolved=None)
    await _cas(store, claim, fields)


async def _finish(store, claim, attempt: Attempt, *, outcome: Optional[str], recorded: Optional[bool]) -> bool:
    """Store the completion and say whether it is confirmed. An unconfirmed write is
    answered by the exact claim read back: only ``completed`` under this action's id
    counts. Otherwise the claim is released, once, so that a retry is not told the
    action is still in progress until the lease ends."""
    if await _cas(store, claim, {"state": COMPLETED, "lease": None, "lease_until": None, "unresolved": None,
                                 "evidence": attempt.evidence, "outcome": outcome, "outcome_recorded": recorded,
                                 "completed_at": _iso(_now())}):
        return True
    try:
        row = await store.find_one({"_id": claim["_id"]})
    except Exception:
        logger.exception("admin action completion readback failed claim=%s", claim["_id"])
        row = None
    if row and row.get("state") == COMPLETED and row.get("action_id") == claim["action_id"]:
        return True
    await _release(store, claim, UNCERTAIN, attempt)
    return False


async def _close_superseded(store, claim: Dict[str, Any]) -> None:
    """Close a claim that can never land. It does not need the lease: the order on a
    record only rises, so the fact stays true whoever holds the claim, and a holder
    still running is fenced by the cleared lease. If this write is lost, the next
    read of the claim reaches the same answer."""
    try:
        await store.update_one(
            {"_id": claim["_id"], "action_id": claim["action_id"], "state": {"$in": [RUNNING, OPEN, UNCERTAIN]}},
            {"$set": {"state": SUPERSEDED, "lease": None, "lease_until": None, "unresolved": None,
                      "updated_at": _iso(_now())}})
    except Exception:
        logger.exception("admin action supersede failed claim=%s", claim["_id"])


async def _end_superseded(ctx: Dict[str, Any], claim: Dict[str, Any]) -> None:
    """Close an earlier attempt's claim that can never land, after a resolution row that says
    so: its last audit row may read ``uncertain``. If the row is not stored the claim stays
    unsettled, for the next read to try again; the caller's answer is the same either way."""
    user = ctx["user"]
    if await audit.record_resolution(
            action=claim["action"], action_id=claim["action_id"], user=user, request=ctx["request"],
            resource_type=ctx["resource_type"], resource_id=ctx["resource_id"], applied=False,
            metadata={"claim_id": claim["_id"], "superseded": True,
                      "initiated_by": (claim.get("actor") or {}).get("id"), "resolved_by": (user or {}).get("id")}):
        await _close_superseded(ctx["store"], claim)
    else:
        await _release(ctx["store"], claim, UNCERTAIN)


# ---------------------------------------------------------------------------
# The runner
# ---------------------------------------------------------------------------

Authorize = Optional[Callable[[], Awaitable[None]]]
Prepare = Callable[[], Awaitable[Dict[str, Any]]]
Effect = Callable[[Attempt], Awaitable[Optional[bool]]]
Complete = Callable[[Attempt], Awaitable[Dict[str, Any]]]
Landed = Optional[Callable[[Attempt], Awaitable[Optional[bool]]]]


def _new_claim(claim_id: str, *, action: str, resource_type: str, resource_id: Any, actor: Dict[str, Any],
               fingerprint: str, proof_key: str, now: datetime) -> Dict[str, Any]:
    return {"_id": claim_id, "action": action, "resource_type": resource_type, "resource_id": resource_id,
            "actor": actor, "fingerprint": fingerprint, "proof_key": proof_key, "action_id": uuid.uuid4().hex,
            "unresolved": None, "plan": None, "effect_started_at": None, "evidence": {}, "created_at": _iso(now)}


async def run(db: Any, *, request: Optional[Request], user: Optional[Dict[str, Any]], action: str,
              resource_type: str, resource_id: Optional[str], payload: Any,
              prepare: Prepare, effect: Effect, complete: Complete, receipt: Complete, landed: Landed,
              authorize: Authorize = None, order_group: Optional[str] = None, ordered: bool = True,
              settles: Tuple[str, ...] = (), words: Optional[Words] = None) -> Dict[str, Any]:
    """Run one canonical fail-closed action under a durable identity.

    ``authorize()`` the current actor's target-level authority (every path).
    ``prepare()`` current preconditions and the plan: ``intent`` is the intent
    row's safe before evidence, the rest is stored once and adopted by every
    later attempt. It raises ``HTTPException`` to refuse or ``NoEffect``.
    ``effect(attempt)`` the domain write, filtered with ``attempt.absent()`` and
    stamped with ``attempt.stamp``; False when acknowledged with no match.
    ``complete(attempt)`` the bounded remainder (rows keyed with
    ``attempt.entry_id``, compare-and-set pointers), from ``attempt.plan`` and
    ``attempt.actor`` only, returning the receipt. ``receipt(attempt)`` the same
    answer rebuilt read-only for a replay. ``landed(attempt)`` the proof read;
    None marks a re-derivation, whose effect returns its result and whose answers
    read ``attempt.result``. ``order_group`` names the fields this action
    writes when another action writes them too (see "Order between different
    keys"); every such route must pass the same name. ``ordered=False`` is for an
    action that only appends. ``settles`` names the other
    actions whose unsettled claims on this record this one may settle (see
    "Siblings"): only actions with this same ``complete`` and ``landed``.
    ``words`` (decision 3) are the action's own: a refused intent answers with
    ``words.blocked``, and an action done whose closing record was lost answers
    with ``words.done`` (as ``notice`` beside a success).
    """
    group = _group(action, order_group) if ordered else None
    key, supplied = request_key(request)
    if authorize is not None:
        await authorize()
    actor = {"id": (user or {}).get("id"), "platform_role": (user or {}).get("platform_role")}
    alias = alias_key.get() is not None
    # R-487-D07-04: key ownership is decided before any claim, audit row or effect.
    # An alias owns its receipt id (reserved at admission and again here); a direct
    # request is refused when the key is owned by an alias or names a stored editor
    # receipt. The alias proceeds in its own claim namespace whoever owns the key.
    owner = await reserve_key(db, actor["id"], key, ALIAS_PROTOCOL if alias else DIRECT_PROTOCOL)
    if not alias and (owner != DIRECT_PROTOCOL or await _names_editor_receipt(db, key)):
        raise _key_reserved(key)
    claim_id = claim_identity(actor["id"], action, resource_type, resource_id, key, alias=alias)
    fingerprint = _digest(payload)
    store = _store(db)
    target = f"{action}|{resource_type}|{resource_id}"
    ctx = {"store": store, "user": user, "request": request, "resource_type": resource_type,
           "resource_id": resource_id, "complete": complete, "receipt": receipt, "landed": landed, "key": key,
           "words": words}

    now = _now()
    claim = await _read(store, claim_id, key)
    fresh = claim is None
    if fresh:
        claim = {**_new_claim(claim_id, action=action, resource_type=resource_type, resource_id=resource_id, actor=actor,
                              fingerprint=fingerprint, proof_key=alias_key.get() or f"admin_action:{claim_id}", now=now),
                 "key_supplied": supplied, "order_group": group, "state": RUNNING, "lease": uuid.uuid4().hex,
                 "lease_until": _iso(now + timedelta(seconds=LEASE_SECONDS)), "attempts": 1}
        binding = alias_binding.get()
        if binding is not None:
            claim["association"] = association(binding, claim)  # immutable from here on
        try:
            await store.insert_one(dict(claim))
        except DuplicateKeyError:
            fresh = False
            claim = await _read(store, claim_id, key)
        except Exception as exc:
            logger.exception("admin action claim insert failed")
            raise _store_unavailable(key) from exc
    bound = alias_binding.get()
    if not fresh:
        if bound is not None and claim.get("state") == SEALED:
            raise _not_applied(claim, key)  # before the input check: an unrecorded one does not know its input
        if claim.get("fingerprint") != fingerprint:
            raise _mismatch(key)
        if bound is None and "association" in claim:
            # R-487-D07-01: a claim created by an editor alias (any association,
            # even a malformed or null one) belongs to the alias protocol. A request
            # without an admitted alias binding never takes, releases, settles or
            # seals it: held before any audit row or effect.
            raise _unresolved(claim, key, "This key names an editor action. Confirm it through its "
                                          "editor receipt; nothing was applied by this request.")
        if bound is not None and claim.get("association") != association(bound, claim):
            # An alias claim's association is fixed at creation; anything else is held.
            raise _unresolved(claim, key)
        if claim.get("state") == COMPLETED:
            return await _replay(ctx, claim)
        if claim.get("state") == NO_CHANGE:
            return await _replay_no_change(ctx, claim)
        claim = await _take(store, claim, key, now)
    attempt = Attempt(claim, key, same_input=True)
    prior_started = bool(claim.get("effect_started_at"))

    if prior_started:
        if landed is None:
            if attempt.result is not None:
                return await _settle(ctx, claim, attempt)
            await _release(store, claim, UNCERTAIN)
            raise _held_rederivation(claim, key)
        try:
            found = await landed(attempt)
        except Superseded:
            await _end_superseded(ctx, claim)
            raise _superseded(claim, key)
        if found is None:
            await _release(store, claim, UNCERTAIN)
            raise _unresolved(claim, key)
        if found:
            return await _settle(ctx, claim, attempt)

    if landed is not None:
        try:
            for name in dict.fromkeys((action, *settles)):
                await _settle_siblings(ctx, f"{name}|{resource_type}|{resource_id}", claim_id)
        except HTTPException:
            await _release(store, claim, UNCERTAIN if prior_started else OPEN, no_effect=not prior_started)
            raise

    try:
        plan = await prepare()
    except NoEffect as done:
        if prior_started:
            # The desired state holds, but this action's own write was started and
            # its proof is absent: it may still land. Held, never a success.
            await _release(store, claim, UNCERTAIN)
            raise _unresolved(claim, key)
        if bound is not None:
            # G6: an alias's claim released OPEN with no marker would be sealed as refused; it ends in
            # NO_CHANGE, under the lease. Fenced out (another holder moved it on): held, never a success.
            if not await _cas(store, claim, {"state": NO_CHANGE, "lease": None, "lease_until": None,
                                             "effect_started_at": None, "unresolved": None,
                                             "no_change_status": done.status, "no_change_at": _iso(_now())}):
                raise _in_progress(claim, key)
            return {**done.receipt, "idempotency_key": key}
        await _release(store, claim, OPEN, no_effect=True)
        return {**done.receipt, "idempotency_key": key}
    except HTTPException:
        try:
            found = prior_started and await landed(attempt)
        except Superseded:
            await _end_superseded(ctx, claim)
            raise _superseded(claim, key)
        if found:
            return await _settle(ctx, claim, attempt)
        await _release(store, claim, UNCERTAIN if prior_started else OPEN, no_effect=not prior_started)
        raise
    except Exception:
        # A failed read, say. Nothing was started by this attempt: let a retry in at once.
        await _release(store, claim, UNCERTAIN if prior_started else OPEN, no_effect=not prior_started)
        raise
    if claim.get("plan") is not None:
        attempt.plan = dict(claim["plan"])  # immutable: every attempt writes the first plan
    else:
        stored = _storable(plan)
        if not await _cas(store, claim, {"plan": stored}, plan=None):
            # Fenced (another attempt owns the claim, and this release matches nothing) or not stored.
            await _release(store, claim, UNCERTAIN if prior_started else OPEN, no_effect=not prior_started)
            raise _in_progress(claim, key)
        attempt.plan = stored

    intent = {**(attempt.plan.get("intent") or {}), "claim_id": claim_id, "idempotency_key_supplied": supplied,
              "attempt": int(claim.get("attempts") or 1)}
    overtaken = False
    stopped_by: Optional[str] = None
    if landed is None:
        attempt._renew = lambda: _cas(store, claim, {"lease_until": _iso(_now() + timedelta(seconds=LEASE_SECONDS))})
    try:
        async with audit.required_action(action=action, user=user, request=request, resource_type=resource_type,
                                         resource_id=resource_id, metadata=intent,
                                         action_id=attempt.action_id) as act:
            attempt.handle = act
            # The effect is marked under the lease before it can start; a holder
            # fenced out by a takeover stops here (R-487-D04).
            if not await _cas(store, claim, {"effect_started_at": _iso(_now()), "unresolved": target}):
                raise _in_progress(claim, key)
            act.effect_started()
            try:
                applied = await effect(attempt)
            except Exception as stopped:
                # A refusal raised by the write itself (a provider read refused, an
                # acknowledged compare-and-set that matched nothing) applied nothing. So
                # did anything that stopped a re-derivation before it began; after that,
                # nothing is known to be absent.
                if attempt.begun:
                    logger.exception("admin action stopped after it began claim=%s", claim_id)
                    if isinstance(stopped, HTTPException) and isinstance(stopped.detail, str):
                        stopped_by = stopped.detail
                        act.note(stopped_by=stopped_by)
                elif landed is None or isinstance(stopped, HTTPException):
                    act.no_effect()
                raise
            if applied is False:
                try:
                    found = False if landed is None else await landed(attempt)
                except Superseded:
                    act.no_effect()
                    act.note(superseded=True)
                    overtaken = True
                    raise _superseded(claim, key)
                if found is None:
                    raise _Unproven()  # an earlier attempt may have landed: uncertain, never "nothing was applied"
                if not found:
                    act.no_effect()
                    raise HTTPException(409, _detail(
                        "admin_action_target_changed", attempt.unapplied or
                        "The record changed before this action could be saved; nothing was applied. "
                        "Read the record again, then send the action with a new Idempotency-Key.", claim, key))
                act.note(applied_by_earlier_attempt=True)
            if landed is None:
                if not isinstance(applied, dict):
                    raise TypeError("a re-derivation's effect returns its result")
                if not await _cas(store, claim, {"result": applied}):
                    raise _Unproven()  # it ran, and what it did is not known to be saved
                attempt.result = claim["result"]
            result = await complete(attempt)
    except Exception as exc:
        started = attempt.handle is not None and attempt.handle.external_started_at
        if (not started and attempt.handle is None and not prior_started and bound is not None
                and claim.get("association") is not None and claim["association"] == association(bound, claim)
                and isinstance(exc, audit.AuditUnavailable) and getattr(exc, "before_effect", False)):
            # R-487-D07: an alias's intent was refused before any effect. Seal under
            # this lease BEFORE any release; only a confirmed seal yields a witness.
            # Unconfirmed: the plain refusal, no release, no settlement, no retake.
            sealed = await _seal(store, claim)
            if sealed is not None:
                raise NotAppliedWitness(exc, witness_of(sealed)) from exc
            raise
        if overtaken:  # its "refused" outcome row is the closing one; if that was lost, a resolution row is
            if attempt.handle.outcome_recorded is True:
                await _close_superseded(store, claim)
            else:
                await _end_superseded(ctx, claim)
            raise
        if not started:  # the intent was refused, the holder was fenced, or nothing was applied
            await _release(store, claim, UNCERTAIN if prior_started else OPEN, attempt, no_effect=not prior_started)
            if (words is not None and not prior_started and type(exc) is audit.AuditUnavailable
                    and exc.before_effect and isinstance(exc.detail, dict)):
                # Its intent row was refused before anything ran: blocked, in the action's own words. An earlier
                # attempt that started keeps the generic answer, since it may have been applied.
                exc.detail = {**exc.detail, "message": words.blocked}
            raise
        await _release(store, claim, UNCERTAIN, attempt)
        if landed is None and attempt.result is None:
            raise _stopped_rederivation(claim, key, stopped_by) from exc
        raise _uncertain(claim, key) from exc
    if not await _finish(store, claim, attempt, outcome=act.outcome, recorded=act.outcome_recorded):
        raise _unconfirmed(claim, key, outcome=act.outcome, recorded=act.outcome_recorded, words=words)
    answer = {**result, **act.summary(), "idempotency_key": key}
    if words is not None and act.outcome_recorded is False:
        answer["notice"] = words.done  # done; only the outcome row was lost
    return answer


async def _seal(store, claim: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The seal compare-and-set (R-487-D07, v3 1a, ACK corrections 1 and 2).

    Requires the exact non-null lease, ``running``, no effect marker and the
    stored association unchanged; writes only the terminal state, the refusal
    reason, the seal time, the cleared lease and its expiry, and ``updated_at``.
    Only a request carrying the current admitted alias binding reaches it
    (R-487-D07-01). Whatever the
    write returns or raises, the exact claim is read back; the sealed row is
    returned only when every terminal field and the unchanged association are
    confirmed, else None (held)."""
    if not claim.get("lease"):
        return None
    sealed_at = _iso(_now())
    try:
        await store.update_one(
            {"_id": claim["_id"], "lease": claim["lease"], "state": RUNNING, "effect_started_at": None,
             "association": claim["association"]},
            {"$set": {"state": SEALED, "reason": NOT_APPLIED_REASON, "sealed_at": sealed_at,
                      "lease": None, "lease_until": None, "updated_at": sealed_at}})
    except Exception:
        logger.exception("admin action seal write raised; reading back claim=%s", claim["_id"])
    try:
        row = await store.find_one({"_id": claim["_id"]})
    except Exception:
        logger.exception("admin action seal readback failed claim=%s", claim["_id"])
        return None
    if (row and row.get("state") == SEALED and row.get("association") == claim["association"]
            and row.get("reason") == NOT_APPLIED_REASON
            and all(f in row and row[f] is None for f in ("effect_started_at", "lease", "lease_until"))
            and type(row.get("sealed_at")) is str and row["sealed_at"]):
        return row
    return None


async def seal_unapplied(store, claim: Dict[str, Any]) -> None:
    """Seal an alias's claim, read by the caller, when nothing of it was applied and
    nothing can be (see "Closing an alias's receipt"). The compare-and-set is on the
    state and lease that were read, so a holder that moved on since is never sealed.
    It answers nothing: the caller reads the claim again."""
    state, lease = claim.get("state"), claim.get("lease")
    if "association" not in claim or "effect_started_at" not in claim:
        return
    if state == SUPERSEDED:
        reason = SUPERSEDED_REASON
    elif claim["effect_started_at"] is None and (
            (state in (OPEN, UNCERTAIN) and lease is None)
            or (state == RUNNING and lease and (claim.get("lease_until") or "") <= _iso(_now()))):
        reason = REFUSED_REASON
    else:
        return
    sealed_at = _iso(_now())
    try:
        await store.update_one(
            {"_id": claim["_id"], "state": state, "lease": lease, "effect_started_at": claim["effect_started_at"],
             "association": claim["association"]},
            {"$set": {"state": SEALED, "reason": reason, "sealed_at": sealed_at, "unresolved": None,
                      "lease": None, "lease_until": None, "updated_at": sealed_at}})
    except Exception:
        logger.exception("admin action seal write raised claim=%s", claim["_id"])


async def seal_unrecorded(store, binding: Any, *, actor_id: Any, action: str, resource_type: str,
                          resource_id: Any) -> None:
    """Insert the sealed claim of an alias's action that stored none, under the identity
    its command would have used, only if none exists. The caller reads it back: whatever
    is stored then, this one or the original's, is the evidence."""
    now = _now()
    key = binding["receipt_id"]
    claim = _new_claim(claim_identity(actor_id, action, resource_type, resource_id, key, alias=True), action=action,
                       resource_type=resource_type, resource_id=resource_id, actor={"id": actor_id},
                       fingerprint=UNKNOWN_INPUT, proof_key=key, now=now)
    claim.update(state=SEALED, reason=UNRECORDED_REASON, sealed_at=_iso(now), lease=None, lease_until=None,
                 key_supplied=True, order_group=None, attempts=0, updated_at=_iso(now),
                 association=association(binding, claim))
    try:
        await store.insert_one(claim)
    except DuplicateKeyError:
        pass
    except Exception:
        logger.exception("admin action sealed insert raised claim=%s", claim["_id"])


async def _settle(ctx: Dict[str, Any], claim: Dict[str, Any], attempt: Attempt) -> Dict[str, Any]:
    """The effect is proven: finish what the lost attempt did not, from its own plan."""
    store, key, user = ctx["store"], ctx["key"], ctx["user"]
    resolution = _Resolution(attempt.action_id)
    attempt.handle = resolution
    try:
        result = await ctx["complete"](attempt)
    except Exception as exc:
        await _release(store, claim, UNCERTAIN, attempt)
        raise _uncertain(claim, key) from exc
    recorded = await audit.record_resolution(
        action=claim["action"], action_id=attempt.action_id, user=user, request=ctx["request"],
        resource_type=ctx["resource_type"], resource_id=ctx["resource_id"],
        metadata={**resolution.metadata, "claim_id": attempt.claim_id,
                  "initiated_by": attempt.actor.get("id"), "resolved_by": (user or {}).get("id")})
    if not recorded:
        await _release(store, claim, UNCERTAIN, attempt)
        raise _unconfirmed(claim, key, outcome="success", recorded=False, words=ctx["words"])
    if not await _finish(store, claim, attempt, outcome="success", recorded=True):
        raise _unconfirmed(claim, key, outcome="success", recorded=True, words=ctx["words"])
    return {**result, "audit_action_id": attempt.action_id, "audit_intent_recorded": True,
            "audit_outcome": "success", "audit_outcome_recorded": True, "reconciled": True,
            "idempotency_key": key}


async def _replay(ctx: Dict[str, Any], claim: Dict[str, Any]) -> Dict[str, Any]:
    """A completed action answered again: a read-only receipt, never a domain write."""
    attempt = Attempt(claim, ctx["key"], same_input=True)
    attempt.handle = _Resolution(attempt.action_id)
    result = await ctx["receipt"](attempt)
    recorded = claim.get("outcome_recorded")
    if recorded is not True and claim.get("outcome"):
        # The outcome row was lost after the effect. If it reached the store after
        # all, it is found; otherwise the resolution row (one per action) is written.
        status = await audit.outcome_status(attempt.action_id)
        # Attempts share one action id; an earlier attempt's refused outcome row
        # never confirms the completed attempt's success.
        own = status.get("audit_outcome_recorded") is True and status.get("audit_outcome") == claim.get("outcome")
        recorded = own or await audit.record_resolution(
            action=claim["action"], action_id=attempt.action_id, user=ctx["user"], request=ctx["request"],
            resource_type=ctx["resource_type"], resource_id=ctx["resource_id"],
            metadata={"claim_id": attempt.claim_id, "outcome_row_lost": True,
                      "initiated_by": attempt.actor.get("id"), "resolved_by": (ctx["user"] or {}).get("id")})
        if recorded:
            try:
                await ctx["store"].update_one({"_id": claim["_id"], "state": COMPLETED},
                                              {"$set": {"outcome_recorded": True}})
            except Exception:
                logger.exception("admin action claim update failed claim=%s", claim["_id"])
    answer = {**result, "audit_action_id": attempt.action_id, "audit_intent_recorded": True,
              "audit_outcome": claim.get("outcome"), "audit_outcome_recorded": recorded, "replayed": True,
              "idempotency_key": ctx["key"]}
    if ctx["words"] is not None and recorded is not True:
        answer["notice"] = ctx["words"].done  # done, and its closing record is still missing
    return answer


async def _replay_no_change(ctx: Dict[str, Any], claim: Dict[str, Any]) -> Dict[str, Any]:
    """G6: an alias's action that found nothing to change, answered again read-only. The route's
    ``receipt`` reads ``attempt.no_change`` and ``attempt.no_change_status``; nothing is written."""
    attempt = Attempt(claim, ctx["key"], same_input=True)
    return {**await ctx["receipt"](attempt), "replayed": True, "idempotency_key": ctx["key"]}


async def _settle_siblings(ctx: Dict[str, Any], target: str, own_id: str) -> None:
    """Before a new identity acts on a record, settle every earlier claim on it
    whose effect may have landed. The query selects unsettled claims only and
    reads all of them; one that cannot be read or taken is a held answer."""
    store, key, landed = ctx["store"], ctx["key"], ctx["landed"]
    try:
        rows = await store.find({"unresolved": target, "state": {"$in": [UNCERTAIN, RUNNING]}}).to_list(None)
    except Exception as exc:
        logger.exception("admin action sibling read failed")
        raise _store_unavailable(key) from exc
    now = _now()
    for row in rows:
        if row["_id"] == own_id:
            continue
        if row.get("state") == RUNNING and (row.get("lease_until") or "") > _iso(now):
            continue  # another request is applying its own action now
        try:
            held = await _take(store, row, key, now)
        except HTTPException:
            raise _sibling_unresolved(key)
        sibling = Attempt(held, key, same_input=False)
        if not held.get("effect_started_at"):
            await _release(store, held, OPEN, no_effect=True)
            continue
        try:
            found = await landed(sibling)
        except Superseded:
            await _end_superseded(ctx, held)
            continue
        if found is None:
            await _release(store, held, UNCERTAIN)
            raise _sibling_unresolved(key)
        if found:
            try:
                await _settle(ctx, held, sibling)
            except HTTPException:
                raise _sibling_unresolved(key)  # left uncertain: never act over it
        else:
            await _release(store, held, UNCERTAIN)
