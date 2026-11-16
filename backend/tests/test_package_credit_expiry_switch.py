"""FF-14-R006: lesson package credit expiry has its own switch, TRAINING_FEATURES=credit_expiry (16 Nov 2026).

Promotion 78 turned on ``packages`` in production, and expiry came on with it, against the
31 Oct ruling that credit expiry stays off until Finance's refund-due confirmation exists.
Design: package-credit-expiry-switch-design-2026-11-16.md (Training, shared notes).

While the switch is off (``packages`` still on): no package takes or shows expiring terms, a
purchase snapshots none, every credit is usable whatever its stored dates, and the sweep applies
no expiry (owed notices for an expiry that already happened are still resent). A purchase made
while the switch is on carries ``in_force`` in its terms; only such terms ever expire, so turning
the switch on never reaches a purchase made while it was off (the lead's default; the founder rules).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest

from core import package_terms
from test_package_credit_expiry import TERMS, create, expiring, remaining
from test_pc05_coverage_safety import api, ctx  # noqa: F401  (real-Mongo lesson completion harness)
from test_trainer_billing_packages import (_FakeDB, _FakeStripeClient, _client, _owner, _package_row, _trainer,
                                           _webhook_client)
from test_trainer_package_expiry import EXPIRED, NOW, _row, _scenario

ON = "packages,credit_expiry"
SHOWN = {**TERMS, "at_expiry": "forfeit", "refund_form": None, "terms_version": 1}
MARKED = {**SHOWN, "in_force": True}


def _switch(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("TRAINING_FEATURES", raising=False)
    else:
        monkeypatch.setenv("TRAINING_FEATURES", value)


# ---------------------------------------------------------------- offering terms

@pytest.mark.parametrize("value", [None, "packages", "credit_expiry", "lessons,packages"])
def test_without_both_tokens_packages_sell_but_expiring_terms_are_refused(monkeypatch, value):
    _switch(monkeypatch, value)
    client, db = _client(_trainer())
    refused = create(client, credit_expiry=TERMS)
    assert refused.status_code == 422 and refused.json()["detail"] == "Expiring lesson credits are not available yet."
    assert create(client).status_code == 200 and create(client, credit_expiry={"expires": False}).status_code == 200
    assert all("credit_expiry" not in row for row in db.trainer_packages.rows)
    assert client.get("/api/trainer/packages/terms-options").json()["credit_expiry"]["available"] is False


def test_with_both_tokens_expiring_terms_are_offered_and_stored_without_the_marker(monkeypatch):
    _switch(monkeypatch, ON)
    client, db = _client(_trainer())
    assert client.get("/api/trainer/packages/terms-options").json()["credit_expiry"]["available"] is True
    made = create(client, credit_expiry=TERMS)
    assert made.status_code == 200, made.text
    assert db.trainer_packages.rows[0]["credit_expiry"] == SHOWN  # the marker is a purchase's, never a package's
    assert create(client, credit_expiry={**TERMS, "in_force": True}).status_code == 422  # nor can a client send it


# ---------------------------------------------------------------- promising terms

@pytest.mark.parametrize("value,shown", [("packages", False), (ON, True)])
def test_a_package_shows_its_stored_terms_only_while_expiry_is_on(monkeypatch, value, shown):
    _switch(monkeypatch, value)
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row(credit_expiry=SHOWN))  # stored while packages alone allowed it
    for user, path in ((_owner(), "/api/trainer-packages"), (_trainer(), "/api/trainer/packages")):
        rows = _client(user, db)[0].get(path).json()
        assert [("credit_expiry" in row) for row in rows] == [shown], path
    assert db.trainer_packages.rows[0]["credit_expiry"] == SHOWN  # hidden, never rewritten


def _buy(monkeypatch, db) -> Dict[str, Any]:
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db.riders.rows.append({"id": "rider-1", "barn_id": "barn-1", "full_name": "Sam Rider", "minor_status": "adult",
                           "account_user_id": "owner-1"})
    db.users.rows.append(_trainer(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    bought = _client(_owner(), db)[0].post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1"})
    assert bought.status_code == 200, bought.text
    purchase = db.trainer_package_purchases.rows[-1]
    event = {"type": "checkout.session.completed",
             "data": {"object": {"metadata": {"trainer_package_purchase_id": purchase["id"]}, "payment_intent": "pi_1"}}}
    assert _webhook_client(db).post("/api/webhook/stripe-trainer-packages", json={"id": "evt_b1", **event}).status_code == 200
    return db.trainer_package_purchases.rows[-1]


def test_a_purchase_made_while_off_never_expires_even_after_the_switch_goes_on(monkeypatch):
    _switch(monkeypatch, "packages")
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row(credit_expiry=SHOWN))
    issued = _buy(monkeypatch, db)
    assert issued["status"] == "active" and issued["lesson_credits_remaining"] == 10
    for absent in ("credit_expiry", "credit_expires_at", "credit_expiry_unreadable"):
        assert absent not in issued, absent
    _switch(monkeypatch, ON)
    late = datetime.now(timezone.utc) + timedelta(days=3650)
    assert not package_terms.in_force(issued) and package_terms.usable_for(issued, late.isoformat())


def test_a_purchase_made_while_on_carries_the_marker_and_its_credits_expire_from_issue(monkeypatch):
    _switch(monkeypatch, ON)
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row(credit_expiry=SHOWN))
    issued = _buy(monkeypatch, db)
    assert issued["credit_expiry"] == MARKED
    issued_at = datetime.fromisoformat(issued["activated_at"])
    assert datetime.fromisoformat(issued["credit_expires_at"]) == issued_at + timedelta(days=90)
    assert package_terms.in_force(issued)
    assert not package_terms.usable_for(issued, (issued_at + timedelta(days=91)).isoformat())


def test_activation_reads_the_marker_not_the_switch(monkeypatch):
    """Bought while on, paid (bank transfer, say) after it went off: the date is still set, and inert while off."""
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    _switch(monkeypatch, "packages")
    db = _FakeDB()
    for pid, terms in (("tpp-marked", MARKED), ("tpp-legacy", SHOWN), ("tpp-broken", {"expires": True, "in_force": True})):
        db.trainer_package_purchases.rows.append({"id": pid, "status": "pending", "lesson_credits_total": 4,
                                                  "lesson_credits_remaining": 0, "trainer_user_id": "trainer-1",
                                                  "rider_id": "rider-1", "credit_expiry": terms})
        event = {"type": "checkout.session.completed",
                 "data": {"object": {"metadata": {"trainer_package_purchase_id": pid}, "payment_intent": "pi_" + pid}}}
        assert _webhook_client(db).post("/api/webhook/stripe-trainer-packages", json={"id": "evt_" + pid, **event}).status_code == 200
    marked, legacy, broken = db.trainer_package_purchases.rows
    assert marked["credit_expires_at"] and package_terms.usable_for(marked, (NOW + timedelta(days=400)).isoformat())
    assert "credit_expires_at" not in legacy and "credit_expiry_unreadable" not in legacy
    assert broken["credit_expiry_unreadable"] is True


# ---------------------------------------------------------------- spending

def _purchase(terms, *, ends=EXPIRED, **extra):
    return {"id": "tpp-x", "status": "active", "credit_expiry": terms, "credit_expires_at": ends,
            "activated_at": "2026-10-01T00:00:00+00:00", **extra}


@pytest.mark.parametrize("value,terms,extra,usable", [
    (ON, MARKED, {}, False),                                   # in force and expired
    ("packages", MARKED, {}, True),                            # switch off: nothing expires
    ("credit_expiry", MARKED, {}, True),                       # needs packages too
    (ON, SHOWN, {}, True),                                     # bought before the marker existed
    (ON, {**SHOWN, "in_force": "yes"}, {}, True),              # only a true marker counts
    (ON, {**MARKED, "expires": False}, {}, True),
    (ON, SHOWN, {"credit_expiry_unreadable": True}, True),     # unreadable, but never in force
    (ON, MARKED, {"credit_expiry_unreadable": True, "credit_expires_at": None}, False),  # in force: fail closed
])
def test_only_terms_in_force_stop_a_credit_covering_a_lesson(monkeypatch, value, terms, extra, usable):
    _switch(monkeypatch, value)
    purchase = _purchase(terms, **extra)
    assert package_terms.usable_for(purchase, NOW.isoformat()) is usable


def test_the_credit_chosen_first_ignores_dates_that_are_not_in_force(monkeypatch):
    _switch(monkeypatch, ON)
    soon = (NOW + timedelta(days=1)).isoformat()
    legacy, marked = _purchase(SHOWN, ends=soon), _purchase(MARKED, ends=soon)
    never = {"id": "tpp-n", "status": "active", "activated_at": "2026-10-01T00:00:00+00:00"}
    assert package_terms.selection_key(legacy) == package_terms.selection_key(never)
    assert package_terms.selection_key(marked) < package_terms.selection_key(never)
    _switch(monkeypatch, "packages")
    assert package_terms.selection_key(marked) == package_terms.selection_key(never)


# ---------------------------------------------------------------- showing purchases

def _rows():
    return [
        {**_purchase(SHOWN), "id": "tpp-legacy", "credit_expiry_unreadable": True},
        {**_purchase(MARKED), "id": "tpp-marked"},
        {**_purchase(SHOWN), "id": "tpp-applied", "expiry_applied_key": "1:" + EXPIRED},  # an expiry already acted on
    ]


@pytest.mark.parametrize("value,kept", [(ON, {"tpp-marked", "tpp-applied"}), ("packages", {"tpp-applied"})])
def test_purchase_lists_show_only_expiry_that_is_in_force_or_already_applied(monkeypatch, value, kept):
    _switch(monkeypatch, value)
    db = _FakeDB()
    for row in _rows():
        db.trainer_package_purchases.rows.append({**row, "trainer_user_id": "trainer-1", "purchased_by_user_id": "owner-1",
                                                  "barn_id": "barn-1", "created_at": "2026-11-16T00:00:00+00:00"})
    for user, path in ((_trainer(), "/api/trainer/package-purchases"), (_owner(), "/api/trainer-package-purchases")):
        listed = {row["id"]: row for row in _client(user, db)[0].get(path).json()}
        assert set(listed) == {"tpp-legacy", "tpp-marked", "tpp-applied"}, path
        for pid, row in listed.items():
            fields = {"credit_expiry", "credit_expires_at", "credit_expiry_unreadable"} & set(row)
            assert bool(fields) is (pid in kept), (path, pid, fields)
    assert db.trainer_package_purchases.rows[0]["credit_expiry"] == SHOWN  # hidden, never rewritten


# ---------------------------------------------------------------- the sweep and apply_expiry (real Mongo)

def _expired(pid, terms, **extra):
    from test_trainer_package_expiry import _purchase as finance_purchase
    row = finance_purchase(pid, **extra)
    row["credit_expiry"] = terms
    return row


def test_the_sweep_applies_no_expiry_while_off_but_still_resends_owed_notices(_require_mongo, monkeypatch):
    from core import package_expiry_sweep as S
    from core import trainer_package_expiry as X
    seen: List[str] = []

    async def record(db, purchase_id, now=None):
        seen.append(purchase_id)
        return {"outcome": X.CONFLICT, "purchase_id": purchase_id, "credits": 0, "entry_id": None, "notice_pending": False}

    monkeypatch.setattr(X, "apply_expiry", record)

    async def run(db):
        await db.trainer_package_purchases.insert_many([
            _expired("tpp_marked", MARKED),
            _expired("tpp_legacy", SHOWN),
            {**_expired("tpp_legacy_broken", SHOWN), "credit_expires_at": None, "credit_expiry_unreadable": True},
            {**_expired("tpp_legacy_nodate", SHOWN), "credit_expires_at": None},
            {**_expired("tpp_notice", MARKED), "status": "refunded", "expiry_notice_pending": True},
            {**_expired("tpp_owed", SHOWN), "status": "refunded", "account_credit_notices_owed": ["ace_1"]},
        ])
        _switch(monkeypatch, "packages")
        await S.sweep(db, now=NOW)
        assert sorted(seen) == ["tpp_notice", "tpp_owed"]
        seen.clear()
        _switch(monkeypatch, ON)
        await S.sweep(db, now=NOW)
        assert sorted(seen) == ["tpp_marked", "tpp_notice", "tpp_owed"]
        seen.clear()
        _switch(monkeypatch, "credit_expiry")  # not without packages
        assert await S.sweep(db, now=NOW) == {} and seen == []
    _scenario(run)


def test_apply_expiry_moves_nothing_for_terms_not_in_force(_require_mongo, monkeypatch):
    from core import trainer_package_expiry as X

    async def run(db):
        await db.trainer_package_purchases.insert_many([_expired("tpp_legacy", SHOWN), _expired("tpp_marked", MARKED)])
        _switch(monkeypatch, ON)
        assert (await X.apply_expiry(db, "tpp_legacy", now=NOW))["outcome"] == X.NOT_DUE
        _switch(monkeypatch, "packages")
        assert (await X.apply_expiry(db, "tpp_marked", now=NOW))["outcome"] == X.NOT_DUE
        for pid in ("tpp_legacy", "tpp_marked"):
            row = await _row(db, pid)
            assert row["lesson_credits_remaining"] == 3 and "expiry_applied_key" not in row, pid
        _switch(monkeypatch, ON)
        assert (await X.apply_expiry(db, "tpp_marked", now=NOW))["outcome"] == X.FORFEITED
        _switch(monkeypatch, "packages")  # switched off after it acted: the record stands, nothing reverses
        assert (await X.apply_expiry(db, "tpp_marked", now=NOW))["outcome"] == X.ALREADY_APPLIED
        assert (await _row(db, "tpp_marked"))["forfeited_credits"] == 3
    _scenario(run)


# ---------------------------------------------------------------- a lesson and My lessons (real Mongo)

@pytest.mark.parametrize("value,terms", [(ON, SHOWN), ("packages", MARKED)])
def test_a_credit_whose_terms_are_not_in_force_covers_a_lesson_and_shows_no_expiry(ctx, monkeypatch, value, terms):
    c, now = ctx, datetime.now(timezone.utc)
    _switch(monkeypatch, value)
    past = expiring(c, "-past", expires_at=now - timedelta(minutes=1), credit_expiry=terms)
    c["db"].trainer_package_purchases.update_one({"id": c["purchase"]},  # the only credit left is the dated one
                                                 {"$set": {"lesson_credits_remaining": 0, "status": "depleted"}})
    complete = c["call"]("POST", f"/lessons/{c['lesson']()['id']}/complete", {})
    assert complete.status_code == 200, complete.text
    assert remaining(c, past) == 3  # its stored date stopped nothing
    mine = c["call"]("GET", "/my-lessons", role="rider").json()["allowances"]
    shown = next(a for a in mine if a["id"] == "package:" + past)
    assert shown["expired"] is False and shown["expires_at"] is None


# ---------------------------------------------------------------- purchases returned by a write

def test_a_refund_or_a_resync_returns_the_purchase_as_the_lists_show_it(monkeypatch):
    """Review finding (16 Nov): the trainer's refund and the operator's resync returned the raw row."""
    from test_trainer_billing_packages import _admin, _paid_purchase, _stuck_bank_purchase
    _switch(monkeypatch, ON)
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    legacy = {"credit_expiry": SHOWN, "credit_expires_at": EXPIRED}  # bought before the marker: never expires

    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_paid_purchase(**legacy))
    refunded = _client(_trainer(), db)[0].post("/api/trainer/package-purchases/tpp-r/refund", json={"reason": "Moved away"})
    assert refunded.status_code == 200, refunded.text
    assert not {"credit_expiry", "credit_expires_at"} & set(refunded.json()["purchase"])

    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client",
                        lambda api_key=None: _FakeStripeClient(calls, "paid", "succeeded"))
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_stuck_bank_purchase(**legacy))
    db.riders.rows.append({"id": "rider-1", "full_name": "Sam Rider"})
    resynced = _client(_admin(), db)[0].post("/api/admin/billing/trainer-package-purchases/tpp-stuck/resync")
    assert resynced.status_code == 200, resynced.text
    assert not {"credit_expiry", "credit_expires_at"} & set(resynced.json()["purchase"])
    assert db.trainer_package_purchases.rows[0]["credit_expiry"] == SHOWN  # hidden, never rewritten


# ---------------------------------------------------------------- stored terms survive while hidden

def test_hidden_terms_cannot_be_erased_because_a_package_is_never_rewritten(monkeypatch):
    """Lead, 16 Nov: the trainer's own list hides stored terms while expiry is off, so a save from the panel
    (TrainerPackagesPanel builds its payload without credit_expiry) must not erase them. It can't: a package has
    no update path. The panel and its editor command only create (POST /trainer/packages inserts a new row), and the
    only other writer, scripts/backfill_trainer_package_pricing.py, sets pricing fields. If an update route is ever
    added, this test fails, and that route must keep the stored credit_expiry when the body omits it and expiry is off."""
    import server
    from core.finance_editor_commands import REGISTRY
    routes = {(route.path, method) for route in server.app.routes if route.path.startswith("/api/trainer/packages")
              for method in getattr(route, "methods", ()) if method != "HEAD"}
    assert routes == {("/api/trainer/packages", "GET"), ("/api/trainer/packages", "POST"),
                      ("/api/trainer/packages/terms-options", "GET")}
    assert [(adapter, action) for adapter, action, _path, _method in REGISTRY["packages"] if adapter == "trainer_package"] \
        == [("trainer_package", "create")]

    _switch(monkeypatch, "packages")
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row(credit_expiry=SHOWN))
    client = _client(_trainer(), db)[0]
    assert "credit_expiry" not in client.get("/api/trainer/packages").json()[0]
    saved = create(client)  # what the panel sends: no credit_expiry
    assert saved.status_code == 200 and saved.json()["id"] != "tpkg-1"
    assert db.trainer_packages.rows[0]["credit_expiry"] == SHOWN and "credit_expiry" not in db.trainer_packages.rows[1]
    assert create(client, credit_expiry={"expires": False, "in_force": True}).status_code == 422  # the marker is never accepted
    _switch(monkeypatch, ON)
    listed = {row["id"]: row for row in client.get("/api/trainer/packages").json()}
    assert listed["tpkg-1"]["credit_expiry"] == SHOWN  # back on: shown again, as stored
