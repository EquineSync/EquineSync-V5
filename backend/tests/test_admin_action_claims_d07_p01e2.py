"""P01-E2 D07 (R-487-D07): the canonical seal.

The obligations of the canonical ACK, correction 1 (D07-ACK-01, D07-ACK-02) and
correction 2 (the closed association), against Care's shared contract on main:

* an alias claim records the closed sixteen-field association once, at creation;
* an alias intent refused before any effect is sealed under the runner's own
  lease BEFORE any release, by a compare-and-set that requires the exact lease,
  ``running``, no effect marker and the unchanged association, and writes only
  the terminal state, the persisted refusal reason and the seal time;
* the exact claim is read back whatever the write returned or raised; only a
  confirmed seal yields a witness, assembled from the association plus the fixed
  schema and the exact persisted terminal fields;
* direct-key and ``NoEffect`` behaviour is unchanged.

The support aliases' own read-only observer of a seal (``confirmed_not_applied``)
validates the single candidate (state, identity, mapping and any present
association) before it may answer "no seal"; its cases are the third section.

Most cases drive ``core.admin_action_claims.run`` directly on the in-process
claim store, recording every write. The last section uses the real local Mongo
driver for what only it can show: exact embedded-document matching and the
readback after a raised write.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import admin_action_claims as claims  # noqa: E402
from core import admin_editor_commands as aec  # noqa: E402
from core import audit  # noqa: E402
from core.editor_commands import (  # noqa: E402
    CommandEvidenceUnavailable, _not_applied_editor_binding, _not_applied_witness, identity, version,
)
from audit_test_support import FakeAuditColl  # noqa: E402

USER = {"id": "operator-d07", "barn_id": "barn-d07", "platform_role": "super_admin", "role": "admin"}
ACTION, RTYPE, RID = "admin.portal.support.status_change", "support_ticket", "ticket-d07"
ASSOCIATION_KEYS = ["receipt_id", "request_id", "adapter", "action", "actor_id", "barn_id", "editor_fingerprint",
                    "context", "base_version", "claim_id", "action_id", "canonical_action", "resource_type",
                    "resource_id", "canonical_fingerprint", "proof_key"]


# ---------------------------------------------------------------------------
# Fixtures: a valid stored receipt row, a recording claim store, an audit store
# ---------------------------------------------------------------------------

def receipt_row(request_id="d07-request-0001", adapter="admin_support_editor", action="status", record="status"):
    key = identity(USER, adapter, action, request_id)
    context = {"adapter": adapter, "subject_id": "st_d07", "record_id": record, "source_version": "everyday-editor:v1"}
    return {**key, "context": context, "fingerprint": version({"request": request_id}),
            "base_version": version({"base": request_id}), "state": "pending",
            "started_at": "2026-10-24T00:00:00+00:00"}


def frozen_binding(row):
    """What the alias's admission freezes from the stored row."""
    editor = _not_applied_editor_binding(row)
    return MappingProxyType({**{k: editor[k] for k in claims._EDITOR_FIELDS if k != "context"},
                             "context": MappingProxyType(dict(editor["context"]))})


class Recording(claims._MemoryClaims):
    """The in-process claim store, recording every write in order."""

    def __init__(self):
        super().__init__()
        self.writes = []
        self.on_update = None  # (query, update) -> "raise" | "apply_then_raise" | None
        self.read_fails = False

    async def insert_one(self, doc):
        self.writes.append(("insert", None, dict(doc)))
        return await super().insert_one(doc)

    async def update_one(self, query, update):
        self.writes.append(("update", json.loads(json.dumps(query, default=str)), dict(update.get("$set") or {})))
        mode = self.on_update(query, update) if self.on_update else None
        if mode == "raise":
            raise RuntimeError("synthetic: the write never reached the store")
        result = await super().update_one(query, update)
        if mode == "apply_then_raise":
            raise TimeoutError("synthetic: acknowledgement lost after the write applied")
        return result

    async def find_one(self, query, projection=None):
        if self.read_fails:
            raise RuntimeError("synthetic: claim read failed")
        return await super().find_one(query, projection)

    def only(self):
        assert len(self.rows) == 1
        return next(iter(self.rows.values()))


class Audit(FakeAuditColl):
    def __init__(self):
        super().__init__()
        self.refuse = False

    async def insert_one(self, doc):
        if self.refuse:
            raise RuntimeError("synthetic: audit store refused")
        return await super().insert_one(doc)


@pytest.fixture
def env(monkeypatch):
    store, sink = Recording(), Audit()
    monkeypatch.setattr(claims, "_store", lambda db: store)
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=sink))
    audit.reset_health_for_tests()
    return SimpleNamespace(store=store, audit=sink, db=SimpleNamespace(), effects=[])


def callbacks(env, *, prepare=None):
    async def default_prepare():
        return {"intent": {"before": "new"}, "set": {"status": "in_progress"}}

    async def effect(attempt):
        env.effects.append(attempt.action_id)
        return True

    async def complete(attempt):
        return {"ok": True}

    async def landed(attempt):
        return bool(env.effects)

    return dict(prepare=prepare or default_prepare, effect=effect, complete=complete, receipt=complete, landed=landed)


