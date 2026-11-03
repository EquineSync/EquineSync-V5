"""FF-35-R006 (founder, C37, 2 Nov 2026 12:30Z): from day 14 past due a barn is read-only (no new records
or edits; reads and exports stay), replacing the day-60 block entirely. Emails and the reinstatement fee
are unchanged. Behind FINANCE_FEATURES=nonpayment_read_only; with it off, dunning is exactly as before.
"""
import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from core import dunning
from core.tenancy import make_require_active_facility
from tests.test_dunning_engine import _FakeDB, _FakeStripeClient, _sub_row  # noqa: F401

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _db(**sub):
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row(dunning_stage=dunning.STAGE_WARNING, dunning_started_at=START.isoformat(), **sub))
    db.barns.rows.append({"id": "barn-dunning-1", "status": "active"})
    return db


def _sync(db, days):
    return asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="past_due",
                                                  now=START + timedelta(days=days)))


def _fake_stripe(monkeypatch, calls=None):
    monkeypatch.setattr("core.dunning.stripe_client", lambda api_key=None: _FakeStripeClient(calls if calls is not None else []))


def test_read_only_from_day_14_replaces_the_day_60_block(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    _fake_stripe(monkeypatch)
    db = _db()
    _sync(db, 13)
    assert not db.barns.rows[0].get("dunning_read_only")
    emails = list(db.subscriptions.rows[0].get("pending_emails") or [])
    _sync(db, 14)  # still the warning stage: read-only is tracked on its own, and no email goes
    barn, sub = db.barns.rows[0], db.subscriptions.rows[0]
    assert (barn["dunning_read_only"], barn["dunning_stage"], sub["dunning_read_only"]) == (True, dunning.STAGE_WARNING, True)
    assert list(sub.get("pending_emails") or []) == emails
    _sync(db, 46)  # the $50 fee is assessed as before
    assert db.subscriptions.rows[0]["dunning_fee_cents"] == dunning.REINSTATEMENT_FEE_CENTS
    _sync(db, 61)
    barn = db.barns.rows[0]
    # The restricted flag is written as before; with the switch on the gate reads it as read-only.
    assert (barn["dunning_stage"], barn["dunning_restricted"], barn["dunning_read_only"]) == (dunning.STAGE_RESTRICTED, True, True)
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="active", now=START + timedelta(days=62)))
    barn = db.barns.rows[0]  # paid: everything lifts
    assert (barn["dunning_read_only"], barn["dunning_restricted"], barn["dunning_stage"]) == (False, False, dunning.STAGE_NONE)


