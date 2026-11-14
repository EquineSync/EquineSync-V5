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



# ID-W1 synthetic storage/resolver probes. No installed-index or MongoDB
# transaction claim is made by the in-memory collections below.
from core import account_memberships as memberships


def _matches(row, query):
    for key, value in query.items():
        if key == "$and":
            if not all(_matches(row, clause) for clause in value):
                return False
        elif key == "$or":
            if not any(_matches(row, clause) for clause in value):
                return False
        elif isinstance(value, dict):
            if "$exists" in value and (key in row) != value["$exists"]:
                return False
            if "$eq" in value and row.get(key) != value["$eq"]:
                return False
            if "$ne" in value and row.get(key) == value["$ne"]:
                return False
            if "$type" in value and type(row.get(key)) is not Int64:
                return False
        elif row.get(key) != value:
            return False
    return True


def _project(row, projection):
    if any(value for key, value in projection.items() if key != "_id"):
        return {k: deepcopy(v) for k, v in row.items()
                if projection.get(k) or (k == "_id" and projection.get("_id", 1))}
    return {k: deepcopy(v) for k, v in row.items() if projection.get(k, 1)}


class PrincipalCursor:
    def __init__(self, rows):
        self.rows, self.maximum = rows, None

    def limit(self, maximum):
        self.maximum = maximum
        return self

    async def to_list(self, length):
        return deepcopy(self.rows[:min(length, self.maximum or length)])


class PrincipalCollection:
    def __init__(self, rows=()):
        self.rows = deepcopy(list(rows))
        self.calls = []
        self.fail_write = False
        self.create_index = AsyncMock(return_value="users_id_unique")

    def find(self, query, projection, **kwargs):
        self.calls.append(("find", deepcopy(query), deepcopy(projection), kwargs))
        return PrincipalCursor([_project(row, projection) for row in self.rows if _matches(row, query)])

    async def find_one(self, query, projection, **kwargs):
        self.calls.append(("find_one", deepcopy(query), deepcopy(projection), kwargs))
        return next((_project(row, projection) for row in self.rows if _matches(row, query)), None)

    async def update_one(self, query, update, **kwargs):
        self.calls.append(("update", deepcopy(query), deepcopy(update), kwargs))
        if self.fail_write:
            return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=None)
        row = next((row for row in self.rows if _matches(row, query)), None)
        if row is None:
            if not kwargs.get("upsert"):
                return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=None)
            row = {k: deepcopy(v) for k, v in query.items() if not k.startswith("$") and not isinstance(v, dict)}
            row.update(deepcopy(update.get("$setOnInsert", {})))
            row["_id"] = "synthetic-insert-" + str(len(self.rows))
            self.rows.append(row)
            upserted = row["_id"]
        else:
            upserted = None
        before = deepcopy(row)
        row.update(deepcopy(update.get("$set", {})))
        for key, increment in update.get("$inc", {}).items():
            row[key] = Int64(row.get(key, 0) + increment)
        return SimpleNamespace(matched_count=int(upserted is None),
                               modified_count=int(before != row), upserted_id=upserted)


class PrincipalDatabase:
    def __init__(self, users, member_rows=()):
        self.client = object()
        self.users = PrincipalCollection(users)
        self.account_memberships = PrincipalCollection(member_rows)

    def __getitem__(self, name):
        assert name == "account_memberships", "No unrelated synthetic collection"
        return self.account_memberships


def principal_environment(monkeypatch, *, member_rows=(), user_changes=None, member_ready=True):
    user = {"_id": "physical-user", "id": "legacy-user", "role": "trainer", "barn_id": "home"}
    user.update(user_changes or {})
    db = PrincipalDatabase([user], member_rows)
    session = SimpleNamespace(client=db.client, in_transaction=True,
                             delegate=SimpleNamespace(_server_session=SimpleNamespace(transaction_id=7)))
    binding = memberships._PrincipalReadiness(
        db, memberships.PRINCIPAL_STORAGE_VERSION,
        "synthetic-identity", "synthetic-key", "synthetic-driver",
        "synthetic-member-key" if member_ready else "",
        "synthetic-all-writers" if member_ready else "",
    )
    monkeypatch.setattr(memberships, "_PRINCIPAL_BINDINGS",
                        MappingProxyType({memberships.PRINCIPAL_STORAGE_VERSION: binding}))
    return db, session


