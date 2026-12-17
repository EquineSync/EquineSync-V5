"""FF-14-R006: lesson package credit expiry has its own switch, TRAINING_FEATURES=credit_expiry (16 Nov 2026).

Promotion 78 turned on ``packages`` in production, and expiry came on with it, against the
31 Oct ruling that credit expiry stays off until Finance's refund-due confirmation exists.
Design: package-credit-expiry-switch-design-2026-11-16.md (Training, shared notes).

While the switch is off (``packages`` still on): no package takes or shows expiring terms, a
purchase snapshots none, every credit is usable whatever its stored dates, and the sweep applies
no expiry (owed notices for an expiry that already happened are still resent).

Founder, 16 Nov 2026 (relayed by the lead at 22:03:06Z), on what switching it on reaches: "All
expiring purchases". Every purchase whose snapshotted terms say its credits expire is in force
while the switch is on, including credits whose date passed while it was off. That is fair
because a purchase snapshots terms only while the switch is on, and checkout refuses expiring
terms the buyer was not shown, so no buyer is held to terms they did not see.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest

from core import package_terms
from test_package_credit_expiry import TERMS, create, expiring, remaining
from test_pc05_coverage_safety import api, ctx  # noqa: F401  (real-Mongo lesson completion harness)
from test_trainer_billing_packages import (_FakeDB, _FakeStripeClient, _PAID_SESSION, _SAVED_SESSION, _client, _owner,
                                           _package_row, _paid_session_of, _trainer, _webhook_client)
from test_trainer_package_expiry import EXPIRED, NOW, _row, _scenario

ON = "packages,credit_expiry"
SHOWN = {**TERMS, "at_expiry": "forfeit", "refund_form": None, "terms_version": 1}
CHANGED = "This package's terms changed since you opened it. Review them, then choose Buy again. Nothing was charged."
# Lead's reviewer (17 Nov): a client built before #1547 (an old web bundle, or a native app with bundled assets) never
# sends credit_expiry_seen, so "Buy again" can't help it: it is told to reload the page or update the app.
STALE = ("This screen is out of date for this package's terms. Reload the page, or update the app, then choose Buy "
         "again. Nothing was charged.")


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


def test_with_both_tokens_expiring_terms_are_offered_and_stored(monkeypatch):
    _switch(monkeypatch, ON)
    client, db = _client(_trainer())
    assert client.get("/api/trainer/packages/terms-options").json()["credit_expiry"]["available"] is True
    made = create(client, credit_expiry=TERMS)
    assert made.status_code == 200, made.text
    assert db.trainer_packages.rows[0]["credit_expiry"] == SHOWN
    assert create(client, credit_expiry={**TERMS, "in_force": True}).status_code == 422  # unknown keys are refused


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


def _checkout(monkeypatch, db, **body):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db.riders.rows.append({"id": "rider-1", "barn_id": "barn-1", "full_name": "Sam Rider", "minor_status": "adult",
                           "account_user_id": "owner-1"})
    db.users.rows.append(_trainer(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    response = _client(_owner(), db)[0].post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1", **body})
    return response, calls


def _buy(monkeypatch, db, **body) -> Dict[str, Any]:
    bought, _calls = _checkout(monkeypatch, db, **body)
    assert bought.status_code == 200, bought.text
    purchase = db.trainer_package_purchases.rows[-1]
    event = {"type": "checkout.session.completed",
             "data": {"object": {**_paid_session_of(purchase), "metadata": {"trainer_package_purchase_id": purchase["id"]},
                                 "payment_intent": "pi_1"}}}
    assert _webhook_client(db).post("/api/webhook/stripe-trainer-packages", json={"id": "evt_b1", **event}).status_code == 200
    return db.trainer_package_purchases.rows[-1]


def test_a_purchase_made_while_off_never_expires_even_after_the_switch_goes_on(monkeypatch):
    _switch(monkeypatch, "packages")
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row(credit_expiry=SHOWN))
    issued = _buy(monkeypatch, db)  # the shop showed no terms, and none are kept
    assert issued["status"] == "active" and issued["lesson_credits_remaining"] == 10
    for absent in ("credit_expiry", "credit_expires_at", "credit_expiry_unreadable"):
        assert absent not in issued, absent
    _switch(monkeypatch, ON)
    late = datetime.now(timezone.utc) + timedelta(days=3650)
    assert not package_terms.in_force(issued) and package_terms.usable_for(issued, late.isoformat())


def test_a_purchase_made_while_on_keeps_the_terms_shown_and_its_credits_expire_from_issue(monkeypatch):
    _switch(monkeypatch, ON)
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row(credit_expiry=SHOWN))
    issued = _buy(monkeypatch, db, credit_expiry_seen=SHOWN)
    assert issued["credit_expiry"] == SHOWN  # as shown, nothing added
    issued_at = datetime.fromisoformat(issued["activated_at"])
    assert datetime.fromisoformat(issued["credit_expires_at"]) == issued_at + timedelta(days=90)
    assert package_terms.in_force(issued)
    assert not package_terms.usable_for(issued, (issued_at + timedelta(days=91)).isoformat())


@pytest.mark.parametrize("body,status,detail", [
    ({}, 409, STALE),                                                            # a client that never sends what it showed
    ({"credit_expiry_seen": None}, 409, CHANGED),                                 # it showed no terms
    ({"credit_expiry_seen": {"expires": False}}, 409, CHANGED),
    ({"credit_expiry_seen": {**SHOWN, "expires_after_days": 60}}, 409, CHANGED),
    ({"credit_expiry_seen": {**SHOWN, "at_expiry": "refund", "refund_form": "cash"}}, 409, CHANGED),
    ({"credit_expiry_seen": "90 days"}, 422, None),                             # not terms at all: the request is malformed
], ids=["not-sent", "none-shown", "not-expiring", "other-period", "other-action", "malformed"])
def test_checkout_refuses_expiring_terms_the_buyer_was_not_shown(monkeypatch, body, status, detail):
    """Review finding (CodeRabbit, 16 Nov): a buyer whose shop loaded while expiry was off saw no terms; if expiry
    came on before they paid, the purchase would hold them to terms they never saw."""
    _switch(monkeypatch, ON)
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row(credit_expiry=SHOWN))
    refused, calls = _checkout(monkeypatch, db, **body)
    assert refused.status_code == status, refused.text
    if detail is not None:
        assert refused.json()["detail"] == detail
    assert not db.trainer_package_purchases.rows and not calls  # no purchase, no Checkout Session


def test_terms_shown_from_an_older_listing_never_add_expiry_while_it_is_off(monkeypatch):
    _switch(monkeypatch, "packages")
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row(credit_expiry=SHOWN))
    issued = _buy(monkeypatch, db, credit_expiry_seen=SHOWN)  # an older listing showed them; none apply now
    assert "credit_expiry" not in issued and "credit_expires_at" not in issued


def test_activation_reads_the_terms_not_the_switch(monkeypatch):
    """Bought while on, paid (bank transfer, say) after it went off: the date is still set, and inert while off."""
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    _switch(monkeypatch, "packages")
    db = _FakeDB()
    for pid, terms in (("tpp-terms", SHOWN), ("tpp-broken", {"expires": True}), ("tpp-never", None)):
        db.trainer_package_purchases.rows.append({"id": pid, "status": "pending", "lesson_credits_total": 4,
                                                  "lesson_credits_remaining": 0, "trainer_user_id": "trainer-1",
                                                  "rider_id": "rider-1", **_SAVED_SESSION,
                                                  **({"credit_expiry": terms} if terms else {})})
        event = {"type": "checkout.session.completed",
                 "data": {"object": {**_PAID_SESSION, "metadata": {"trainer_package_purchase_id": pid},
                                     "payment_intent": "pi_" + pid}}}
        assert _webhook_client(db).post("/api/webhook/stripe-trainer-packages", json={"id": "evt_" + pid, **event}).status_code == 200
    dated, broken, never = db.trainer_package_purchases.rows
    late = (datetime.fromisoformat(dated["credit_expires_at"]) + timedelta(days=1)).isoformat()
    assert package_terms.usable_for(dated, late)  # off: the date does nothing
    _switch(monkeypatch, ON)
    assert not package_terms.usable_for(dated, late)  # on: it does
    assert broken["credit_expiry_unreadable"] is True
    assert "credit_expires_at" not in never and "credit_expiry_unreadable" not in never


# ---------------------------------------------------------------- spending

def _purchase(terms, *, ends=EXPIRED, **extra):
    return {"id": "tpp-x", "status": "active", "credit_expiry": terms, "credit_expires_at": ends,
            "activated_at": "2026-10-01T00:00:00+00:00", **extra}


@pytest.mark.parametrize("value,terms,extra,usable", [
    (ON, SHOWN, {}, False),                                    # expiring terms, switch on: past its date
    ("packages", SHOWN, {}, True),                             # switch off: nothing expires
    ("credit_expiry", SHOWN, {}, True),                        # needs packages too
    (ON, {**SHOWN, "expires": False}, {}, True),
    (ON, {**SHOWN, "expires": "yes"}, {}, True),               # only expires true counts
    (ON, None, {}, True),                                      # no terms at all
    (ON, SHOWN, {"credit_expiry_unreadable": True, "credit_expires_at": None}, False),  # on: fail closed
    ("packages", SHOWN, {"credit_expiry_unreadable": True, "credit_expires_at": None}, True),
])
def test_only_terms_in_force_stop_a_credit_covering_a_lesson(monkeypatch, value, terms, extra, usable):
    _switch(monkeypatch, value)
    purchase = _purchase(terms, **extra)
    assert package_terms.usable_for(purchase, NOW.isoformat()) is usable


def test_the_credit_chosen_first_reads_dates_only_while_expiry_is_on(monkeypatch):
    soon = (NOW + timedelta(days=1)).isoformat()
    dated = _purchase(SHOWN, ends=soon)
    never = {"id": "tpp-n", "status": "active", "activated_at": "2026-10-01T00:00:00+00:00"}
    _switch(monkeypatch, ON)
    assert package_terms.selection_key(dated) < package_terms.selection_key(never)
    _switch(monkeypatch, "packages")
    assert package_terms.selection_key(dated) == package_terms.selection_key(never)


# ---------------------------------------------------------------- showing purchases

def _rows():
    return [
        {**_purchase(SHOWN), "id": "tpp-dated", "credit_expiry_unreadable": True},
        {**_purchase(SHOWN), "id": "tpp-applied", "expiry_applied_key": "1:" + EXPIRED,  # an expiry already acted on
         "expiry_outcome": "forfeited"},
    ]


@pytest.mark.parametrize("value,kept", [(ON, {"tpp-dated", "tpp-applied"}), ("packages", {"tpp-applied"})])
def test_purchase_lists_show_only_expiry_that_is_in_force_or_already_applied(monkeypatch, value, kept):
    _switch(monkeypatch, value)
    db = _FakeDB()
    for row in _rows():
        db.trainer_package_purchases.rows.append({**row, "trainer_user_id": "trainer-1", "purchased_by_user_id": "owner-1",
                                                  "barn_id": "barn-1", "created_at": "2026-11-16T00:00:00+00:00"})
    for user, path in ((_trainer(), "/api/trainer/package-purchases"), (_owner(), "/api/trainer-package-purchases")):
        listed = {row["id"]: row for row in _client(user, db)[0].get(path).json()}
        assert set(listed) == {"tpp-dated", "tpp-applied"}, path
        for pid, row in listed.items():
            fields = {"credit_expiry", "credit_expires_at", "credit_expiry_unreadable"} & set(row)
            assert bool(fields) is (pid in kept), (path, pid, fields)
    assert db.trainer_package_purchases.rows[0]["credit_expiry"] == SHOWN  # hidden, never rewritten


@pytest.mark.parametrize("outcome,extra,kept", [
    ("forfeited", {}, True), ("refund_due", {}, True), ("unreadable", {}, False), ("nothing_left", {}, False),
    # A lesson reopened after a nothing-left expiry: its credit follows the terms (trainer_package_expiry.returned_credit,
    # called from the reopen in operations.py) into the forfeit or refund due, while the outcome still reads nothing_left.
    ("nothing_left", {"forfeited_credits": 1}, True), ("nothing_left", {"refund_due_credits": 1}, True),
    ("nothing_left", {"forfeited_credits": "1 credit"}, True),  # a count that can't be read is shown, never hidden
], ids=["forfeited", "refund-due", "unreadable", "nothing-left", "nothing-left-then-forfeit", "nothing-left-then-refund-due",
        "unreadable-count"])
def test_with_expiry_off_only_an_applied_forfeit_or_refund_due_keeps_its_expiry_shown(monkeypatch, outcome, extra, kept):
    """Lead's reviewer (17 Nov): an outcome that moved nothing (unreadable terms, nothing left) must not tell the
    buyer their credits "cover no lessons" or "Expired" while usable_for lets them cover lessons. Credits that did
    move (my reviewer, 17 Nov: a returned credit after nothing left) stay explained."""
    _switch(monkeypatch, "packages")
    db = _FakeDB()
    db.trainer_package_purchases.rows.append({**_purchase(SHOWN), "id": "tpp-o", "expiry_applied_key": "1:" + EXPIRED,
                                              "expiry_outcome": outcome, **extra, "trainer_user_id": "trainer-1",
                                              "purchased_by_user_id": "owner-1", "barn_id": "barn-1",
                                              "created_at": "2026-11-16T00:00:00+00:00"})
    for user, path in ((_trainer(), "/api/trainer/package-purchases"), (_owner(), "/api/trainer-package-purchases")):
        row = _client(user, db)[0].get(path).json()[0]
        assert ("credit_expiry" in row and "credit_expires_at" in row) is kept, (path, outcome)


# ---------------------------------------------------------------- the sweep and apply_expiry (real Mongo)

def test_an_owed_refund_due_notice_is_still_written_while_expiry_is_off(_require_mongo, monkeypatch):
    """Lead's reviewer (17 Nov): with credit_expiry off the sweep applies no expiry, but a trainer's refund-due notice
    owed for an expiry that already happened is still written, once, and nothing moves again."""
    from core import package_expiry_sweep as S
    from core import trainer_package_expiry as X
    from test_trainer_package_expiry import _NoticeWriteFails

    async def run(db):
        await db.trainer_package_purchases.insert_one(_expired("tpp_cash", remaining=2, at_expiry="refund", refund_form="cash"))
        _switch(monkeypatch, ON)
        first = await X.apply_expiry(_NoticeWriteFails(db), "tpp_cash", now=NOW)  # recorded; its notice write lost
        assert (first["outcome"], first["notice_pending"]) == (X.REFUND_DUE, True)
        assert await db.notifications.count_documents({}) == 0
        _switch(monkeypatch, "packages")  # expiry off: nothing new expires, but the owed notice goes
        counts = await S.sweep(db, now=NOW)
        assert not S.failed(counts), counts
        notes = await db.notifications.find({}, {"_id": 0}).to_list(10)
        assert [(n["user_id"], n["event_id"]) for n in notes] == [("u_trainer", first["entry_id"])]
        row = await _row(db, "tpp_cash")
        assert row["expiry_notice_pending"] is False and row["refund_due_credits"] == 2 and len(row["refund_due"]) == 1
        assert await S.sweep(db, now=NOW) == {}  # written once
    _scenario(run)

def _expired(pid, *, no_terms=False, **extra):
    """Finance's purchase fixture (expiring terms, past their date), or one whose credits never expire."""
    from test_trainer_package_expiry import _purchase as finance_purchase
    row = finance_purchase(pid, **extra)
    if no_terms:
        row["credit_expiry"] = None
    return row


