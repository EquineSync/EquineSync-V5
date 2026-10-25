"""Dormant Item02 same-attempt report composition; no route, DDL or factory.

Links one already owner-qualified S1 report_guard attempt to one B1 action
attempt inside the caller's native transaction, so every B1 action check must
consume the live S1 source evidence. The bridge grants no authority: the
owning-domain check still decides policy and returns the native-attempt token.
It begins/commits nothing, emits no receipt and registers no binding. Link
cleanup is not rollback; the caller aborts or retains an unknown outcome.
"""
import copy
from dataclasses import dataclass
from weakref import WeakKeyDictionary, WeakSet

from fastapi import HTTPException
from core import editor_commands as commands
from core import facility_issues as domain
from core import facility_issue_store as store
from core import facility_report_sources as sources


class _StoreSourceCheck:
    """Immutable B1 binding check; delegates policy, never grants it.

    Action requires this bridge's active link for the exact attempt and the
    real S1 evidence on every call. A proof read delegates the owner's
    independent current-reader decision and consults no current source.
    """
    __slots__ = ("_owner", "__weakref__")

    def __new__(cls, owner_check):
        if not callable(owner_check) or type(owner_check) is _StoreSourceCheck:
            raise ValueError("Facilities source check needs one owning-domain checker")
        check = object.__new__(cls)
        object.__setattr__(check, "_owner", owner_check)
        return check

    def __setattr__(self, name, value):
        raise AttributeError("Facilities source checks are immutable")

    def __delattr__(self, name):
        raise AttributeError("Facilities source checks are immutable")

    def __copy__(self):
        raise TypeError("Facilities source checks cannot be copied")

    def __deepcopy__(self, memo):
        raise TypeError("Facilities source checks cannot be copied")

    def __reduce_ex__(self, protocol):
        raise TypeError("Facilities source checks cannot be serialized")

    def __call__(self, attempt, *, purpose, scope, frozen):
        if purpose == "proof_read":
            return self._owner(attempt, purpose=purpose, scope=scope, frozen=frozen)
        if purpose != "action" or type(attempt) is not store._StoreAttempt:
            raise domain.held()
        link = _LINKS.get(attempt)
        if type(link) is not _Link or link.check is not self:
            raise domain.held()
        _live(link, scope, frozen)
        token = self._owner(attempt, purpose=purpose, scope=scope, frozen=frozen)
        _live(link, scope, frozen)
        sources._require_report_source_evidence(link.evidence, db=link.db, attempt=link.source_attempt,
            session=link.session, view=link.view, scope=copy.deepcopy(scope), frozen=copy.deepcopy(frozen),
            expected_observations=copy.deepcopy(link.observations))
        # The owner or S1 callbacks may reenter; the pair must still be exact.
        _live(link, scope, frozen)
        return token


@dataclass(frozen=True)
class _Pair:
    """Captured exact records; identity, not equality, is compared later."""
    source_attempt: object
    source_record: object
    source_binding: object
    store_attempt: object
    store_record: object
    store_binding: object
    check: object
    owner: object
    qualifications: tuple


@dataclass(frozen=True)
class _Link:
    """Ephemeral in-process association; never stored, copied or disclosed."""
    pair: object
    check: object
    db: object
    source_attempt: object
    session: object
    view: object
    scope_digest: str
    plan_digest: str
    observations: dict
    observation_digest: str
    evidence: object


_LINKS = WeakKeyDictionary()
_CONSUMED = WeakSet()


def _pair(db, source_attempt, store_attempt, scope, frozen, *, captured=None):
    source_record = sources._record(db, source_attempt, "report_guard", scope, {"frozen": frozen})
    store_record = store._record(db, store_attempt, "action", scope, frozen)
    source_binding, store_binding = source_record.binding, store_record.binding
    check = store_binding.check
    if type(check) is not _StoreSourceCheck:
        # An unwrapped B1 checker would let staging skip the S1 evidence.
        raise domain.unbound()
    if (source_binding.client is not store_binding.client
            or source_binding.session_type is not store_binding.session_type
            or source_record.session is not store_record.session or source_record.view is not store_record.view
            or source_record.token != store_record.token or source_record.guard is not store_record.guard
            or source_record.principal_evaluation is not store_record.principal_evaluation
            or source_record.actor_id != store_record.actor_id or source_record.barn_id != store_record.barn_id
            or source_record.scope_digest != store_record.scope_digest
            or source_record.plan_digest != store_record.plan_digest):
        raise domain.held()
    pair = _Pair(source_attempt, source_record, source_binding, store_attempt, store_record, store_binding,
                 check, check._owner, (source_record.qualification, store_record.qualification))
    if captured is not None and any(getattr(pair, field) is not getattr(captured, field) for field in (
            "source_record", "source_binding", "store_record", "store_binding", "check", "owner")):
        raise domain.held()
    if captured is not None and any(now is not then for now, then in zip(pair.qualifications, captured.qualifications)):
        raise domain.held()
    return pair


