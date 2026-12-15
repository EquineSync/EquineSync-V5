"""G3: the payout-account review and the hold or lift, under the durable action runner, on a real MongoDB.

A hold stops a payee from being paid, so what must hold is: an answer is never "applied" when it was not, a later
decision is never undone by an earlier one that arrives late, and a Stripe update and a hold never erase one another.
Every case runs for an individual's account and for a practice's, through the assembled app; the overlapping ones stop
a request at an exact store call, as the G2 suite does.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import datetime, timedelta, timezone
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
from core import provider_kyc as kyc  # noqa: E402
from test_admin_audit_p01e2 import _super_admin  # noqa: E402
from test_admin_webhook_note_runner_g2 import _entered, _Hold, _install  # noqa: E402

HOLD = {"action": "hold", "reason": "Identity report"}
LIFT = {"action": "lift", "reason": "Cleared"}
REVIEW = {"outcome": "needs_follow_up", "note": "G3-REVIEW-NOTE asked for the ID scan"}
COLLECTIONS = {"individual": "users", "practice": "provider_practices"}
ORDER = f"{claims.PROOF_FIELD}.order_payout_hold"


def _account(acct, **over):
    requirements = {"currently_due": [], "past_due": [], "eventually_due": [], "pending_verification": [], "errors": [],
                    "disabled_reason": None, "current_deadline": None, **over.pop("requirements", {})}
    return {"id": acct, "details_submitted": True, "charges_enabled": True, "payouts_enabled": True,
            "requirements": requirements, **over}


@pytest.fixture(params=list(COLLECTIONS))
def pay(request, client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_PRACTICE_ACCOUNTS_ENABLED", "1")
    db, kind = isolated_app_database, request.param
    uid, _barn, headers = _super_admin(db)
    target, acct = f"g3k-{kind}-{uuid.uuid4().hex[:12]}", f"acct_{uuid.uuid4().hex[:14]}"
    row = {"id": target, "stripe_connect_account_id": acct, "stripe_connect_status": "active",
           "payout_eligibility": kyc.build_eligibility(_account(acct))}
    row.update({"email": f"{target}@fixtures.equinesync.invalid", "role": "farrier", "full_name": "G3 Payee",
                "account_status": "active"} if kind == "individual" else {"name": "G3 Practice", "category": "veterinary",
               "authorized_representative": {"user_id": f"{target}-rep"}})  # without one a practice is restricted
    db[COLLECTIONS[kind]].insert_one(row)
    return SimpleNamespace(db=db, client=client, uid=uid, headers=headers, kind=kind, target=target, acct=acct,
                           rows=db[COLLECTIONS[kind]], name=COLLECTIONS[kind],
                           url=f"/api/admin/billing/kyc/accounts/{kind}/{target}")


def _key(name):
    return f"g3k-{name}-{uuid.uuid4().hex[:12]}"


def _send(pay, key, body, headers=None):
    verb = "review" if "note" in body else "override"
    return pay.client.post(f"{pay.url}/{verb}", json=body,
                           headers={**(headers or pay.headers), **({claims.HEADER: key} if key else {})})


def _elig(pay):
    return pay.rows.find_one({"id": pay.target}).get("payout_eligibility")


def _ledger(pay):
    field = "provider_user_id" if pay.kind == "individual" else "practice_id"
    return list(pay.db.billing_actions.find({field: pay.target}, {"_id": 0}).sort("created_at", 1))


def _reviews(pay):
    return list(pay.db.provider_kyc_reviews.find({"user_id" if pay.kind == "individual" else "practice_id": pay.target}))


def _claim(pay, action_id):
    return pay.db[claims.COLLECTION].find_one({"action_id": action_id})


def _audit(pay, action_id, phase):
    return list(pay.db.audit_log.find({"metadata.action_id": action_id, "metadata.phase": phase}))


def _admin_rows(pay):
    return pay.db.audit_log.count_documents({"action": {"$regex": "^admin.billing.kyc"}})


def _writes(pay, reason):
    """The first write of a hold or lift given for ``reason``."""
    def match(query, update, *rest):
        change = update.get("$set") or {}
        hold = change.get("payout_eligibility.admin_hold") or (change.get("payout_eligibility") or {}).get("admin_hold")
        return reason in ((hold or {}).get("reason"), (hold or {}).get("lift_reason"))
    return _Hold(pay.name, "update_one", match)


def _overlap(pay, scenario):
    async def run():
        transport = httpx.ASGITransport(app=pay.client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
            def send(key, body):
                verb = "review" if "note" in body else "override"
                return asyncio.ensure_future(
                    api.post(f"{pay.url}/{verb}", headers={**pay.headers, claims.HEADER: key}, json=body))
            return await scenario(send)
    return pay.client.portal.call(run)


def _stripe_says(pay, **account):
    """What an ``account.updated`` delivery leaves on the row, the admin's own fields kept as they stand."""
    elig = kyc.build_eligibility(_account(pay.acct, **account), existing=_elig(pay))
    assert pay.rows.update_one({"id": pay.target}, {"$set": {"payout_eligibility": elig}}).matched_count == 1
    return elig["stripe_status"]