def test_the_sweep_selects_expiries_only_while_on_but_always_resends_owed_notices(_require_mongo, monkeypatch):
    from core import package_expiry_sweep as S
    from core import trainer_package_expiry as X
    seen: List[str] = []

    async def record(db, purchase_id, now=None):
        seen.append(purchase_id)
        return {"outcome": X.CONFLICT, "purchase_id": purchase_id, "credits": 0, "entry_id": None, "notice_pending": False}

    monkeypatch.setattr(X, "apply_expiry", record)

    async def run(db):
        await db.trainer_package_purchases.insert_many([
            _expired("tpp_expired"),
            {**_expired("tpp_broken"), "credit_expires_at": None, "credit_expiry_unreadable": True},
            {**_expired("tpp_nodate"), "credit_expires_at": None},
            _expired("tpp_future", expires_at=(NOW + timedelta(days=1)).isoformat()),
            _expired("tpp_never", no_terms=True, credit_expires_at=None),
            {**_expired("tpp_notice"), "status": "refunded", "expiry_notice_pending": True},
            {**_expired("tpp_owed"), "status": "refunded", "account_credit_notices_owed": ["ace_1"]},
        ])
        _switch(monkeypatch, "packages")
        await S.sweep(db, now=NOW)
        assert sorted(seen) == ["tpp_notice", "tpp_owed"]
        seen.clear()
        _switch(monkeypatch, ON)
        await S.sweep(db, now=NOW)
        assert sorted(seen) == ["tpp_broken", "tpp_expired", "tpp_nodate", "tpp_notice", "tpp_owed"]
        seen.clear()
        _switch(monkeypatch, "credit_expiry")  # not without packages
        assert await S.sweep(db, now=NOW) == {} and seen == []
    _scenario(run)