def home_context(**changes):
    values = dict(actor_id="legacy-user", requested_barn_id=None, home_barn_id="home",
                  home_role="trainer", barn_id="home", role="trainer", membership_id=None)
    values.update(changes)
    return care.PrincipalContext(**values)


def member_row(**changes):
    row = {"_id": "physical-member", "id": "stored-member", "user_id": "legacy-user",
           "membership_status": "active", "account_type": "facility", "barn_id": "other",
           "account_id": "other", "source": "invite", "role": "farrier"}
    row.update(changes)
    return row


def other_context(**changes):
    values = dict(requested_barn_id=" other ", barn_id="other", role="farrier", membership_id="stored-member")
    values.update(changes)
    return home_context(**values)


@_run_async
async def test_principal_default_readiness_denies_before_any_access():
    with pytest.raises(memberships.PrincipalStorageUnavailable, match="readiness_unbound"):
        await care.resolve_canonical_principal(object(), original=object(), session=object())
    with pytest.raises(memberships.PrincipalStorageUnavailable, match="readiness_unbound"):
        await memberships.witness_membership_change(object(), user_ids=["one"], session=object())
    assert not care._CARE_POLICIES


@_run_async
async def test_principal_home_facts_immutable_and_guarded_without_membership(monkeypatch):
    db, session = principal_environment(monkeypatch, user_changes={"account_status": None, "disabled": False})
    original = home_context(); before = deepcopy(db.users.rows)
    result = await care.resolve_canonical_principal(db, original=original, session=session)
    assert result.physical_user_id == "physical-user" and result.is_provider is False
    assert result.user_facts["account_status"] == (True, None)
    assert result.user_facts["disabled"] == (True, False)
    assert result.user_facts["status"] == (False, None)
    assert not db.account_memberships.calls
    assert db.users.rows[0][memberships._PRINCIPAL_GUARD] == Int64(1)
    assert {k: v for k, v in db.users.rows[0].items() if k != memberships._PRINCIPAL_GUARD} == before[0]
    with pytest.raises(TypeError):
        result.user_facts["role"] = (True, "admin")
    for call in db.users.calls:
        assert call[3]["session"] is session
    db.users.create_index.assert_not_awaited()


@_run_async
@pytest.mark.parametrize("change", ["missing", "duplicate", "null_id", "wrong_session", "inactive", "missing_driver"])
async def test_principal_invalid_identity_or_session_never_writes(monkeypatch, change):
    db, session = principal_environment(monkeypatch)
    if change == "missing": db.users.rows = []
    elif change == "duplicate": db.users.rows.append({**db.users.rows[0], "_id": "duplicate"})
    elif change == "null_id": db.users.rows[0]["id"] = None
    elif change == "wrong_session": session.client = object()
    elif change == "inactive": session.in_transaction = False
    else: del session.delegate._server_session.transaction_id
    with pytest.raises(memberships.PrincipalStorageUnavailable):
        await care.resolve_canonical_principal(db, original=home_context(), session=session)
    assert not [call for call in db.users.calls if call[0] == "update"]


