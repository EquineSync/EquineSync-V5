"""Dormant L1 synthetic contracts. Source authored only; cases are NOT RUN.

These fakes verify API/failure behavior and emitted guards, not MongoDB
transactions, authorization policy, providers, or original family acceptance.
"""
import asyncio
from copy import deepcopy
from functools import wraps
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson.int64 import Int64

from core import recovery_care_editors as care


ACTOR = {"id": "synthetic-actor", "role": "ignored", "disabled": False}
OPERATION = ("synthetic-actor", "synthetic-barn", "synthetic-adapter",
             "synthetic-action", "synthetic-request")
FINGERPRINT = "a" * 64
ABSENT = object()


def _run_async(test):
    """Run each synthetic coroutine with the repository's standard runner."""
    @wraps(test)
    def run(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))
    return run


class Cursor:
    def __init__(self, rows):
        self.rows = rows
        self.limit_seen = None
        self.length_seen = None

    def limit(self, value):
        self.limit_seen = value
        return self

    async def to_list(self, *, length):
        self.length_seen = length
        return deepcopy(self.rows)


class Collection:
    def __init__(self, rows):
        self.cursor = Cursor(rows)
        self.find_calls = []
        self.update_one = AsyncMock(
            return_value=SimpleNamespace(matched_count=1, modified_count=1)
        )

    def find(self, query, projection, *, session):
        self.find_calls.append((deepcopy(query), deepcopy(projection), session))
        return self.cursor


class Database:
    def __init__(self, rows):
        self.client = object()
        self.users = Collection(rows)
        self.accesses = []

    def __getitem__(self, name):
        self.accesses.append(name)
        assert name == "users", "No live or unrelated collection is available"
        return self.users


def environment(revision=ABSENT, **row_changes):
    row = {"_id": "physical-actor", "id": ACTOR["id"], "role": "synthetic-role"}
    if revision is not ABSENT:
        row[care._CARE_GUARD_FIELD] = revision
    row.update(row_changes)
    db = Database([row])
    session = SimpleNamespace(
        client=db.client, in_transaction=True,
        delegate=SimpleNamespace(_server_session=SimpleNamespace(transaction_id=1)),
    )
    return db, session


def install_synthetic_policy(monkeypatch, action="A2", *, kind="mutation"):
    # Local monkeypatch only: no positive production policy or registration API.
    calls = []

    async def prepare(db, *, attempt, actor_id, binding, expected, session):
        assert actor_id == ACTOR["id"]
        assert attempt.actor_id == actor_id
        await care._care_guard_row(
            attempt, "users", actor_id, "physical-actor",
            {"role": (True, "synthetic-role")},
        )
        calls.append(("prepare", session))
        postimage = {"proof_id": "synthetic-proof", "revision": 2}
        if kind == "read":
            postimage["t_auth"] = "synthetic-original-authorization-time"
        return {
            "operation": OPERATION,
            "fingerprint": FINGERPRINT,
            "expected_postimage": postimage,
        }

    async def verify(db, *, plan, staged, session):
        # Stand-in fixed validator: actual storage reads/invariants are held.
        if staged != plan["expected_postimage"]:
            care._care_fail("staged_invariant_changed")
        calls.append(("verify", session))
        return {"proof_id": staged["proof_id"]}

    async def authorize_at(db, *, actor_id, plan, t_auth, session):
        assert t_auth.tzinfo is not None
        calls.append(("authorize_at", t_auth))

    async def persist(db, *, plan, decision, session):
        assert plan["operation"] == decision["operation"]
        assert plan["fingerprint"] == decision["fingerprint"]
        calls.append(("persist", deepcopy(decision)))

    policy = care._CarePolicy("synthetic-only:v1", kind, prepare, verify,
                              authorize_at, persist)
    monkeypatch.setattr(care, "_CARE_POLICIES", MappingProxyType({action: policy}))
    return calls, policy


async def prepared_action(db, session):
    return await care.prepare_care_action(
        db, actor=ACTOR, action="A2", binding={"synthetic": True},
        expected={"revision": 1}, session=session,
    )


async def pending_action(db, session):
    prepared = await prepared_action(db, session)
    pending = await care.finalize_care_action(
        db, prepared=prepared,
        staged_invariant={"proof_id": "synthetic-proof", "revision": 2},
        session=session,
    )
    return prepared, pending


