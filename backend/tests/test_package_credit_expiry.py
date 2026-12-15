"""FF-14-R006: a trainer's lesson-credit expiry terms, snapshotted on purchase, block expired credit.

Founder, 31 Oct 2026: each trainer decides whether credits expire; if they do, the credits
are forfeit (the default) or refunded, as account credit or cash. This builds the terms
and their effect on which credit a lesson uses. Nothing here forfeits or refunds.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest

from test_pc05_coverage_safety import api, ctx  # noqa: F401  (real-Mongo lesson completion harness)
from test_trainer_billing_packages import (_FakeDB, _FakeStripeClient, _PAID_SESSION, _SAVED_SESSION, _client, _owner,
                                           _package_row, _paid_session_of, _trainer, _webhook_client)

TERMS = {"expires": True, "expires_after_days": 90}


@pytest.fixture
def switch(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "packages,credit_expiry")  # expiry has its own switch (16 Nov 2026)


def create(client, **body):
    return client.post("/api/trainer/packages", json={"name": "Ten lessons", "trainer_proceeds_cents": 50000,
                                                      "lesson_credits": 10, **body})


# ---------------------------------------------------------------- terms on the package

def test_expiring_credits_need_the_switch_and_never_expiring_needs_nothing(monkeypatch):
    monkeypatch.delenv("TRAINING_FEATURES", raising=False)
    client, db = _client(_trainer())
    assert create(client, credit_expiry=TERMS).status_code == 422
    assert create(client).status_code == 200 and create(client, credit_expiry={"expires": False}).status_code == 200
    assert all("credit_expiry" not in row for row in db.trainer_packages.rows)


def test_forfeit_is_the_default_and_a_refund_names_its_form(switch):
    client, db = _client(_trainer())
    made = create(client, credit_expiry=TERMS)
    assert made.status_code == 200, made.text
    assert made.json()["credit_expiry"] == {"expires": True, "expires_after_days": 90, "at_expiry": "forfeit",
                                            "refund_form": None, "terms_version": 1}
    for form in ("account_credit", "cash"):
        made = create(client, credit_expiry={**TERMS, "at_expiry": "refund", "refund_form": form})
        assert made.status_code == 200 and made.json()["credit_expiry"]["refund_form"] == form
    listed = _client(_owner(), db)[0].get("/api/trainer-packages").json()
    assert all(row["credit_expiry"]["expires"] for row in listed)  # the buyer sees the terms before buying


@pytest.mark.parametrize("terms", [
    {**TERMS, "at_expiry": "refund"},                                # a refund must say credit or cash
    {**TERMS, "at_expiry": "refund", "refund_form": "voucher"},
    {**TERMS, "refund_form": "cash"},                                # forfeit takes no refund form
    {**TERMS, "at_expiry": "donate"}, {**TERMS, "at_expiry": ""}, {**TERMS, "at_expiry": False},
    {"expires": True},                                               # no period
    {**TERMS, "expires_after_days": 0}, {**TERMS, "expires_after_days": 1096}, {**TERMS, "expires_after_days": 30.5},
    {**TERMS, "expires_after_days": True},
    {"expires": "yes", "expires_after_days": 90},
    {"expires": False, "expires_after_days": 90},                    # never-expiring takes no period
    {**TERMS, "price_cents": 1},                                     # unknown key
])
def test_terms_that_do_not_say_one_thing_are_refused(switch, terms):
    client, db = _client(_trainer())
    assert create(client, credit_expiry=terms).status_code == 422
    assert not db.trainer_packages.rows


# ---------------------------------------------------------------- snapshot and issue

def test_the_purchase_keeps_the_terms_shown_and_credits_expire_from_issue(switch, monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    shown = {**TERMS, "at_expiry": "refund", "refund_form": "account_credit", "terms_version": 1}
    db.trainer_packages.rows.append(_package_row(credit_expiry=shown))
    db.riders.rows.append({"id": "rider-1", "barn_id": "barn-1", "full_name": "Sam Rider", "minor_status": "adult", "account_user_id": "owner-1"})
    db.users.rows.append(_trainer(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    client, _ = _client(_owner(), db)
    bought = client.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1", "credit_expiry_seen": shown})
    assert bought.status_code == 200, bought.text  # the shop sends the terms it showed
    purchase = db.trainer_package_purchases.rows[0]
    assert purchase["credit_expiry"] == shown and "credit_expires_at" not in purchase  # no credits issued yet
    db.trainer_packages.rows[0]["credit_expiry"] = {**shown, "expires_after_days": 7}  # a later edit changes nothing bought

    hook = _webhook_client(db)
    event = {"type": "checkout.session.completed",
             "data": {"object": {**_paid_session_of(purchase), "metadata": {"trainer_package_purchase_id": purchase["id"]},
                                 "payment_intent": "pi_1"}}}
    assert hook.post("/api/webhook/stripe-trainer-packages", json={"id": "evt_x1", **event}).status_code == 200
    issued = db.trainer_package_purchases.rows[0]
    issued_at = datetime.fromisoformat(issued["activated_at"])
    assert datetime.fromisoformat(issued["credit_expires_at"]) == issued_at + timedelta(days=90)
    first = issued["credit_expires_at"]
    for again in ("evt_x2", "evt_x3"):  # a repeat under another event id changes nothing (#1614): the expiry stays
        assert hook.post("/api/webhook/stripe-trainer-packages", json={"id": again, **event}).status_code == 200
        assert db.trainer_package_purchases.rows[0]["credit_expires_at"] == first


def test_unreadable_terms_still_issue_credits_but_mark_them_and_cover_nothing(switch, monkeypatch):
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.trainer_package_purchases.rows.append({"id": "tpp-u", "status": "pending", "lesson_credits_total": 10,
                                              "lesson_credits_remaining": 0, "trainer_user_id": "trainer-1", "rider_id": "rider-1",
                                              "credit_expiry": {"expires": True, "at_expiry": "forfeit"},  # no period
                                              **_SAVED_SESSION})
    assert _webhook_client(db).post("/api/webhook/stripe-trainer-packages", json={
        "id": "evt_u1", "type": "checkout.session.completed",
        "data": {"object": {**_PAID_SESSION, "metadata": {"trainer_package_purchase_id": "tpp-u"},
                            "payment_intent": "pi_1"}}}).status_code == 200
    row = db.trainer_package_purchases.rows[0]
    assert row["status"] == "active" and row["lesson_credits_remaining"] == 10
    assert row["credit_expiry_unreadable"] is True and "credit_expires_at" not in row
    from core import package_terms
    assert not package_terms.usable_for(row, None)


def test_a_package_without_terms_issues_credits_that_never_expire(monkeypatch):
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.trainer_package_purchases.rows.append({"id": "tpp-1", "status": "pending", "lesson_credits_total": 10,
                                              "lesson_credits_remaining": 0, "trainer_user_id": "trainer-1", "rider_id": "rider-1",
                                              **_SAVED_SESSION})
    assert _webhook_client(db).post("/api/webhook/stripe-trainer-packages", json={
        "id": "evt_n1", "type": "checkout.session.completed",
        "data": {"object": {**_PAID_SESSION, "metadata": {"trainer_package_purchase_id": "tpp-1"},
                            "payment_intent": "pi_1"}}}).status_code == 200
    assert "credit_expires_at" not in db.trainer_package_purchases.rows[0]


# ---------------------------------------------------------------- which credit a lesson uses (real Mongo)

def expiring(c, suffix, *, expires_at, activated=None, credits=4, **extra):
    now = datetime.now(timezone.utc)
    row = {"id": c["purchase"] + suffix, "barn_id": c["barn"], "rider_id": c["rider"], "trainer_user_id": c["trainer"],
           "package_name": "Synthetic expiring fixture", "status": "active", "settlement_status": "settled",
           "activated_at": (activated or now - timedelta(hours=2)).isoformat(), "lesson_credits_total": credits,
           "lesson_credits_remaining": credits, "lesson_credit_events": [], "refunded_credits": 0, "financial_effect": None,
           "amount_cents": 20000, "credit_expiry": {**TERMS, "at_expiry": "forfeit", "refund_form": None, "terms_version": 1},
           "credit_expires_at": expires_at.isoformat() if expires_at else None, **extra}
    c["db"].trainer_package_purchases.insert_one(row)
    return row["id"]


def remaining(c, purchase):
    return c["db"].trainer_package_purchases.find_one({"id": purchase})["lesson_credits_remaining"]


def complete(c):
    lesson = c["lesson"]()
    response = c["call"]("POST", f"/lessons/{lesson['id']}/complete", {})
    assert response.status_code == 200, response.text
    return lesson


def test_the_soonest_expiring_credit_is_used_first_and_never_expiring_last(ctx, switch):
    c, now = ctx, datetime.now(timezone.utc)
    # Purchase order disagrees with expiry order both ways: oldest-first would pick
    # "oldest", newest-first would pick "newest"; soonest-expiring picks "sooner".
    oldest = expiring(c, "-oldest", expires_at=now + timedelta(days=30), activated=now - timedelta(hours=3))
    sooner = expiring(c, "-sooner", expires_at=now + timedelta(days=5), activated=now - timedelta(hours=1))
    newest = expiring(c, "-newest", expires_at=now + timedelta(days=60), activated=now - timedelta(minutes=5))
    complete(c)
    assert [remaining(c, p) for p in (sooner, oldest, newest, c["purchase"])] == [3, 4, 4, 4]
    c["db"].trainer_package_purchases.update_many({"id": {"$in": [sooner, oldest, newest]}},
                                                  {"$set": {"lesson_credits_remaining": 0, "status": "depleted"}})
    complete(c)  # with every expiring credit used up, the never-expiring package is next
    assert remaining(c, c["purchase"]) == 3


def test_an_expired_credit_covers_no_lesson_and_keeps_its_balance(ctx, switch):
    c, now = ctx, datetime.now(timezone.utc)
    gone = expiring(c, "-gone", expires_at=now - timedelta(minutes=1))
    complete(c)
    assert (remaining(c, gone), remaining(c, c["purchase"])) == (4, 3)
    mine = c["call"]("GET", "/my-lessons", role="rider").json()["allowances"]
    shown = next(a for a in mine if a["id"] == "package:" + gone)
    assert shown["remaining"] == 4 and shown["expired"] is True and shown["expires_at"]
    fresh = next(a for a in mine if a["id"] == "package:" + c["purchase"])
    assert fresh["expired"] is False and fresh["expires_at"] is None


def test_a_lesson_that_started_before_the_expiry_may_still_use_it(ctx, switch):
    c, now = ctx, datetime.now(timezone.utc)
    lesson = c["lesson"]()
    c["db"].lessons.update_one({"id": lesson["id"]}, {"$set": {"start_time": (now - timedelta(hours=2)).isoformat()}})
    soon = expiring(c, "-soon", expires_at=now - timedelta(hours=1))  # expired between the lesson and its completion
    response = c["call"]("POST", f"/lessons/{lesson['id']}/complete", {})
    assert response.status_code == 200, response.text
    assert (remaining(c, soon), remaining(c, c["purchase"])) == (3, 4)


def test_expiring_terms_with_no_readable_expiry_fail_closed(ctx, switch):
    c = ctx
    broken = expiring(c, "-broken", expires_at=None, activated=datetime.now(timezone.utc) - timedelta(days=9))
    complete(c)
    assert (remaining(c, broken), remaining(c, c["purchase"])) == (4, 3)


# ---------------------------------------------------------------- what the form may offer

def test_the_form_offers_expiring_credits_only_while_the_api_accepts_them(monkeypatch):
    monkeypatch.delenv("TRAINING_FEATURES", raising=False)
    client, _ = _client(_trainer())
    off = client.get("/api/trainer/packages/terms-options").json()["credit_expiry"]
    assert off["available"] is False
    monkeypatch.setenv("TRAINING_FEATURES", "packages,credit_expiry")
    on = client.get("/api/trainer/packages/terms-options").json()["credit_expiry"]
    assert on == {"available": True, "max_days": 1095, "at_expiry": ["forfeit", "refund"], "refund_forms": ["account_credit", "cash"]}
    assert _client(_owner())[0].get("/api/trainer/packages/terms-options").status_code == 403


def test_a_package_draft_keeps_its_expiry_fields():
    from core.recovery_finance import validate_payload
    form = {"name": "Ten", "description": "", "proceeds": "150", "lesson_credits": "10",
            "expires": True, "expires_after_days": "90", "at_expiry": "refund", "refund_form": "cash"}
    validate_payload("trainer_package", {"form": form, "baseVersion": None, "pendingCreate": None})
