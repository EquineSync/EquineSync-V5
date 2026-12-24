"""P-a: the KYC account resync under the durable action runner, on a real MongoDB.

The resync re-reads one Connected Account from Stripe and writes it through the webhook's own handler, which may tell
the payee and audit a status move. Decision 3 of the 17 Dec 2026 admin plan: it is not performed unless it can be
recorded first, and the person is told what did not happen and why, in its own words, then what to do next; one that
went through and lost only its closing record is said to be done, and not to be repeated. What must hold besides: it
runs once per key and answers the same again, a refusal before its write frees the key, a write that matched nothing
frees it too, and a write that stopped after it began leaves the key held, never run again.
"""
from __future__ import annotations

import csv
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import stripe as stripe_sdk
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import AutoReconnect

from core import admin_action_claims as claims
from core import audit
from core import audit_policy as ap
from core import provider_kyc as kyc
from test_admin_audit_p01e2 import TABLE, _super_admin, _table

ROOT = Path(__file__).resolve().parents[2]
ACTION = "admin.billing.kyc.resync"
ROUTE = ("POST", "/api/admin/billing/kyc/accounts/{kind}/{account_id}/resync")
COLLECTIONS = {"individual": "users", "practice": "provider_practices"}
REASON = "Webhook lost during the secret rotation"
BLOCKED = ("The account's status wasn't refreshed from Stripe, because we couldn't record the action. Nothing was "
           "changed. Wait a minute and try once more. If it is refused again, stop: the audit notice at the top of the "
           "Admin Portal shows recent audit failures.")
DONE = ("The account's status was refreshed from Stripe. Only its closing record couldn't be saved. It is done: don't "
        "run it again.")


def _account(acct, **over):
    requirements = {"currently_due": [], "past_due": [], "eventually_due": [], "pending_verification": [], "errors": [],
                    "disabled_reason": None, "current_deadline": None, **over.pop("requirements", {})}
    return {"id": acct, "details_submitted": True, "charges_enabled": True, "payouts_enabled": True,
            "requirements": requirements, **over}


class _Answer(dict):
    def to_dict(self):
        return dict(self)


class _Stripe:
    """accounts.retrieve answers a verified account, or raises ``fails``; ``during`` runs while Stripe is read."""

    def __init__(self, acct):
        self.v1, self.accounts = self, self
        self.acct, self.reads, self.during, self.fails = acct, [], None, None

    def retrieve(self, account_id, *args, **kwargs):
        self.reads.append(account_id)
        if self.during:
            self.during()
        if self.fails:
            raise self.fails
        return _Answer(_account(self.acct))