@_run_async
@pytest.mark.parametrize("action", ["A1", "A2", "A3", "R2", "unknown"])
async def test_production_actions_deny_before_any_database_access(action):
    # Plain objects have no database/session/actor properties to read.
    with pytest.raises(care.CareAuthorityUnavailable, match="unbound_positive_policy"):
        await care.prepare_care_action(
            object(), actor=object(), action=action, binding=object(),
            expected=object(), session=object(),
        )


@_run_async
async def test_production_read_denies_before_database_access():
    with pytest.raises(care.CareAuthorityUnavailable, match="unbound_positive_policy"):
        await care.prepare_care_receipt_read(
            object(), actor=object(), receipt_context=object(), session=object(),
        )


@_run_async
@pytest.mark.parametrize("revision", [ABSENT, Int64(0), Int64(7)])
async def test_guard_exact_identity_int64_increment_and_same_session(monkeypatch, revision):
    install_synthetic_policy(monkeypatch)
    db, session = environment(revision)
    await prepared_action(db, session)
    query, projection, read_session = db.users.find_calls[0]
    assert query == {"id": {"$eq": ACTOR["id"]}}
    assert read_session is session
    assert projection == {"_id": 1, "id": 1, care._CARE_GUARD_FIELD: 1, "role": 1}
    assert db.users.cursor.limit_seen == db.users.cursor.length_seen == 2
    args, kwargs = db.users.update_one.call_args
    clauses = args[0]["$and"]
    assert {"_id": {"$eq": "physical-actor"}} in clauses
    assert {"id": {"$eq": ACTOR["id"]}} in clauses
    assert {"role": {"$exists": True, "$eq": "synthetic-role"}} in clauses
    increment = args[1]["$inc"][care._CARE_GUARD_FIELD]
    assert type(increment) is Int64 and increment == 1
    assert kwargs == {"upsert": False, "session": session}
    expected_rev = ({"$exists": False} if revision is ABSENT else
                    {"$exists": True, "$type": "long", "$eq": revision})
    assert {care._CARE_GUARD_FIELD: expected_rev} in clauses


@_run_async
@pytest.mark.parametrize("revision", [
    None, True, 1, 1.0, "1", Int64(-1), Int64((1 << 63) - 1),
])
async def test_guard_rejects_unbound_types_and_overflow(monkeypatch, revision):
    install_synthetic_policy(monkeypatch)
    db, session = environment(revision)
    with pytest.raises(care.CareAuthorityUnavailable, match="guard_revision"):
        await prepared_action(db, session)
    db.users.update_one.assert_not_awaited()


@_run_async
@pytest.mark.parametrize("rows", [[], [
    {"_id": "physical-actor", "id": ACTOR["id"], "role": "synthetic-role"},
    {"_id": "duplicate", "id": ACTOR["id"], "role": "synthetic-role"},
], [{"_id": "replacement", "id": ACTOR["id"], "role": "synthetic-role"}]])
async def test_ambiguous_missing_or_replaced_identity_denies(monkeypatch, rows):
    install_synthetic_policy(monkeypatch)
    db, session = environment()
    db.users.cursor.rows = rows
    with pytest.raises(care.CareAuthorityUnavailable, match="canonical_identity"):
        await prepared_action(db, session)
    db.users.update_one.assert_not_awaited()


@_run_async
@pytest.mark.parametrize("matched,modified", [(0, 0), (1, 0), (2, 2)])
async def test_guard_requires_exactly_one_real_change(monkeypatch, matched, modified):
    install_synthetic_policy(monkeypatch)
    db, session = environment()
    db.users.update_one.return_value = SimpleNamespace(
        matched_count=matched, modified_count=modified,
    )
    with pytest.raises(care.CareAuthorityUnavailable, match="guard_conflict"):
        await prepared_action(db, session)


@_run_async
@pytest.mark.parametrize("present", [False, True])
async def test_guard_preserves_missing_versus_null(monkeypatch, present):
    _, policy = install_synthetic_policy(monkeypatch)
    db, session = environment()
    if present:
        db.users.cursor.rows[0]["account_status"] = None
    attempt = care._CareAttempt(db, db.client, session, 1, "A2",
                                ACTOR["id"], policy, guards={})
    await care._care_guard_row(
        attempt, "users", ACTOR["id"], "physical-actor",
        {"account_status": (present, None)},
    )
    clauses = db.users.update_one.call_args.args[0]["$and"]
    predicate = {"$exists": present}
    if present:
        predicate["$eq"] = None
    assert {"account_status": predicate} in clauses