async def alias_run(env, row, binding=None, **over):
    k = claims.alias_key.set(row["_id"])
    b = claims.alias_binding.set(frozen_binding(row) if binding is None else binding)
    try:
        return await claims.run(env.db, request=None, user=USER, action=ACTION, resource_type=RTYPE, resource_id=RID,
                                payload={"status": "in_progress"}, **{**callbacks(env), **over})
    finally:
        claims.alias_binding.reset(b)
        claims.alias_key.reset(k)


def direct_request(key):
    return Request({"type": "http", "method": "POST", "path": "/", "query_string": b"",
                    "headers": [(claims.HEADER.lower().encode(), key.encode())]})


async def direct_run(env, key, **over):
    return await claims.run(env.db, request=direct_request(key), user=USER, action=ACTION, resource_type=RTYPE,
                            resource_id=RID, payload={"status": "in_progress"}, **{**callbacks(env), **over})


def go(coro):
    return asyncio.run(coro)


async def _reached(event, task, timeout=30.0):
    """Wait for ``event`` while ``task`` runs; fail fast and clean up if the task
    ends first (its exception surfaces) or neither happens before the deadline."""
    waiter = asyncio.ensure_future(event.wait())
    done, _ = await asyncio.wait({waiter, task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    if waiter in done:
        return
    waiter.cancel()
    try:
        await waiter  # the cancelled waiter is awaited on every failure path
    except asyncio.CancelledError:
        pass
    if task in done:
        task.result()  # re-raises the first owner's own failure
        raise AssertionError("the first owner finished before reaching its gate")
    task.cancel()
    try:
        await task
    except BaseException:
        pass
    raise AssertionError("the first owner did not reach its gate in time")


# ---------------------------------------------------------------------------
# The association: closed, recorded once at creation, never on a direct claim
# ---------------------------------------------------------------------------

def test_an_alias_claim_records_the_closed_sixteen_field_association_at_creation(env):
    row = receipt_row()
    out = go(alias_run(env, row))
    assert out["ok"] is True and env.effects
    claim = env.store.only()
    assert list(claim["association"]) == ASSOCIATION_KEYS
    editor = _not_applied_editor_binding(row)
    assert {k: claim["association"][k] for k in claims._EDITOR_FIELDS} == editor
    assert claim["association"]["claim_id"] == claim["_id"] and claim["association"]["proof_key"] == row["_id"]
    assert claim["association"]["canonical_action"] == ACTION and claim["association"]["resource_type"] == RTYPE
    assert claim["association"]["canonical_fingerprint"] == claim["fingerprint"]
    assert claim["association"]["action_id"] == claim["action_id"] and claim["association"]["resource_id"] == RID
    inserted = env.store.writes[0]
    assert inserted[0] == "insert" and inserted[2]["association"] == claim["association"]
    assert all("association" not in w[2] for w in env.store.writes[1:])  # never rewritten


def test_a_direct_keyed_claim_carries_no_association(env):
    go(direct_run(env, "direct-key-0001"))
    claim = env.store.only()
    assert "association" not in claim and claim["proof_key"].startswith("admin_action:")


# ---------------------------------------------------------------------------
# The seal: before any release, exact preconditions, exact terminal fields
# ---------------------------------------------------------------------------

def test_a_refused_alias_intent_is_sealed_before_any_release_and_yields_the_exact_witness(env):
    row = receipt_row()
    env.audit.refuse = True
    with pytest.raises(claims.NotAppliedWitness) as sealed:
        go(alias_run(env, row))
    claim = env.store.only()
    assert not env.effects and env.audit.rows == []
    assert claim["state"] == claims.SEALED and claim["reason"] == "intent_refused"
    assert claim["effect_started_at"] is None and claim["lease"] is None and claim["lease_until"] is None
    assert sealed.value.witness == claims.witness_of(claim)
    assert list(sealed.value.witness) == ["schema", *ASSOCIATION_KEYS, "reason", "sealed_at"]
    assert sealed.value.witness["sealed_at"] == claim["sealed_at"]
    assert _not_applied_witness(sealed.value.witness, row) == sealed.value.witness  # Care's validator accepts it
    # the association is byte-identical before and after sealing
    assert json.dumps(env.store.writes[0][2]["association"]) == json.dumps(claim["association"])
    # every update before the seal leaves the state alone; the seal is the only terminal write; no release
    updates = [w for w in env.store.writes if w[0] == "update"]
    seal = updates[-1]
    assert seal[2]["state"] == claims.SEALED
    assert set(seal[2]) == {"state", "reason", "sealed_at", "lease", "lease_until", "updated_at"}
    assert seal[1]["lease"] and seal[1]["state"] == claims.RUNNING and seal[1]["effect_started_at"] is None
    assert seal[1]["association"] == claim["association"]
    assert all("state" not in w[2] for w in updates[:-1])
    assert not any(w[2].get("state") in (claims.OPEN, claims.UNCERTAIN) for w in updates)


def test_a_lost_seal_acknowledgement_is_confirmed_by_readback_with_the_persisted_seal_time(env):
    row = receipt_row()
    persisted = "2026-10-24T01:02:03.000004+00:00"

    def lose_ack(query, update):
        if (update.get("$set") or {}).get("state") == claims.SEALED:
            update["$set"]["sealed_at"] = persisted  # what the store keeps; the caller's value is not reused
            return "apply_then_raise"
        return None

    env.store.on_update = lose_ack
    env.audit.refuse = True
    with pytest.raises(claims.NotAppliedWitness) as sealed:
        go(alias_run(env, row))
    assert env.store.only()["sealed_at"] == persisted and sealed.value.witness["sealed_at"] == persisted


def test_an_unread_seal_answers_the_plain_refusal_and_releases_nothing(env):
    row = receipt_row()
    env.audit.refuse = True
    original = env.store.find_one
    seen = {"seal": False}

    async def find_one(query, projection=None):
        if seen["seal"]:
            raise RuntimeError("synthetic: readback failed")
        return await original(query, projection)

    def mark(query, update):
        if (update.get("$set") or {}).get("state") == claims.SEALED:
            seen["seal"] = True
        return None

    env.store.find_one, env.store.on_update = find_one, mark
    with pytest.raises(audit.AuditUnavailable) as refused:
        go(alias_run(env, row))
    assert not isinstance(refused.value, claims.NotAppliedWitness)
    updates = [w for w in env.store.writes if w[0] == "update"]
    assert updates[-1][2]["state"] == claims.SEALED  # the attempt; nothing after it
    assert not any(w[2].get("state") in (claims.OPEN, claims.UNCERTAIN) for w in updates)


def test_a_seal_that_does_not_apply_answers_the_plain_refusal_and_leaves_the_claim_held(env):
    row = receipt_row()
    env.audit.refuse = True

    def drop_seal(query, update):
        return "raise" if (update.get("$set") or {}).get("state") == claims.SEALED else None

    env.store.on_update = drop_seal
    with pytest.raises(audit.AuditUnavailable) as refused:
        go(alias_run(env, row))
    assert not isinstance(refused.value, claims.NotAppliedWitness)
    claim = env.store.only()
    assert claim["state"] == claims.RUNNING and claim["lease"]  # held under its lease: not released, not retaken
    assert "reason" not in claim and "sealed_at" not in claim


@pytest.mark.parametrize("change", ["lease", "state_open", "effect_started", "association", "claim_without_lease"])
def test_the_seal_compare_and_set_requires_each_precondition(env, change):
    row = receipt_row()
    env.audit.refuse = True
    env.store.on_update = lambda q, u: "raise" if (u.get("$set") or {}).get("state") == claims.SEALED else None
    with pytest.raises(audit.AuditUnavailable):
        go(alias_run(env, row))
    stored = env.store.only()
    claim = dict(stored)
    env.store.on_update = None
    if change == "lease":
        stored["lease"] = "someone-else"
    elif change == "state_open":
        stored["state"] = claims.OPEN
    elif change == "effect_started":
        stored["effect_started_at"] = "2026-10-24T00:00:01+00:00"
    elif change == "association":
        stored["association"] = {**stored["association"], "base_version": "0" * 64}
    else:
        claim["lease"] = None
    before = json.dumps(stored, sort_keys=True)
    assert go(claims._seal(env.store, claim)) is None
    assert json.dumps(env.store.only(), sort_keys=True) == before
    # control: the exact claim seals
    if change == "lease":
        stored["lease"] = claim["lease"]
        assert go(claims._seal(env.store, claim))["state"] == claims.SEALED


def test_a_seal_against_a_changed_association_does_not_apply(env):
    row = receipt_row()
    env.audit.refuse = True
    original = env.store.update_one

    async def tamper_first(query, update):
        if (update.get("$set") or {}).get("state") == claims.SEALED:
            env.store.only()["association"]["request_id"] = "tampered-0001"
        return await original(query, update)

    env.store.update_one = tamper_first
    with pytest.raises(audit.AuditUnavailable) as refused:
        go(alias_run(env, row))
    assert not isinstance(refused.value, claims.NotAppliedWitness)
    assert env.store.only()["state"] == claims.RUNNING


def test_a_command_that_finds_its_action_closed_unrecorded_is_told_it_was_not_applied(env):
    """That claim does not know the input, so a comparison would call this another request's key."""
    row = receipt_row()
    go(claims.seal_unrecorded(env.store, frozen_binding(row), actor_id=USER["id"], action=ACTION,
                              resource_type=RTYPE, resource_id=RID))
    sealed = dict(env.store.only())
    with pytest.raises(HTTPException) as late:
        go(alias_run(env, row))
    assert late.value.status_code == 409 and late.value.detail["code"] == "admin_action_not_applied"
    assert env.store.only() == sealed and not env.effects and env.audit.rows == []


def test_a_sealed_claim_refuses_every_later_transition(env):
    row = receipt_row()
    env.audit.refuse = True
    with pytest.raises(claims.NotAppliedWitness):
        go(alias_run(env, row))
    sealed = dict(env.store.only())
    held_lease = [w for w in env.store.writes if w[0] == "update"][-1][1]["lease"]
    stale = {**sealed, "lease": held_lease}
    for fields in ({"state": claims.OPEN, "lease": None}, {"state": claims.COMPLETED}, {"plan": {"x": 1}},
                   {"effect_started_at": "2026-10-24T00:00:02+00:00"}):
        assert go(claims._cas(env.store, stale, fields)) is False
        assert go(claims._cas(env.store, sealed, fields)) is False  # the null lease holds nothing either
    go(claims._release(env.store, stale, claims.OPEN, no_effect=True))
    assert env.store.only() == sealed
    with pytest.raises(HTTPException) as taken:
        go(claims._take(env.store, sealed, row["_id"], claims._now()))
    assert taken.value.status_code == 409 and taken.value.detail["code"] == "admin_action_not_applied"
    env.audit.refuse = False
    with pytest.raises(HTTPException) as again:
        go(alias_run(env, row))
    assert again.value.status_code == 409 and again.value.detail["code"] == "admin_action_not_applied"
    assert env.audit.rows == [] and not env.effects and env.store.only() == sealed


def test_a_stale_owner_cannot_seal_a_claim_another_owner_took_over(env):
    row = receipt_row()

    class Gated(Audit):
        def __init__(self):
            super().__init__()
            self.gate, self.entered, self.first = asyncio.Event(), asyncio.Event(), True

        async def insert_one(self, doc):
            if self.first and doc.get("action", "").endswith(".intent"):
                self.first = False
                self.entered.set()
                await self.gate.wait()
                raise RuntimeError("synthetic: the first owner's intent is refused late")
            return await super().insert_one(doc)

    gated = Gated()
    audit.db = SimpleNamespace(audit_log=gated)

    async def scenario():
        a = asyncio.create_task(alias_run(env, row))
        await _reached(gated.entered, a)
        for claim in env.store.rows.values():
            claim["lease_until"] = "2000-01-01T00:00:00+00:00"
        b = await alias_run(env, row)
        gated.gate.set()
        with pytest.raises(audit.AuditUnavailable) as stale:
            await a
        return b, stale.value

    b, stale = go(scenario())
    assert b["ok"] is True and len(env.effects) == 1
    assert not isinstance(stale, claims.NotAppliedWitness)
    claim = env.store.only()
    assert claim["state"] == claims.COMPLETED and "sealed_at" not in claim and "reason" not in claim


# ---------------------------------------------------------------------------
# Unchanged controls: direct keys, NoEffect, refusals from preconditions
# ---------------------------------------------------------------------------

def test_a_direct_keyed_refusal_releases_open_and_the_same_key_then_runs_once(env):
    env.audit.refuse = True
    with pytest.raises(audit.AuditUnavailable) as refused:
        go(direct_run(env, "direct-key-0002"))
    assert not isinstance(refused.value, claims.NotAppliedWitness)
    claim = env.store.only()
    assert claim["state"] == claims.OPEN and "sealed_at" not in claim and not env.effects
    env.audit.refuse = False
    assert go(direct_run(env, "direct-key-0002"))["ok"] is True
    assert len(env.effects) == 1 and env.store.only()["state"] == claims.COMPLETED


def test_no_effect_under_an_alias_ends_in_no_change_and_never_seals(env):
    """G6: an alias's NoEffect ends its claim in NO_CHANGE, with the status its read found and no write started;
    a direct request's is still released open (below, and test_admin_user_runner_g6)."""
    row = receipt_row()

    async def prepare():
        raise claims.NoEffect({"ok": True, "_noop": True}, status="suspended")

    out = go(alias_run(env, row, prepare=prepare))
    assert out["_noop"] is True and not env.effects
    claim = env.store.only()
    assert claim["state"] == claims.NO_CHANGE and "sealed_at" not in claim and "reason" not in claim
    assert claim["no_change_status"] == "suspended" and claim["effect_started_at"] is None and claim["lease"] is None


def test_a_precondition_refusal_under_an_alias_releases_open_and_never_seals(env):
    row = receipt_row()

    async def prepare():
        raise HTTPException(409, "Facility already disabled.")

    with pytest.raises(HTTPException) as refused:
        go(alias_run(env, row, prepare=prepare))
    assert refused.value.status_code == 409
    claim = env.store.only()
    assert claim["state"] == claims.OPEN and "sealed_at" not in claim


def test_an_existing_alias_claim_with_a_different_association_is_held(env):
    row = receipt_row()

    async def prepare():
        raise claims.NoEffect({"ok": True})

    go(alias_run(env, row, prepare=prepare))
    other = dict(frozen_binding(row))
    other["base_version"] = "1" * 64
    with pytest.raises(HTTPException) as held:
        go(alias_run(env, row, binding=MappingProxyType(other)))
    assert held.value.status_code == 409 and held.value.detail["code"] == "admin_action_unresolved"
    assert not env.effects and env.audit.rows == []


@pytest.mark.parametrize("audit_refuses", [True, False])
def test_a_direct_request_never_takes_an_alias_claim_under_the_alias_receipt_key(env, audit_refuses):
    # R-487-D07-01: an alias precondition refusal leaves its associated claim open;
    # a direct request under the same (legal) receipt-id key and matching input is
    # held before any audit row or effect, and the claim is untouched.
    row = receipt_row()

    async def refuse():
        raise HTTPException(409, "Facility already disabled.")

    with pytest.raises(HTTPException):
        go(alias_run(env, row, prepare=refuse))
    before = json.loads(json.dumps(env.store.only()))
    assert before["state"] == claims.OPEN and "association" in before
    writes = len(env.store.writes)
    env.audit.refuse = audit_refuses
    with pytest.raises(HTTPException) as held:
        go(direct_run(env, row["_id"]))
    assert held.value.status_code == 409 and held.value.detail["code"] == "admin_action_unresolved"
    assert not isinstance(held.value, claims.NotAppliedWitness)
    assert env.store.only() == before and len(env.store.writes) == writes
    assert env.audit.rows == [] and not env.effects
    # the alias's own retry keeps its normal flow
    env.audit.refuse = False
    assert go(alias_run(env, row))["ok"] is True
    assert len(env.effects) == 1 and env.store.only()["state"] == claims.COMPLETED


@pytest.mark.parametrize("association", [None, "x", {}, {"receipt_id": "y"}])
def test_any_present_association_fences_a_direct_request(env, association):
    row = receipt_row()

    async def noop():
        raise claims.NoEffect({"ok": True})

    go(alias_run(env, row, prepare=noop))
    env.store.only()["association"] = association
    before = json.loads(json.dumps(env.store.only()))
    with pytest.raises(HTTPException) as held:
        go(direct_run(env, row["_id"]))
    assert held.value.status_code == 409 and held.value.detail["code"] == "admin_action_unresolved"
    assert env.store.only() == before and env.audit.rows == [] and not env.effects


def test_a_direct_refusal_on_its_own_claim_never_seals(env):
    # seal eligibility is the current admitted binding, not a stored field
    env.audit.refuse = True
    with pytest.raises(audit.AuditUnavailable) as refused:
        go(direct_run(env, "direct-key-0003"))
    assert not isinstance(refused.value, claims.NotAppliedWitness)
    claim = env.store.only()
    assert claim["state"] == claims.OPEN and "sealed_at" not in claim


# R-487-D07-04: key ownership is decided by a unique reservation before any claim

def _claims_by_proof(env):
    return {("alias" if not c["proof_key"].startswith("admin_action:") else "direct"): c
            for c in env.store.rows.values()}


def test_a_direct_request_after_the_alias_reserved_its_key_is_held_before_any_claim(env):
    row = receipt_row()
    assert go(claims.reserve_key(env.db, USER["id"], row["_id"], claims.ALIAS_PROTOCOL)) == claims.ALIAS_PROTOCOL
    env.audit.refuse = False
    with pytest.raises(HTTPException) as held:
        go(direct_run(env, row["_id"]))
    assert held.value.status_code == 409 and held.value.detail["code"] == "admin_action_unresolved"
    assert env.store.rows == {} and env.store.writes == [] and env.audit.rows == [] and not env.effects
    assert go(alias_run(env, row))["ok"] is True and len(env.effects) == 1


def test_direct_success_first_then_the_alias_completes_in_its_own_namespace(env):
    row = receipt_row()
    assert go(direct_run(env, row["_id"]))["ok"] is True
    direct = json.loads(json.dumps(_claims_by_proof(env)["direct"]))
    assert direct["state"] == claims.COMPLETED and "association" not in direct
    out = go(alias_run(env, row))
    assert out["ok"] is True and len(env.effects) == 2
    both = _claims_by_proof(env)
    assert both["direct"] == direct  # never taken, released, settled or sealed by the alias
    assert both["alias"]["_id"] != direct["_id"] and both["alias"]["state"] == claims.COMPLETED
    assert both["alias"]["association"]["proof_key"] == row["_id"]


def test_direct_audit_refusal_first_then_the_alias_retry_completes_without_touching_it(env):
    row = receipt_row()
    env.audit.refuse = True
    with pytest.raises(audit.AuditUnavailable):
        go(direct_run(env, row["_id"]))
    direct = json.loads(json.dumps(_claims_by_proof(env)["direct"]))
    assert direct["state"] == claims.OPEN and not env.effects
    env.audit.refuse = False
    assert go(alias_run(env, row))["ok"] is True and len(env.effects) == 1
    both = _claims_by_proof(env)
    assert both["direct"] == direct and both["alias"]["state"] == claims.COMPLETED
    assert [r["action"] for r in env.audit.rows if r["action"].endswith(".intent")] == [ACTION + ".intent"]


def test_a_direct_key_that_names_a_stored_editor_receipt_is_held(env):
    row = receipt_row()

    class Receipts:
        async def find_one(self, query, projection=None):
            return {"_id": row["_id"]} if query == {"_id": row["_id"]} else None

    class DB:
        def __getitem__(self, name):
            assert name == claims.EDITOR_RECEIPTS
            return Receipts()

    env.db = DB()
    with pytest.raises(HTTPException) as held:
        go(direct_run(env, row["_id"]))
    assert held.value.status_code == 409 and env.store.rows == {} and env.audit.rows == []


@pytest.mark.parametrize("fail", ["insert", "read"])
def test_an_unconfirmed_key_reservation_holds_both_protocols_before_any_claim(env, monkeypatch, fail):
    class Broken(claims._MemoryClaims):
        async def insert_one(self, doc):
            if fail == "insert":
                raise RuntimeError("synthetic: reservation write failed")
            raise claims.DuplicateKeyError("owned")

        async def find_one(self, query, projection=None):
            raise RuntimeError("synthetic: reservation read failed")

    monkeypatch.setattr(claims, "_key_store", lambda db: Broken())
    row = receipt_row()
    for run in (lambda: direct_run(env, "direct-key-0009"), lambda: alias_run(env, row)):
        with pytest.raises(HTTPException) as held:
            go(run())
        assert held.value.status_code == 503 and held.value.detail["code"] == "admin_action_store_unavailable"
    assert env.store.rows == {} and env.audit.rows == [] and not env.effects


# ---------------------------------------------------------------------------
# Real local Mongo: exact embedded-document matching and raised-write readback
# ---------------------------------------------------------------------------

def _mongo_run(check):
    from test_onboarding_recovery_commands import run_db
    run_db(check)


@pytest.mark.requires_mongo
def test_real_mongo_seal_confirms_exact_association_and_a_lost_acknowledgement(_require_mongo, monkeypatch):
    sink = Audit()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=sink))
    audit.reset_health_for_tests()

    async def check(db):
        collection = db[claims.COLLECTION]

        class LoseSealAck:
            def __getattr__(self, name):
                return getattr(collection, name)

            async def update_one(self, query, update, *a, **k):
                result = await collection.update_one(query, update, *a, **k)
                if (update.get("$set") or {}).get("state") == claims.SEALED:
                    raise TimeoutError("synthetic: acknowledgement lost after the seal applied")
                return result

        monkeypatch.setattr(claims, "_store", lambda _db: LoseSealAck())
        env = SimpleNamespace(db=db, effects=[])
        row = receipt_row("d07-mongo-0001")
        sink.refuse = True
        with pytest.raises(claims.NotAppliedWitness) as sealed:
            await alias_run(env, row)
        stored = await collection.find_one({"proof_key": row["_id"]})
        assert stored["state"] == claims.SEALED and list(stored["association"]) == ASSOCIATION_KEYS
        assert sealed.value.witness == claims.witness_of(stored)
        assert sealed.value.witness["sealed_at"] == stored["sealed_at"]

        # the same association content in another key order is a different embedded
        # document to the server: the seal does not apply and nothing is released
        monkeypatch.setattr(claims, "_store", lambda _db: collection)
        row2 = receipt_row("d07-mongo-0002")
        original_seal = claims._seal

        async def reorder_then_seal(store, claim):
            await collection.update_one({"_id": claim["_id"]},
                                        {"$set": {"association": dict(reversed(list(claim["association"].items())))}})
            return await original_seal(store, claim)

        monkeypatch.setattr(claims, "_seal", reorder_then_seal)
        with pytest.raises(audit.AuditUnavailable) as refused:
            await alias_run(env, row2)
        assert not isinstance(refused.value, claims.NotAppliedWitness)
        held = await collection.find_one({"proof_key": row2["_id"]})
        assert held["state"] == claims.RUNNING and held["lease"] and "sealed_at" not in held
        assert not env.effects and sink.rows == []

    _mongo_run(check)