def _assert_not_held(pay, refused):
    """Nothing was written, the claim is let go and nothing on the account waits for it."""
    claim = _claim(pay, refused.json()["detail"]["action_id"])
    assert (claim["state"], claim["unresolved"], claim["lease"]) in (
        (claims.OPEN, None, None), (claims.SUPERSEDED, None, None)), claim
    assert [r["outcome"] for r in _audit(pay, claim["action_id"], "outcome")] == ["refused"]


# ---------------------------------------------------------------------------
# One action, its evidence, and what is refused

@pytest.mark.parametrize("body", [HOLD, REVIEW], ids=["hold", "review"])
def test_without_a_key_nothing_is_written(pay, body):
    before = pay.rows.find_one({"id": pay.target})
    r = _send(pay, None, body)
    assert r.status_code == 428 and r.json()["detail"]["code"] == "admin_action_key_required", r.text
    assert pay.rows.find_one({"id": pay.target}) == before and _ledger(pay) == [] and _reviews(pay) == []


def test_a_hold_and_its_lift_are_each_saved_once_and_answer_the_same_again(pay):
    held_key = _key("hold")
    held = _send(pay, held_key, HOLD)
    assert held.status_code == 200, held.text
    body = held.json()
    assert (body["previous_status"], body["status"], body["eligibility"]["status"]) == (
        kyc.ELIGIBLE, kyc.ADMIN_HOLD, kyc.ADMIN_HOLD)
    elig = _elig(pay)
    assert (elig["status"], elig["admin_hold"]["active"], elig["last_admin_action_id"]) == (
        kyc.ADMIN_HOLD, True, body["action"]["id"])
    lifted = _send(pay, _key("lift"), LIFT)
    assert lifted.status_code == 200 and lifted.json()["status"] == kyc.ELIGIBLE, lifted.text
    after = pay.rows.find_one({"id": pay.target})
    assert [h["source"] for h in after["payout_eligibility"]["history"]] == ["admin.override.hold", "admin.override.lift"]
    again = _send(pay, held_key, HOLD)
    assert again.status_code == 200 and again.json()["replayed"] is True, again.text
    assert {k: again.json()[k] for k in ("previous_status", "status", "action")} == {
        k: body[k] for k in ("previous_status", "status", "action")}
    assert again.json()["eligibility"]["status"] == kyc.ELIGIBLE  # the account as it stands now
    assert _send(pay, held_key, {**HOLD, "reason": "changed"}).json()["detail"]["code"] == "admin_action_mismatch"
    assert pay.rows.find_one({"id": pay.target}) == after
    assert _ledger(pay) == [body["action"], lifted.json()["action"]]


def test_the_audit_rows_name_our_own_payout_account_and_keep_the_stripe_id_in_the_details(pay):
    for body in (HOLD, REVIEW):
        answer = _send(pay, _key("label"), body)
        assert answer.status_code == 200, answer.text
        for phase in ("intent", "outcome"):
            [row] = _audit(pay, answer.json()["audit_action_id"], phase)
            assert (row["resource_type"], row["resource_id"]) == (f"{pay.kind}_payout_account", pay.target)
            assert row["metadata"]["stripe_account_id"] == pay.acct
            assert "G3-REVIEW-NOTE" not in str(row)
    listed = pay.client.get(f"/api/admin/portal/audit-logs?resource_type={pay.kind}_payout_account", headers=pay.headers)
    assert listed.status_code == 200 and len(listed.json()["items"]) == 4, listed.text[:300]
    assert {i["resource"]["kind"] for i in listed.json()["items"]} == {f"{pay.kind} payout account"}
    assert pay.acct not in listed.text and "[stripe_id_redacted]" in listed.text  # stored, never shown on the screen


