"""P01-E2: regressions for the review findings fixed on the integrated head.

Runner (core.admin_action_claims, in-process store, recorded writes):
* a proof is landed only when it is a mapping naming this action;
* a started action whose preparation finds a no-op stays held;
* a replay never confirms its success with an earlier attempt's refused outcome;
* a sibling settlement whose resolution row is not recorded holds the new action.

The cases that drive later routes (payout backfill, the KYC hold, the suspend
revoke) come with those routes.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import admin_action_claims as claims  # noqa: E402
from core import audit  # noqa: E402
from test_admin_action_claims_d07_p01e2 import direct_run, env, go  # noqa: E402,F401  (env is a fixture)


# ---------------------------------------------------------------------------
# landed_on: a proof that names this action, nothing else

class _One:
    def __init__(self, row):
        self.row = row

    async def find_one(self, query, projection=None):
        return self.row


def _attempt(action_id="act-1", proof_key="admin_action:claim-1"):
    return SimpleNamespace(proof_key=proof_key, action_id=action_id, claim_id="claim-1",
                           order_key="order_g", order="2026-12-15T00:00:00.000000+00:00|claim-1")


@pytest.mark.parametrize("row,expected", [
    (None, False),
    ({"_id": 1}, False),
    ({"_id": 1, claims.PROOF_FIELD: {}}, False),
    ({"_id": 1, claims.PROOF_FIELD: None}, None),
    ({"_id": 1, claims.PROOF_FIELD: "x"}, None),
    ({"_id": 1, claims.PROOF_FIELD: {"admin_action:claim-1": None}}, None),
    ({"_id": 1, claims.PROOF_FIELD: {"admin_action:claim-1": "x"}}, None),
    ({"_id": 1, claims.PROOF_FIELD: {"admin_action:claim-1": {"action_id": "another"}}}, None),
    ({"_id": 1, claims.PROOF_FIELD: {"admin_action:claim-1": {"action_id": "act-1", "at": "t"}}}, True),
    ({"_id": 1, claims.PROOF_FIELD: {"admin_action:claim-1": {"id": "s", "ok": True, "audit_action_id": "act-1"}}}, True),
], ids=["no_record", "no_container", "empty_container", "null_container", "string_container", "null_proof", "string_proof", "other_action",
        "canonical_stamp", "alias_proof"])
def test_a_proof_is_landed_only_when_it_names_this_action(row, expected):
    assert go(claims.landed_on(_One(row), {"id": "t"}, _attempt())) is expected


@pytest.mark.parametrize("saved,own_proof,expected", [
    ("2026-12-14T23:59:59.999999+00:00|zzz", False, False),
    ("2026-12-15T00:00:00.000000+00:00|claim-0", False, False),
    ("2026-12-15T00:00:00.000000+00:00|claim-2", False, "superseded"),
    ("2026-12-15T00:00:00.000001+00:00|aaa", False, "superseded"),
    (None, False, None),
    ("2026-12-15T00:00:00.000001+00:00|aaa", True, True),
], ids=["earlier", "same_time_lower_id", "same_time_higher_id", "later", "malformed", "later_but_this_one_landed"])
def test_a_later_order_with_no_proof_means_this_action_can_never_land(saved, own_proof, expected):
    """G2. The proof is read first: an action that landed and was then replaced did land."""
    row = {"_id": 1, claims.PROOF_FIELD: {"order_g": saved, "order_other": "9999",
                                          **({"admin_action:claim-1": {"action_id": "act-1"}} if own_proof else {})}}
    if expected == "superseded":
        with pytest.raises(claims.Superseded):
            go(claims.landed_on(_One(row), {"id": "t"}, _attempt()))
    else:
        assert go(claims.landed_on(_One(row), {"id": "t"}, _attempt())) is expected


@pytest.mark.requires_mongo
def test_landed_on_reads_the_container_through_a_real_mongo_projection(_require_mongo):
    from test_onboarding_recovery_commands import run_db
    attempt = _attempt()

    async def check(db):
        rows = {
            "missing": ({"id": "missing"}, False),
            "empty": ({"id": "empty", claims.PROOF_FIELD: {}}, False),
            "null_container": ({"id": "null_container", claims.PROOF_FIELD: None}, None),
            "string_container": ({"id": "string_container", claims.PROOF_FIELD: "x"}, None),
            "null_proof": ({"id": "null_proof", claims.PROOF_FIELD: {"admin_action:claim-1": None}}, None),
            "other_action": ({"id": "other_action", claims.PROOF_FIELD: {"admin_action:claim-1": {"action_id": "x"}}}, None),
            "landed": ({"id": "landed", claims.PROOF_FIELD: {"admin_action:claim-1": {"action_id": "act-1"}}}, True),
        }
        await db.records.insert_many([doc for doc, _ in rows.values()])
        for name, (doc, expected) in rows.items():
            assert await claims.landed_on(db.records, {"id": doc["id"]}, attempt) is expected, name
        assert await claims.landed_on(db.records, {"id": "absent"}, attempt) is False

    run_db(check)


# ---------------------------------------------------------------------------
# a started action's no-op stays held

def test_a_started_action_whose_preparation_finds_a_no_op_stays_held(env):
    async def started_then_lost(attempt):
        raise RuntimeError("synthetic: the write's answer was lost")

    with pytest.raises(HTTPException) as first:
        go(direct_run(env, "noop-key-0001", effect=started_then_lost, landed=lambda a: _false()))
    assert first.value.status_code == 503
    assert env.store.only()["state"] == claims.UNCERTAIN and env.store.only()["effect_started_at"]

    async def already_holds():
        raise claims.NoEffect({"ok": True, "noop": True})

    with pytest.raises(HTTPException) as held:
        go(direct_run(env, "noop-key-0001", prepare=already_holds, effect=started_then_lost,
                      landed=lambda a: _false()))
    assert held.value.status_code == 409 and held.value.detail["code"] == "admin_action_unresolved"
    assert env.store.only()["state"] == claims.UNCERTAIN


async def _false():
    return False


def test_a_no_op_with_no_started_effect_still_answers_the_no_op(env):
    async def already_holds():
        raise claims.NoEffect({"ok": True, "noop": True})

    assert go(direct_run(env, "noop-key-0002", prepare=already_holds))["noop"] is True
    assert env.store.only()["state"] == claims.OPEN


# ---------------------------------------------------------------------------
# a replay confirms only the completed attempt's own outcome

def test_a_replay_never_confirms_success_with_an_earlier_refused_outcome(env, monkeypatch):
    go(direct_run(env, "replay-key-0001"))
    claim = env.store.only()
    claim["outcome_recorded"] = False  # the success outcome row was lost
    resolutions = []

    async def status(action_id):
        return {"audit_action_id": action_id, "audit_outcome": "refused", "audit_outcome_recorded": True}

    async def resolution(**kwargs):
        resolutions.append(kwargs["action_id"])
        return True

    monkeypatch.setattr(audit, "outcome_status", status)
    monkeypatch.setattr(audit, "record_resolution", resolution)
    out = go(direct_run(env, "replay-key-0001"))
    assert out["replayed"] is True and resolutions == [claim["action_id"]]


# ---------------------------------------------------------------------------
# a seal is confirmed only with each cleared field present and null

@pytest.mark.parametrize("missing", [None, "effect_started_at", "lease", "lease_until"])
def test_the_seal_readback_requires_each_cleared_field(env, missing):
    claim = {"_id": "claim-1", "action_id": "act-1", "state": claims.RUNNING, "lease": "lease-1",
             "lease_until": "2026-10-24T00:02:00+00:00", "effect_started_at": None, "association": {"claim_id": "claim-1"}}
    go(env.store.insert_one(dict(claim)))
    original = env.store.update_one

    async def drop_the_field(query, update):
        result = await original(query, update)
        env.store.rows["claim-1"].pop(missing, None)
        return result

    env.store.update_one = drop_the_field
    sealed = go(claims._seal(env.store, claim))
    assert (sealed is None) is (missing is not None)


# ---------------------------------------------------------------------------
# an unconfirmed sibling settlement holds the new action

def test_an_unrecorded_sibling_resolution_holds_the_new_action(env, monkeypatch):
    state = {"fail": True}

    async def complete(attempt):
        if state["fail"]:
            raise RuntimeError("synthetic: completion lost after the effect")
        return {"ok": True}

    async def landed(attempt):
        return bool(env.effects)

    with pytest.raises(HTTPException):
        go(direct_run(env, "sibling-key-a", complete=complete, receipt=complete, landed=landed))
    assert len(env.effects) == 1
    state["fail"] = False

    async def unrecorded(**kwargs):
        return False

    monkeypatch.setattr(audit, "record_resolution", unrecorded)
    with pytest.raises(HTTPException) as held:
        go(direct_run(env, "sibling-key-b", complete=complete, receipt=complete, landed=landed))
    assert held.value.status_code == 409 and held.value.detail["code"] == "admin_action_unresolved"
    assert len(env.effects) == 1  # the new action applied nothing