# ---------------------------------------------------------------------------
# confirmed_not_applied (D07-ACK-01): validate the single candidate
# ---------------------------------------------------------------------------

def stored_claim(row, *, state=claims.RUNNING, associated=True, actor_id=None, action=None, rtype=None):
    action_name, resource_type = aec.ALIAS_MAP[(row["adapter"], row["action"])]
    action_name, resource_type = action or action_name, rtype or resource_type
    actor = {"id": actor_id or row["actor_id"], "platform_role": "super_admin"}
    cid = claims.claim_identity(actor["id"], action_name, resource_type, RID, row["_id"], alias=True)
    claim = {"_id": cid, "action": action_name, "resource_type": resource_type, "resource_id": RID, "actor": actor,
             "fingerprint": version({"canonical": row["request_id"]}), "key_supplied": True, "proof_key": row["_id"],
             "action_id": "a" * 32, "state": state, "lease": "lease-1",
             "lease_until": "2026-10-24T00:02:00+00:00", "attempts": 1, "unresolved": None, "plan": None,
             "effect_started_at": None, "evidence": {}, "created_at": "2026-10-24T00:00:00+00:00"}
    if associated:
        claim["association"] = claims.association(_not_applied_editor_binding(row), claim)
    if state == claims.SEALED:
        claim.update(reason="intent_refused", sealed_at="2026-10-24T00:00:05.123456+00:00", lease=None,
                     lease_until=None)
    return claim