def _live(link, scope, frozen):
    pair = link.pair
    if (_LINKS.get(pair.store_attempt) is not link
            or sources._ATTEMPTS.get(pair.source_attempt) is not pair.source_record
            or store._ATTEMPTS.get(pair.store_attempt) is not pair.store_record
            or pair.store_binding.check is not pair.check or pair.check._owner is not pair.owner
            or not any(entry is pair.source_binding for entry in sources._BINDINGS)
            or not any(entry is pair.store_binding for entry in store._BINDINGS)
            or commands._bounded_json(scope, 65536)[1] != link.scope_digest
            or type(frozen) is not dict or frozen.get("digest") != link.plan_digest
            or sources._json(link.observations)[1] != link.observation_digest):
        raise domain.held()


def _preflight(db, pair, scope, frozen):
    """Current admission and shared/principal witnesses, before any write.

    Uses the owner checker directly: this is not the B1 action check and
    cannot let B1 stage without a source link.
    """
    record = pair.store_record
    token = pair.owner(pair.store_attempt, purpose="action", scope=copy.deepcopy(scope), frozen=copy.deepcopy(frozen))
    if type(token) is not bytes or token != record.token:
        raise domain.held()
    commands.require_domain_operation_guard(record.guard, db=db, locator=scope["receipt_key"],
        expected_scope=scope, expected_plan_digest=frozen["digest"], session=record.session, view=record.view)
    from core.recovery_care_editors import require_principal_evaluation
    require_principal_evaluation(record.principal_evaluation, db=db, view=record.view,
        session=record.session, actor_id=record.actor_id, barn_id=record.barn_id)
    sources._require(db, pair.source_attempt, "report_guard", scope, {"frozen": frozen}, expected=pair.source_record)
    _pair(db, pair.source_attempt, pair.store_attempt, scope, frozen, captured=pair)


async def _stage_report_with_sources_in_session(db, *, source_attempt, store_attempt, scope, frozen):
    """Fence S1 sources, then stage exactly one B1 issue; private result only."""
    try:
        scope, frozen = store._validated(scope, frozen)
        scope, frozen, selection = sources._report_plan(scope, frozen)
        if selection["kind"] != "physical_location":
            # Equipment fencing and attachments remain closed in this slice.
            raise domain.unbound()
        pair = _pair(db, source_attempt, store_attempt, scope, frozen)
        if source_attempt in _CONSUMED or store_attempt in _CONSUMED or store_attempt in _LINKS:
            raise domain.held()
        # A failed or uncertain invocation cannot reuse these local handles.
        _CONSUMED.add(source_attempt)
        _CONSUMED.add(store_attempt)
        _preflight(db, pair, scope, frozen)
        plan = frozen["plan"]
        observations = sources._json({"target": plan["target"], "responsibility": plan["responsibility"],
                                      "attachments": []})[0]
        evidence = await sources._guard_report_sources_in_session(db, attempt=source_attempt,
            scope=copy.deepcopy(scope), frozen=copy.deepcopy(frozen), expected_observations=copy.deepcopy(observations))
        _pair(db, source_attempt, store_attempt, scope, frozen, captured=pair)
        if store_attempt in _LINKS:
            raise domain.held()
        record = pair.store_record
        link = _Link(pair, pair.check, db, source_attempt, record.session, record.view, record.scope_digest,
                     record.plan_digest, observations, sources._json(observations)[1], evidence)
        _LINKS[store_attempt] = link
        try:
            staged = await store._stage_report_in_session(db, attempt=store_attempt,
                scope=copy.deepcopy(scope), frozen=copy.deepcopy(frozen))
            _live(link, scope, frozen)
            _pair(db, source_attempt, store_attempt, scope, frozen, captured=pair)
            sources._require_report_source_evidence(evidence, db=db, attempt=source_attempt, session=record.session,
                view=record.view, scope=copy.deepcopy(scope), frozen=copy.deepcopy(frozen),
                expected_observations=copy.deepcopy(observations))
            expected = store.report_document(scope, frozen)
            if (type(staged) is not store._StagedIssue or staged.operation_id != expected["operation_id"]
                    or staged.issue_id != expected["_id"] or staged.proof_id != expected["report_effect"]["proof_id"]):
                raise domain.held()
            return staged
        finally:
            if _LINKS.get(store_attempt) is link:
                del _LINKS[store_attempt]
    except HTTPException:
        raise
    except Exception as error:
        # Includes partial source fences and uncertain inserts; never no-effect proof.
        raise domain.held() from error
    # Cancellation propagates; neither it nor link cleanup is rollback.