def test_switched_off_dunning_is_unchanged_and_switching_off_restores_the_block_at_once(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _db()
    _sync(db, 20)
    _sync(db, 61)
    assert db.barns.rows[0]["dunning_restricted"] is True
    assert "dunning_read_only" not in db.barns.rows[0]  # not even written while dormant
    # Switched on for a barn already restricted: read-only on the next tick, no new email.
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    emails = list(db.subscriptions.rows[0].get("pending_emails") or [])
    _sync(db, 62)
    barn = db.barns.rows[0]
    assert (barn["dunning_read_only"], barn["dunning_restricted"]) == (True, True)
    assert list(db.subscriptions.rows[0].get("pending_emails") or []) == emails
    # Switched off again: the gate blocks it at once, with no tick in between.
    monkeypatch.setenv("FINANCE_FEATURES", "")
    blocked = _client(STAFF, {**barn, "id": "barn-1"})
    assert blocked.get("/api/records").status_code == 403


def _client(user: Dict[str, Any], barn: Dict[str, Any]):
    db = _FakeDB()
    db.barns.rows.append(barn)

    async def get_current_user():
        return dict(user)
    gate = make_require_active_facility(db, get_current_user)
    app = FastAPI()

    @app.api_route("/api/records", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"])
    async def records(_user=Depends(gate)):
        return {"ok": True}

    @app.post("/api/reports/families/{family}/export")
    async def export(family: str, _user=Depends(gate)):
        return {"ok": True}

    @app.post("/api/payroll-rules/summary")
    async def payroll_summary(_user=Depends(gate)):
        return {"ok": True}

    @app.api_route("/api/invoices/{invoice_id}/checkout", methods=["POST", "DELETE"])
    async def checkout(invoice_id: str, _user=Depends(gate)):
        return {"ok": True}

    for path in ("/api/billing/trainer-invoices/{invoice_id}/checkout", "/api/safeguarding/reports",
                 "/api/student-profiles/{student_id}/guardian-links/{link_id}/revoke",
                 "/api/student-profiles/{student_id}/guardian-links/{link_id}/restrict",
                 "/api/student-profiles/{student_id}/guardian-links/{link_id}/restrict/lift",
                 "/api/staff-portal/time-clock/clock-in", "/api/staff-portal/time-clock/{record_id}/clock-out"):
        app.add_api_route(path, _ok, methods=["POST"], dependencies=[Depends(gate)])

    @app.post("/api/horses/{horse_id}/notes")
    async def note(horse_id: str, _user=Depends(gate)):
        return {"ok": True}

    @app.post("/api/export-settings")
    async def export_settings(_user=Depends(gate)):
        return {"ok": True}
    return TestClient(app)


async def _ok():
    return {"ok": True}


STAFF = {"id": "u1", "role": "barn_manager", "barn_id": "barn-1"}


def test_a_read_only_barn_reads_and_exports_but_writes_nothing(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    client = _client(STAFF, {"id": "barn-1", "status": "active", "dunning_read_only": True})
    assert client.get("/api/records").status_code == 200
    assert client.head("/api/records").status_code == 200
    for method in ("post", "put", "patch", "delete"):
        refused = getattr(client, method)("/api/records")
        assert refused.status_code == 403 and "read-only" in refused.json()["detail"], method
    assert client.post("/api/reports/families/billing/export").status_code == 200
    assert client.post("/api/payroll-rules/summary").status_code == 200  # a read that is a POST
    assert client.post("/api/export-settings").status_code == 403  # only listed routes are reads
    assert client.post("/api/horses/export/notes").status_code == 403  # the route, not the URL, decides
    owner = _client({**STAFF, "role": "horse_owner"}, {"id": "barn-1", "status": "active", "dunning_read_only": True})
    assert owner.post("/api/records").status_code == 200  # the founder's data-continuity carve-out stays


def test_a_barn_not_past_due_keeps_writing_with_the_switch_on(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    for barn in ({"id": "barn-1", "status": "active"},
                 {"id": "barn-1", "status": "active", "dunning_read_only": False, "dunning_restricted": False}):
        client = _client(STAFF, barn)
        assert client.post("/api/records").status_code == 200
        assert client.delete("/api/records").status_code == 200


def test_payments_and_safety_actions_stay_open_while_read_only(monkeypatch):
    """Founder C45: customers keep paying. Lead ruling (founder may overrule): safety is never blocked."""
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    client = _client({**STAFF, "role": "rider"}, {"id": "barn-1", "status": "active", "dunning_read_only": True})
    for path in ("/api/invoices/i1/checkout", "/api/billing/trainer-invoices/i1/checkout", "/api/safeguarding/reports",
                 "/api/student-profiles/s1/guardian-links/l1/revoke", "/api/student-profiles/s1/guardian-links/l1/restrict",
                 "/api/staff-portal/time-clock/clock-in", "/api/staff-portal/time-clock/r1/clock-out"):
        assert client.post(path).status_code == 200, path
    # Lifting a guardian restriction is not a safety action; another method on an allowed path is not allowed.
    assert client.post("/api/student-profiles/s1/guardian-links/l1/restrict/lift").status_code == 403
    assert client.delete("/api/invoices/i1/checkout").status_code == 403


def test_with_read_only_on_a_restricted_barn_still_reads(monkeypatch):
    """A barn restricted before the switch went on is read-only, never fully blocked."""
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    client = _client(STAFF, {"id": "barn-1", "status": "active", "dunning_restricted": True})
    assert client.get("/api/records").status_code == 200
    assert client.post("/api/records").status_code == 403


def test_switched_off_the_gate_is_unchanged(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    stale = _client(STAFF, {"id": "barn-1", "status": "active", "dunning_read_only": True})
    assert stale.post("/api/records").status_code == 200  # read-only means nothing while dormant
    blocked = _client(STAFF, {"id": "barn-1", "status": "active", "dunning_restricted": True})
    assert blocked.get("/api/records").status_code == 403  # the day-60 block as before


def test_the_status_names_read_only_only_while_switched_on(monkeypatch):
    db = _FakeDB()
    db.barns.rows.append({"id": "barn-1", "dunning_stage": dunning.STAGE_WARNING, "dunning_read_only": True})
    monkeypatch.setenv("FINANCE_FEATURES", "")
    assert asyncio.run(dunning.dunning_status_for(db, STAFF)) == {"stage": dunning.STAGE_WARNING, "restricted": False}
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    assert asyncio.run(dunning.dunning_status_for(db, STAFF))["read_only"] is True
    # Restricted before the switch went on, not yet re-synced: read-only, as the gate treats it.
    db.barns.rows[0] = {"id": "barn-1", "dunning_stage": dunning.STAGE_RESTRICTED, "dunning_restricted": True}
    assert asyncio.run(dunning.dunning_status_for(db, STAFF))["read_only"] is True


def _gated(dependant) -> bool:
    return any(getattr(d.call, "__name__", "") == "_require_active_facility" or _gated(d) for d in dependant.dependencies)


def test_the_allowed_list_matches_the_apps_gated_routes():
    """Every listed (method, template) is a gated route of the real app, and every gated non-GET export
    route is listed, so a new export (or a write that looks like one) gets a decision, not a silent pass."""
    from fastapi.routing import APIRoute
    from core.tenancy import ALLOWED_WHILE_READ_ONLY
    from server import app
    gated_writes = {(m, r.path_format) for r in app.routes if isinstance(r, APIRoute) and _gated(r.dependant)
                    for m in set(r.methods) - {"GET", "HEAD", "OPTIONS"}}
    assert ALLOWED_WHILE_READ_ONLY <= gated_writes, ALLOWED_WHILE_READ_ONLY - gated_writes
    assert {w for w in gated_writes if "export" in w[1]} <= ALLOWED_WHILE_READ_ONLY


def test_read_only_lifts_when_the_debt_is_paid_never_by_cancelling(monkeypatch):
    """#940 must-fix 1, as the lead ruled on #960: cancelling while past due keeps the barn read-only (the
    debt stands); paying it lifts read-only, with or without a new subscription. "unpaid" is still unpaid."""
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 20)
    _at(db, 21, "canceled")
    assert db.barns.rows[0]["dunning_read_only"] is True
    _paid(db, "sub_dunning_1")  # paid off, not re-subscribed
    assert (db.barns.rows[0]["dunning_read_only"], db.subscriptions.rows[0]["dunning_read_only"]) == (False, False)
    db = _held()
    _at(db, 0)
    _at(db, 20)
    _at(db, 21, "unpaid")
    _paid(db, "sub_dunning_1")  # an unpaid subscription recovers through Stripe going active, not here
    assert db.barns.rows[0]["dunning_read_only"] is True


def test_switched_off_an_ended_subscription_keeps_the_day_60_restriction(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _db()
    _sync(db, 61)
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="canceled", now=START + timedelta(days=62)))
    assert db.barns.rows[0]["dunning_restricted"] is True and "dunning_read_only" not in db.barns.rows[0]


def test_the_day_60_email_says_read_only_while_switched_on(monkeypatch):
    """Founder C46: the same day-60 email, worded for read-only; timing and fee unchanged."""
    from tests.test_dunning_engine import dispatcher
    sent = []

    async def fake_send(**kwargs):
        sent.append(kwargs)
        return {"status": "dev_logged", "dev": True}

    def run_pass():
        db = _FakeDB()
        db.subscriptions.rows.append(_sub_row(pending_emails=["dunning_restricted"],
                                              dunning_started_at=(START - timedelta(days=61)).isoformat()))
        db.users.rows.append({"id": "owner-1", "email": "owner@example.com", "full_name": "Jamie Rider"})
        asyncio.run(dispatcher.run_subscription_email_pass(db, {"send": fake_send}))
    monkeypatch.setenv("FINANCE_FEATURES", "")
    run_pass()
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    run_pass()
    assert [(m["template"], m["subject"]) for m in sent] == [
        ("dunning_restricted", "EquineSync — your account access is now restricted"),
        ("dunning_read_only", "EquineSync — your account is read-only until payment")]
    from pathlib import Path
    body = (Path(__file__).resolve().parents[1] / "email_templates" / "dunning_read_only.html").read_text()
    assert "readable and exportable" in body and "{reinstatement_fee}" in body


def test_direct_late_rechecks_still_work_and_still_refuse_a_disabled_barn(monkeypatch):
    """report_selection calls the gate as gate(user=...) and ai_workflows as gate(user): no request, so no
    method to judge (their own request already passed the gate); a disabled barn is still refused."""
    import pytest
    from fastapi import HTTPException
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    db = _FakeDB()
    db.barns.rows.append({"id": "barn-1", "status": "active", "dunning_read_only": True})
    gate = make_require_active_facility(db, lambda: None)
    assert asyncio.run(gate(user=dict(STAFF)))["id"] == "u1"
    assert asyncio.run(gate(dict(STAFF)))["id"] == "u1"
    db.barns.rows[0]["status"] = "disabled"
    with pytest.raises(HTTPException) as refused:
        asyncio.run(gate(dict(STAFF)))
    assert refused.value.status_code == 403


def _held(subscription_id="sub_dunning_1"):
    """A barn that points at its subscription, which starts with no dunning: the real stamping path."""
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id=subscription_id))
    db.barns.rows.append({"id": "barn-dunning-1", "status": "active", "subscription_id": subscription_id})
    return db


def _at(db, days, status="past_due", sub="sub_dunning_1"):
    """As the webhook handlers do: the subscription's status is written, then dunning is synced; a cancel
    then runs the invoice-facts check. A subscription that goes past due has an open invoice."""
    for row in db.subscriptions.rows:
        if row.get("stripe_subscription_id") == sub:
            row["status"] = status
    now = START + timedelta(days=days)
    if status == "past_due" and not any(r.get("subscription_id") == sub for r in db.subscription_invoices.rows):
        _invoice(db, sub, f"in_{sub}_1")
    result = asyncio.run(dunning.sync_dunning_state(db, subscription_id=sub, status=status, now=now))
    if status == "canceled":
        asyncio.run(dunning.record_subscription_ended(db, sub, now=now))
    return result


def _invoice(db, sub, iid, status="open"):
    db.subscription_invoices.rows.append({"stripe_invoice_id": iid, "subscription_id": sub, "status": status})


def test_the_past_due_banner_goes_when_the_debt_is_paid(monkeypatch):
    """#955: the barn's stage goes back to none when it is lifted; that is now when the debt is paid."""
    _fake_stripe(monkeypatch)
    for switch in ("nonpayment_read_only", ""):
        monkeypatch.setenv("FINANCE_FEATURES", switch)
        db = _held()
        _at(db, 0)
        _at(db, 20)
        assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_WARNING, switch  # stamped by the sync itself
        _at(db, 21, "canceled")
        assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_WARNING, switch  # still owed
        _paid(db, "sub_dunning_1")
        assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_NONE, switch
        # Re-subscribed and paid off: the banner goes; a new past-due period stamps it again; a late cancel
        # of the old subscription changes nothing.
        db = _held()
        _at(db, 0)
        _at(db, 21, "canceled")
        _resubscribe(db, 22)
        assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_WARNING, switch
        _paid(db, "sub_dunning_1")
        assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_NONE, switch
        _at(db, 40, sub="sub_new")
        assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_WARNING, switch
        _at(db, 41, "canceled")
        assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_WARNING, switch


def test_a_subscription_that_never_paid_does_not_clear_another_still_past_due(monkeypatch):
    """#955 review: a re-subscribe left incomplete_expired (it held the barn's pointer, never paid, was
    never past due) must not reset the stage of the subscription that still is."""
    _fake_stripe(monkeypatch)
    for switch in ("nonpayment_read_only", ""):
        monkeypatch.setenv("FINANCE_FEATURES", switch)
        db = _held()
        _at(db, 0)
        _at(db, 20)
        db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_try", status="incomplete"))
        db.barns.rows[0].update({"subscription_id": None, "last_inactive_subscription_id": "sub_try"})
        _at(db, 21, "incomplete_expired", sub="sub_try")
        assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_WARNING, switch


def test_a_barn_pointing_at_another_subscription_is_not_lifted(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 61)
    db.barns.rows[0]["subscription_id"] = "someone-elses-plan"
    _at(db, 62, "canceled")
    barn = db.barns.rows[0]
    assert (barn["dunning_stage"], barn["dunning_restricted"], barn["dunning_read_only"]) == (dunning.STAGE_RESTRICTED, True, True)


def test_cancelling_a_restricted_barn_lifts_nothing_whatever_the_switch(monkeypatch):
    _fake_stripe(monkeypatch)
    for switch in ("", "nonpayment_read_only"):
        monkeypatch.setenv("FINANCE_FEATURES", switch)
        db = _held()
        _at(db, 0)
        _at(db, 61)
        _at(db, 62, "canceled")
        barn = db.barns.rows[0]
        assert (barn["dunning_stage"], barn["dunning_restricted"]) == (dunning.STAGE_RESTRICTED, True), switch
        _paid(db, "sub_dunning_1")
        barn = db.barns.rows[0]
        assert (barn["dunning_stage"], barn["dunning_restricted"], barn.get("dunning_read_only", False)) == (
            dunning.STAGE_NONE, False, False), switch


def _restricted_with_fee(db):
    _at(db, 0)
    _at(db, 46)  # the $50 reinstatement fee is billed as a pending invoice item
    _at(db, 61)
    return db.subscriptions.rows[0].get("dunning_fee_invoice_item_id")


def _paid(db, subscription_id, *items, invoice=None):
    """invoice.paid for an invoice of ``subscription_id`` carrying these invoice items (basil line shape),
    after the handler has written it paid. With no invoice named, it pays that subscription's open invoices,
    or a new one of its own (a new subscription's first invoice)."""
    rows = [r for r in db.subscription_invoices.rows if r.get("subscription_id") == subscription_id
            and (r["stripe_invoice_id"] == invoice if invoice else r.get("status") == "open")]
    if not rows:
        _invoice(db, subscription_id, invoice or f"in_{subscription_id}_{len(db.subscription_invoices.rows)}")
        rows = [db.subscription_invoices.rows[-1]]
    lines = [{"parent": {"invoice_item_details": {"invoice_item": item}}} for item in items]
    for row in rows:
        row["status"] = "paid"
        asyncio.run(dunning.record_invoice_paid(db, {"id": row["stripe_invoice_id"], "lines": {"data": lines}},
                                                subscription_id=subscription_id))


def _resubscribe(db, days=63):
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_new", status="active"))
    db.barns.rows[0]["subscription_id"] = "sub_new"
    _at(db, days, "active", sub="sub_new")


def test_a_restricted_barn_that_re_subscribes_is_lifted_once_its_old_debt_is_paid(monkeypatch):
    """Lead (2 Nov, found in #955's review; live in production): a day-60 restricted barn that cancelled
    and re-subscribed stayed blocked for good. Lead ruling: it is lifted when the old balance and the $50
    fee are paid (the fee rides on the new subscription's first invoice), in either order, whatever the
    switch; a new subscription alone never lifts it."""
    _fake_stripe(monkeypatch)
    for switch in ("", "nonpayment_read_only"):
        for order in ("fee first", "balance first"):
            monkeypatch.setenv("FINANCE_FEATURES", switch)
            db = _held()
            fee = _restricted_with_fee(db)
            assert fee, "the fee's invoice item is recorded"
            _at(db, 62, "canceled")
            _resubscribe(db)
            assert db.barns.rows[0]["dunning_restricted"] is True, (switch, order)  # cancelling first is no way out
            steps = [lambda: _paid(db, "sub_new", fee), lambda: _paid(db, "sub_dunning_1")]
            steps[0 if order == "fee first" else 1]()
            assert db.barns.rows[0]["dunning_restricted"] is True, (switch, order)  # half paid: still blocked
            steps[1 if order == "fee first" else 0]()
            barn = db.barns.rows[0]
            assert (barn["dunning_restricted"], barn.get("dunning_read_only", False), barn["dunning_stage"]) == (
                False, False, dunning.STAGE_NONE), (switch, order)
            assert db.subscriptions.rows[0]["dunning_stage"] == dunning.STAGE_NONE
            client = _client(STAFF, {**barn, "id": "barn-1"})
            assert client.get("/api/records").status_code == 200 and client.post("/api/records").status_code == 200


def test_a_new_subscription_arriving_before_the_old_ones_cancel_lifts_only_at_payoff(monkeypatch):
    """Webhook order (lead): the new subscription's active event lands before the old one's cancel."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _resubscribe(db, 62)  # the old one is still past due
    _at(db, 63, "canceled")  # then it ends, still owing
    assert db.barns.rows[0]["dunning_restricted"] is True
    _paid(db, "sub_dunning_1")
    _paid(db, "sub_new", fee)
    assert db.barns.rows[0]["dunning_restricted"] is False  # the barn's current holder re-checked at payoff


def test_a_fee_never_billed_does_not_hold_the_barn(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    monkeypatch.setattr("core.dunning._assess_reinstatement_fee", lambda *a, **k: _none())
    db = _held()
    assert not _restricted_with_fee(db)
    _at(db, 62, "canceled")
    _resubscribe(db)
    _paid(db, "sub_dunning_1")
    assert db.barns.rows[0]["dunning_restricted"] is False


async def _none():
    return None


def test_paying_off_one_old_debt_does_not_lift_a_barn_still_owing_another(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _at(db, 62, "canceled")
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_older", status="canceled",
                                          dunning_stage=dunning.STAGE_WARNING, dunning_ended_owing=True))
    _invoice(db, "sub_older", "in_older")  # an earlier plan, ended still owing
    _resubscribe(db)
    _paid(db, "sub_new", fee)
    _paid(db, "sub_dunning_1")
    assert db.subscriptions.rows[0]["dunning_stage"] == dunning.STAGE_NONE  # that debt is settled ...
    assert db.barns.rows[0]["dunning_restricted"] is True  # ... the other is not
    _paid(db, "sub_older")
    assert db.barns.rows[0]["dunning_restricted"] is False


def test_a_new_subscription_going_past_due_does_not_clear_an_old_debt(monkeypatch):
    """#960 review must-fix 1 (the reviewer's probe): restricted, cancelled, re-subscribed; the new
    subscription then goes past due and pays. Neither its stamp nor its payment clears the old restriction."""
    _fake_stripe(monkeypatch)
    for switch in ("", "nonpayment_read_only"):
        monkeypatch.setenv("FINANCE_FEATURES", switch)
        db = _held()
        fee = _restricted_with_fee(db)
        _at(db, 62, "canceled")
        _resubscribe(db)
        _at(db, 70, sub="sub_new")
        barn = db.barns.rows[0]
        assert (barn["dunning_stage"], barn["dunning_restricted"]) == (dunning.STAGE_RESTRICTED, True), switch
        if switch:
            assert barn["dunning_read_only"] is True
        _at(db, 71, "active", sub="sub_new")  # the new subscription's own invoice is paid
        barn = db.barns.rows[0]
        assert (barn["dunning_stage"], barn["dunning_restricted"]) == (dunning.STAGE_RESTRICTED, True), switch
        _paid(db, "sub_dunning_1")
        _paid(db, "sub_new", fee)
        barn = db.barns.rows[0]
        assert (barn["dunning_stage"], barn["dunning_restricted"], barn.get("dunning_read_only", False)) == (
            dunning.STAGE_NONE, False, False), switch


def test_an_old_debt_settled_while_the_new_subscription_is_past_due_shows_its_own_stage(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _at(db, 62, "canceled")
    _resubscribe(db)
    _paid(db, "sub_new", fee)
    _at(db, 70, sub="sub_new")
    _paid(db, "sub_dunning_1")
    barn = db.barns.rows[0]
    assert (barn["dunning_stage"], barn["dunning_restricted"]) == (dunning.STAGE_WARNING, False)


def test_paying_one_of_several_open_invoices_settles_nothing(monkeypatch):
    """#960 review must-fix 2: the debt is settled on invoice facts, not on any one invoice.paid. Paying one
    of several open invoices, a replay or resync of a paid one, or a $0 invoice lifts nothing."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _invoice(db, "sub_dunning_1", "in_second")
    _paid(db, "sub_dunning_1", invoice="in_sub_dunning_1_1")  # paid before the cancel
    _at(db, 62, "canceled")
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is True
    _resubscribe(db)
    _paid(db, "sub_new", fee)
    _paid(db, "sub_dunning_1", invoice="in_sub_dunning_1_1")  # a replay or resync of the pre-cancel payment
    _paid(db, "sub_dunning_1", invoice="in_zero")  # a $0 invoice
    assert db.barns.rows[0]["dunning_restricted"] is True
    _paid(db, "sub_dunning_1", invoice="in_second")
    assert db.barns.rows[0]["dunning_restricted"] is False


def test_an_uncollectible_invoice_is_still_owed(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _invoice(db, "sub_dunning_1", "in_written_off", status="uncollectible")
    _at(db, 62, "canceled")
    _resubscribe(db)
    _paid(db, "sub_dunning_1", invoice="in_sub_dunning_1_1")
    _paid(db, "sub_new", fee)
    assert db.barns.rows[0]["dunning_restricted"] is True


class _StripeFacts:
    """A Stripe client that answers the reads the settlement makes: a subscription's invoices, an invoice
    item, an invoice."""

    def __init__(self, invoices, items):
        self.v1 = self
        self.invoices = type("Invoices", (), {
            "list": lambda _, params: {"data": [i for i in invoices if i["subscription"] == params["subscription"]]},
            "retrieve": lambda _, iid: next(i for i in invoices if i["id"] == iid)})()
        self.invoice_items = type("Items", (), {"retrieve": lambda _, iid: items[iid],
                                                "create": lambda _, params: {"id": "ii_test_1"}})()


def test_a_void_settles_and_the_tick_sees_it(monkeypatch):
    """Lead ruling 3 Nov: a void is support forgiving the invoice, for the balance and the fee alike. No
    invoice.voided webhook is handled, so Stripe is read; the tick re-checks ended-owing subscriptions."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _at(db, 62, "canceled")
    _resubscribe(db)
    facts = [{"id": "in_sub_dunning_1_1", "subscription": "sub_dunning_1", "status": "uncollectible"},
             {"id": "in_fee", "subscription": "sub_new", "status": "open"}]
    monkeypatch.setattr("core.dunning.stripe_client", lambda api_key=None: _StripeFacts(facts, {fee: {"invoice": "in_fee"}}))
    asyncio.run(dunning.run_dunning_tick(db))
    assert db.barns.rows[0]["dunning_restricted"] is True  # written off is still owed; the fee is unpaid
    facts[0]["status"] = "void"
    asyncio.run(dunning.run_dunning_tick(db))
    assert db.barns.rows[0]["dunning_restricted"] is True  # the fee still holds
    assert db.subscription_invoices.rows[0]["status"] == "void"  # the local row refreshed from Stripe
    facts[1]["status"] = "void"
    asyncio.run(dunning.run_dunning_tick(db))
    assert db.barns.rows[0]["dunning_restricted"] is False
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is False


def test_a_subscription_cancelled_before_this_change_is_not_a_debt(monkeypatch):
    """Lead ruling 3 Nov, forward-only: before #960 a cancel never reset the stage, so a legacy row
    cancelled at a past-due stage (settled or not) is not a debt, and the tick does not mark it."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    db.subscriptions.rows[0].update(status="canceled", dunning_stage=dunning.STAGE_RESTRICTED,
                                    dunning_fee_invoice_item_id="ii_legacy")
    db.barns.rows[0].update(dunning_stage=dunning.STAGE_RESTRICTED, dunning_restricted=True)
    _invoice(db, "sub_dunning_1", "in_legacy")
    asyncio.run(dunning.run_dunning_tick(db))
    assert "dunning_ended_owing" not in db.subscriptions.rows[0]
    _resubscribe(db)
    assert (db.barns.rows[0]["dunning_restricted"], db.barns.rows[0]["dunning_stage"]) == (False, dunning.STAGE_NONE)


def test_the_invoice_paid_webhook_is_the_payoff_path(monkeypatch):
    from routes import subscriptions_webhook_handlers as handlers

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _at(db, 62, "canceled")
    _resubscribe(db)
    for iid, sub, lines in (("in_sub_dunning_1_1", "sub_dunning_1", []),
                            ("in_new", "sub_new", [{"parent": {"invoice_item_details": {"invoice_item": fee}}}])):
        event = {"data": {"object": {"id": iid, "status": "paid", "amount_paid": 0, "lines": {"data": lines},
                                     "parent": {"subscription_details": {"subscription": sub}}}}}
        asyncio.run(handlers._h_invoice_paid(db, event))
    assert db.barns.rows[0]["dunning_restricted"] is False


def test_an_invoice_paid_processed_before_the_cancel_still_lifts(monkeypatch):
    """#960 review should-fix 3, through process_event: the old subscription's invoice.paid is processed
    before its cancel (out of order, or a retried event). The cancel finds nothing owed and lifts the barn."""
    from routes.subscriptions_webhook_handlers import process_event
    from tests.test_stripe_test_mode_activation_proof import _FakeDB as _EventDB

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _EventDB()
    db.barns.rows[:] = [{"id": "barn-dunning-1", "status": "active", "subscription_id": "sub_dunning_1",
                         "dunning_stage": dunning.STAGE_RESTRICTED, "dunning_restricted": True}]
    db.subscriptions.rows.append(_sub_row(id="sub_dunning_1", plan_tier_code="starter_barn", pending_emails=[],
                                          dunning_stage=dunning.STAGE_RESTRICTED, dunning_started_at=START.isoformat()))
    _invoice(db, "sub_dunning_1", "in_old")
    paid = {"id": "in_old", "object": "invoice", "status": "paid", "amount_paid": 0, "customer": "cus_dunning_1",
            "parent": {"subscription_details": {"subscription": "sub_dunning_1"}}, "lines": {"data": []}}
    ended = {"id": "sub_dunning_1", "object": "subscription", "status": "canceled", "customer": "cus_dunning_1"}
    for event_id, event_type, obj in (("evt_paid", "invoice.paid", paid),
                                      ("evt_ended", "customer.subscription.deleted", ended)):
        status, _ = asyncio.run(process_event(db, {"id": event_id, "type": event_type, "created": 1790000100,
                                                   "data": {"object": obj}}))
        assert status == 200, event_type
    assert db.barns.rows[0]["dunning_restricted"] is False
    assert db.subscriptions.rows[0]["dunning_stage"] == dunning.STAGE_NONE
    assert not db.subscriptions.rows[0].get("dunning_ended_owing")


def test_switched_off_a_new_subscription_that_does_not_hold_the_barn_lifts_nothing(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 61)
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="personal", status="active"))
    _at(db, 62, "active", sub="personal")  # a personal plan: the barn still points at its own subscription
    assert (db.barns.rows[0]["dunning_restricted"], db.barns.rows[0]["dunning_stage"]) == (True, dunning.STAGE_RESTRICTED)