class Rows:
    """A claim store whose lookup answers exactly the given rows (or fails)."""

    def __init__(self, rows=(), fail=None):
        self.rows, self.fail = list(rows), fail

    def find(self, query, projection=None):
        if self.fail == "find":
            raise RuntimeError("synthetic: find failed")
        rows, fail = self.rows, self.fail

        class Cursor:
            async def to_list(self, length=None):
                if fail == "to_list":
                    raise RuntimeError("synthetic: cursor failed")
                return [json.loads(json.dumps(r)) for r in rows[:length]]
        return Cursor()


def observe(monkeypatch, row, rows=(), fail=None):
    monkeypatch.setattr(claims, "_store", lambda db: Rows(rows, fail))
    return go(aec.confirmed_not_applied(SimpleNamespace(), USER, json.loads(json.dumps(row))))


def test_no_candidate_is_no_matching_seal(monkeypatch):
    assert observe(monkeypatch, receipt_row()) is None


@pytest.mark.parametrize("state", [claims.RUNNING, claims.OPEN, claims.UNCERTAIN, claims.COMPLETED])
@pytest.mark.parametrize("associated", [False, True])
def test_a_valid_unsealed_candidate_is_no_seal_only_after_validation(monkeypatch, state, associated):
    row = receipt_row()
    assert observe(monkeypatch, row, [stored_claim(row, state=state, associated=associated)]) is None