@_run_async
@pytest.mark.parametrize("denial", [None, "proof", "authority"])
async def test_receipt_current_reader_preserves_distinct_original_actor(monkeypatch, denial):
    calls, policy = install_synthetic_policy(monkeypatch, "R1", kind="read")
    db, session = environment()
    original_operation = ("synthetic-original-actor", *OPERATION[1:])
    proof = {"proof_id": "synthetic-proof", "revision": 2,
             "t_auth": "synthetic-original-authorization-time"}
    original_proof = deepcopy(proof)
    observed = []

    async def prepare(*args, **kwargs):
        plan = await policy.prepare(*args, **kwargs)
        plan["operation"] = original_operation
        return plan

    async def verify(db, *, plan, staged, session):
        assert plan["operation"] == original_operation
        assert plan["fingerprint"] == FINGERPRINT
        observed.append(("original", plan["operation"]))
        return await policy.verify_staged(db, plan=plan, staged=staged, session=session)

    async def authorize(db, *, actor_id, plan, t_auth, session):
        assert actor_id == ACTOR["id"] != original_operation[0]
        assert plan["operation"] == original_operation
        assert plan["expected_postimage"]["t_auth"] == original_proof["t_auth"]
        observed.append(("reader", actor_id))
        if denial == "authority":
            care._care_fail("synthetic_read_authority_denied")
        await policy.authorize_at(db, actor_id=actor_id, plan=plan,
                                  t_auth=t_auth, session=session)

    monkeypatch.setattr(care, "_CARE_POLICIES", MappingProxyType({
        "R1": care._CarePolicy(policy.version, "read", prepare, verify, authorize,
                               policy.persist_decision),
    }))
    prepared = await care.prepare_care_receipt_read(
        db, actor=ACTOR, receipt_context={"request": "synthetic"}, session=session,
    )
    assert db.users.find_calls[0][0] == {"id": {"$eq": ACTOR["id"]}}
    assert db.users.update_one.await_count == 1
    attempt = care._CARE_CONTEXTS[prepared]
    assert attempt.actor_id == ACTOR["id"]
    assert ("users", ACTOR["id"]) in attempt.guards
    assert ("users", original_operation[0]) not in attempt.guards

    staged = deepcopy(proof)
    if denial == "proof":
        staged["proof_id"] = "unrelated-proof"
    if denial:
        reason = ("staged_invariant_changed" if denial == "proof"
                  else "synthetic_read_authority_denied")
        with pytest.raises(care.CareAuthorityUnavailable, match=reason):
            await care.finalize_care_receipt_read(
                db, prepared=prepared, exact_proof=staged, session=session,
            )
        assert attempt.phase == "invalid" and attempt.projection is None
    else:
        pending = await care.finalize_care_receipt_read(
            db, prepared=prepared, exact_proof=staged, session=session,
        )
        assert observed == [("original", original_operation), ("reader", ACTOR["id"])]
        session.in_transaction = False
        assert care.resolve_care_decision(
            db, pending=pending, session=session, outcome="committed",
        ) == {"proof_id": "synthetic-proof"}
    assert proof == original_proof
    assert not any(name == "persist" for name, _ in calls)


@_run_async
async def test_mutation_rejects_distinct_original_actor(monkeypatch):
    calls, policy = install_synthetic_policy(monkeypatch)
    db, session = environment()

    async def prepare(*args, **kwargs):
        plan = await policy.prepare(*args, **kwargs)
        plan["operation"] = ("synthetic-original-actor", *OPERATION[1:])
        return plan

    monkeypatch.setattr(care, "_CARE_POLICIES", MappingProxyType({
        "A2": care._CarePolicy(policy.version, "mutation", prepare,
                               policy.verify_staged, policy.authorize_at,
                               policy.persist_decision),
    }))
    with pytest.raises(care.CareAuthorityUnavailable, match="invalid_operation_identity"):
        await prepared_action(db, session)
    assert [name for name, _ in calls] == ["prepare"]


@_run_async
async def test_principal_alternate_uses_legacy_projection_and_stored_identity(monkeypatch):
    ignored = member_row(id="mirror", _id="mirror-row", source="users_mirror", role="admin")
    duplicate_barn = member_row(id="different-role", _id="other-role", role="barn_owner")
    db, session = principal_environment(monkeypatch, member_rows=[ignored, member_row(), duplicate_barn])
    result = await care.resolve_canonical_principal(db, original=other_context(), session=session)
    assert result.context.membership_id == "stored-member"
    assert result.physical_membership_id == "physical-member" and result.is_provider is True
    first = db.account_memberships.calls[0]
    assert first[1] == {"user_id": "legacy-user", "membership_status": "active", "account_type": "facility"}
    assert first[2] == {"_id": 0} and first[3] == {"session": session}
    assert len(db.account_memberships.rows) == 3  # no coalescing or new single-role policy


@_run_async
@pytest.mark.parametrize("variant", ["selection", "duplicate_id", "cap", "inactive", "readiness"])
async def test_principal_alternate_denies_stale_ambiguous_or_unbound(monkeypatch, variant):
    rows = [member_row()]
    if variant == "selection": rows.insert(0, member_row(id="selected-instead", _id="new", role="admin"))
    if variant == "duplicate_id": rows.append(member_row(_id="duplicate"))
    if variant == "cap": rows = [member_row(id=f"mirror-{i}", _id=f"m-{i}", source="users_mirror") for i in range(100)] + rows
    if variant == "inactive": rows[0]["membership_status"] = "suspended"
    db, session = principal_environment(monkeypatch, member_rows=rows, member_ready=variant != "readiness")
    with pytest.raises((care.CareAuthorityUnavailable, memberships.PrincipalStorageUnavailable)):
        await care.resolve_canonical_principal(db, original=other_context(), session=session)
    assert not [call for call in db.users.calls if call[0] == "update"]