def test_asking_for_the_state_it_is_already_in_is_a_no_op_with_no_audit_row(pay):
    def no_op(body, status):
        before, rows, ledger = pay.rows.find_one({"id": pay.target}), _admin_rows(pay), _ledger(pay)
        r = _send(pay, _key("noop"), body)
        assert r.status_code == 200 and (r.json()["noop"], r.json()["status"]) == (True, status), r.text
        assert (pay.rows.find_one({"id": pay.target}), _admin_rows(pay), _ledger(pay)) == (before, rows, ledger)
    no_op(LIFT, kyc.ELIGIBLE)
    assert _send(pay, _key("hold"), HOLD).status_code == 200
    no_op({**HOLD, "reason": "again"}, kyc.ADMIN_HOLD)


@pytest.mark.parametrize("body", [HOLD, REVIEW], ids=["hold", "review"])
def test_while_the_audit_store_is_down_nothing_is_written_and_the_key_works_afterwards(pay, monkeypatch, body):
    before, key = pay.rows.find_one({"id": pay.target}), _key("outage")

    class Refusing:
        async def insert_one(self, doc):
            raise RuntimeError("synthetic: audit store down")

    with monkeypatch.context() as down:
        down.setattr(audit, "db", SimpleNamespace(audit_log=Refusing()))
        r = _send(pay, key, body)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "audit_unavailable", r.text
    assert pay.rows.find_one({"id": pay.target}) == before and _ledger(pay) == [] and _reviews(pay) == []
    assert _send(pay, key, body).status_code == 200 and len(_ledger(pay)) == 1


def test_a_replay_asks_for_the_callers_authority_again(pay):
    key = _key("authority")
    assert _send(pay, key, HOLD).status_code == 200
    pay.db.users.update_one({"id": pay.uid}, {"$set": {"platform_role": "support_admin"}})
    r = _send(pay, key, HOLD)
    assert r.status_code == 403 and "billing authority required" in r.text, r.text


# ---------------------------------------------------------------------------
# An account with no eligibility yet (a practice starts with null)

@pytest.mark.parametrize("start", ["null", "missing"])
@pytest.mark.parametrize("body", [HOLD, REVIEW], ids=["hold", "review"])
def test_an_account_with_no_eligibility_yet_can_be_reviewed_and_held(pay, body, start):
    pay.rows.update_one({"id": pay.target}, {"$set": {"payout_eligibility": None}} if start == "null"
                        else {"$unset": {"payout_eligibility": ""}})
    r = _send(pay, _key("first"), body)
    assert r.status_code == 200, r.text
    elig = _elig(pay)
    assert elig["last_admin_action_id"] == r.json()["action"]["id"] == _ledger(pay)[0]["id"]
    if body is REVIEW:
        assert elig == {"last_admin_action_id": r.json()["action"]["id"]} and len(_reviews(pay)) == 1
        assert _send(pay, _key("then"), HOLD).status_code == 200  # and a hold on what the review left
        elig = _elig(pay)
    assert elig["status"] == kyc.ADMIN_HOLD and elig["admin_hold"]["active"] is True and len(elig["history"]) == 1
    assert pay.client.get(pay.url, headers=pay.headers).json()["status"] == kyc.ADMIN_HOLD


# ---------------------------------------------------------------------------
# Stripe's update and an operator's decision, whichever lands first

def test_a_hold_lands_over_a_stripe_update_and_keeps_what_stripe_said(pay, monkeypatch):
    async def scenario(send):
        stop = _writes(pay, HOLD["reason"])
        _install(monkeypatch, [stop])
        held = send(_key("hold"), HOLD)
        await _entered(stop, held)
        status = _stripe_says(pay, payouts_enabled=False, requirements={"currently_due": ["individual.id_number"],
                                                                        "disabled_reason": "requirements.past_due"})
        stop.go.set()
        return status, await held

    status, held = _overlap(pay, scenario)
    assert held.status_code == 200, held.text
    elig = _elig(pay)
    assert status != kyc.ELIGIBLE and elig["stripe_status"] == status
    assert (elig["status"], elig["admin_hold"]["active"]) == (kyc.ADMIN_HOLD, True)
    assert elig["currently_due"] == ["individual.id_number"] and elig["payouts_enabled"] is False