@pytest.mark.parametrize("field,value", [("fingerprint", "not-a-sha256"), ("fingerprint", None),
                                         ("action_id", "a" * 257), ("resource_id", "r" * 257)])
def test_a_legacy_unbound_candidate_with_malformed_canonical_fields_holds(monkeypatch, field, value):
    # R-487-D07-02: the candidate's native canonical fields are validated even
    # without an association; only a well-formed legacy claim is the absence control
    row = receipt_row()
    claim = stored_claim(row, associated=False)
    claim[field] = value
    if field == "resource_id":
        claim["_id"] = claims.claim_identity(claim["actor"]["id"], claim["action"], claim["resource_type"], value,
                                             claim["proof_key"], alias=True)
    with pytest.raises(CommandEvidenceUnavailable):
        observe(monkeypatch, row, [claim])


def test_a_candidate_without_an_association_whose_id_is_not_its_own_holds(monkeypatch):
    # nothing else names the resource of such a claim, so only its recomputed id can tell
    row = receipt_row()
    claim = stored_claim(row, associated=False)
    claim["resource_id"] = "another-ticket"
    with pytest.raises(CommandEvidenceUnavailable):
        observe(monkeypatch, row, [claim])


def test_a_valid_seal_is_the_witness(monkeypatch):
    row = receipt_row()
    claim = stored_claim(row, state=claims.SEALED)
    witness = observe(monkeypatch, row, [claim])
    assert witness == claims.witness_of(claim) and witness["sealed_at"] == claim["sealed_at"]
    assert _not_applied_witness(witness, row) == witness