@pytest.fixture(params=list(COLLECTIONS))
def pay(request, client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_PRACTICE_ACCOUNTS_ENABLED", "1")
    monkeypatch.setenv("FINANCE_FEATURES", "connect_resync")
    db, kind = isolated_app_database, request.param
    uid, _barn, headers = _super_admin(db)
    target, acct = f"pa-{kind}-{uuid.uuid4().hex[:12]}", f"acct_{uuid.uuid4().hex[:14]}"
    stale = kyc.build_eligibility(_account(acct, requirements={"currently_due": ["individual.id_number"]}))
    row = {"id": target, "stripe_connect_account_id": acct, "stripe_connect_status": "pending",
           "stripe_connect_updated_at": "2026-12-01T00:00:00+00:00", "payout_eligibility": stale}
    row.update({"email": f"{target}@fixtures.equinesync.invalid", "role": "farrier", "full_name": "P-a Payee",
                "account_status": "active"} if kind == "individual" else {"name": "P-a Practice", "category": "veterinary",
               "authorized_representative": {"user_id": f"{target}-rep"}})
    db[COLLECTIONS[kind]].insert_one(row)
    fake = _Stripe(acct)
    monkeypatch.setattr("routes.admin_billing_actions.stripe_client", lambda *a, **k: fake)
    return SimpleNamespace(db=db, client=client, uid=uid, headers=headers, kind=kind, target=target, acct=acct,
                           rows=db[COLLECTIONS[kind]], name=COLLECTIONS[kind], stripe=fake, before=stale["status"],
                           url=f"/api/admin/billing/kyc/accounts/{kind}/{target}/resync")


def _key(name):
    return f"pa-{name}-{uuid.uuid4().hex[:12]}"


def _send(pay, key, reason=REASON):
    return pay.client.post(pay.url, json={"reason": reason},
                           headers={**pay.headers, **({claims.HEADER: key} if key else {})})


def _elig(pay):
    return pay.rows.find_one({"id": pay.target})["payout_eligibility"]


def _ledger(pay):
    field = "provider_user_id" if pay.kind == "individual" else "practice_id"
    return list(pay.db.billing_actions.find({field: pay.target, "action": "kyc.resync"}, {"_id": 0}))


def _claims(pay):
    return list(pay.db[claims.COLLECTION].find({"action": ACTION}))


def _rows(pay, phase=None):
    query = {"action": {"$in": [ACTION, ACTION + ".intent"]}, "resource_id": pay.target}
    if phase:
        query["metadata.phase"] = phase
    return list(pay.db.audit_log.find(query, {"_id": 0}))


def _refusing(monkeypatch, phase):
    """The audit store refuses every row of this phase of the resync."""
    original = AsyncIOMotorCollection.insert_one

    async def refuse(self, doc, *args, **kwargs):
        if self.name == "audit_log" and (doc.get("action") or "").startswith(ACTION) and \
                (doc.get("metadata") or {}).get("phase") == phase:
            raise AutoReconnect("synthetic: the audit store is unreachable")
        return await original(self, doc, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", refuse)
    return original


def _failing_once(monkeypatch, collection, method, match):
    original, used = getattr(AsyncIOMotorCollection, method), []

    async def patched(self, *args, **kwargs):
        if self.name == collection and not used and match(*args):
            used.append(True)
            raise AutoReconnect("synthetic: connection lost")
        return await original(self, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, method, patched)
    return used


def _assert_freed(pay, refused, status):
    """Nothing was written, and the same key may be used again."""
    assert refused.status_code == status, refused.text
    [claim] = _claims(pay)
    assert (claim["state"], claim["unresolved"], claim["lease"], claim["effect_started_at"]) == (
        claims.OPEN, None, None, None), claim
    assert _elig(pay)["status"] == pay.before and _ledger(pay) == []


# ---------------------------------------------------------------------------
# One resync, once per key

def test_a_resync_without_a_key_reads_and_writes_nothing(pay):
    r = _send(pay, None)
    assert r.status_code == 428 and r.json()["detail"]["code"] == "admin_action_key_required", r.text
    assert pay.stripe.reads == [] and _claims(pay) == [] and _rows(pay) == [] and _ledger(pay) == []


def test_a_resync_runs_once_and_answers_the_same_again(pay):
    key = _key("once")
    first = _send(pay, key)
    assert first.status_code == 200, first.text
    body = first.json()
    assert (body["previous_status"], body["status"], body["changed"]) == (pay.before, kyc.ELIGIBLE, True)
    assert "notice" not in body and body["audit_outcome_recorded"] is True
    assert _elig(pay)["status"] == kyc.ELIGIBLE and _elig(pay)["history"][-1]["source"] == "stripe.resync"
    entries = _ledger(pay)
    assert len(entries) == 1, entries  # one ledger row, written by this resync
    [entry] = entries
    assert entry == body["action"] and entry["reason"] == REASON and entry["audit_action_id"] == body["audit_action_id"]
    again = _send(pay, key)
    assert again.status_code == 200 and again.json()["replayed"] is True, again.text
    def answer(a):  # the resync's own answer, without the runner's audit and replay fields
        return {k: v for k, v in a.items() if k != "replayed" and not k.startswith("audit_")}
    assert answer(again.json()) == answer(body) and again.json()["action"] == entry
    assert pay.stripe.reads == [pay.acct] and len(_ledger(pay)) == 1  # read once, written once
    ident = {"user_id": pay.target} if pay.kind == "individual" else {"practice_id": pay.target}
    [intent] = _rows(pay, "intent")  # it names what is to be done, before anything is read
    assert {k: intent["metadata"][k] for k in (*ident, "kind", "reason", "stripe_account_id")} == {
        **ident, "kind": pay.kind, "reason": REASON, "stripe_account_id": pay.acct}
    [outcome] = _rows(pay, "outcome")
    assert outcome["outcome"] == "success" and outcome["resource_type"] == f"{pay.kind}_payout_account"
    assert {k: outcome["metadata"][k] for k in ("previous_status", "new_status", "stripe_account_id",
                                                "billing_action_id", "reason")} == {
        "previous_status": pay.before, "new_status": kyc.ELIGIBLE, "stripe_account_id": pay.acct,
        "billing_action_id": entry["id"], "reason": REASON}


def _answering_server_errors(pay, monkeypatch):
    """The shared client raises a server error into the test; here it answers with it, so the test's own asserts run."""
    patched = [obj for obj in (pay.client, getattr(pay.client, "_transport", None))
               if obj is not None and hasattr(obj, "raise_server_exceptions")]
    assert patched, "the test client no longer has raise_server_exceptions"
    for obj in patched:
        monkeypatch.setattr(obj, "raise_server_exceptions", False)


def test_the_intent_names_the_stripe_account_before_stripe_is_read(pay, monkeypatch):
    _answering_server_errors(pay, monkeypatch)
    r = _send(pay, _key("intent-account"))
    assert r.status_code == 200, r.text
    [intent] = _rows(pay, "intent")
    assert intent["metadata"].get("stripe_account_id") == pay.acct, intent["metadata"]
    assert pay.stripe.reads == [pay.acct]


def test_a_new_reason_under_the_same_key_is_refused(pay):
    key = _key("mismatch")
    assert _send(pay, key).status_code == 200
    r = _send(pay, key, reason="Another reason entirely")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "admin_action_mismatch", r.text
    assert pay.stripe.reads == [pay.acct] and len(_ledger(pay)) == 1


# ---------------------------------------------------------------------------
# Decision 3: blocked when it cannot be recorded first, and said to be done when only its closing record is lost

def test_an_intent_the_audit_store_refuses_is_blocked_in_the_resyncs_own_words(pay, monkeypatch):
    original = _refusing(monkeypatch, "intent")
    key = _key("blocked")
    r = _send(pay, key)
    assert r.status_code == 503, r.text
    assert r.json()["detail"]["code"] == "audit_unavailable" and r.json()["detail"]["message"] == BLOCKED
    assert pay.stripe.reads == [] and _rows(pay) == []  # Stripe is not read before the record is
    _assert_freed(pay, r, 503)
    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", original)
    assert _send(pay, key).status_code == 200 and _elig(pay)["status"] == kyc.ELIGIBLE


def test_a_resync_whose_closing_row_is_lost_says_it_is_done(pay, monkeypatch):
    original = _refusing(monkeypatch, "outcome")
    resolution = AsyncIOMotorCollection.insert_one

    async def no_resolution(self, doc, *args, **kwargs):  # the repair row a replay writes is refused too
        if self.name == "audit_log" and (doc.get("metadata") or {}).get("phase") == "resolution":
            raise AutoReconnect("synthetic: the audit store is unreachable")
        return await resolution(self, doc, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", no_resolution)
    key = _key("closing")
    r = _send(pay, key)
    assert r.status_code == 200, r.text
    assert r.json()["notice"] == DONE and r.json()["audit_outcome_recorded"] is False
    assert _elig(pay)["status"] == kyc.ELIGIBLE and len(_ledger(pay)) == 1 and _rows(pay, "outcome") == []
    [claim] = _claims(pay)
    assert claim["state"] == claims.COMPLETED
    again = _send(pay, key)  # still missing: said again
    assert again.json()["replayed"] is True and again.json()["notice"] == DONE, again.text
    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", original)
    mended = _send(pay, key)  # the replay writes its repair row, and the notice goes
    assert mended.json()["audit_outcome_recorded"] is True and "notice" not in mended.json(), mended.text
    assert pay.stripe.reads == [pay.acct] and len(_ledger(pay)) == 1


def test_an_action_without_its_own_words_keeps_the_general_ones(pay, monkeypatch):
    run = claims.run

    async def without_words(*args, **kwargs):
        return await run(*args, **{**kwargs, "words": None})
    monkeypatch.setattr(claims, "run", without_words)
    original = _refusing(monkeypatch, "intent")
    refused = _send(pay, _key("general"))
    assert refused.status_code == 503, refused.text
    assert refused.json()["detail"]["message"] == audit.AuditUnavailable(ACTION).detail["message"] != BLOCKED
    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", original)
    _refusing(monkeypatch, "outcome")
    done = _send(pay, _key("general-done"))
    assert done.status_code == 200 and done.json()["audit_outcome_recorded"] is False, done.text
    assert "notice" not in done.json()
    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", original)
    assert _failing_once(monkeypatch, claims.COLLECTION, "update_one",
                         lambda query, update, *rest: (update.get("$set") or {}).get("state") == claims.COMPLETED) == []
    lost = _send(pay, _key("general-unconfirmed"))
    assert lost.status_code == 503 and lost.json()["detail"]["code"] == "admin_action_uncertain", lost.text
    assert lost.json()["detail"]["message"] != DONE and "its confirmation was lost" in lost.json()["detail"]["message"]


def test_an_incomplete_audit_record_keeps_its_own_words(pay, monkeypatch):
    """Trying again would not help, so it is not told to."""
    def incomplete(*args, **kwargs):
        refused = audit.AuditContextInvalid(ACTION, "synthetic")
        refused.before_effect = True  # as audit.required_action refuses it
        raise refused
    monkeypatch.setattr(audit, "required_action", incomplete)
    r = _send(pay, _key("incomplete"))
    assert r.json()["detail"]["code"] == "audit_context_invalid", r.text
    assert r.json()["detail"]["message"] == audit.AuditContextInvalid(ACTION, "synthetic").detail["message"]
    _assert_freed(pay, r, 503)


def test_a_completion_that_is_not_confirmed_says_it_is_done(pay, monkeypatch):
    used = _failing_once(monkeypatch, claims.COLLECTION, "update_one",
                         lambda query, update, *rest: (update.get("$set") or {}).get("state") == claims.COMPLETED)
    key = _key("unconfirmed")
    r = _send(pay, key)
    assert used and r.status_code == 503, r.text
    assert r.json()["detail"]["code"] == "admin_action_uncertain" and r.json()["detail"]["message"] == DONE
    assert _elig(pay)["status"] == kyc.ELIGIBLE and len(_ledger(pay)) == 1
    again = _send(pay, key)  # the same key finishes it from its saved result; Stripe is not read again
    assert again.status_code == 200 and pay.stripe.reads == [pay.acct] and len(_ledger(pay)) == 1, again.text


# ---------------------------------------------------------------------------
# Refusals that free the key, and a write that leaves it held

@pytest.mark.parametrize("error, status", [
    (stripe_sdk.InvalidRequestError("No such account", "account"), 409),
    (stripe_sdk.APIConnectionError("timed out"), 502),
])
def test_a_refusal_from_stripe_frees_the_key(pay, error, status):
    pay.stripe.fails = error
    key = _key("stripe")
    r = _send(pay, key)
    assert "nothing was changed" in r.json()["detail"], r.text
    _assert_freed(pay, r, status)
    assert [row["outcome"] for row in _rows(pay, "outcome")] == ["refused"]
    pay.stripe.fails = None
    assert _send(pay, key).status_code == 200


def test_an_unknown_kind_is_refused_before_the_runner_holds_a_key(pay):
    r = pay.client.post(f"/api/admin/billing/kyc/accounts/horse/{pay.target}/resync", json={"reason": REASON},
                        headers={**pay.headers, claims.HEADER: _key("kind")})
    assert r.status_code == 404, r.text
    assert _claims(pay) == [] and pay.db[claims.COLLECTION].count_documents({}) == 0 and _rows(pay) == []


def test_an_account_without_onboarding_is_refused_before_any_record(pay):
    pay.rows.update_one({"id": pay.target}, {"$unset": {"stripe_connect_account_id": ""}})
    r = _send(pay, _key("none"))
    assert r.status_code == 409 and "nothing to read" in r.json()["detail"], r.text
    assert pay.stripe.reads == [] and _rows(pay) == []


CHANGED = ("This account changed while Stripe was being read (a Stripe update, or a hold, lift or review); "
           "nothing was changed. Open it again to see the latest.")
GONE = ("No record carries this Connected Account any more; nothing was changed. "
        "Open the account again to see the latest.")


def test_a_webhook_that_lands_while_stripe_is_read_wins_and_frees_the_key(pay):
    def webhook():
        pay.rows.update_one({"id": pay.target}, {"$set": {"stripe_connect_updated_at": "2026-12-20T09:00:00+00:00"}})
    pay.stripe.during = webhook
    key = _key("webhook")
    r = _send(pay, key)
    assert r.json()["detail"]["code"] == "admin_action_target_changed", r.text
    assert r.json()["detail"]["message"] == CHANGED
    _assert_freed(pay, r, 409)
    assert [row["outcome"] for row in _rows(pay, "outcome")] == ["refused"]
    pay.stripe.during = None
    assert _send(pay, key).status_code == 200 and pay.stripe.reads == [pay.acct, pay.acct]


def test_an_account_no_record_carries_at_the_write_is_said_and_frees_the_key(pay, monkeypatch):
    original, reads = kyc.resolve_account_target, []

    async def resolve(db, account):  # the payee's account moves between the check and the write
        reads.append(True)
        if len(reads) == 2:
            pay.rows.update_one({"id": pay.target}, {"$set": {"stripe_connect_account_id": "acct_moved"}})
        return await original(db, account)
    monkeypatch.setattr(kyc, "resolve_account_target", resolve)
    r = _send(pay, _key("gone"))
    assert r.json()["detail"]["code"] == "admin_action_target_changed" and len(reads) == 2, r.text
    assert r.json()["detail"]["message"] == GONE
    _assert_freed(pay, r, 409)


def test_an_account_moved_while_stripe_is_read_is_said_and_frees_the_key(pay):
    pay.stripe.during = lambda: pay.rows.update_one({"id": pay.target}, {"$set": {"stripe_connect_account_id": "acct_moved"}})
    r = _send(pay, _key("moved-in-read"))
    assert r.json()["detail"] == GONE, r.text
    _assert_freed(pay, r, 409)


def test_an_account_moved_after_its_intent_is_refused_before_stripe_is_read(pay, monkeypatch):
    original = AsyncIOMotorCollection.insert_one

    async def move(self, doc, *args, **kwargs):  # the payee's account changes once the intent is recorded
        done = await original(self, doc, *args, **kwargs)
        if self.name == "audit_log" and (doc.get("metadata") or {}).get("phase") == "intent":
            pay.rows.update_one({"id": pay.target}, {"$set": {"stripe_connect_account_id": "acct_moved"}})
        return done
    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", move)
    r = _send(pay, _key("moved"))
    assert "changed after the action was recorded" in r.json()["detail"], r.text
    _assert_freed(pay, r, 409)
    assert pay.stripe.reads == []
    [intent] = _rows(pay, "intent")
    assert intent["metadata"]["stripe_account_id"] == pay.acct


def test_a_write_that_stops_after_it_began_leaves_the_key_held(pay, monkeypatch):
    used = _failing_once(monkeypatch, pay.name, "update_one",
                         lambda query, update, *rest: "payout_eligibility" in (update.get("$set") or {}))
    key = _key("held")
    first = _send(pay, key)
    assert used and first.status_code == 503 and first.json()["detail"]["code"] == "admin_action_uncertain", first.text
    said = first.json()["detail"]["message"]  # it may or may not have been applied: not "done"
    assert said != DONE and "it is not run again" in said, said
    again = _send(pay, key)
    assert again.status_code == 409 and again.json()["detail"]["code"] == "admin_action_unresolved", again.text
    [claim] = _claims(pay)
    assert claim["state"] == claims.UNCERTAIN and claim["effect_started_at"] and claim.get("result") is None
    assert pay.stripe.reads == [pay.acct] and _ledger(pay) == []


# ---------------------------------------------------------------------------
# Its class

def test_the_resync_is_a_financial_reconciliation_by_decision_3_and_the_matrix_says_so():
    assert ap.classify(*ROUTE) == "fail_closed_action:financial_reconciliation"
    assert ROUTE in ap.FAIL_CLOSED_ACTIONS and ROUTE not in ap.UNRESOLVED
    assert ROUTE not in _table(), TABLE  # the 18 Oct table is left as it was approved
    with (ROOT / "docs" / "admin_portal" / "APG-01_PERMISSION_MATRIX_D02_D05.csv").open(
            encoding="utf-8-sig", newline="") as fh:
        [row] = [r for r in csv.DictReader(fh) if (r["method"], r["path"]) == ROUTE]
    assert row["d08_audit_class"] == ("FAIL_CLOSED_ACTION (financial_reconciliation; decision 3, 17 Dec 2026; "
                                      "added after the D-08a table)")