def test_switching_on_takes_every_expiring_purchase_even_a_date_passed_while_off(_require_mongo, monkeypatch):
    """Founder, 16 Nov: "All expiring purchases". Credits whose date passed while expiry was off are forfeit, or
    held as refund due, by the first pass after it comes on, per each purchase's terms."""
    from core import package_expiry_sweep as S
    from core import trainer_package_expiry as X

    async def run(db):
        long_ago = (NOW - timedelta(days=40)).isoformat()
        await db.trainer_package_purchases.insert_many([
            _expired("tpp_forfeit", expires_at=long_ago),
            _expired("tpp_cash", at_expiry="refund", refund_form="cash", expires_at=long_ago),
            _expired("tpp_future", expires_at=(NOW + timedelta(days=1)).isoformat()),
        ])
        _switch(monkeypatch, "packages")
        assert await S.sweep(db, now=NOW) == {}
        for pid in ("tpp_forfeit", "tpp_cash"):
            assert (await _row(db, pid))["lesson_credits_remaining"] == 3, pid
        _switch(monkeypatch, ON)
        assert await S.sweep(db, now=NOW) == {X.FORFEITED: 1, X.REFUND_DUE: 1}
        assert (await _row(db, "tpp_forfeit"))["forfeited_credits"] == 3
        assert (await _row(db, "tpp_cash"))["refund_due_credits"] == 3
        assert "expiry_applied_key" not in await _row(db, "tpp_future")
    _scenario(run)


