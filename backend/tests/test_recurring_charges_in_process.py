"""R2 (lead, 13 Nov 2026): recurring-charge rules that only a live-only file pinned, now in process.

``test_recurring_charges.py`` is on ``live_test_allowlist.txt`` (it needs a deployed, seeded API), so the gate has never
run it in V5. These drive the real ``routes/recurring_charges.py`` router over the in-process fake used by
``test_barn_invoice_payments.py``, money and cross-barn behaviour first:

* another barn's charge is invisible and untouched: list, read, edit, end and the monthly run;
* the run skips charges that are ended, not yet started or no longer active, and bills one in its last month;
* a horse must belong to the payer the charge bills;
* ending a charge is repeatable and stops the next run.

Every run names its period, so nothing here reads the real clock.
"""
from __future__ import annotations

import pytest

from test_barn_invoice_payments import _FakeDB, _admin, _recurring_client

PERIOD = "2026-11"


@pytest.fixture(autouse=True)
def _no_mail(monkeypatch):
    import routes.billing as billing_module

    async def fake_send(*_a, **_k):
        return {"ok": True}
    monkeypatch.setattr(billing_module, "mailer_send", fake_send)


def _db():
    db = _FakeDB()
    db.barns.rows += [{"id": "barn-1", "name": "Pilot Stable"}, {"id": "barn-2", "name": "Other Stable"}]
    db.users.rows += [
        {"id": "owner-1", "full_name": "Owner One", "email": "o1@example.test", "role": "horse_owner",
         "barn_id": "barn-1", "email_verified": True, "minor_status": "adult"},
        {"id": "owner-2", "full_name": "Owner Two", "email": "o2@example.test", "role": "horse_owner",
         "barn_id": "barn-1", "email_verified": True, "minor_status": "adult"},
        {"id": "owner-x", "full_name": "Owner X", "email": "ox@example.test", "role": "horse_owner",
         "barn_id": "barn-2", "email_verified": True, "minor_status": "adult"},
    ]
    db.horses.rows += [{"id": "horse-1", "name": "Valencia", "barn_id": "barn-1", "owner_id": "owner-1"},
                       {"id": "horse-2", "name": "Other's", "barn_id": "barn-1", "owner_id": "owner-2"}]
    return db