def test_a_lift_is_refused_when_stripes_status_moved_and_its_key_is_not_held(pay, monkeypatch):
    """It would have written back the status it read, over a newer and worse one."""
    assert _send(pay, _key("hold"), HOLD).status_code == 200

    async def scenario(send):
        stop = _writes(pay, LIFT["reason"])
        _install(monkeypatch, [stop])
        lift = send(_key("lift"), LIFT)
        await _entered(stop, lift)
        status = _stripe_says(pay, payouts_enabled=False, requirements={"disabled_reason": "requirements.past_due"})
        stop.go.set()
        return status, await lift

    status, lift = _overlap(pay, scenario)
    assert lift.status_code == 409 and lift.json()["detail"]["code"] == "admin_action_target_changed", lift.text
    elig = _elig(pay)
    assert elig["admin_hold"]["active"] is True and elig["status"] == kyc.ADMIN_HOLD and len(_ledger(pay)) == 1
    _assert_not_held(pay, lift)
    again = _send(pay, _key("again"), LIFT)
    assert again.status_code == 200 and again.json()["status"] == status == _elig(pay)["status"], again.text


def test_a_refused_lift_is_applied_once_by_its_own_key_when_stripes_status_has_gone_back(pay, monkeypatch):
    """The key is let go, not closed: it can still do only what was first asked, under the same conditions."""
    assert _send(pay, _key("hold"), HOLD).status_code == 200
    key = _key("lift")

    async def scenario(send):
        stop = _writes(pay, LIFT["reason"])
        _install(monkeypatch, [stop])
        lift = send(key, LIFT)
        await _entered(stop, lift)
        _stripe_says(pay, payouts_enabled=False, requirements={"disabled_reason": "requirements.past_due"})
        stop.go.set()
        return await lift

    refused = _overlap(pay, scenario)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "admin_action_target_changed", refused.text
    assert _elig(pay)["status"] == kyc.ADMIN_HOLD
    assert _stripe_says(pay) == kyc.ELIGIBLE
    lifted = _send(pay, key, LIFT)
    assert lifted.status_code == 200 and lifted.json()["status"] == kyc.ELIGIBLE == _elig(pay)["status"], lifted.text
    assert _send(pay, key, LIFT).json()["replayed"] is True
    action_id = refused.json()["detail"]["action_id"]
    assert lifted.json()["audit_action_id"] == action_id
    assert sorted(r["outcome"] for r in _audit(pay, action_id, "outcome")) == ["refused", "success"]
    assert [h["source"] for h in _elig(pay)["history"]].count("admin.override.lift") == 1 and len(_ledger(pay)) == 2


# ---------------------------------------------------------------------------
# Two operators: a later decision stays

@pytest.mark.parametrize("order_field", ["kept", "removed"])
def test_a_lift_of_an_earlier_hold_never_lifts_a_later_one(pay, monkeypatch, order_field):
    """``removed``: by what the lift found alone, whatever the runner's own order says."""
    assert _send(pay, _key("one"), HOLD).status_code == 200

    async def scenario(send):
        stop = _writes(pay, "late lift")
        _install(monkeypatch, [stop])
        late = send(_key("late"), {**LIFT, "reason": "late lift"})
        await _entered(stop, late)
        assert (await send(_key("lift"), LIFT)).status_code == 200
        assert (await send(_key("two"), {**HOLD, "reason": "second report"})).status_code == 200
        if order_field == "removed":
            assert pay.rows.update_one({"id": pay.target}, {"$unset": {ORDER: ""}}).modified_count == 1
        stop.go.set()
        return await late

    late = _overlap(pay, scenario)
    assert late.status_code == 409 and late.json()["detail"]["code"] == (
        "admin_action_not_applied" if order_field == "kept" else "admin_action_target_changed"), late.text
    hold = _elig(pay)["admin_hold"]
    assert hold["active"] is True and hold["reason"] == "second report" and len(_ledger(pay)) == 3
    _assert_not_held(pay, late)


