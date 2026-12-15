"""G3: the three fee assignments under the durable action runner, on a real MongoDB.

A provider's tier, a practice's tier and a barn's platform fee each state the terms they
replaced and the terms they put in force. Those are fixed when the action is planned, and
the write lands only on the terms it was planned over, so what the ledger says was replaced
is what was replaced. Every case runs against all three routes through the assembled app;
the overlapping ones hold a request at an exact store call, as the G2 suite does.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import AutoReconnect

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import admin_action_claims as claims  # noqa: E402
from core import audit  # noqa: E402
from core import barn_platform_fee as barn_fee  # noqa: E402
from test_admin_audit_p01e2 import _super_admin  # noqa: E402
from test_admin_webhook_note_runner_g2 import _entered, _Hold, _install  # noqa: E402

BILLING = "/api/admin/billing"
TIER_ACTION, BARN_ACTION = "admin.billing.fee_tier.assign", "admin.billing.barn_platform_fee.assign"
PRIVATE_NAME = "G3-PRIVATE-NAME"
FIRST, SECOND = "first reason", "second reason"
# kind: collection, path, audit action, the two assignments, and the rates (bps) before, after one, after two
KINDS = {
    "provider": SimpleNamespace(
        collection="users", path="providers/{}/fee-tier", action=TIER_ACTION, rates=(150, 100, 200),
        first={"tier": "pro", "reason": FIRST}, second={"tier": "free", "reason": SECOND}),
    "practice": SimpleNamespace(
        collection="provider_practices", path="practices/{}/fee-tier", action=TIER_ACTION, rates=(150, 100, 200),
        first={"tier": "pro", "reason": FIRST}, second={"tier": "free", "reason": SECOND}),
    "barn": SimpleNamespace(
        collection="barns", path="barns/{}/platform-fee", action=BARN_ACTION, rates=(75, 50, 0),
        first={"mode": "override", "bps": 50, "cap_cents": 1000, "reason": FIRST},
        second={"mode": "waived", "reason": SECOND}),
}


@pytest.fixture(params=list(KINDS))
def fee(request, client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_PRACTICE_ACCOUNTS_ENABLED", "1")
    for name in (barn_fee.ENV_BPS, barn_fee.ENV_CAP_CENTS):
        monkeypatch.delenv(name, raising=False)
    db, kind = isolated_app_database, KINDS[request.param]
    uid, _barn, headers = _super_admin(db)
    target = f"g3-{request.param}-{uuid.uuid4().hex[:12]}"
    db[kind.collection].insert_one({
        "provider": {"id": target, "email": f"{target}@fixtures.equinesync.invalid", "role": "farrier",
                     "full_name": PRIVATE_NAME, "account_status": "active"},
        "practice": {"id": target, "name": PRIVATE_NAME, "legal_name": PRIVATE_NAME, "category": "veterinary"},
        "barn": {"id": target, "name": PRIVATE_NAME, "population": "customer"},
    }[request.param])
    return SimpleNamespace(db=db, client=client, uid=uid, headers=headers, kind=kind, name=request.param,
                           target=target, url=f"{BILLING}/{kind.path.format(target)}")


def _key(name):
    return f"g3-{name}-{uuid.uuid4().hex[:12]}"


def _put(fee, key, body, headers=None):
    return fee.client.put(fee.url, headers={**(headers or fee.headers), **({claims.HEADER: key} if key else {})}, json=body)


def _row(fee):
    return fee.db[fee.kind.collection].find_one({"id": fee.target})


def _reason(fee):
    """The reason on the assignment the record carries now."""
    row = _row(fee)
    return (row.get(barn_fee.POLICY_FIELD) or {}).get("reason") if fee.name == "barn" \
        else row.get("provider_billing_tier_reason")


def _rate(fee, side):
    return (side["effective"] if fee.name == "barn" else side)["effective_bps" if fee.name != "barn" else "bps"]


def _rates(fee, answer):
    return _rate(fee, answer["previous"]), _rate(fee, answer["current"])


def _ledger(fee):
    field = {"provider": "provider_user_id", "practice": "practice_id", "barn": "barn_id"}[fee.name]
    return list(fee.db.billing_actions.find({field: fee.target}, {"_id": 0}).sort("created_at", 1))


def _claims(fee):
    return list(fee.db[claims.COLLECTION].find({"resource_id": fee.target}).sort("created_at", 1))


def _audit(fee, action_id, phase):
    return list(fee.db.audit_log.find({"metadata.action_id": action_id, "metadata.phase": phase}))


def _writes(fee, reason):
    def match(query, update, *rest):
        change = update.get("$set") or {}
        policy = change.get(barn_fee.POLICY_FIELD) or {}
        return reason in (change.get("provider_billing_tier_reason"), policy.get("reason"))
    return _Hold(fee.kind.collection, "update_one", match)


def _overlap(fee, scenario):
    async def run():
        transport = httpx.ASGITransport(app=fee.client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
            def send(key, body):
                return asyncio.ensure_future(api.put(fee.url, headers={**fee.headers, claims.HEADER: key}, json=body))
            return await scenario(send)
    return fee.client.portal.call(run)


def _lose_the_answer(fee, monkeypatch, key, body):
    """The assignment lands and its answer is lost before the ledger row is written."""
    original, state = AsyncIOMotorCollection.update_one, {"armed": True}
    hold = _writes(fee, body["reason"])

    async def lose(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        if state["armed"] and self.name == fee.kind.collection and hold.match(*args):
            state["armed"] = False
            raise AutoReconnect("synthetic: the assignment's answer was lost")
        return result

    with monkeypatch.context() as once:
        once.setattr(AsyncIOMotorCollection, "update_one", lose)
        r = _put(fee, key, body)
    assert state["armed"] is False, "the write was not reached"
    assert r.status_code == 503 and r.json()["detail"]["audit_outcome"] == "uncertain", r.text
    assert _reason(fee) == body["reason"] and _ledger(fee) == []


# ---------------------------------------------------------------------------
# One assignment, its evidence, and what is refused

def test_an_assignment_without_a_key_is_refused_before_anything_is_written(fee):
    before = _row(fee)
    r = _put(fee, None, fee.kind.first)
    assert r.status_code == 428 and r.json()["detail"]["code"] == "admin_action_key_required", r.text
    assert _row(fee) == before and _ledger(fee) == [] and _claims(fee) == []


def test_an_assignment_is_saved_once_and_its_key_answers_the_same_again(fee):
    key = _key("once")
    first = _put(fee, key, fee.kind.first)
    assert first.status_code == 200, first.text
    body = first.json()
    assert _rates(fee, body) == fee.kind.rates[:2] and body["audit_outcome_recorded"] is True
    after = _row(fee)
    [entry] = _ledger(fee)
    assert body["action"] == entry
    assert (entry["effective_bps"], entry["reason"], entry["performed_by"], entry["audit_action_id"]) == (
        fee.kind.rates[1], FIRST, fee.uid, body["audit_action_id"])
    again = _put(fee, key, fee.kind.first)
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert {k: again.json()[k] for k in ("previous", "current", "action")} == {
        k: body[k] for k in ("previous", "current", "action")}
    changed = _put(fee, key, fee.kind.second)
    assert changed.status_code == 409 and changed.json()["detail"]["code"] == "admin_action_mismatch"
    assert _row(fee) == after and _ledger(fee) == [entry]
    [intent] = _audit(fee, body["audit_action_id"], "intent")
    [outcome] = _audit(fee, body["audit_action_id"], "outcome")
    assert (intent["action"], outcome["action"], outcome["outcome"]) == (
        fee.kind.action + ".intent", fee.kind.action, "success")
    assert outcome["metadata"]["billing_action_id"] == entry["id"] and outcome["metadata"]["reason"] == FIRST


def test_the_same_terms_again_change_nothing_and_write_no_ledger_row(fee):
    assert _put(fee, _key("one"), fee.kind.first).status_code == 200
    before, ledger = _row(fee), _ledger(fee)
    again = _put(fee, _key("two"), {**fee.kind.first, "reason": "again"})
    assert again.status_code == 200 and again.json()["noop"] is True, again.text
    assert _rates(fee, again.json()) == (fee.kind.rates[1],) * 2
    assert _row(fee) == before and _ledger(fee) == ledger


def test_a_missing_target_is_not_found_and_leaves_no_ledger_row(fee):
    r = fee.client.put(f"{BILLING}/{fee.kind.path.format('g3-nobody')}", headers={**fee.headers, claims.HEADER: _key("gone")},
                       json=fee.kind.first)
    assert r.status_code == 404, r.text
    assert fee.db.billing_actions.count_documents({}) == 0


def test_an_assignment_is_refused_while_the_audit_store_is_down_and_its_key_works_afterwards(fee, monkeypatch):
    before, key = _row(fee), _key("outage")

    class Refusing:
        async def insert_one(self, doc):
            raise RuntimeError("synthetic: audit store down")

    with monkeypatch.context() as down:
        down.setattr(audit, "db", SimpleNamespace(audit_log=Refusing()))
        r = _put(fee, key, fee.kind.first)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "audit_unavailable", r.text
    assert _row(fee) == before and _ledger(fee) == []
    assert _put(fee, key, fee.kind.first).status_code == 200 and len(_ledger(fee)) == 1


# ---------------------------------------------------------------------------
# The terms an action states are its own, whatever came later

def test_a_replay_states_the_original_terms_after_a_later_assignment(fee, monkeypatch):
    key = _key("original")
    first = _put(fee, key, fee.kind.first).json()
    second = _put(fee, _key("later"), fee.kind.second)
    assert second.status_code == 200 and _rates(fee, second.json()) == fee.kind.rates[1:], second.text
    # a platform default changed since is not read back into it either
    monkeypatch.setenv(barn_fee.ENV_BPS, "12")
    monkeypatch.setenv(barn_fee.ENV_CAP_CENTS, "34")
    replay = _put(fee, key, fee.kind.first)
    assert replay.status_code == 200 and replay.json()["replayed"] is True, replay.text
    assert {k: replay.json()[k] for k in ("previous", "current", "action")} == {
        k: first[k] for k in ("previous", "current", "action")}
    assert _reason(fee) == SECOND and [e["effective_bps"] for e in _ledger(fee)] == list(fee.kind.rates[1:])


def test_a_replay_asks_for_the_callers_authority_again(fee):
    key = _key("authority")
    assert _put(fee, key, fee.kind.first).status_code == 200
    fee.db.users.update_one({"id": fee.uid}, {"$set": {"platform_role": "support_admin"}})
    r = _put(fee, key, fee.kind.first)
    assert r.status_code == 403 and "billing authority required" in r.text, r.text


# ---------------------------------------------------------------------------
# A lost answer is settled from the plan, once

@pytest.mark.parametrize("settled_by", ["its_own_key", "another_operators_next_action"])
def test_a_landed_assignment_whose_answer_was_lost_is_settled_with_its_own_terms_and_actor(fee, monkeypatch, settled_by):
    key = _key("lost")
    _lose_the_answer(fee, monkeypatch, key, fee.kind.first)
    [lost] = _claims(fee)
    if settled_by == "its_own_key":
        r = _put(fee, key, fee.kind.first)
        assert r.status_code == 200 and r.json()["reconciled"] is True, r.text
        assert _rates(fee, r.json()) == fee.kind.rates[:2]
        rates, resolver = list(fee.kind.rates[1:2]), fee.uid
    else:
        resolver, _barn, headers = _super_admin(fee.db)
        r = _put(fee, _key("next"), fee.kind.second, headers)
        assert r.status_code == 200 and _rates(fee, r.json()) == fee.kind.rates[1:], r.text
        rates = list(fee.kind.rates[1:])
    ledger = _ledger(fee)
    assert [e["effective_bps"] for e in ledger] == rates
    assert (ledger[0]["reason"], ledger[0]["performed_by"], ledger[0]["audit_action_id"]) == (
        FIRST, fee.uid, lost["action_id"])
    [resolution] = _audit(fee, lost["action_id"], "resolution")
    assert (resolution["metadata"]["initiated_by"], resolution["metadata"]["resolved_by"]) == (fee.uid, resolver)
    if fee.name == "barn":
        assert [h["new"]["reason"] for h in _row(fee)[barn_fee.HISTORY_FIELD]] == [FIRST, SECOND][:len(rates)]


# ---------------------------------------------------------------------------
# Two keys at once: each write lands only on the terms it was planned over

def test_an_assignment_planned_over_terms_that_have_since_changed_is_refused(fee, monkeypatch):
    """Both are planned over the starting terms. The older lands; the newer's ledger row would then
    say it replaced the starting terms, which it did not, so it is refused and writes nothing."""
    newer_key = _key("new")

    async def scenario(send):
        first, second = _writes(fee, FIRST), _writes(fee, SECOND)
        _install(monkeypatch, [first, second])
        older = send(_key("old"), fee.kind.first)
        await _entered(first, older)
        newer = send(newer_key, fee.kind.second)
        await _entered(second, newer)
        first.go.set()
        older = await older
        second.go.set()
        return older, await newer

    older, newer = _overlap(fee, scenario)
    assert older.status_code == 200, older.text
    assert newer.status_code == 409 and newer.json()["detail"]["code"] == "admin_action_target_changed", newer.text
    assert "new Idempotency-Key" in newer.json()["detail"]["message"]
    assert _reason(fee) == FIRST and [e["reason"] for e in _ledger(fee)] == [FIRST]
    [outcome] = _audit(fee, newer.json()["detail"]["action_id"], "outcome")
    assert outcome["outcome"] == "refused"
    retry = _put(fee, _key("reviewed"), fee.kind.second)
    assert retry.status_code == 200 and _rates(fee, retry.json()) == fee.kind.rates[1:], retry.text


def test_an_older_assignment_that_arrives_after_a_newer_one_landed_is_not_applied(fee, monkeypatch):
    async def scenario(send):
        hold = _writes(fee, FIRST)
        _install(monkeypatch, [hold])
        older = send(_key("old"), fee.kind.first)
        await _entered(hold, older)
        newer = await send(_key("new"), fee.kind.second)
        hold.go.set()
        return newer, await older

    newer, older = _overlap(fee, scenario)
    assert newer.status_code == 200, newer.text
    assert older.status_code == 409 and older.json()["detail"]["code"] == "admin_action_not_applied", older.text
    assert _reason(fee) == SECOND and [e["reason"] for e in _ledger(fee)] == [SECOND]


def test_a_delayed_write_does_not_land_when_the_same_terms_have_come_back(fee, monkeypatch):
    """The terms go first, second, first again. A write planned over the earlier ``first`` is refused
    by when those terms were set, not only by what they say, whatever the runner's own order says."""
    assert _put(fee, _key("a"), fee.kind.first).status_code == 200

    async def scenario(send):
        hold = _writes(fee, "late")
        _install(monkeypatch, [hold])
        late = send(_key("late"), {**fee.kind.second, "reason": "late"})
        await _entered(hold, late)
        assert (await send(_key("b"), fee.kind.second)).status_code == 200
        assert (await send(_key("c"), fee.kind.first)).status_code == 200
        order = {f"{claims.PROOF_FIELD}.order_{fee.kind.action.replace('.', '_')}": ""}
        assert fee.db[fee.kind.collection].update_one({"id": fee.target}, {"$unset": order}).modified_count == 1
        hold.go.set()
        return await late

    late = _overlap(fee, scenario)
    assert late.status_code == 409 and late.json()["detail"]["code"] == "admin_action_target_changed", late.text
    assert _reason(fee) == FIRST and "late" not in [e["reason"] for e in _ledger(fee)]