def _mutations():
    def state(v):
        return lambda c, r: c.update(state=v) if v is not None else c.pop("state")

    def key(k, v):
        return lambda c, r: c.update({k: v})

    def assoc(fn):
        return lambda c, r: fn(c["association"])

    def reorder(c, r):
        c["association"] = dict(reversed(list(c["association"].items())))

    def recompute(c):
        c["_id"] = claims.claim_identity(c["actor"]["id"], c["action"], c["resource_type"], c["resource_id"],
                                         c["proof_key"], alias=True)
        if "association" in c:
            c["association"]["claim_id"] = c["_id"]
            c["association"]["canonical_action"] = c["action"]
            c["association"]["resource_type"] = c["resource_type"]

    def remap(**fields):
        def apply(c, r):
            c.update(fields) if "actor" not in fields else c.update(actor={**c["actor"], "id": fields["actor"]})
            recompute(c)
        return apply

    def both(native, assoc_key, value, *, reid=False):
        def apply(c, r):
            c[native] = value
            c["association"][assoc_key] = value
            if reid:
                recompute(c)
        return apply

    return {
        # R-487-D07-02: malformed values copied consistently into the claim and its
        # association (self-consistent), which an equality check alone accepts
        "self_consistent_bad_fingerprint": both("fingerprint", "canonical_fingerprint", "not-a-sha256"),
        "self_consistent_upper_fingerprint": lambda c, r: both("fingerprint", "canonical_fingerprint",
                                                               c["fingerprint"].upper())(c, r),
        "self_consistent_null_fingerprint": both("fingerprint", "canonical_fingerprint", None),
        "self_consistent_long_resource_id": both("resource_id", "resource_id", "r" * 257, reid=True),
        "self_consistent_blank_resource_id": both("resource_id", "resource_id", "   ", reid=True),
        "self_consistent_non_string_resource_id": both("resource_id", "resource_id", 5, reid=True),
        "self_consistent_long_action_id": both("action_id", "action_id", "b" * 257),
        "self_consistent_blank_canonical_action": both("action", "canonical_action", "  ", reid=True),
        "self_consistent_long_resource_type": both("resource_type", "resource_type", "t" * 129, reid=True),
        "unknown_state": state("finished"), "missing_state": state(None), "non_string_state": state(1),
        "id_inconsistent": key("resource_id", "another-ticket"), "id_uppercase": lambda c, r: c.update(_id=c["_id"].upper()),
        "id_short": key("_id", "abc"), "proof_key_wrong": key("proof_key", "f" * 64),
        "action_id_blank": key("action_id", "  "), "action_id_long": key("action_id", "a" * 257),
        "action_id_non_string": key("action_id", 7),
        "wrong_action": remap(action="admin.facility.updated"), "wrong_resource_type": remap(resource_type="facility"),
        "wrong_actor": remap(actor="someone-else"),
        "association_null": key("association", None), "association_not_dict": key("association", "x"),
        "association_missing_field": assoc(lambda a: a.pop("canonical_fingerprint")),
        "association_extra_field": assoc(lambda a: a.update(schema="admin_action_not_applied/v1")),
        "association_editor_mismatch": assoc(lambda a: a.update(base_version="2" * 64)),
        "association_context_mismatch": assoc(lambda a: a["context"].update(record_id="assignment")),
        "association_canonical_mismatch": assoc(lambda a: a.update(action_id="b" * 32)),
        "association_reordered": reorder,
    }