def test_apply_expiry_moves_nothing_while_expiry_is_off(_require_mongo, monkeypatch):
    from core import trainer_package_expiry as X

    async def run(db):
        await db.trainer_package_purchases.insert_many([_expired("tpp_1"), _expired("tpp_never", no_terms=True)])
        _switch(monkeypatch, "packages")
        assert (await X.apply_expiry(db, "tpp_1", now=NOW))["outcome"] == X.NOT_DUE
        row = await _row(db, "tpp_1")
        assert row["lesson_credits_remaining"] == 3 and "expiry_applied_key" not in row
        _switch(monkeypatch, ON)
        assert (await X.apply_expiry(db, "tpp_never", now=NOW))["outcome"] == X.NOT_DUE
        assert (await X.apply_expiry(db, "tpp_1", now=NOW))["outcome"] == X.FORFEITED
        _switch(monkeypatch, "packages")  # switched off after it acted: the record stands, nothing reverses
        assert (await X.apply_expiry(db, "tpp_1", now=NOW))["outcome"] == X.ALREADY_APPLIED
        assert (await _row(db, "tpp_1"))["forfeited_credits"] == 3
    _scenario(run)


# ---------------------------------------------------------------- a lesson and My lessons (real Mongo)

def test_while_expiry_is_off_a_dated_credit_covers_a_lesson_and_shows_no_expiry(ctx, monkeypatch):
    c, now = ctx, datetime.now(timezone.utc)
    _switch(monkeypatch, "packages")
    past = expiring(c, "-past", expires_at=now - timedelta(minutes=1))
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
    _switch(monkeypatch, "packages")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    dated = {"credit_expiry": SHOWN, "credit_expires_at": EXPIRED}  # expiry off: not in force, so not shown

    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_paid_purchase(**dated))
    refunded = _client(_trainer(), db)[0].post("/api/trainer/package-purchases/tpp-r/refund", json={"reason": "Moved away"})
    assert refunded.status_code == 200, refunded.text
    assert not {"credit_expiry", "credit_expires_at"} & set(refunded.json()["purchase"])

    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client",
                        lambda api_key=None: _FakeStripeClient(calls, "paid", "succeeded"))
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_stuck_bank_purchase(**dated))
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
    assert create(client, credit_expiry={"expires": False, "in_force": True}).status_code == 422  # unknown keys are refused
    _switch(monkeypatch, ON)
    listed = {row["id"]: row for row in client.get("/api/trainer/packages").json()}
    assert listed["tpkg-1"]["credit_expiry"] == SHOWN  # back on: shown again, as stored
