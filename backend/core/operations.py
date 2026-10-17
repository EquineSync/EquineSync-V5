"""core/operations.py — a stable identity for a logical money operation (P01-E, D-08, R-420-01).

``audit.required_action`` gives every *attempt* a fresh ``action_id``. That is
right for the audit trail and wrong for retries: when the provider commits an
effect but its reply is lost, the operator's retry must not become a second
effect under a second id. This module adds the identity that survives the
retry, and (Codex R-420-D01..D04, second round) makes ownership of that
identity exclusive, fenced and conservative:

* the client names the logical operation (``operation_id``, required on the
  money actions). The same id with the same intent is the same operation.
* one row per operation in ``admin_operations`` (``_id`` = operation_id).
  Every claim — the first attempt, a retry, a reconciler's takeover — is an
  acknowledged compare-and-set on the row's **lease version** that mints a new
  **owner token**; two callers holding the same stale snapshot cannot both
  win, because the first winner's write changes the version the second
  compares against. Every ownership-sensitive write afterwards carries the
  token: before any effect a fenced write raises (nothing runs); after an
  effect a fenced write is logged and the handle marked, so an expired owner
  can never overwrite a newer owner's result.
* the **binding** of the operation — target, amounts, currency — and the
  **canonical provider request** of the first attempt are pinned once, read
  back, and never reselected; a failure to persist either admits no effect.
* states: ``intent`` (an attempt is running) → ``succeeded`` | ``refused`` |
  ``failed`` (no effect; a retry is allowed under the same id) |
  ``uncertain`` (an effect may exist, or is pending at the provider; replay is
  refused until reconciled) | ``reconciling`` (a reconciler owns it) |
  ``not_effected`` (reconciled: nothing at the provider; a retry is allowed) |
  ``provider_failed`` (the provider recorded a failed effect under this key; a
  new operation id is needed).
* a replay of a succeeded operation returns the stored receipt and makes no
  call; a replay while unresolved is refused with the reconciliation path.

An exception after ``effect_started()`` becomes an **uncertain receipt**
(HTTP 502 ``operation_uncertain``), never a bare 500. What counts as evidence
of the effect, and how the local ledger is completed, is the route module's
job; this module keeps the state honest and the ownership exclusive.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, AsyncIterator, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

logger = logging.getLogger(__name__)

COLLECTION = "admin_operations"
OPERATION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

STATE_INTENT = "intent"
STATE_SUCCEEDED = "succeeded"
STATE_REFUSED = "refused"
STATE_FAILED = "failed"
STATE_UNCERTAIN = "uncertain"
STATE_RECONCILING = "reconciling"
STATE_NOT_EFFECTED = "not_effected"
STATE_PROVIDER_FAILED = "provider_failed"
RETRYABLE_STATES = frozenset({STATE_REFUSED, STATE_FAILED, STATE_NOT_EFFECTED})
UNRESOLVED_STATES = frozenset({STATE_INTENT, STATE_UNCERTAIN, STATE_RECONCILING})
TERMINAL_NO_RETRY = frozenset({STATE_PROVIDER_FAILED})

# An attempt or a reconciliation that has been running longer than this is
# treated as abandoned by a reconciler (never by a new attempt). The lease
# version, not the clock, is what fences the abandoned owner afterwards.
STALE_OWNER_SECONDS = 900

# Free-text keys never kept in a stored receipt (the receipt is ids and amounts).
_RECEIPT_FREE_TEXT = frozenset({"reason", "note", "notes", "description", "review_note", "message"})
# Storage-internal keys never returned (BSON ids are not JSON and not part of the contract).
_RECEIPT_INTERNAL = frozenset({"_id"})


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: Optional[datetime] = None) -> str:
    return (dt or _now()).isoformat()


def fingerprint(action: str, actor_id: Optional[str], resource_id: Optional[str], params: Dict[str, Any]) -> str:
    """What makes two requests the same logical operation: the actor's stated
    intent, not values the server computed. Two deliberate credits of the same
    amount under two operation ids are two operations."""
    canon = json.dumps({"action": action, "actor": actor_id, "resource": resource_id, "params": params},
                       sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canon.encode()).hexdigest()


def idempotency_key(action: str, operation_id: str) -> str:
    return f"equinesync:{action}:{operation_id}"


def validate_operation_id(value: Any) -> str:
    if not isinstance(value, str) or not OPERATION_ID_RE.match(value):
        raise HTTPException(422, {"code": "operation_id_required",
                                  "message": "operation_id must be 8-64 characters of A-Z, a-z, 0-9, _ or -, chosen by "
                                             "the caller once per intended operation and reused on any retry."})
    return value


def json_safe(value: Any) -> Any:
    """Plain JSON only: BSON ids become strings, datetimes ISO strings, sets lists."""
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(v) for v in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def scrub_receipt(value: Any) -> Any:
    """Drop free-text and storage-internal keys recursively and make the rest JSON-safe:
    a receipt is identifiers, amounts and states (R-420-D07)."""
    if isinstance(value, dict):
        return {str(k): scrub_receipt(v) for k, v in value.items()
                if k not in _RECEIPT_FREE_TEXT and k not in _RECEIPT_INTERNAL}
    if isinstance(value, (list, tuple, set)):
        return [scrub_receipt(v) for v in value]
    return json_safe(value)


def _acknowledged(result: Any) -> bool:
    """True when the store acknowledged the write and it matched one row."""
    if result is None:
        return False
    if getattr(result, "acknowledged", True) is False:
        return False
    matched = getattr(result, "matched_count", None)
    if matched is None:
        raw = getattr(result, "raw_result", None)
        matched = (raw or {}).get("n") if isinstance(raw, dict) else None
    return bool(matched)


def is_stale(row: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    started = row.get("reconcile_started_at") if row.get("state") == STATE_RECONCILING else row.get("started_at")
    if not started:
        return True
    try:
        then = datetime.fromisoformat(str(started))
    except ValueError:
        return True
    return ((now or _now()) - then) > timedelta(seconds=STALE_OWNER_SECONDS)


class OperationRefused(HTTPException):
    """409: the operation id is already in use in a way that forbids a new attempt."""

    def __init__(self, code: str, operation_id: str, state: str, message: str, **extra: Any):
        super().__init__(status_code=409, detail=json_safe({"code": code, "operation_id": operation_id, "state": state,
                                                            "message": message, **extra}))


class OperationNotDurable(HTTPException):
    """503: the store did not acknowledge a write the operation needs before any effect."""

    def __init__(self, operation_id: str, what: str):
        super().__init__(status_code=503, detail={
            "code": "operation_not_durable", "operation_id": operation_id, "what": what,
            "message": f"The operation's {what} could not be stored, so nothing was performed. Retry with the same "
                       "operation_id once the store is healthy."})


class OperationUncertain(HTTPException):
    """502: an effect may have happened and its outcome is unknown. Reconcile; do not repeat."""

    def __init__(self, operation_id: str, action: str, audit_action_id: Optional[str], reconcile_path: str,
                 provider_ref: Optional[Dict[str, Any]], cause: str):
        super().__init__(status_code=502, detail=json_safe({
            "code": "operation_uncertain", "operation_id": operation_id, "action": action,
            "audit_action_id": audit_action_id, "provider_ref": provider_ref, "state": STATE_UNCERTAIN,
            "message": "The effect may have been performed; its outcome is not confirmed. Do not repeat this "
                       "operation. Reconcile it first, then retry with the same operation_id only if reconciliation "
                       "says it was not performed.",
            "reconcile": reconcile_path, "cause": cause,
        }))


class Operation:
    def __init__(self, db, row: Dict[str, Any], *, replay: bool, reconcile_path: str):
        self._db = db
        self.row = row
        self.id: str = row["_id"]
        self.action: str = row["action"]
        self.attempt: int = int(row.get("attempt") or 1)
        self.owner_token: Optional[str] = row.get("owner_token")
        self.replay = replay
        self.receipt: Optional[Dict[str, Any]] = row.get("receipt") if replay else None
        self.reconcile_path = reconcile_path
        self.idempotency_key = idempotency_key(self.action, self.id)
        self.effect_started_at: Optional[str] = None
        self.provider_ref: Optional[Dict[str, Any]] = row.get("provider_ref")
        self.audit_action_id: Optional[str] = None
        self.fenced = False
        self.deferred_state: Optional[str] = None
        self.deferred_fields: Dict[str, Any] = {}

    # --- the binding: pinned once, never reselected (R-420-D03) ---------------
    @property
    def context(self) -> Dict[str, Any]:
        return dict(self.row.get("context") or {})

    @property
    def pinned(self) -> bool:
        return bool(self.row.get("context"))

    def _owned(self) -> Dict[str, Any]:
        return {"_id": self.id, "owner_token": self.owner_token}

    # --- durable prerequisites (raise; nothing has happened yet) --------------
    async def _durable_set(self, fields: Dict[str, Any], what: str) -> None:
        try:
            result = await self._db[COLLECTION].update_one({**self._owned(), "state": STATE_INTENT},
                                                           {"$set": {**fields, "updated_at": _iso()}})
            if not _acknowledged(result):
                raise RuntimeError("not acknowledged or no longer owned")
            back = await self._db[COLLECTION].find_one({"_id": self.id})
            if not back or back.get("owner_token") != self.owner_token:
                raise RuntimeError("ownership lost")
            for k, v in fields.items():
                if back.get(k) != v:
                    raise RuntimeError(f"read-back of {k} differs")
        except HTTPException:
            raise
        except Exception as exc:
            logger.error("operation %s: %s not durable (%s)", self.id, what, type(exc).__name__)
            raise OperationNotDurable(self.id, what) from exc
        self.row.update(fields)

    async def bind_audit(self, action_id: str) -> None:
        """Record this attempt's audit action id on the attempt history (durable)."""
        self.audit_action_id = action_id
        attempts: List[Dict[str, Any]] = list(self.row.get("attempts") or [])
        if attempts and attempts[-1].get("attempt") == self.attempt:
            attempts[-1]["audit_action_id"] = action_id
        else:
            attempts.append({"attempt": self.attempt, "audit_action_id": action_id, "started_at": self.row.get("started_at")})
        # R-420-D08 (second round): the attempt's exact audit identity is declared on
        # the row before any effect, so a later read-back is by this id and no other.
        await self._durable_set({"attempts": attempts, "audit_action_id": action_id,
                                 "audit": {"audit_action_id": action_id, "audit_outcome_recorded": None}}, "attempt record")

    async def pin_context(self, **context: Any) -> Dict[str, Any]:
        """Pin the binding (target, amounts, currency) once. Later attempts get the
        pinned values back and must not reselect; a caller that wants a different
        binding needs a new operation id."""
        existing = self.row.get("context") or {}
        if existing:
            return dict(existing)
        await self._durable_set({"context": dict(context)}, "recovery context")
        return dict(context)

    async def pin_provider_request(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Pin the canonical provider request on the first attempt; later attempts
        replay it unchanged under the same idempotency key (R-420-D03)."""
        stored = self.row.get("provider_request")
        if stored:
            return stored
        await self._durable_set({"provider_request": request}, "provider request")
        return request

    # --- what the route tells the operation as it goes ---------------------
    def effect_started(self) -> None:
        """Immediately before the first call or write that can commit an effect."""
        self.effect_started_at = _iso()

    async def _fenced_set(self, fields: Dict[str, Any], what: str) -> bool:
        """A post-effect write that must not overwrite a newer owner's row."""
        try:
            result = await self._db[COLLECTION].update_one(self._owned(), {"$set": {**fields, "updated_at": _iso()}})
            if not _acknowledged(result):
                self.fenced = True
                logger.error("operation %s: %s write fenced (ownership moved)", self.id, what)
                return False
            self.row.update(fields)
            return True
        except Exception:
            logger.exception("operation %s: %s not persisted (kept in memory)", self.id, what)
            return False

    async def provider_effect(self, kind: str, ref_id: Optional[str], **extra: Any) -> None:
        """The provider reported an effect. Persist its reference at once so a
        later local failure can be completed from it without another provider call."""
        self.provider_ref = json_safe({"kind": kind, "id": ref_id, **extra})
        await self._fenced_set({"provider_ref": self.provider_ref, "provider_effect_at": _iso()}, "provider_ref")

    async def set_ledger_entry(self, ledger_id: Optional[str]) -> None:
        await self._fenced_set({"ledger_entry_id": ledger_id}, "ledger_entry_id")

    async def set_audit_summary(self, summary: Dict[str, Any]) -> None:
        """The attempt's audit identity and verification status, known only after
        the audit context has exited (R-420-D08); written only over this attempt's
        own declared identity, never over another attempt's."""
        try:
            result = await self._db[COLLECTION].update_one(
                {**self._owned(), "audit.audit_action_id": summary.get("audit_action_id")},
                {"$set": {"audit": json_safe(summary), "updated_at": _iso()}})
            if not _acknowledged(result):
                self.fenced = True
                logger.error("operation %s: audit summary write fenced (ownership or identity moved)", self.id)
                return
            self.row["audit"] = json_safe(summary)
        except Exception:
            logger.exception("operation %s: audit summary not persisted", self.id)

    def defer(self, state: str, **fields: Any) -> None:
        """End this attempt in ``state`` instead of ``succeeded`` on a normal exit:
        a provider result that is pending (``uncertain``) or failed
        (``provider_failed``) is not a success and must not be recorded as one."""
        self.deferred_state = state
        self.deferred_fields = json_safe(fields)

    def set_receipt(self, receipt: Dict[str, Any]) -> None:
        """The response a replay should return (free text and BSON stripped). Stored on success."""
        self.receipt = scrub_receipt(dict(receipt))

    def summary(self) -> Dict[str, Any]:
        return {"operation_id": self.id, "operation_attempt": self.attempt, "replayed": False}


async def load(db, operation_id: str) -> Optional[Dict[str, Any]]:
    row = await db[COLLECTION].find_one({"_id": operation_id})
    if row is None:
        return None
    # the key is the operation id by construction; a projection that drops _id must not lose it
    return {**row, "_id": operation_id}


async def _set_state(db, operation_id: str, state: str, owner_token: Optional[str] = None, **fields: Any) -> bool:
    """A terminal transition after the effect, fenced by the owner token when one is
    known. Its loss is logged, never raised: the row then stays in its owning
    state, which is the conservative reading."""
    predicate: Dict[str, Any] = {"_id": operation_id}
    if owner_token:
        predicate["owner_token"] = owner_token
    try:
        result = await db[COLLECTION].update_one(predicate, {"$set": json_safe({"state": state, "updated_at": _iso(), **fields})})
        ok = _acknowledged(result)
        if not ok:
            logger.error("operation %s: state %s not applied (fenced or missing)", operation_id, state)
        return ok
    except Exception:
        logger.exception("operation %s: state %s not persisted", operation_id, state)
        return False


async def _record_attempt_outcome(db, op: Operation, outcome: str) -> None:
    attempts = list(op.row.get("attempts") or [])
    if attempts and attempts[-1].get("attempt") == op.attempt:
        attempts[-1].update({"outcome": outcome, "finished_at": _iso()})
        op.row["attempts"] = attempts
        await op._fenced_set({"attempts": attempts}, "attempt outcome")


def _new_token() -> str:
    return uuid.uuid4().hex


def _with_history(prior: Dict[str, Any], field: str) -> List[Dict[str, Any]]:
    """The explicit history of a summary field: earlier attempts' / reconciliations'
    summaries, kept as history and never read as the current one (R-420-D08)."""
    history = list(prior.get(f"{field}_history") or [])
    current = prior.get(field)
    if isinstance(current, dict):
        history.append({**current, "lease_version": prior.get("lease_version")})
    return history


async def _claim_new(db, row: Dict[str, Any]) -> bool:
    """Insert the first attempt. True only when the store acknowledged the insert."""
    try:
        result = await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:
        return False
    if getattr(result, "acknowledged", True) is False:
        raise RuntimeError("insert not acknowledged")
    return True


async def _claim_retry(db, prior: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Compare-and-set the retry on the lease version: only the caller whose
    update matched the prior state, attempt and version owns attempt n+1
    (R-420-D01)."""
    attempt = int(prior.get("attempt") or 1) + 1
    version = int(prior.get("lease_version") or 0) + 1
    token = _new_token()
    started = _iso()
    attempts = list(prior.get("attempts") or []) + [{"attempt": attempt, "started_at": started}]
    fields = {"state": STATE_INTENT, "attempt": attempt, "started_at": started, "updated_at": started,
              "attempts": attempts, "owner_token": token, "lease_version": version,
              # the previous attempt's audit summary becomes history; the new attempt declares its own
              "audit": None, "audit_history": _with_history(prior, "audit")}
    result = await db[COLLECTION].update_one(
        {"_id": prior["_id"], "state": prior.get("state"), "attempt": prior.get("attempt"),
         "lease_version": prior.get("lease_version")}, {"$set": fields})
    if not _acknowledged(result):
        return None
    back = await load(db, prior["_id"])
    if not back or back.get("owner_token") != token:
        return None
    return back


@asynccontextmanager
async def operation(db, *, operation_id: str, action: str, user: Optional[Dict[str, Any]], resource_type: str,
                    resource_id: str, params: Dict[str, Any], reconcile_path: str) -> AsyncIterator[Operation]:
    """Claim (or resume) the logical operation, then run the attempt.

    * same id + same intent + ``succeeded``  → ``op.replay`` is True and
      ``op.receipt`` holds the stored response; the route returns it and
      performs nothing.
    * same id + different intent             → 409 ``operation_mismatch``.
    * ``intent`` / ``uncertain`` / ``reconciling`` → 409 with the reconcile path.
    * ``provider_failed``                    → 409; a new operation id is needed.
    * ``refused`` / ``failed`` / ``not_effected`` → a new attempt under the same
      id, admitted only by an acknowledged compare-and-set on the lease
      version; a lost race is 409.

    Inside the block the route calls ``op.effect_started()`` before the first
    committing call. An exception after that point is recorded ``uncertain``
    and surfaced as ``OperationUncertain`` (502); before it, ``refused`` (an
    HTTPException) or ``failed``, and the original exception propagates. A
    normal exit records ``succeeded`` unless the route deferred the attempt to
    another state (a pending or failed provider result).
    """
    operation_id = validate_operation_id(operation_id)
    actor_id = (user or {}).get("id")
    fp = fingerprint(action, actor_id, resource_id, params)
    row: Optional[Dict[str, Any]] = None
    prior = await load(db, operation_id)
    if prior is None:
        token = _new_token()
        candidate = {"_id": operation_id, "action": action, "actor_user_id": actor_id, "resource_type": resource_type,
                     "resource_id": resource_id, "fingerprint": fp, "params": params, "context": {},
                     "state": STATE_INTENT, "attempt": 1, "created_at": _iso(), "started_at": _iso(),
                     "attempts": [{"attempt": 1, "started_at": _iso()}], "owner_token": token, "lease_version": 1,
                     "idempotency_key": idempotency_key(action, operation_id)}
        try:
            claimed = await _claim_new(db, candidate)
        except Exception as exc:
            raise OperationNotDurable(operation_id, "claim") from exc
        if claimed:
            row = await load(db, operation_id) or candidate
            if row.get("state") != STATE_INTENT or row.get("owner_token") != token:
                raise OperationNotDurable(operation_id, "claim")
        else:
            prior = await load(db, operation_id)
    if row is None:
        if prior is None:
            raise OperationNotDurable(operation_id, "claim")
        if prior.get("fingerprint") != fp:
            raise OperationRefused("operation_mismatch", operation_id, prior.get("state", "?"),
                                   "This operation_id was already used for a different operation (other actor, "
                                   "target or parameters). Choose a new id for a new operation.")
        state = prior.get("state")
        if state == STATE_SUCCEEDED:
            yield Operation(db, prior, replay=True, reconcile_path=reconcile_path)
            return
        if state in UNRESOLVED_STATES:
            raise OperationRefused("operation_uncertain" if state == STATE_UNCERTAIN else "operation_in_progress",
                                   operation_id, state,
                                   "This operation may already have taken effect. Reconcile it before retrying.",
                                   reconcile=reconcile_path, provider_ref=prior.get("provider_ref"),
                                   audit_action_id=prior.get("audit_action_id"), started_at=prior.get("started_at"))
        if state in TERMINAL_NO_RETRY:
            raise OperationRefused("operation_provider_failed", operation_id, state,
                                   "The provider recorded a failed effect under this operation's key. A new "
                                   "operation_id is required for a new attempt.", provider_ref=prior.get("provider_ref"))
        try:
            row = await _claim_retry(db, prior)
        except Exception as exc:
            raise OperationNotDurable(operation_id, "claim") from exc
        if row is None:
            fresh = await load(db, operation_id) or prior
            raise OperationRefused("operation_in_progress", operation_id, fresh.get("state", "?"),
                                   "Another attempt or a reconciliation owns this operation. Wait for it, then "
                                   "check the receipt before retrying.", reconcile=reconcile_path,
                                   started_at=fresh.get("started_at"))
    op = Operation(db, row, replay=False, reconcile_path=reconcile_path)
    try:
        yield op
    except HTTPException as exc:
        if op.effect_started_at:
            await _set_state(db, operation_id, STATE_UNCERTAIN, op.owner_token, provider_ref=op.provider_ref,
                             audit_action_id=op.audit_action_id, effect_started_at=op.effect_started_at,
                             cause=f"http {exc.status_code}")
            await _record_attempt_outcome(db, op, STATE_UNCERTAIN)
            raise OperationUncertain(operation_id, action, op.audit_action_id, reconcile_path, op.provider_ref,
                                     cause=f"http {exc.status_code}") from exc
        await _set_state(db, operation_id, STATE_REFUSED, op.owner_token, audit_action_id=op.audit_action_id,
                         refusal_status=exc.status_code)
        await _record_attempt_outcome(db, op, STATE_REFUSED)
        raise
    except BaseException as exc:
        if op.effect_started_at:
            await _set_state(db, operation_id, STATE_UNCERTAIN, op.owner_token, provider_ref=op.provider_ref,
                             audit_action_id=op.audit_action_id, effect_started_at=op.effect_started_at,
                             cause=type(exc).__name__)
            await _record_attempt_outcome(db, op, STATE_UNCERTAIN)
            logger.exception("operation %s uncertain after effect started", operation_id)
            raise OperationUncertain(operation_id, action, op.audit_action_id, reconcile_path, op.provider_ref,
                                     cause=type(exc).__name__) from exc
        await _set_state(db, operation_id, STATE_FAILED, op.owner_token, audit_action_id=op.audit_action_id,
                         cause=type(exc).__name__)
        await _record_attempt_outcome(db, op, STATE_FAILED)
        raise
    else:
        if op.deferred_state:
            await _set_state(db, operation_id, op.deferred_state, op.owner_token, provider_ref=op.provider_ref,
                             audit_action_id=op.audit_action_id, effect_started_at=op.effect_started_at,
                             **op.deferred_fields)
            await _record_attempt_outcome(db, op, op.deferred_state)
            return
        await _set_state(db, operation_id, STATE_SUCCEEDED, op.owner_token, receipt=op.receipt,
                         provider_ref=op.provider_ref, audit_action_id=op.audit_action_id, completed_at=_iso())
        await _record_attempt_outcome(db, op, STATE_SUCCEEDED)


# --- reconciliation ownership ------------------------------------------------

async def claim_reconcile(db, operation_id: str, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """Take exclusive ownership of an unresolved operation for reconciliation.

    Claimable: ``uncertain``; ``intent`` or ``reconciling`` only when their owner
    is stale (older than ``STALE_OWNER_SECONDS``). The compare-and-set is on the
    lease version and mints a new owner token, so two callers with the same
    stale snapshot cannot both win. Returns the row (with ``owner_token``) once
    the write was acknowledged and read back, else ``None``.
    """
    prior = await load(db, operation_id)
    if not prior:
        return None
    state = prior.get("state")
    if state not in UNRESOLVED_STATES:
        return None
    if state in (STATE_INTENT, STATE_RECONCILING) and not is_stale(prior, now):
        return None
    started = _iso(now)
    token = _new_token()
    version = int(prior.get("lease_version") or 0) + 1
    result = await db[COLLECTION].update_one(
        {"_id": operation_id, "state": state, "attempt": prior.get("attempt"), "lease_version": prior.get("lease_version")},
        {"$set": {"state": STATE_RECONCILING, "reconcile_started_at": started, "reconciled_from_state": state,
                  "owner_token": token, "lease_version": version, "updated_at": started,
                  # the previous reconciliation's summary becomes history; this one declares its own
                  "reconcile_audit": None, "reconcile_audit_history": _with_history(prior, "reconcile_audit")}})
    if not _acknowledged(result):
        return None
    back = await load(db, operation_id)
    if not back or back.get("owner_token") != token:
        return None
    return back


async def finish_reconcile(db, operation_id: str, owner_token: str, state: str, **fields: Any) -> bool:
    """Release ownership with the reconciled state (or back to ``uncertain``).
    Fenced: only the current owner may write; an expired owner's result is dropped."""
    predicate = {"_id": operation_id, "owner_token": owner_token, "state": STATE_RECONCILING}
    try:
        result = await db[COLLECTION].update_one(
            predicate, {"$set": json_safe({"state": state, "reconciled_at": _iso(), "updated_at": _iso(), **fields})})
        ok = _acknowledged(result)
        if not ok:
            logger.error("operation %s: reconcile result %s fenced (ownership moved)", operation_id, state)
        return ok
    except Exception:
        logger.exception("operation %s: reconcile result %s not persisted", operation_id, state)
        return False


async def declare_reconcile_audit(db, operation_id: str, owner_token: str, action_id: str) -> bool:
    """Declare this reconciliation's exact audit action id on the row before any
    evidence is read (R-420-D08): an acknowledged, fenced write, read back. A
    later read-back of the verification status is by this id and no other."""
    declared = {"audit_action_id": action_id, "audit_outcome_recorded": None}
    try:
        result = await db[COLLECTION].update_one({"_id": operation_id, "owner_token": owner_token, "state": STATE_RECONCILING},
                                                 {"$set": {"reconcile_audit": declared, "updated_at": _iso()}})
        if not _acknowledged(result):
            return False
        back = await db[COLLECTION].find_one({"_id": operation_id})
        return bool(back) and back.get("owner_token") == owner_token and (back.get("reconcile_audit") or {}).get("audit_action_id") == action_id
    except Exception:
        logger.exception("operation %s: reconcile audit identity not declared", operation_id)
        return False


async def set_reconcile_audit(db, operation_id: str, owner_token: str, summary: Dict[str, Any]) -> bool:
    """The reconciliation's audit identity and verification status, written after its
    audit context exited; fenced by the owner token and by the declared identity:
    it never replaces another reconciliation's summary (R-420-D08)."""
    try:
        result = await db[COLLECTION].update_one(
            {"_id": operation_id, "owner_token": owner_token, "reconcile_audit.audit_action_id": summary.get("audit_action_id")},
            {"$set": {"reconcile_audit": json_safe(summary)}})
        return _acknowledged(result)
    except Exception:
        logger.exception("operation %s: reconcile audit not persisted", operation_id)
        return False


def receipt_view(row: Dict[str, Any], *, replayed: bool) -> Dict[str, Any]:
    """What a caller may see about an operation: identifiers, amounts and states; no free text, no BSON."""
    return scrub_receipt({
        "operation_id": row["_id"], "action": row.get("action"), "state": row.get("state"),
        "attempt": row.get("attempt"), "attempts": row.get("attempts"),
        "resource_type": row.get("resource_type"), "resource_id": row.get("resource_id"),
        "provider_ref": row.get("provider_ref"), "audit_action_id": row.get("audit_action_id"),
        "audit": row.get("audit"), "reconcile_audit": row.get("reconcile_audit"),
        "audit_history": row.get("audit_history") or [], "reconcile_audit_history": row.get("reconcile_audit_history") or [],
        "evidence": row.get("evidence"),
        "created_at": row.get("created_at"), "completed_at": row.get("completed_at"),
        "reconciled_at": row.get("reconciled_at"), "receipt": row.get("receipt"), "replayed": replayed,
    })
