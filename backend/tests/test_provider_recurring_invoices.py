"""FD-2026-09-28-38 item 5: invoice-created notices, recurring provider
invoices, and automatic payment reminders."""
import asyncio
import os
import sys
from datetime import date, datetime, timezone
from typing import Any, Dict, List

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "equinesync_test")

from core import provider_recurring_invoices as prec  # noqa: E402
from tests.test_provider_payments import _FakeDB, _client, _provider, _owner, _horse_and_grant  # noqa: E402
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)


def _premium(db):
    db.subscriptions = db.subscriptions if hasattr(db, "subscriptions") else None
    return db


class _DBPlus(_FakeDB):
    """The provider-payments fake plus the collections item 5 touches."""
    def __init__(self):
        super().__init__()
        from tests.test_provider_payments import _Collection
        self.subscriptions = _Collection([])
        self.provider_recurring_invoices = _Collection([])
        self.provider_care_schedules = _Collection([])
        self.student_profiles = _Collection([])
        self.guardian_links = _Collection([])
        self.audit_log = _Collection([])
        self.account_memberships = _Collection([])
        self.provider_branding = _Collection([])


def _db(premium=True):
    db = _DBPlus()
    db.users.rows.append(_provider())
    db.users.rows.append({"id": "owner-1", "role": "horse_owner", "barn_id": "barn-1", "email": "owner@example.com", "full_name": "Olive Owner"})
    _horse_and_grant(db)
    if premium:
        db.subscriptions.rows.append({"id": "sub-1", "owner_user_id": "vet-1", "plan_tier_code": "service_provider_premium", "status": "active"})
    return db


LINES = [{"description": "Monthly wellness check", "quantity": 1, "unit_amount": 120.0, "amount": 120.0}]


def test_period_and_run_day_rules():
    monthly = {"active": True, "cadence": "monthly", "day_of_month": 5, "start_date": "2026-10-01"}
    assert prec.runs_on(monthly, date(2026, 10, 5)) and not prec.runs_on(monthly, date(2026, 10, 6))
    assert not prec.runs_on(monthly, date(2026, 9, 5))          # before start
    assert prec.period_key(monthly, date(2026, 10, 5)) == "2026-10"
    weekly = {"active": True, "cadence": "weekly", "weekday": "tuesday", "start_date": "2026-10-01", "end_date": "2026-10-31"}
    assert prec.runs_on(weekly, date(2026, 10, 6)) and not prec.runs_on(weekly, date(2026, 10, 7))
    assert not prec.runs_on(weekly, date(2026, 11, 3))           # after end
    assert prec.period_key(weekly, date(2026, 10, 6)) == "2026-W41"
    assert prec.next_run_after(monthly, date(2026, 10, 5)) == date(2026, 11, 5)
    assert not prec.runs_on({**monthly, "active": False}, date(2026, 10, 5))


def test_reminder_stages_fire_once_and_one_per_day():
    inv = {"status": "open", "due_date": "2026-10-20", "reminders_sent": {}}
    assert prec.reminders_due(inv, date(2026, 10, 16)) == []
    assert prec.reminders_due(inv, date(2026, 10, 17)) == ["before"]
    assert prec.reminders_due(inv, date(2026, 10, 20)) == ["due"]        # the later stage wins on one day
    assert prec.reminders_due({**inv, "reminders_sent": {"before": "x", "due": "y"}}, date(2026, 10, 26)) == []
    assert prec.reminders_due({**inv, "reminders_sent": {"before": "x", "due": "y"}}, date(2026, 10, 27)) == ["overdue"]
    assert prec.reminders_due({**inv, "status": "paid"}, date(2026, 10, 27)) == []
    assert prec.reminders_due({**inv, "due_date": None}, date(2026, 10, 27)) == []