@_run_async
@pytest.mark.parametrize("role", ["missing", None, "", "   "], ids=["no_key", "null", "empty", "only_spaces"])
async def test_principal_membership_with_no_role_refuses_and_never_takes_the_home_role(monkeypatch, role):
    """A membership with no role (no key, null, empty, only spaces: core/active_barn._role_of) is not one the person can
    act in (lead, 13 Nov 2026, with #1465): it refuses, where it once took the home role ("trainer" here)."""
    row = member_row(barn_id=None, role=role)
    if role == "missing":
        del row["role"]
    db, session = principal_environment(monkeypatch, member_rows=[row])
    with pytest.raises(care.CareAuthorityUnavailable, match="principal_role_malformed"):
        await care.resolve_canonical_principal(db, original=other_context(role="trainer"), session=session)
    assert not [call for call in db.users.calls if call[0] == "update"]


@_run_async
async def test_principal_barn_fallback_preserves_raw_facts(monkeypatch):
    db, session = principal_environment(monkeypatch, member_rows=[member_row(barn_id=None, role=" farrier ")])
    result = await care.resolve_canonical_principal(db, original=other_context(), session=session)
    assert result.context.role == "farrier" and result.is_provider is True   # the stored role, read as active_barn reads it
    assert result.membership_facts["barn_id"] == (True, None)
    assert result.membership_facts["role"] == (True, " farrier ")
    db, session = principal_environment(monkeypatch, user_changes={"barn_id": None})
    result = await care.resolve_canonical_principal(db, original=home_context(home_barn_id="primary", barn_id="primary"), session=session)
    assert result.user_facts["barn_id"] == (True, None)


@_run_async
@pytest.mark.parametrize("change", ["role", "physical", "attempt", "readiness"])
async def test_principal_revalidation_cannot_renew_original_basis(monkeypatch, change):
    db, session = principal_environment(monkeypatch)
    result = await care.resolve_canonical_principal(db, original=home_context(), session=session)
    if change == "role": db.users.rows[0]["role"] = "admin"
    elif change == "physical": db.users.rows[0]["_id"] = "replacement"
    elif change == "attempt": session.delegate._server_session.transaction_id += 1
    else: monkeypatch.setattr(memberships, "_PRINCIPAL_BINDINGS", MappingProxyType({}))
    with pytest.raises((care.CareAuthorityUnavailable, memberships.PrincipalStorageUnavailable)):
        await care.revalidate_canonical_principal(db, principal=result, session=session)


@_run_async
@pytest.mark.parametrize("participant", [False, True])
async def test_invite_refresh_returns_actual_stored_id_preserving_multirole(monkeypatch, participant):
    row = member_row(id="old-migrated-id", membership_status="suspended")
    second = member_row(id="second-role", _id="second", role="trainer")
    db, session = principal_environment(monkeypatch, member_rows=[row, second])
    result = await memberships.upsert_invite_membership(
        db, {"id": "legacy-user"}, invite={"role": "farrier", "id": "synthetic-invite"},
        barn_id="other", generated_at="synthetic-time", **({"session": session} if participant else {}),
    )
    assert "_id" not in result
    if participant:
        assert result["id"] == "old-migrated-id"
    else:
        assert result["id"] != "old-migrated-id"  # historical generated response retained
        assert not [call for call in db.account_memberships.calls if call[0] != "update"]
    assert db.account_memberships.rows[0]["id"] == "old-migrated-id"
    assert db.account_memberships.rows[0]["membership_status"] == "active"
    assert db.account_memberships.rows[1] == second
    for call in db.account_memberships.calls:
        assert call[3].get("session") is (session if participant else None)
    assert bool(db.users.calls) is participant