@_run_async
async def test_missing_does_not_satisfy_explicit_null(monkeypatch):
    _, policy = install_synthetic_policy(monkeypatch)
    db, session = environment()
    attempt = care._CareAttempt(db, db.client, session, 1, "A2",
                                ACTOR["id"], policy, guards={})
    with pytest.raises(care.CareAuthorityUnavailable, match="consumed_fact_changed"):
        await care._care_guard_row(
            attempt, "users", ACTOR["id"], "physical-actor",
            {"account_status": (True, None)},
        )
    db.users.update_one.assert_not_awaited()


@_run_async
@pytest.mark.parametrize("change", ["session", "client", "attempt", "inactive", "driver"])
async def test_transaction_binding_rejects_wrong_or_unsupported_context(monkeypatch, change):
    install_synthetic_policy(monkeypatch)
    db, session = environment()
    prepared = await prepared_action(db, session)
    if change == "session":
        session = deepcopy(session)
        session.client = db.client
    elif change == "client":
        session.client = object()
    elif change == "attempt":
        session.delegate._server_session.transaction_id += 1
    elif change == "inactive":
        session.in_transaction = False
    else:
        del session.delegate._server_session.transaction_id
    with pytest.raises(care.CareAuthorityUnavailable):
        await care.finalize_care_action(
            db, prepared=prepared, staged_invariant={}, session=session,
        )


@_run_async
async def test_unminted_handle_denies():
    with pytest.raises(care.CareAuthorityUnavailable, match="unminted_context"):
        await care.finalize_care_action(
            object(), prepared={}, staged_invariant={}, session=object(),
        )


@_run_async
async def test_staged_mismatch_invalidates_and_does_not_persist(monkeypatch):
    calls, _ = install_synthetic_policy(monkeypatch)
    db, session = environment()
    prepared = await prepared_action(db, session)
    with pytest.raises(care.CareAuthorityUnavailable, match="staged_invariant_changed"):
        await care.finalize_care_action(
            db, prepared=prepared,
            staged_invariant={"proof_id": "different", "revision": 2}, session=session,
        )
    assert not any(name in {"authorize_at", "persist"} for name, _ in calls)
    with pytest.raises(care.CareAuthorityUnavailable, match="invalid_context_phase"):
        await care.finalize_care_action(
            db, prepared=prepared,
            staged_invariant={"proof_id": "synthetic-proof", "revision": 2}, session=session,
        )


@_run_async
async def test_successful_lifecycle_is_immutable_and_releases_only_after_commit(monkeypatch):
    calls, _ = install_synthetic_policy(monkeypatch)
    db, session = environment()
    actor_before = deepcopy(ACTOR)
    prepared, pending = await pending_action(db, session)
    assert ACTOR == actor_before
    assert [name for name, _ in calls] == ["prepare", "verify", "authorize_at", "persist"]
    assert not hasattr(pending, "projection")
    with pytest.raises(care.CareAuthorityUnavailable, match="invalid_context_phase"):
        await care.finalize_care_action(
            db, prepared=prepared, staged_invariant={}, session=session,
        )
    session.in_transaction = False
    assert care.resolve_care_decision(
        db, pending=pending, session=session, outcome="committed",
    ) == {"proof_id": "synthetic-proof"}
    with pytest.raises(care.CareAuthorityUnavailable, match="invalid_context_phase"):
        care.resolve_care_decision(
            db, pending=pending, session=session, outcome="committed",
        )


@_run_async
@pytest.mark.parametrize("outcome", ["aborted", "unknown"])
async def test_abort_or_unknown_releases_nothing_and_cannot_replay(monkeypatch, outcome):
    install_synthetic_policy(monkeypatch)
    db, session = environment()
    _, pending = await pending_action(db, session)
    session.in_transaction = False
    assert care.resolve_care_decision(
        db, pending=pending, session=session, outcome=outcome,
    ) is None
    with pytest.raises(care.CareAuthorityUnavailable):
        care.resolve_care_decision(
            db, pending=pending, session=session, outcome="committed",
        )