def test_creating_a_provider_invoice_tells_the_owner(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _db(premium=False)
    client, _ = _client(_provider(), db)
    r = client.post("/api/service-provider/invoices", json={"horse_id": "horse-1", "items": LINES, "due_date": "2026-10-20"})
    assert r.status_code == 200, r.text
    note = db.notifications.rows[0]
    assert note["user_id"] == "owner-1" and note["event_type"] == "provider_invoice.created"
    assert "$120.00" in note["title"] and note["link"] == f"/billing/provider-invoices/{r.json()['id']}"


def test_recurring_requires_the_plan_and_a_grant(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    body = {"horse_id": "horse-1", "items": LINES, "cadence": "monthly", "day_of_month": 5, "start_date": "2026-10-01", "due_days": 14}
    free, _ = _client(_provider(), _db(premium=False))
    r = free.post("/api/service-provider/recurring-invoices", json=body)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "premium_required"
    paid, _ = _client(_provider(), _db())
    assert paid.post("/api/service-provider/recurring-invoices", json={**body, "horse_id": "horse-9"}).status_code == 404
    assert paid.post("/api/service-provider/recurring-invoices", json={**body, "start_date": "soon"}).status_code == 422


def test_recurring_template_materializes_once_per_period_and_notifies(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    # The create response reports the next run from today's date; pin the
    # clock so the test reads the same on and after 5 October 2026.
    import routes.service_provider_payments as spp
    monkeypatch.setattr(spp, "_now", lambda: datetime(2026, 10, 1, 12, tzinfo=timezone.utc))
    db = _db()
    client, _ = _client(_provider(), db)
    r = client.post("/api/service-provider/recurring-invoices", json={
        "horse_id": "horse-1", "description": "Monthly wellness", "items": LINES, "cadence": "monthly", "day_of_month": 5,
        "start_date": "2026-10-01", "due_days": 14})
    assert r.status_code == 200, r.text
    tpl = r.json()
    assert tpl["total_preview"] == 120.0 and tpl["next_run_date"] == "2026-10-05" and tpl["active"] is True
    assert [t["id"] for t in client.get("/api/service-provider/recurring-invoices").json()] == [tpl["id"]]

    from routes.service_provider_payments import build_router
    async def gcu(): return None
    run = build_router(db=db, get_current_user=gcu).run_invoice_automation

    early = asyncio.run(run(date(2026, 10, 4)))
    assert early["recurring"]["generated"] == 0 and db.provider_invoices.rows == []

    first = asyncio.run(run(date(2026, 10, 5)))
    assert first["recurring"]["generated"] == 1
    inv = db.provider_invoices.rows[0]
    assert inv["source"] == "recurring" and inv["recurring_invoice_id"] == tpl["id"] and inv["period_key"] == "2026-10"
    assert inv["total"] == 120.0 and inv["due_date"] == "2026-10-19" and inv["status"] == "open" and inv["owner_id"] == "owner-1"
    assert inv["payee_kind"] == "individual"
    assert db.notifications.rows[-1]["event_type"] == "provider_invoice.created"
    assert db.provider_recurring_invoices.rows[0]["last_run_period"] == "2026-10"

    again = asyncio.run(run(date(2026, 10, 5)))
    assert again["recurring"]["generated"] == 0 and again["recurring"]["skipped"] == 1 and len(db.provider_invoices.rows) == 1

    # Pause stops it; resume restores it; ending sets today as the end date.
    assert client.post(f"/api/service-provider/recurring-invoices/{tpl['id']}/pause").json()["active"] is False
    assert asyncio.run(run(date(2026, 11, 5)))["recurring"]["generated"] == 0
    assert client.post(f"/api/service-provider/recurring-invoices/{tpl['id']}/resume").json()["active"] is True
    assert asyncio.run(run(date(2026, 11, 5)))["recurring"]["generated"] == 1
    assert client.delete(f"/api/service-provider/recurring-invoices/{tpl['id']}").json() == {"ok": True}
    assert db.provider_recurring_invoices.rows[0]["active"] is False


def test_reminders_go_to_the_owner_while_unpaid_and_stop_when_paid(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _db()
    db.provider_invoices.rows.append({"id": "pinv-1", "barn_id": "barn-1", "owner_id": "owner-1", "provider_user_id": "vet-1",
                                      "provider_name": "Dr. Vet", "horse_id": "horse-1", "horse_name": "Bella", "total": 120.0,
                                      "status": "open", "due_date": "2026-10-20"})
    from routes.service_provider_payments import build_router
    async def gcu(): return None
    run = build_router(db=db, get_current_user=gcu).run_invoice_automation

    assert asyncio.run(run(date(2026, 10, 16)))["reminders"]["reminders_sent"] == 0
    assert asyncio.run(run(date(2026, 10, 17)))["reminders"]["reminders_sent"] == 1
    note = db.notifications.rows[-1]
    assert note["event_type"] == "provider_invoice.reminder_before" and note["user_id"] == "owner-1" and "Dr. Vet" in note["title"]
    assert asyncio.run(run(date(2026, 10, 18)))["reminders"]["reminders_sent"] == 0      # once per stage
    assert asyncio.run(run(date(2026, 10, 20)))["reminders"]["reminders_sent"] == 1
    assert db.notifications.rows[-1]["event_type"] == "provider_invoice.reminder_due"
    db.provider_invoices.rows[0]["status"] = "paid"
    assert asyncio.run(run(date(2026, 10, 27)))["reminders"]["reminders_sent"] == 0      # paid: nothing more
    assert set(db.provider_invoices.rows[0]["reminders_sent"]) == {"before", "due"}


def test_reminders_respect_the_owners_mute_and_the_providers_plan(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    from routes.service_provider_payments import build_router
    async def gcu(): return None
    inv = {"id": "pinv-1", "barn_id": "barn-1", "owner_id": "owner-1", "provider_user_id": "vet-1", "provider_name": "Dr. Vet",
           "horse_id": "horse-1", "horse_name": "Bella", "total": 120.0, "status": "open", "due_date": "2026-10-20"}
    # Owner muted this provider's reminders (item 4's mute covers item 5).
    db = _db()
    db.provider_invoices.rows.append(dict(inv))
    db.provider_care_schedules.rows.append({"id": "pcs-1", "provider_user_id": "vet-1", "owner_user_ids": ["owner-1"], "muted_by_owner": True})
    assert asyncio.run(build_router(db=db, get_current_user=gcu).run_invoice_automation(date(2026, 10, 20)))["reminders"]["reminders_sent"] == 0
    # A provider off the plan gets no automatic reminders.
    db2 = _db(premium=False)
    db2.provider_invoices.rows.append(dict(inv))
    assert asyncio.run(build_router(db=db2, get_current_user=gcu).run_invoice_automation(date(2026, 10, 20)))["reminders"]["reminders_sent"] == 0


def test_operator_run_requires_platform_authority():
    db = _db()
    assert _client(_owner(), db)[0].post("/api/admin/provider-invoices/run").status_code == 403
    admin = {"id": "adm", "role": "admin", "platform_role": "billing_admin", "_privileged_session": proven_verdict(), "email": "b@example.com", "barn_id": "barn-1"}
    r = _client(admin, db)[0].post("/api/admin/provider-invoices/run")
    assert r.status_code == 200 and "recurring" in r.json() and "reminders" in r.json()
