"""P01-E2: regressions for the review findings fixed on the integrated head.

Runner (core.admin_action_claims, in-process store, recorded writes):
* a proof is landed only when it is a mapping naming this action;
* a started action whose preparation finds a no-op stays held;
* a replay never confirms its success with an earlier attempt's refused outcome;
* a sibling settlement whose resolution row is not recorded holds the new action;
* a seal needs each cleared field present and null.

Routes (the real application on the local database):
* a payout backfill whose Stripe client cannot be built is a pre-write refusal,
  and the same key then runs once Stripe is configured;
* a KYC hold whose answer was lost is confirmed under its key after it expires;
* the suspend revoke's cutoff is taken before ownership is read, so a token
  issued during that read is not revoked.
"""
from __future__ import annotations

import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorCollection

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import admin_action_claims as claims  # noqa: E402
from core import audit  # noqa: E402
from core.editor_commands import CommandEvidenceUnavailable  # noqa: E402
from test_admin_action_claims_d07_p01e2 import (  # noqa: E402,F401  (env is a fixture)
    direct_run, env, go, observe, receipt_row, stored_claim,
)
from test_admin_action_claims_p01e2 import _fault, _hdr, actor  # noqa: E402,F401  (actor is a fixture)


# ---------------------------------------------------------------------------
# landed_on: a proof that names this action, nothing else

class _One:
    def __init__(self, row):
        self.row = row

    async def find_one(self, query, projection=None):
        return self.row


def _attempt(action_id="act-1", proof_key="admin_action:claim-1"):
    return SimpleNamespace(proof_path=f"{claims.PROOF_FIELD}.{proof_key}", action_id=action_id, claim_id="claim-1")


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


# ---------------------------------------------------------------------------
# a seal needs each cleared field present and null

@pytest.mark.parametrize("field", ["effect_started_at", "lease", "lease_until"])
def test_a_seal_missing_a_cleared_field_holds(monkeypatch, field):
    row = receipt_row()
    claim = stored_claim(row, state=claims.SEALED)
    claim.pop(field)
    with pytest.raises(CommandEvidenceUnavailable):
        observe(monkeypatch, row, [claim])


def test_the_seal_readback_requires_each_cleared_field(env):
    row = receipt_row()
    claim = stored_claim(row, state=claims.RUNNING)
    go(env.store.insert_one(dict(claim)))
    original = env.store.update_one

    async def drop_lease_until(query, update):
        result = await original(query, update)
        env.store.rows[claim["_id"]].pop("lease_until", None)
        return result

    env.store.update_one = drop_lease_until
    assert go(claims._seal(env.store, claim)) is None


# ---------------------------------------------------------------------------
# Routes on the real application

def _vet(db, acct):
    uid = uuid.uuid4().hex
    db.users.insert_one({"id": uid, "email": f"vet-{uid[:8]}@example.com", "role": "veterinarian",
                         "role_status": "active", "account_status": "active", "full_name": "Vet",
                         "stripe_connect_account_id": acct, "stripe_connect_status": "pending"})
    return uid


def test_a_backfill_whose_stripe_client_cannot_be_built_is_retryable(actor, monkeypatch):
    import routes.admin_billing_actions as billing
    acct = "acct_rv_" + uuid.uuid4().hex[:8]
    _vet(actor.db, acct)
    key = "backfill-" + uuid.uuid4().hex[:10]

    def broken(api_key):
        raise RuntimeError("synthetic: no Stripe key")

    monkeypatch.setattr(billing, "stripe_client", broken)
    url = "/api/admin/billing/payouts/backfill"
    first = actor.client.post(url, headers=_hdr(actor, key), json={"account_id": acct, "limit": 5})
    assert first.status_code == 503, first.text
    claim = actor.db[claims.COLLECTION].find_one({"action": "admin.billing.payouts_backfilled"})
    assert claim["state"] == claims.OPEN and not claim.get("effect_started_at")

    class _Stripe:
        class v1:
            class payouts:
                @staticmethod
                def list(params=None, options=None):
                    return []

    async def record(dbx, account_id, items, request=None):
        return []

    monkeypatch.setattr(billing, "stripe_client", lambda api_key: _Stripe())
    monkeypatch.setattr(billing.payouts, "payouts_from_listing", lambda listing: [])
    monkeypatch.setattr(billing.payouts, "record_listed_payouts", record)
    again = actor.client.post(url, headers=_hdr(actor, key), json={"account_id": acct, "limit": 5})
    assert again.status_code == 200, again.text


def test_a_landed_hold_is_confirmed_under_its_key_after_it_expires(actor, monkeypatch):
    import routes.admin_billing_actions as billing
    vet = _vet(actor.db, "acct_rv_" + uuid.uuid4().hex[:8])
    url = f"/api/admin/billing/kyc/accounts/individual/{vet}/override"
    expires = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
    body = {"action": "hold", "reason": "review hold", "expires_at": expires}
    key = "hold-" + uuid.uuid4().hex[:10]
    _fault(monkeypatch, "users", mode="after")
    first = actor.client.post(url, headers=_hdr(actor, key), json=body)
    assert first.status_code == 503, first.text

    class _Later(datetime):  # the route's clock moves past the hold's expiry
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(hours=1)

    monkeypatch.setattr(billing, "datetime", _Later)
    retry = actor.client.post(url, headers=_hdr(actor, key), json=body)
    assert retry.status_code == 200 and retry.json().get("reconciled") is True, retry.text
    fresh = actor.client.post(url, headers=_hdr(actor, "hold-" + uuid.uuid4().hex[:10]), json=body)
    assert fresh.status_code == 422 and "future" in fresh.text  # a new hold that has expired is still refused


def test_a_token_issued_while_suspension_ownership_is_read_is_not_revoked(actor, monkeypatch):
    db = actor.db
    target = uuid.uuid4().hex
    db.users.insert_one({"id": target, "email": f"t-{target[:8]}@example.com", "role": "horse_owner",
                         "barn_id": actor.barn, "role_status": "active", "account_status": "active",
                         "full_name": "Target"})
    old = {"_id": "rt_old_" + target[:8], "token_hash": "old-" + target, "user_id": target, "revoked": False,
           "created_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()}
    db.refresh_tokens.insert_one(old)
    original = AsyncIOMotorCollection.find_one
    issued = {}

    async def find_one(self, query, *args, **kwargs):
        row = await original(self, query, *args, **kwargs)
        projection = args[0] if args else kwargs.get("projection")
        if (self.name == "users" and query == {"id": target} and not issued
                and projection == {"_id": 0, "account_status": 1, "suspended_at": 1}):
            # a reactivation and a new session land while ownership is being read
            issued["id"] = "rt_new_" + target[:8]
            await self.database["refresh_tokens"].insert_one(
                {"_id": issued["id"], "token_hash": "new-" + target, "user_id": target, "revoked": False,
                 "created_at": datetime.now(timezone.utc).isoformat()})  # issued during the read
        return row

    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", find_one)
    r = actor.client.post(f"/api/admin/portal/users/{target}/suspend", headers=actor.headers)
    assert r.status_code == 200, r.text
    assert issued, "the ownership read did not run"
    assert db.refresh_tokens.find_one({"_id": old["_id"]})["revoked"] is True
    assert db.refresh_tokens.find_one({"_id": issued["id"]})["revoked"] is False