MUTATIONS = _mutations()


@pytest.mark.parametrize("state", [claims.RUNNING, claims.SEALED])
@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_an_invalid_candidate_holds_and_is_never_no_seal(monkeypatch, name, state):
    row = receipt_row()
    claim = stored_claim(row, state=state)
    MUTATIONS[name](claim, row)
    with pytest.raises(CommandEvidenceUnavailable):
        observe(monkeypatch, row, [claim])


@pytest.mark.parametrize("change", [
    lambda c: c.pop("association"), lambda c: c.update(reason="refused"), lambda c: c.pop("reason"),
    lambda c: c.update(effect_started_at="2026-10-24T00:00:01+00:00"), lambda c: c.update(lease="lease-2"),
    lambda c: c.update(lease_until="2026-10-24T00:02:00+00:00"), lambda c: c.pop("sealed_at"),
    lambda c: c.update(sealed_at=12), lambda c: c.update(sealed_at=""), lambda c: c.update(sealed_at="2" * 65),
], ids=["no_association", "wrong_reason", "no_reason", "effect_marker", "lease", "lease_until", "no_sealed_at",
        "sealed_at_type", "sealed_at_empty", "sealed_at_long"])
def test_an_incomplete_seal_holds(monkeypatch, change):
    row = receipt_row()
    claim = stored_claim(row, state=claims.SEALED)
    change(claim)
    with pytest.raises(CommandEvidenceUnavailable):
        observe(monkeypatch, row, [claim])