@_run_async
async def test_failed_membership_witness_stops_before_mutation(monkeypatch):
    db, session = principal_environment(monkeypatch)
    db.users.fail_write = True
    with pytest.raises(memberships.PrincipalStorageUnavailable, match="guard_conflict"):
        await memberships.upsert_invite_membership(db, {"id": "legacy-user"}, invite={"role": "trainer"}, barn_id="other", session=session)
    assert not db.account_memberships.calls


@_run_async
async def test_backfill_participant_uses_canonical_user_not_stale_snapshot(monkeypatch):
    db, session = principal_environment(monkeypatch, user_changes={"account_status": "suspended"})
    stale = {"id": "legacy-user", "role": "admin", "barn_id": "stale", "account_status": "active"}
    result = await memberships.backfill_account_memberships_from_users(db, users=[stale], generated_at="synthetic-time", session=session)
    assert result["upserted"] == 1
    stored = db.account_memberships.rows[0]
    assert stored["role"] == "trainer" and stored["barn_id"] == "home"
    assert stored["membership_status"] == "suspended" and stale["role"] == "admin"
    assert all(call[3].get("session") is session for call in db.account_memberships.calls)


@_run_async
async def test_membership_reassignment_witness_covers_both_users(monkeypatch):
    db, session = principal_environment(monkeypatch)
    db.users.rows.append({"_id": "other-user", "id": "new-user", "role": "trainer"})
    await memberships.witness_membership_change(db, user_ids=["new-user", "legacy-user", "new-user"], session=session)
    writes = [call for call in db.users.calls if call[0] == "update"]
    assert len(writes) == 2
    assert all(row[memberships._PRINCIPAL_GUARD] == Int64(1) for row in db.users.rows)
    assert not db.account_memberships.calls  # caller still owns the atomic mutation/commit


@_run_async
async def test_index_declaration_is_explicit_and_never_marks_readiness():
    db = SimpleNamespace(users=SimpleNamespace(create_index=AsyncMock(return_value="users_id_unique")))
    spec = memberships.principal_identity_index_spec(); spec["unique"] = False
    assert memberships.principal_identity_index_spec()["unique"] is True
    assert not memberships._PRINCIPAL_BINDINGS
    db.users.create_index.assert_not_awaited()
    assert await memberships.ensure_principal_identity_index(db) == "users_id_unique"
    db.users.create_index.assert_awaited_once_with([("id", 1)], name="users_id_unique", unique=True, sparse=False)
    assert not memberships._PRINCIPAL_BINDINGS


@_run_async
async def test_principal_revalidation_distinguishes_false_from_zero(monkeypatch):
    db, session = principal_environment(monkeypatch, user_changes={"disabled": False})
    principal = await care.resolve_canonical_principal(db, original=home_context(), session=session)
    db.users.rows[0]["disabled"] = 0
    with pytest.raises(care.CareAuthorityUnavailable, match="principal_facts_changed"):
        await care.revalidate_canonical_principal(db, principal=principal, session=session)


@_run_async
@pytest.mark.parametrize("failure", ["ambiguous", "write_unconfirmed"])
async def test_invite_participant_rejects_ambiguous_or_unconfirmed_update(monkeypatch, failure):
    rows = [member_row()]
    if failure == "ambiguous":
        rows.append(member_row(id="legacy-twin", _id="twin"))
    db, session = principal_environment(monkeypatch, member_rows=rows)
    if failure == "write_unconfirmed":
        db.account_memberships.fail_write = True
    with pytest.raises(memberships.PrincipalStorageUnavailable, match="membership_"):
        await memberships.upsert_invite_membership(db, {"id": "legacy-user"},
            invite={"role": "farrier"}, barn_id="other", session=session)
    assert db.account_memberships.rows == rows
    # The synthetic user witness may have been issued. Caller must abort;
    # this fake does not claim rollback, and no success/allow value is returned.


@_run_async
async def test_principal_attempt_change_during_read_denies_before_guard(monkeypatch):
    db, session = principal_environment(monkeypatch)
    original_find = db.users.find
    def find(*args, **kwargs):
        cursor = original_find(*args, **kwargs)
        original_list = cursor.to_list
        async def changed(length):
            rows = await original_list(length)
            session.delegate._server_session.transaction_id += 1
            return rows
        cursor.to_list = changed
        return cursor
    db.users.find = find
    with pytest.raises(memberships.PrincipalStorageUnavailable, match="principal_attempt_changed"):
        await care.resolve_canonical_principal(db, original=home_context(), session=session)
    assert not [call for call in db.users.calls if call[0] == "update"]