# ---------------------------------------------------------------------------
# What is kept, and what is answered

def test_the_claim_holds_no_name_and_no_answer_returns_the_action_proofs(fee):
    r = _put(fee, _key("private"), fee.kind.first)
    assert r.status_code == 200, r.text
    assert PRIVATE_NAME not in str(_claims(fee))
    assert claims.PROOF_FIELD in _row(fee)
    reads = [fee.url] + {
        "provider": [f"{BILLING}/kyc/accounts", f"{BILLING}/kyc/accounts/individual/{fee.target}",
                     f"/api/admin/portal/users/{fee.target}"],
        "practice": [f"{BILLING}/kyc/accounts", f"{BILLING}/kyc/accounts/practice/{fee.target}"],
        "barn": [f"/api/admin/portal/facilities/{fee.target}"],
    }[fee.name]
    for url in reads:
        read = fee.client.get(url, headers=fee.headers)
        assert read.status_code == 200, (url, read.text[:200])
        assert claims.PROOF_FIELD not in read.text, url
    assert claims.PROOF_FIELD not in r.text


@pytest.mark.parametrize("fee", ["practice"], indirect=True)
def test_no_practice_fee_answers_while_practice_accounts_are_off_a_replay_included(fee, monkeypatch):
    key = _key("flag")
    assert _put(fee, key, fee.kind.first).status_code == 200
    monkeypatch.delenv("PROVIDER_PRACTICE_ACCOUNTS_ENABLED")
    assert _put(fee, key, fee.kind.first).status_code == 404