def _charge(client, **over):
    body = {"owner_id": "owner-1", "description": "Monthly add-ons",
            "items": [{"description": "Blanketing", "quantity": 1, "unit_amount": 25}],
            "day_of_month": 1, "start_date": "2026-01-01", "due_days": 7, **over}
    r = client.post("/api/recurring-charges", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _run(client, period=PERIOD):
    r = client.post("/api/admin/recurring-charges/run", json={"period": period})
    assert r.status_code == 200, r.text
    return r.json()


def _billed(db, charge_id):
    return [i for i in db.invoices.rows if i.get("recurring_charge_id") == charge_id]


# ---------------------------------------------------------------- another barn

def test_another_barns_charge_is_invisible_and_untouched():
    db = _db()
    theirs = _charge(_recurring_client(_admin(id="admin-2", barn_id="barn-2"), db), owner_id="owner-x")
    before = dict(next(r for r in db.recurring_charges.rows if r["id"] == theirs["id"]))
    ours = _recurring_client(_admin(), db)
    mine = _charge(ours)

    assert [r["id"] for r in ours.get("/api/recurring-charges").json()] == [mine["id"]]
    assert ours.get(f"/api/recurring-charges/{theirs['id']}").status_code == 404
    assert ours.patch(f"/api/recurring-charges/{theirs['id']}", json={"description": "x"}).status_code == 404
    assert ours.post(f"/api/recurring-charges/{theirs['id']}/deactivate", json={}).status_code == 404

    run = _run(ours)
    assert run["generated_count"] == 1 and len(run["generated_invoice_ids"]) == 1
    assert len(_billed(db, mine["id"])) == 1 and _billed(db, theirs["id"]) == []
    assert next(r for r in db.recurring_charges.rows if r["id"] == theirs["id"]) == before

    # The other barn's own run still bills it: the charge was out of scope, not broken.
    assert _run(_recurring_client(_admin(id="admin-2", barn_id="barn-2"), db))["generated_count"] == 1
    assert [i["barn_id"] for i in _billed(db, theirs["id"])] == ["barn-2"]


def test_a_charge_cannot_bill_a_payer_from_another_barn():
    db = _db()
    r = _recurring_client(_admin(), db).post("/api/recurring-charges", json={
        "owner_id": "owner-x", "description": "x", "items": [{"description": "x", "quantity": 1, "unit_amount": 5}],
        "day_of_month": 1, "start_date": "2026-01-01", "due_days": 7})
    assert r.status_code == 404 and db.recurring_charges.rows == []


# ---------------------------------------------------------------- which charges a run bills

def test_the_run_bills_only_active_started_and_unended_charges():
    db = _db()
    c = _recurring_client(_admin(), db)
    running = _charge(c)
    later = _charge(c, start_date="2026-12-01")                                # not yet started in November
    ended = _charge(c, start_date="2026-01-01", end_date="2026-10-31")         # ended before November
    last_month = _charge(c, start_date="2026-01-01", end_date="2026-11-30")    # November is its last month
    stopped = _charge(c)
    assert c.post(f"/api/recurring-charges/{stopped['id']}/deactivate", json={"reason": "moved out"}).status_code == 200

    run = _run(c)
    billed = {rc["id"] for rc in (running, later, ended, last_month, stopped) if _billed(db, rc["id"])}
    assert billed == {running["id"], last_month["id"]}
    assert run["generated_count"] == 2 and run["skipped_count"] >= 3
    assert sorted(run["generated_invoice_ids"]) == sorted(i["id"] for i in db.invoices.rows)

    # The month the later charge starts, it is billed; the ended one never is again.
    december = _run(c, "2026-12")
    assert _billed(db, later["id"]) and not _billed(db, ended["id"]) and len(_billed(db, last_month["id"])) == 1
    assert december["generated_count"] == 2   # running and later


def test_a_bad_period_is_refused_and_bills_nothing():
    db = _db()
    c = _recurring_client(_admin(), db)
    _charge(c)
    for period in ("2026-13", "2026/11", "november"):
        assert c.post("/api/admin/recurring-charges/run", json={"period": period}).status_code == 422, period
    assert db.invoices.rows == []


# ---------------------------------------------------------------- the horse and the payer

def test_the_horse_must_belong_to_the_payer_billed():
    db = _db()
    c = _recurring_client(_admin(), db)
    for horse in ("horse-2", "no-such-horse"):                                   # another owner's horse; none at all
        r = c.post("/api/recurring-charges", json={
            "owner_id": "owner-1", "horse_id": horse, "description": "x",
            "items": [{"description": "x", "quantity": 1, "unit_amount": 5}],
            "day_of_month": 1, "start_date": "2026-01-01", "due_days": 7})
        assert r.status_code == 404 and r.json()["detail"] == "Horse not found in this barn", horse
    assert db.recurring_charges.rows == []
    assert _charge(c, horse_id="horse-1")["horse_id"] == "horse-1"


# ---------------------------------------------------------------- ending a charge

def test_ending_a_charge_is_repeatable_and_stops_the_next_run():
    db = _db()
    c = _recurring_client(_admin(), db)
    charge = _charge(c)
    first = c.post(f"/api/recurring-charges/{charge['id']}/deactivate", json={"reason": "sold"})
    assert first.status_code == 200 and first.json()["active"] is False
    again = c.post(f"/api/recurring-charges/{charge['id']}/deactivate", json={})
    assert again.status_code == 200 and again.json()["active"] is False
    assert [r["id"] for r in c.get("/api/recurring-charges?active=false").json()] == [charge["id"]]
    assert c.get("/api/recurring-charges?active=true").json() == []
    assert _run(c)["generated_count"] == 0 and db.invoices.rows == []
    assert c.post("/api/recurring-charges/no-such-charge/deactivate", json={}).status_code == 404