def authenticated_projection(**changes):
    user = {"id": "legacy-user", "home_barn_id": "home", "home_role": "trainer",
            "barn_id": "home", "role": "trainer"}
    user.update(changes)
    return user


def actual_provider_view(db, session):
    # The actual provider evaluator shape, without its transaction runner or app.
    from core.provider_client_decisions import ReadView
    return ReadView(db, session)


@pytest.mark.parametrize("alternate", [False, True])
def test_authenticated_context_projection_retains_current_selection_only(alternate):
    user = authenticated_projection()
    if alternate:
        user.update(barn_id="other", role="farrier", active_membership_id="stored-member")
    user.update(original_scope={"actor_id": "old-actor", "barn_id": "old-barn"},
                age=12, guardian=True, payer_id="payer", delegated_permissions=["all"])
    before = deepcopy(user)
    context = care.principal_context_from_authenticated_user(user)
    assert context == (other_context(requested_barn_id="other") if alternate else home_context())
    assert user == before
    assert not hasattr(context, "guardian") and not hasattr(context, "permissions")
    assert not care._CARE_POLICIES  # Projected roles/extra assertions grant nothing.


@pytest.mark.parametrize("change", ["missing_home", "wrong_home_role", "missing_membership",
                                   "home_membership", "numeric_id", "boolean_role", "null_barn"])
def test_authenticated_context_projection_rejects_inconsistent_server_shape(change):
    user = authenticated_projection()
    if change == "missing_home": del user["home_barn_id"]
    elif change == "wrong_home_role": user["home_role"] = "other-role"
    elif change == "missing_membership": user["barn_id"] = "other"
    elif change == "home_membership": user["active_membership_id"] = "stored-member"
    elif change == "numeric_id": user["id"] = 42
    elif change == "boolean_role": user["role"] = False
    else: user["barn_id"] = None
    with pytest.raises(care.CareAuthorityUnavailable, match="principal_server_context_"):
        care.principal_context_from_authenticated_user(user)


@_run_async
async def test_current_context_callback_is_read_only_and_not_a_fact_refresh(monkeypatch):
    db, session = principal_environment(monkeypatch)
    view = actual_provider_view(db, session)
    # Deliberately stale projection: context construction performs no row read.
    user = authenticated_projection(role="stale", home_role="stale")
    context = await care.current_principal_context(view, user, object())
    assert context.role == "stale"
    assert not db.users.calls and not db.account_memberships.calls and not view._records
    with pytest.raises(care.CareAuthorityUnavailable, match="principal_selection_changed"):
        await care.prepare_principal_evaluation(db, original=context, actor_id=context.actor_id,
            barn_id=context.barn_id, session=session, view=view)
    assert not [call for call in db.users.calls if call[0] == "update"]


@_run_async
async def test_evaluation_default_readiness_remains_closed():
    db, session = object(), object()
    view = SimpleNamespace(_db=db, _session=session)
    with pytest.raises(memberships.PrincipalStorageUnavailable, match="readiness_unbound"):
        await care.current_principal_context(view, authenticated_projection(), object())
    with pytest.raises(memberships.PrincipalStorageUnavailable, match="readiness_unbound"):
        await care.prepare_principal_evaluation(db, original=home_context(),
            actor_id="legacy-user", barn_id="home", session=session, view=view)


