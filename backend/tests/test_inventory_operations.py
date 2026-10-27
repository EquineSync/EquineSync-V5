"""FF-24-R002/R003/R004/R005/R007, founder decision 27 Oct ("simple defaults,
dormant"): owner or manager reviews expired or suspect stock; the purchaser
approves orders; receiving records quantity per line and flags differences,
never adjusting; usage reduces stock only from a completed task or a manual
entry; the forecast is 30-day average use, as an estimate. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_ops"
ROOT = "/api/inventory-operations"
USERS = {"mgr_o": "barn_manager", "groom_o": "groom", "owner_o": "horse_owner"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Ops Barn", "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.inventory.insert_many([
        {"id": "inv_grain", "barn_id": BARN, "name": "Grain", "unit": "bag", "quantity": 10, "count_version": 2},
        {"id": "inv_spray", "barn_id": BARN, "name": "Fly spray", "unit": "bottle", "quantity": None},
    ])
    db.tasks.insert_many([
        {"id": "task_done", "barn_id": BARN, "title": "Feed", "status": "completed"},
        {"id": "task_open", "barn_id": BARN, "title": "Feed", "status": "scheduled"},
    ])
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "inventory_lots,inventory_purchasing,inventory_usage,inventory_counts")


def use(client, rid="use-0001", user="groom_o", **body):
    return client.post(f"{ROOT}/usage", headers=h(user), json={"request_id": rid, "item_id": "inv_grain", "quantity": 2, **body})


def test_switches_off_hide_every_lane(client, db):
    caps = client.get(f"{ROOT}/capabilities", headers=h("mgr_o")).json()
    assert caps["enabled"] is False and caps["unavailable"] == {}
    assert use(client, note="Fed").status_code == 404
    assert client.get(f"{ROOT}/lots", headers=h("mgr_o")).status_code == 404
    assert client.get(f"{ROOT}/purchase-orders", headers=h("mgr_o")).status_code == 404


def test_usage_needs_a_completed_task_or_a_manual_entry(client, db, on):
    assert use(client).status_code == 422  # manual entry says what it was for
    assert use(client, task_id="task_open").status_code == 422
    assert use(client, user="owner_o", note="Fed").status_code == 403
    done = use(client, task_id="task_done")
    assert done.status_code == 200, done.text
    assert done.json()["quantity"] == 8 and done.json()["previous"] == 10
    assert use(client, task_id="task_done").json()["replayed"] is True  # same request once
    assert use(client, task_id="task_done", quantity=3).status_code == 409  # reused id
    manual = use(client, rid="use-0002", note="Spilled on the aisle")
    assert manual.json()["quantity"] == 6
    item = db.inventory.find_one({"id": "inv_grain"})
    assert item["quantity"] == 6 and item["count_version"] == 4  # a concurrent count would now be stale
    assert use(client, rid="use-0003", quantity=7, note="Fed").json()["detail"]["code"] == "stock_below_zero"
    unknown = client.post(f"{ROOT}/usage", headers=h("groom_o"),
                          json={"request_id": "use-0004", "item_id": "inv_spray", "quantity": 1, "note": "Turnout"})
    assert unknown.json()["quantity"] is None and db.inventory.find_one({"id": "inv_spray"})["quantity"] is None


def test_the_forecast_is_thirty_day_average_use_as_an_estimate(client, db, on):
    long_ago = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    use(client, rid="use-old1", quantity=1, note="Fed", used_at=long_ago)  # outside the window
    use(client, rid="use-0001", quantity=3, note="Fed")
    grain = next(i for i in client.get(f"{ROOT}/items", headers=h("groom_o")).json() if i["id"] == "inv_grain")
    assert grain["quantity"] == 6
    assert grain["forecast"]["estimate"] is True and grain["forecast"]["average_daily_use"] == 0.1
    assert grain["forecast"]["days_of_supply"] == 60.0 and grain["forecast"]["usage_entries"] == 1
    spray = next(i for i in client.get(f"{ROOT}/items", headers=h("groom_o")).json() if i["id"] == "inv_spray")
    assert spray["forecast"]["days_of_supply"] is None


def test_the_purchaser_approves_and_receiving_flags_differences(client, db, on):
    made = client.post(f"{ROOT}/purchase-orders", headers=h("groom_o"), json={
        "request_id": "po-0001", "vendor": "Feed Co", "lines": [{"item_id": "inv_grain", "quantity": 5}, {"label": "Salt block", "quantity": 2}]})
    assert made.status_code == 200, made.text
    po = made.json()
    assert po["status"] == "awaiting_approval" and po["lines"][0]["label"] == "Grain"
    act = lambda user, action, version, **x: client.post(f"{ROOT}/purchase-orders/{po['id']}/actions", headers=h(user),
                                                          json={"action": action, "version": version, **x})
    assert act("groom_o", "approve", 1).status_code == 403  # the purchaser approves
    assert act("mgr_o", "order", 1).status_code == 409       # not approved yet
    assert act("mgr_o", "approve", 1).json()["status"] == "approved"
    assert act("mgr_o", "order", 2).json()["status"] == "ordered"
    grain_line, salt_line = po["lines"][0]["id"], po["lines"][1]["id"]
    got = client.post(f"{ROOT}/purchase-orders/{po['id']}/receive", headers=h("groom_o"), json={
        "request_id": "rcv-0001", "version": 3, "complete": True,
        "lines": [{"line_id": grain_line, "quantity": 4, "lot_label": "L-7", "expires_on": "2099-01-01"},
                  {"line_id": salt_line, "quantity": 2}]})
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["status"] == "received" and body["stock_problems"] == []
    assert body["discrepancies"] == [{"line_id": grain_line, "label": "Grain", "ordered": 5, "received": 4}]
    assert db.inventory.find_one({"id": "inv_grain"})["quantity"] == 14  # received adds; the short line is not adjusted
    assert db.notifications.count_documents({"user_id": "mgr_o", "event_type": "purchase_order_discrepancy"}) == 1
    # The same receipt sent again posts nothing twice.
    again = client.post(f"{ROOT}/purchase-orders/{po['id']}/receive", headers=h("groom_o"), json={
        "request_id": "rcv-0001", "version": 3, "complete": True, "lines": []})
    assert again.status_code == 200 and db.inventory.find_one({"id": "inv_grain"})["quantity"] == 14
    lots = client.get(f"{ROOT}/lots", headers=h("groom_o")).json()
    assert [(l["label"], l["expires_on"], l["source"]["order_id"]) for l in lots] == [("L-7", "2099-01-01", po["id"])]


def test_expired_or_suspect_lots_wait_for_the_owner_or_manager(client, db, on):
    made = client.post(f"{ROOT}/lots", headers=h("groom_o"), json={"item_id": "inv_grain", "label": "Old", "expires_on": "2020-01-01"})
    assert made.status_code == 200 and made.json()["needs_review"] is True and made.json()["usable"] is None
    lot = made.json()
    act = lambda user, version, **x: client.post(f"{ROOT}/lots/{lot['id']}/actions", headers=h(user), json={"version": version, **x})
    assert act("groom_o", 1, action="review", outcome="usable").status_code == 403
    assert act("mgr_o", 1, action="review", outcome="not_usable").status_code == 422  # say why
    reviewed = act("mgr_o", 1, action="review", outcome="not_usable", note="Mould")
    assert reviewed.json()["needs_review"] is False and reviewed.json()["usable"] is False
    assert db.inventory.find_one({"id": "inv_grain"})["quantity"] == 10  # a review never changes stock
    fresh = client.post(f"{ROOT}/lots", headers=h("groom_o"), json={"item_id": "inv_grain", "label": "New"}).json()
    flagged = client.post(f"{ROOT}/lots/{fresh['id']}/actions", headers=h("groom_o"),
                          json={"version": 1, "action": "flag", "reason": "Bag torn"})
    assert flagged.json()["needs_review"] is True
    caps = client.get("/api/inventory/capabilities", headers=h("mgr_o")).json()
    assert not {"lots_and_expiry", "purchasing", "receiving", "usage", "forecast"} & set(caps["unavailable"])