@pytest.mark.parametrize("fail", ["find", "to_list"])
def test_a_failed_claim_read_holds(monkeypatch, fail):
    with pytest.raises(CommandEvidenceUnavailable):
        observe(monkeypatch, receipt_row(), fail=fail)


def test_two_candidates_hold(monkeypatch):
    row = receipt_row()
    with pytest.raises(CommandEvidenceUnavailable):
        observe(monkeypatch, row, [stored_claim(row), stored_claim(row, state=claims.SEALED)])


def test_a_malformed_or_unmapped_receipt_row_holds_before_any_read(monkeypatch):
    row = receipt_row()
    with pytest.raises(CommandEvidenceUnavailable):
        observe(monkeypatch, {**row, "fingerprint": "not-a-hash"}, fail="find")
    unmapped = receipt_row(adapter="admin_support_editor", action="close", record="status")
    with pytest.raises(CommandEvidenceUnavailable):
        observe(monkeypatch, unmapped, fail="find")


def test_the_observer_is_read_only(monkeypatch):
    row = receipt_row()
    claim = stored_claim(row, state=claims.SEALED)

    class NoWrites(Rows):
        def __getattr__(self, name):
            raise AssertionError("confirmed_not_applied used " + name)

    monkeypatch.setattr(claims, "_store", lambda db: NoWrites([claim]))
    assert go(aec.confirmed_not_applied(SimpleNamespace(), USER, row)) == claims.witness_of(claim)