def test_a_new_subscription_does_not_buy_the_barn_out_of_an_old_debt(monkeypatch):
    """#960 review: while the old subscription is still past due or unpaid, a new one lifts nothing; when
    the old one is paid in full, the barn is lifted although it now points at the new one."""
    _fake_stripe(monkeypatch)
    for switch in ("", "nonpayment_read_only"):
        for still in ("past_due", "unpaid"):
            monkeypatch.setenv("FINANCE_FEATURES", switch)
            db = _held()
            _at(db, 0)
            _at(db, 61)
            _at(db, 62, still)  # "unpaid": Stripe's retries ran out, still owed
            db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_new", status="active"))
            db.barns.rows[0]["subscription_id"] = "sub_new"
            _at(db, 63, "active", sub="sub_new")
            assert db.barns.rows[0]["dunning_restricted"] is True, (switch, still)
            assert "dunning_restored" not in (db.subscriptions.rows[1].get("pending_emails") or [])
            _at(db, 64, "active")  # the old balance and fee are paid
            barn = db.barns.rows[0]
            assert (barn["dunning_restricted"], barn["dunning_stage"]) == (False, dunning.STAGE_NONE), (switch, still)


def test_a_re_subscribe_that_lifts_the_block_says_so(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _at(db, 62, "canceled")
    _resubscribe(db)
    _paid(db, "sub_new", fee)
    _paid(db, "sub_dunning_1")
    assert "dunning_restored" in db.subscriptions.rows[1]["pending_emails"]
    db.subscriptions.rows[1]["pending_emails"] = []  # the email went out
    _at(db, 64, "active", sub="sub_new")  # nothing left to lift: no second email
    _paid(db, "sub_dunning_1")
    assert "dunning_restored" not in db.subscriptions.rows[1]["pending_emails"]