@pytest.mark.parametrize("order_field", ["kept", "removed"])
def test_a_hold_that_arrives_after_another_hold_and_its_lift_is_not_applied(pay, monkeypatch, order_field):
    async def scenario(send):
        stop = _writes(pay, "late hold")
        _install(monkeypatch, [stop])
        late = send(_key("late"), {**HOLD, "reason": "late hold"})
        await _entered(stop, late)
        assert (await send(_key("hold"), HOLD)).status_code == 200
        assert (await send(_key("lift"), LIFT)).status_code == 200
        if order_field == "removed":
            assert pay.rows.update_one({"id": pay.target}, {"$unset": {ORDER: ""}}).modified_count == 1
        stop.go.set()
        return await late

    late = _overlap(pay, scenario)
    assert late.status_code == 409 and late.json()["detail"]["code"] == (
        "admin_action_not_applied" if order_field == "kept" else "admin_action_target_changed"), late.text
    assert _elig(pay)["status"] == kyc.ELIGIBLE and len(_ledger(pay)) == 2
    _assert_not_held(pay, late)


def test_a_review_neither_cancels_a_hold_in_flight_nor_takes_its_place_as_the_last_action(pay, monkeypatch):
    async def scenario(send):
        stop = _writes(pay, HOLD["reason"])
        filing = _Hold("provider_kyc_reviews", "insert_one", lambda doc, *rest: doc.get("note") == REVIEW["note"])
        _install(monkeypatch, [stop, filing])
        held = send(_key("hold"), HOLD)
        await _entered(stop, held)
        quick = await send(_key("quick"), {**REVIEW, "note": "a quick look"})
        review = send(_key("review"), REVIEW)
        await _entered(filing, review)
        stop.go.set()
        held = await held
        filing.go.set()
        return quick, held, await review

    quick, held, review = _overlap(pay, scenario)
    assert (quick.status_code, held.status_code, review.status_code) == (200, 200, 200), (held.text, review.text)
    elig = _elig(pay)
    assert elig["status"] == kyc.ADMIN_HOLD and elig["last_admin_action_id"] == held.json()["action"]["id"]
    assert len(_reviews(pay)) == 2 and len(_ledger(pay)) == 3


# ---------------------------------------------------------------------------
# A lost answer is settled once