@_run_async
async def test_prefreeze_evaluation_uses_real_view_and_native_physical_keys(monkeypatch):
    from bson import ObjectId
    user_key, member_key = ObjectId("000000000000000000000001"), ObjectId("000000000000000000000002")
    db, session = principal_environment(monkeypatch, user_changes={"_id": user_key},
                                       member_rows=[member_row(_id=member_key)])
    view = actual_provider_view(db, session)
    original = other_context()
    handle = await care.prepare_principal_evaluation(db, original=original,
        actor_id="legacy-user", barn_id="other", session=session, view=view)
    before = len(db.users.calls), len(db.account_memberships.calls)
    result = care.require_principal_evaluation(handle, db=db, view=view, session=session,
                                               actor_id="legacy-user", barn_id="other")
    assert type(result) is care.CanonicalPrincipal
    assert type(result.physical_user_id) is ObjectId and result.physical_user_id == user_key
    assert type(result.physical_membership_id) is ObjectId and result.physical_membership_id == member_key
    assert result.context == original and result.context.membership_id == "stored-member"
    assert (len(db.users.calls), len(db.account_memberships.calls)) == before
    assert not view._records  # Identity never forges an A observation or plan.
    assert not hasattr(handle, "principal") and not hasattr(handle, "operation")
    assert len([call for call in db.users.calls if call[0] == "update"]) == 1
    care.discard_principal_evaluation(handle)
    care.discard_principal_evaluation(handle)
    with pytest.raises(care.CareAuthorityUnavailable, match="evaluation_unavailable"):
        care.require_principal_evaluation(handle, db=db, view=view, session=session,
                                          actor_id="legacy-user", barn_id="other")


@_run_async
@pytest.mark.parametrize("change", ["actor", "barn", "view", "context"])
async def test_evaluation_mismatched_original_context_denies_before_storage(monkeypatch, change):
    db, session = principal_environment(monkeypatch)
    view = actual_provider_view(db, session)
    original, actor, barn = home_context(), "legacy-user", "home"
    if change == "actor": actor = "another-user"
    elif change == "barn": barn = "another-barn"
    elif change == "view": view._session = object()
    else: original = {"actor_id": actor, "barn_id": barn}
    with pytest.raises(care.CareAuthorityUnavailable):
        await care.prepare_principal_evaluation(db, original=original, actor_id=actor,
                                                barn_id=barn, session=session, view=view)
    assert not db.users.calls and not db.account_memberships.calls


@_run_async
@pytest.mark.parametrize("change", ["new_view", "view_db", "view_session", "attempt",
                                   "readiness", "client", "actor", "barn"])
async def test_evaluation_rejects_changed_provenance_without_storage(monkeypatch, change):
    db, session = principal_environment(monkeypatch)
    view = actual_provider_view(db, session)
    handle = await care.prepare_principal_evaluation(db, original=home_context(),
        actor_id="legacy-user", barn_id="home", session=session, view=view)
    actor, barn = "legacy-user", "home"
    if change == "new_view": view = actual_provider_view(db, session)
    elif change == "view_db": view._db = object()
    elif change == "view_session": view._session = object()
    elif change == "attempt": session.delegate._server_session.transaction_id += 1
    elif change == "readiness": monkeypatch.setattr(memberships, "_PRINCIPAL_BINDINGS", MappingProxyType({}))
    elif change == "client": db.client = object()
    elif change == "actor": actor = "another-user"
    else: barn = "another-barn"
    before = len(db.users.calls)
    with pytest.raises((care.CareAuthorityUnavailable, memberships.PrincipalStorageUnavailable)):
        care.require_principal_evaluation(handle, db=db, view=view, session=session, actor_id=actor, barn_id=barn)
    assert len(db.users.calls) == before
    with pytest.raises(care.CareAuthorityUnavailable, match="evaluation_unavailable"):
        care.require_principal_evaluation(handle, db=db, view=view, session=session,
                                          actor_id="legacy-user", barn_id="home")


@_run_async
async def test_evaluation_cannot_be_forged_copied_or_restored(monkeypatch):
    from copy import copy
    import pickle
    db, session = principal_environment(monkeypatch)
    view = actual_provider_view(db, session)
    with pytest.raises(care.CareAuthorityUnavailable, match="evaluation_unminted"):
        care.PrincipalEvaluation()
    forged = object.__new__(care.PrincipalEvaluation)
    with pytest.raises(care.CareAuthorityUnavailable, match="evaluation_unavailable"):
        care.require_principal_evaluation(forged, db=db, view=view, session=session,
                                          actor_id="legacy-user", barn_id="home")
    handle = await care.prepare_principal_evaluation(db, original=home_context(),
        actor_id="legacy-user", barn_id="home", session=session, view=view)
    for copier in (copy, deepcopy, pickle.dumps):
        with pytest.raises(TypeError): copier(handle)
    care.discard_principal_evaluation(handle)