@_run_async
async def test_active_transaction_cannot_release_success(monkeypatch):
    install_synthetic_policy(monkeypatch)
    db, session = environment()
    _, pending = await pending_action(db, session)
    with pytest.raises(care.CareAuthorityUnavailable, match="transaction_state_mismatch"):
        care.resolve_care_decision(
            db, pending=pending, session=session, outcome="committed",
        )


@_run_async
async def test_receipt_read_never_persists_or_changes_original_time(monkeypatch):
    calls, _ = install_synthetic_policy(monkeypatch, "R1", kind="read")
    db, session = environment()
    proof = {"proof_id": "synthetic-proof", "revision": 2,
             "t_auth": "synthetic-original-authorization-time"}
    original = deepcopy(proof)
    prepared = await care.prepare_care_receipt_read(
        db, actor=ACTOR, receipt_context={"request": "synthetic"}, session=session,
    )
    pending = await care.finalize_care_receipt_read(
        db, prepared=prepared, exact_proof=proof, session=session,
    )
    assert proof == original
    assert [name for name, _ in calls] == ["prepare", "verify", "authorize_at"]
    session.in_transaction = False
    assert care.resolve_care_decision(
        db, pending=pending, session=session, outcome="committed",
    ) == {"proof_id": "synthetic-proof"}


@_run_async
async def test_discarded_context_cannot_finalize(monkeypatch):
    install_synthetic_policy(monkeypatch)
    db, session = environment()
    prepared = await prepared_action(db, session)
    care.discard_care_context(prepared)
    with pytest.raises(care.CareAuthorityUnavailable, match="invalid_context_phase"):
        await care.finalize_care_action(
            db, prepared=prepared, staged_invariant={}, session=session,
        )


@_run_async
@pytest.mark.parametrize("suspended_phase", ["verify", "authorize", "persist"])
async def test_inflight_discard_blocks_later_phases_and_result(monkeypatch, suspended_phase):
    calls, policy = install_synthetic_policy(monkeypatch)
    entered, resume = asyncio.Event(), asyncio.Event()

    async def pause():
        entered.set()
        await resume.wait()

    async def verify(*args, **kwargs):
        if suspended_phase == "verify":
            await pause()
        return await policy.verify_staged(*args, **kwargs)

    async def authorize(*args, **kwargs):
        if suspended_phase == "authorize":
            await pause()
        return await policy.authorize_at(*args, **kwargs)

    async def persist(*args, **kwargs):
        if suspended_phase == "persist":
            await pause()
        return await policy.persist_decision(*args, **kwargs)

    wrapped = care._CarePolicy(policy.version, policy.kind, policy.prepare,
                               verify, authorize, persist)
    monkeypatch.setattr(care, "_CARE_POLICIES", MappingProxyType({"A2": wrapped}))
    db, session = environment()
    prepared = await prepared_action(db, session)
    task = asyncio.create_task(care.finalize_care_action(
        db, prepared=prepared,
        staged_invariant={"proof_id": "synthetic-proof", "revision": 2}, session=session,
    ))
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        care.discard_care_context(prepared)
        resume.set()
        with pytest.raises(care.CareAuthorityUnavailable, match="context_invalidated"):
            await task
    finally:
        resume.set()
        if not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    names = [name for name, _ in calls]
    if suspended_phase == "verify":
        assert "authorize_at" not in names and "persist" not in names
    elif suspended_phase == "authorize":
        assert "persist" not in names
    # An already-issued persistence await cannot be undone by invalidating an
    # in-process handle. Caller must abort its transaction; no pending result
    # is minted or released. This fake does not prove transactional rollback.
    assert prepared not in care._CARE_CONTEXTS


@_run_async
async def test_legacy_invalid_actor_still_uses_original_http_denial():
    # Legacy code is byte-preserved. This case checks one existing denial only;
    # it does not establish full compatibility or authored family acceptance.
    with pytest.raises(care.HTTPException) as raised:
        await care.authorize(object(), {}, {"adapter": "care_editor_profile"})
    assert raised.value.status_code == 403
    assert raised.value.detail["code"] == "care_editor_context_unavailable"