def _lose(monkeypatch, collection, method, match):
    """The matching write lands and its answer is lost."""
    original, state = getattr(AsyncIOMotorCollection, method), {"armed": True}

    async def lose(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        if state["armed"] and self.name == collection and match(*args):
            state["armed"] = False
            raise AutoReconnect("synthetic: the answer was lost")
        return result
    monkeypatch.setattr(AsyncIOMotorCollection, method, lose)
    return state


def test_a_hold_whose_answer_was_lost_is_confirmed_even_after_it_expired(pay, monkeypatch):
    key, body = _key("lost"), {**HOLD, "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
    with monkeypatch.context() as once:
        state = _lose(once, pay.name, "update_one", _writes(pay, HOLD["reason"]).match)
        r = _send(pay, key, body)
    assert state["armed"] is False and r.status_code == 503 and _ledger(pay) == [], r.text
    assert _elig(pay)["admin_hold"]["active"] is True
    later = datetime.now(timezone.utc) + timedelta(hours=2)
    import routes.admin_billing_actions as module

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return later
    with monkeypatch.context() as clock:
        clock.setattr(module, "datetime", Later)
        settled = _send(pay, key, body)
    assert settled.status_code == 200 and settled.json()["reconciled"] is True, settled.text
    assert (settled.json()["previous_status"], settled.json()["status"]) == (kyc.ELIGIBLE, kyc.ADMIN_HOLD)
    [entry] = _ledger(pay)
    assert entry == settled.json()["action"] and entry["id"] == _elig(pay)["last_admin_action_id"]
    assert len(_elig(pay)["history"]) == 1


@pytest.mark.parametrize("settled_by", ["its_own_key", "another_operators_next_review"])
def test_a_review_whose_answer_was_lost_is_filed_once_with_its_own_note_and_reviewer(pay, monkeypatch, settled_by):
    key = _key("lost")
    with monkeypatch.context() as once:
        state = _lose(once, "provider_kyc_reviews", "insert_one", lambda *a: True)
        r = _send(pay, key, REVIEW)
    assert state["armed"] is False and r.status_code == 503 and len(_reviews(pay)) == 1 and _ledger(pay) == [], r.text
    assert "G3-REVIEW-NOTE" not in str(list(pay.db[claims.COLLECTION].find({"resource_id": pay.target})))
    if settled_by == "its_own_key":
        settled = _send(pay, key, REVIEW)
        assert settled.status_code == 200 and settled.json()["reconciled"] is True, settled.text
        want = 1
    else:
        _uid, _barn, headers = _super_admin(pay.db)
        assert _send(pay, _key("next"), {"outcome": "cleared", "note": "second look"}, headers).status_code == 200
        want = 2
    ledger = _ledger(pay)
    assert len(_reviews(pay)) == len(ledger) == want
    first = next(e for e in ledger if e["outcome"] == REVIEW["outcome"])
    assert (first["reason"], first["performed_by"]) == (REVIEW["note"], pay.uid)
    assert _elig(pay)["last_admin_action_id"] == next(
        e["id"] for e in ledger if want == 1 or e["outcome"] == "cleared")


OVERRIDE = "admin.billing.kyc.override"
BOTH_WAYS = pytest.mark.parametrize("lost, following", [(HOLD, LIFT), (LIFT, HOLD)], ids=["hold-then-lift", "lift-then-hold"])


def _held_first(pay, lost):
    """A lift needs a hold to lift. Returns how many actions are on the account before the lost one."""
    if lost is HOLD:
        return 0
    assert _send(pay, _key("before"), {**HOLD, "reason": "Before"}).status_code == 200
    return 1


def _never_lands(monkeypatch, pay, reason):
    """The write fails before it reaches the store, so the runner cannot tell whether it landed."""
    original, state = AsyncIOMotorCollection.update_one, {"armed": True}
    match = _writes(pay, reason).match

    async def fail(self, *args, **kwargs):
        if state["armed"] and self.name == pay.name and match(*args):
            state["armed"] = False
            raise AutoReconnect("synthetic: the write never left")
        return await original(self, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", fail)
    return state


def _uncertain(pay, monkeypatch, body, *, landed):
    """Sends ``body`` and loses its answer. Returns its key and its claim."""
    key = _key("uncertain")
    with monkeypatch.context() as once:
        state = (_lose(once, pay.name, "update_one", _writes(pay, body["reason"]).match) if landed
                 else _never_lands(once, pay, body["reason"]))
        r = _send(pay, key, body)
    assert state["armed"] is False and r.status_code == 503, r.text
    claim = _claim(pay, r.json()["detail"]["action_id"])
    assert claim["state"] == claims.UNCERTAIN and _audit(pay, claim["action_id"], "resolution") == []
    return key, claim


@BOTH_WAYS
def test_a_lost_hold_is_settled_by_another_operators_lift_and_a_lost_lift_by_a_hold(pay, monkeypatch, lost, following):
    before = _held_first(pay, lost)
    key, claim = _uncertain(pay, monkeypatch, lost, landed=True)
    assert len(_ledger(pay)) == before
    other, _barn, headers = _super_admin(pay.db)
    r = _send(pay, _key("following"), following, headers)
    assert r.status_code == 200, r.text
    first, second = _ledger(pay)[before:]
    assert [(e["action"], e["reason"], e["performed_by"]) for e in (first, second)] == [
        (f"kyc.override.{lost['action']}", lost["reason"], pay.uid),
        (f"kyc.override.{following['action']}", following["reason"], other)]
    [row] = _audit(pay, claim["action_id"], "resolution")
    assert (row["action"], row["outcome"]) == (f"{OVERRIDE}.{lost['action']}", "success")
    assert (row["metadata"]["initiated_by"], row["metadata"]["resolved_by"]) == (pay.uid, other)
    assert _audit(pay, r.json()["audit_action_id"], "resolution") == []
    assert _claim(pay, claim["action_id"])["state"] == claims.COMPLETED

    def everything():
        return (pay.rows.find_one({"id": pay.target}), _ledger(pay), _admin_rows(pay),
                list(pay.db[claims.COLLECTION].find({"resource_id": pay.target}).sort("_id", 1)))
    settled = everything()
    again = _send(pay, key, lost)
    assert again.status_code == 200 and again.json()["replayed"] is True, again.text
    assert again.json()["action"] == first and everything() == settled


@BOTH_WAYS
def test_an_earlier_hold_or_lift_that_never_landed_is_not_settled_by_the_other(pay, monkeypatch, lost, following):
    before = _held_first(pay, lost)
    _key_, claim = _uncertain(pay, monkeypatch, lost, landed=False)
    _other, _barn, headers = _super_admin(pay.db)
    assert _send(pay, _key("following"), following, headers).status_code == 200  # already so: a no-op
    after = _claim(pay, claim["action_id"])
    assert (after["state"], after["attempts"]) == (claims.UNCERTAIN, 2)  # it was looked at, and left as it was
    assert claim["unresolved"] and [after[k] for k in ("unresolved", "effect_started_at", "plan")] == [
        claim[k] for k in ("unresolved", "effect_started_at", "plan")]  # so the next action looks at it again
    assert _audit(pay, claim["action_id"], "resolution") == [] and len(_ledger(pay)) == before


@BOTH_WAYS
def test_while_the_others_proof_cannot_be_read_the_second_action_writes_nothing(pay, monkeypatch, lost, following):
    _held_first(pay, lost)
    _key_, claim = _uncertain(pay, monkeypatch, lost, landed=True)
    before, ledger, find_one = pay.rows.find_one({"id": pay.target}), _ledger(pay), AsyncIOMotorCollection.find_one

    async def unreadable(self, *args, **kwargs):
        if self.name == pay.name and args[1:2] == ({"_id": 1, claims.PROOF_FIELD: 1},):
            raise AutoReconnect("synthetic: the proof could not be read")
        return await find_one(self, *args, **kwargs)
    _other, _barn, headers = _super_admin(pay.db)
    second = _key("following")
    with monkeypatch.context() as down:
        down.setattr(AsyncIOMotorCollection, "find_one", unreadable)
        r = _send(pay, second, following, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "admin_action_unresolved", r.text
    assert pay.rows.find_one({"id": pay.target}) == before and _ledger(pay) == ledger
    assert _claim(pay, claim["action_id"])["state"] == claims.UNCERTAIN
    assert _send(pay, second, following, headers).status_code == 200 and len(_ledger(pay)) == len(ledger) + 2


def test_when_a_hold_and_a_lift_are_both_lost_each_is_settled_once_and_a_refused_request_keeps_its_key(pay, monkeypatch):
    """The lift passes over the lost hold because its lease is still live, which is how both can be waiting at once."""
    hold = {**HOLD, "expires_at": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()}
    store = pay.db[claims.COLLECTION]
    _key_, first = _uncertain(pay, monkeypatch, hold, landed=True)
    lease = {"state": claims.RUNNING, "lease": "its-release-was-lost-too"}
    store.update_one({"_id": first["_id"]}, {"$set": {**lease, "lease_until": claims._iso(claims._now() + timedelta(minutes=2))}})
    _key_, second = _uncertain(pay, monkeypatch, LIFT, landed=True)
    assert (_claim(pay, first["action_id"])["state"], _ledger(pay)) == (claims.RUNNING, [])
    store.update_one({"_id": first["_id"]}, {"$set": {"lease_until": claims._iso(claims._now() - timedelta(minutes=2))}})

    _other, _barn, headers = _super_admin(pay.db)
    insert_one, before = AsyncIOMotorCollection.insert_one, pay.rows.find_one({"id": pay.target})

    async def no_lift_row(self, doc, *args, **kwargs):
        if self.name == "billing_actions" and doc.get("action") == "kyc.override.lift":
            raise AutoReconnect("synthetic: the ledger is down")
        return await insert_one(self, doc, *args, **kwargs)
    key, again = _key("again"), {**HOLD, "reason": "Again"}
    with monkeypatch.context() as down:
        down.setattr(AsyncIOMotorCollection, "insert_one", no_lift_row)
        refused = _send(pay, key, again, headers)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "admin_action_unresolved", refused.text
    assert pay.rows.find_one({"id": pay.target}) == before
    assert [_claim(pay, c["action_id"])["state"] for c in (first, second)] == [claims.COMPLETED, claims.UNCERTAIN]
    [own] = store.find({"resource_id": pay.target, "_id": {"$nin": [first["_id"], second["_id"]]}})
    assert (own["state"], own["unresolved"], own["lease"]) == (claims.OPEN, None, None)

    assert _send(pay, key, again, headers).status_code == 200
    ledger = _ledger(pay)
    assert [(e["action"], e["reason"]) for e in ledger] == [
        ("kyc.override.hold", HOLD["reason"]), ("kyc.override.lift", LIFT["reason"]), ("kyc.override.hold", "Again")]
    assert ledger[0]["expires_at"] and ledger[1]["expires_at"] is None and ledger[2]["expires_at"] is None
    assert [len(_audit(pay, c["action_id"], "resolution")) for c in (first, second)] == [1, 1]


@BOTH_WAYS
def test_an_overtaken_hold_or_lift_is_closed_under_its_own_name_by_the_other(pay, monkeypatch, lost, following):
    _held_first(pay, lost)
    _key_, claim = _uncertain(pay, monkeypatch, lost, landed=False)
    assert _send(pay, _key("later"), {**lost, "reason": "Later"}).status_code == 200  # the same action again, saved
    assert _claim(pay, claim["action_id"])["state"] == claims.UNCERTAIN
    other, _barn, headers = _super_admin(pay.db)
    assert _send(pay, _key("following"), following, headers).status_code == 200
    assert _claim(pay, claim["action_id"])["state"] == claims.SUPERSEDED
    [row] = _audit(pay, claim["action_id"], "resolution")
    assert (row["action"], row["outcome"]) == (f"{OVERRIDE}.{lost['action']}", "refused")
    assert (row["metadata"]["initiated_by"], row["metadata"]["resolved_by"]) == (pay.uid, other)
    assert lost["reason"] not in [e["reason"] for e in _ledger(pay)]


def test_a_review_settles_no_hold_and_a_hold_no_review(pay, monkeypatch):
    """The review route names no other action, and the override names only its own two."""
    _other, _barn, headers = _super_admin(pay.db)
    _key_, hold = _uncertain(pay, monkeypatch, HOLD, landed=True)
    assert _send(pay, _key("review"), {**REVIEW, "outcome": "cleared"}, headers).status_code == 200
    assert (_claim(pay, hold["action_id"])["state"], _claim(pay, hold["action_id"])["attempts"]) == (claims.UNCERTAIN, 1)
    with monkeypatch.context() as once:
        _lose(once, "provider_kyc_reviews", "insert_one", lambda *a: True)
        lost = _send(pay, _key("lost-review"), REVIEW)
    assert lost.status_code == 503, lost.text
    assert _send(pay, _key("lift"), LIFT, headers).status_code == 200
    review = _claim(pay, lost.json()["detail"]["action_id"])
    assert (review["state"], review["attempts"]) == (claims.UNCERTAIN, 1)
    assert _claim(pay, hold["action_id"])["state"] == claims.COMPLETED


# ---------------------------------------------------------------------------
# What is answered

def test_no_answer_returns_the_action_proofs(pay):
    answers = [_send(pay, _key("hold"), HOLD), _send(pay, _key("review"), REVIEW),
               pay.client.get(pay.url, headers=pay.headers),
               pay.client.get("/api/admin/billing/kyc/accounts", headers=pay.headers)]
    assert claims.PROOF_FIELD in pay.rows.find_one({"id": pay.target})
    for r in answers:
        assert r.status_code == 200 and claims.PROOF_FIELD not in r.text, r.text[:300]


@pytest.mark.parametrize("pay", ["practice"], indirect=True)
def test_a_practice_answers_nothing_while_practice_accounts_are_off_a_replay_included(pay, monkeypatch):
    key = _key("flag")
    assert _send(pay, key, HOLD).status_code == 200
    monkeypatch.delenv("PROVIDER_PRACTICE_ACCOUNTS_ENABLED")
    assert _send(pay, key, HOLD).status_code == 404