@_run_async
async def test_cancelled_reprepare_does_not_leave_old_evaluation_usable(monkeypatch):
    db, session = principal_environment(monkeypatch)
    view = actual_provider_view(db, session)
    args = dict(original=home_context(), actor_id="legacy-user", barn_id="home", session=session, view=view)
    old = await care.prepare_principal_evaluation(db, **args)
    entered, never = asyncio.Event(), asyncio.Event()
    async def blocked(*args, **kwargs):
        entered.set()
        await never.wait()
    monkeypatch.setattr(care, "resolve_canonical_principal", blocked)
    task = asyncio.create_task(care.prepare_principal_evaluation(db, **args))
    await entered.wait(); task.cancel()
    with pytest.raises(asyncio.CancelledError): await task
    with pytest.raises(care.CareAuthorityUnavailable, match="evaluation_unavailable"):
        care.require_principal_evaluation(old, db=db, view=view, session=session,
                                          actor_id="legacy-user", barn_id="home")


@_run_async
async def test_evaluation_checks_view_after_guard_await_before_minting(monkeypatch):
    db, session = principal_environment(monkeypatch)
    view = actual_provider_view(db, session)
    resolver = care.resolve_canonical_principal
    async def moved(*args, **kwargs):
        value = await resolver(*args, **kwargs)
        view._session = object()
        return value
    monkeypatch.setattr(care, "resolve_canonical_principal", moved)
    with pytest.raises(care.CareAuthorityUnavailable, match="evaluation_view_mismatch"):
        await care.prepare_principal_evaluation(db, original=home_context(),
            actor_id="legacy-user", barn_id="home", session=session, view=view)
    assert not any(record.view is view for record in care._PRINCIPAL_EVALUATIONS.values())
    assert any(call[0] == "update" for call in db.users.calls)
    # Caller must abort; the fake does not prove rollback of the issued guard.


@_run_async
@pytest.mark.parametrize("physical", ["user", "membership"])
async def test_revalidation_preserves_physical_type_even_when_values_compare_equal(monkeypatch, physical):
    db, session = principal_environment(monkeypatch, user_changes={"_id": 1},
                                       member_rows=[member_row(_id=2)])
    principal = await care.resolve_canonical_principal(db, original=other_context(), session=session)
    if physical == "user": db.users.rows[0]["_id"] = True
    else: db.account_memberships.rows[0]["_id"] = 2.0
    with pytest.raises(care.CareAuthorityUnavailable, match="principal_facts_changed"):
        await care.revalidate_canonical_principal(db, principal=principal, session=session)


@_run_async
@pytest.mark.parametrize("later_outcome", ["invalid_context", "cancelled"])
async def test_superseded_inflight_evaluation_cannot_mint_after_failed_refresh(monkeypatch, later_outcome):
    db, session = principal_environment(monkeypatch)
    view = actual_provider_view(db, session)
    args = dict(original=home_context(), actor_id="legacy-user", barn_id="home", session=session, view=view)
    first_entered, resume_first = asyncio.Event(), asyncio.Event()
    second_entered, never = asyncio.Event(), asyncio.Event()
    resolver = care.resolve_canonical_principal
    calls = 0

    async def suspended(*a, **kw):
        nonlocal calls
        calls += 1
        if calls == 1:
            first_entered.set()
            await resume_first.wait()
            return await resolver(*a, **kw)
        second_entered.set()
        await never.wait()  # No concurrent database call in this interleaving.

    monkeypatch.setattr(care, "resolve_canonical_principal", suspended)
    first = asyncio.create_task(care.prepare_principal_evaluation(db, **args))
    await first_entered.wait()
    if later_outcome == "invalid_context":
        with pytest.raises(care.CareAuthorityUnavailable, match="evaluation_context_mismatch"):
            await care.prepare_principal_evaluation(db, **{**args, "actor_id": "wrong-actor"})
    else:
        second = asyncio.create_task(care.prepare_principal_evaluation(db, **args))
        await second_entered.wait()
        second.cancel()
        with pytest.raises(asyncio.CancelledError): await second
    resume_first.set()
    with pytest.raises(care.CareAuthorityUnavailable, match="evaluation_superseded"):
        await first
    assert not any(record.view is view for record in care._PRINCIPAL_EVALUATIONS.values())
    assert id(view) not in care._PRINCIPAL_PREPARATIONS
    # The resumed first resolver may issue a guard; its caller must abort.
