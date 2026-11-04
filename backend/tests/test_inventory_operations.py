"""FF-24-R002/R003/R004/R005/R007, founder decisions 27 Oct, final: expiry date
only with a warning; the owner or manager holds suspect stock; usage reduces
stock from a completed care record or a manual entry; a 14-day forecast shown
after 7+ days, as an estimate; an owner, manager or designated purchaser
approves orders; vendors per barn in the barn's currency; receiving records
what arrived, only received quantity adds stock, short, extra, damaged or
wrong items open a discrepancy the purchaser resolves; an order never marks
itself received. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_ops"
ROOT = "/api/inventory-operations"
USERS = {"mgr_o": "barn_manager", "groom_o": "groom", "groom2_o": "groom", "owner_o": "horse_owner"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


def ago(**delta):
    return (datetime.now(timezone.utc) - timedelta(**delta)).isoformat()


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
    monkeypatch.setenv("FACILITY_FEATURES", "inventory_expiry,inventory_purchasing,inventory_usage,inventory_counts")


def use(client, rid="use-0001", user="groom_o", **body):
    return client.post(f"{ROOT}/usage", headers=h(user), json={"request_id": rid, "item_id": "inv_grain", "quantity": 2, **body})


def item(client, item_id="inv_grain", user="groom_o"):
    return next(i for i in client.get(f"{ROOT}/items", headers=h(user)).json() if i["id"] == item_id)


def test_switches_off_hide_every_lane(client, db):
    caps = client.get(f"{ROOT}/capabilities", headers=h("mgr_o")).json()
    assert caps["enabled"] is False and caps["unavailable"] == {}
    assert use(client, note="Fed").status_code == 404
    assert client.get(f"{ROOT}/purchase-orders", headers=h("mgr_o")).status_code == 404


def test_usage_needs_a_completed_task_or_a_manual_entry(client, db, on):
    assert use(client).status_code == 422
    assert use(client, task_id="task_open").status_code == 422
    assert use(client, user="owner_o", note="Fed").status_code == 403
    done = use(client, task_id="task_done")
    assert done.status_code == 200 and done.json()["quantity"] == 8
    assert use(client, task_id="task_done").json()["replayed"] is True
    assert use(client, rid="use-0003", quantity=9, note="Fed").json()["detail"]["code"] == "stock_below_zero"
    assert client.post(f"{ROOT}/usage", headers=h("groom_o"),
                       json={"request_id": "use-0001", "item_id": "inv_spray", "quantity": 2, "task_id": "task_done"}).status_code == 409


def test_the_forecast_is_fourteen_days_shown_after_seven_days_of_use(client, db, on):
    use(client, rid="use-new1", quantity=1, note="Fed")
    early = item(client)["forecast"]
    assert early["shown"] is False and early["days_of_supply"] is None  # one day of history
    use(client, rid="use-old1", quantity=1, note="Fed", used_at=ago(days=20))  # history, outside the window
    use(client, rid="use-mid1", quantity=6, note="Fed", used_at=ago(days=10))
    later = item(client)["forecast"]
    assert later["shown"] is True and later["estimate"] is True and later["window_days"] == 14
    assert later["average_daily_use"] == 0.5 and later["days_of_supply"] == 4.0  # 7 used in 14 days; 2 left


def test_expiry_is_a_warning_and_the_owner_or_manager_holds_suspect_stock(client, db, on):
    soon = (datetime.now(timezone.utc) + timedelta(days=3)).date().isoformat()
    assert client.put(f"{ROOT}/items/inv_grain/expiry", headers=h("groom_o"), json={"expires_on": soon, "previous": "x"}).status_code == 409
    set_ = client.put(f"{ROOT}/items/inv_grain/expiry", headers=h("groom_o"), json={"expires_on": soon, "previous": None})
    assert set_.status_code == 200 and set_.json()["expiry"] == "expiring"
    assert item(client)["expiry"] == "expiring"
    assert use(client, note="Fed").status_code == 200  # an expiry warning holds nothing
    hold = lambda user, **b: client.post(f"{ROOT}/items/inv_grain/hold", headers=h(user), json=b)
    assert hold("groom_o", action="hold", kind="recall", reason="Maker recall").status_code == 403
    assert hold("mgr_o", action="hold", kind="flood", reason="x").status_code == 422
    held = hold("mgr_o", action="hold", kind="recall", reason="Maker recall 2026-114")
    assert held.status_code == 200 and held.json()["hold"]["kind"] == "recall"
    marked = use(client, rid="use-0002", note="Fed before the recall notice was read")
    assert marked.status_code == 200 and marked.json()["ref"]["while_held"]["kind"] == "recall"  # kept, marked
    assert hold("mgr_o", action="release", note="").status_code == 422
    assert hold("mgr_o", action="release", note="Lot not affected").json()["hold"] is None
    assert db.inventory.find_one({"id": "inv_grain"})["quantity"] == 6  # holds never change stock


def test_purchasers_vendors_and_approval(client, db, on):
    db.barns.update_one({"id": BARN}, {"$set": {"currency": "CAD"}})
    assert client.post(f"{ROOT}/vendors", headers=h("groom_o"), json={"name": "Feed Co"}).status_code == 403
    vendor = client.post(f"{ROOT}/vendors", headers=h("mgr_o"), json={"name": "Feed Co", "contact": "orders@feed.test"}).json()
    assert vendor["currency"] == "cad"
    assert client.post(f"{ROOT}/vendors", headers=h("mgr_o"), json={"name": "feed  co"}).status_code == 409
    po = client.post(f"{ROOT}/purchase-orders", headers=h("groom_o"), json={
        "request_id": "po-0001", "vendor_id": vendor["id"], "lines": [{"item_id": "inv_grain", "quantity": 5, "unit_price": 12.5}]}).json()
    assert po["status"] == "awaiting_approval" and po["total"] == 62.5 and po["currency"] == "cad"
    act = lambda user, action, version: client.post(f"{ROOT}/purchase-orders/{po['id']}/actions", headers=h(user),
                                                    json={"action": action, "version": version})
    assert act("groom2_o", "approve", 1).status_code == 403
    assert client.put(f"{ROOT}/purchasers", headers=h("groom_o"), json={"user_ids": ["groom2_o"], "version": 0}).status_code == 403
    assert client.put(f"{ROOT}/purchasers", headers=h("mgr_o"), json={"user_ids": ["owner_o"], "version": 0}).status_code == 422
    assert client.put(f"{ROOT}/purchasers", headers=h("mgr_o"), json={"user_ids": ["groom2_o"], "version": 0}).status_code == 200
    assert act("groom2_o", "approve", 1).json()["status"] == "approved"  # a designated purchaser


def test_receiving_adds_only_good_stock_and_opens_discrepancies_the_purchaser_resolves(client, db, on):
    vendor = client.post(f"{ROOT}/vendors", headers=h("mgr_o"), json={"name": "Feed Co"}).json()
    po = client.post(f"{ROOT}/purchase-orders", headers=h("groom_o"), json={
        "request_id": "po-0002", "vendor_id": vendor["id"],
        "lines": [{"item_id": "inv_grain", "quantity": 5}, {"label": "Salt block", "quantity": 2}]}).json()
    for n, action in enumerate(("approve", "order")):
        client.post(f"{ROOT}/purchase-orders/{po['id']}/actions", headers=h("mgr_o"), json={"action": action, "version": n + 1})
    grain, salt = po["lines"][0]["id"], po["lines"][1]["id"]
    got = client.post(f"{ROOT}/purchase-orders/{po['id']}/receive", headers=h("groom_o"), json={
        "request_id": "rcv-0001", "version": 3,
        "lines": [{"line_id": grain, "quantity": 3, "damaged": 1}, {"line_id": salt, "quantity": 3}]}).json()
    assert got["status"] == "receiving" and got["stock_problems"] == []
    assert db.inventory.find_one({"id": "inv_grain"})["quantity"] == 13  # only the 3 in good order
    kinds = sorted((d["label"], d["kind"], d["quantity"]) for d in got["discrepancies"])
    assert kinds == [("Grain", "damaged", 1), ("Salt block", "extra", 1)]
    assert db.notifications.count_documents({"event_type": "purchase_order_discrepancy", "user_id": "mgr_o"}) == 1
    final = client.post(f"{ROOT}/purchase-orders/{po['id']}/receive", headers=h("groom_o"), json={
        "request_id": "rcv-0002", "version": got["version"], "final": True, "lines": [{"line_id": grain, "quantity": 0}]}).json()
    assert final["status"] == "receiving"  # an order never marks itself received
    assert ("Grain", "short", 2) in [(d["label"], d["kind"], d["quantity"]) for d in final["discrepancies"]]
    act = lambda action, version, **x: client.post(f"{ROOT}/purchase-orders/{po['id']}/actions", headers=h("mgr_o"),
                                                   json={"action": action, "version": version, **x})
    assert act("mark_received", final["version"]).json()["detail"]["code"] == "discrepancies_open"
    current = final
    for d in final["discrepancies"]:
        current = client.post(f"{ROOT}/purchase-orders/{po['id']}/discrepancies", headers=h("mgr_o"), json={
            "version": current["version"], "discrepancy_id": d["id"], "resolution": "Credit note requested"}).json()
    assert all(d["state"] == "resolved" for d in current["discrepancies"])
    assert act("mark_received", current["version"]).json()["status"] == "received"


def test_owners_cannot_read_purchasing_or_stock_records(client, db, on):
    for path in ("purchase-orders", "items", "vendors"):
        assert client.get(f"{ROOT}/{path}", headers=h("owner_o")).status_code == 403
    caps = client.get("/api/inventory/capabilities", headers=h("mgr_o")).json()
    assert not {"lots_and_expiry", "purchasing", "receiving", "usage", "forecast"} & set(caps["unavailable"])


def _ordered_po(client, rid, lines):
    vendor = client.post(f"{ROOT}/vendors", headers=h("mgr_o"), json={"name": f"Vendor {rid}"}).json()
    po = client.post(f"{ROOT}/purchase-orders", headers=h("groom_o"), json={"request_id": rid, "vendor_id": vendor["id"], "lines": lines}).json()
    for n, action in enumerate(("approve", "order")):
        po = client.post(f"{ROOT}/purchase-orders/{po['id']}/actions", headers=h("mgr_o"), json={"action": action, "version": n + 1}).json()
    return po


def _deliver(client, po, rid, lines, final=False):
    return client.post(f"{ROOT}/purchase-orders/{po['id']}/receive", headers=h("groom_o"),
                       json={"request_id": rid, "version": po["version"], "final": final, "lines": lines}).json()


def test_extra_and_short_follow_every_delivery_and_a_short_order_cannot_close_unrecorded(client, db, on):
    po = _ordered_po(client, "po-0010", [{"item_id": "inv_grain", "quantity": 10}])
    line = po["lines"][0]["id"]
    po = _deliver(client, po, "rcv-0010", [{"line_id": line, "quantity": 12}])
    assert [(d["kind"], d["quantity"]) for d in po["discrepancies"]] == [("extra", 2)]
    po = _deliver(client, po, "rcv-0011", [{"line_id": line, "quantity": 5}])
    assert [(d["kind"], d["quantity"]) for d in po["discrepancies"]] == [("extra", 2), ("extra", 5)]  # the new 5 too
    short = _ordered_po(client, "po-0011", [{"item_id": "inv_grain", "quantity": 10}])
    sline = short["lines"][0]["id"]
    short = _deliver(client, short, "rcv-0012", [{"line_id": sline, "quantity": 5}])
    refused = client.post(f"{ROOT}/purchase-orders/{short['id']}/actions", headers=h("mgr_o"),
                          json={"action": "mark_received", "version": short["version"]})
    assert refused.json()["detail"]["code"] == "short_not_recorded"  # never closed short without a record
    short = _deliver(client, short, "rcv-0013", [], final=True)  # nothing more is coming, nothing arrived
    assert [(d["kind"], d["quantity"], d["state"]) for d in short["discrepancies"]] == [("short", 5, "open")]
    short = _deliver(client, short, "rcv-0014", [{"line_id": sline, "quantity": 3}], final=True)  # it came after all
    states = [(d["kind"], d["quantity"], d["state"]) for d in short["discrepancies"]]
    assert states == [("short", 5, "resolved"), ("short", 2, "open")]  # superseded, not stale


def test_the_people_offered_are_the_people_the_save_accepts(client, db, on):
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role, "barn_id": "barn_far",
                           "email_verified": True, "account_status": "active", "role_status": "active"}
                          for uid, name, role in (("guest_o", "Guest Groom", "groom"), ("visitor_o", "Visitor", "groom"))])
    db.account_memberships.insert_many([
        {"id": "mg", "user_id": "guest_o", "barn_id": BARN, "account_type": "facility", "membership_status": "active", "role": "groom", "source": "invite"},
        {"id": "mv", "user_id": "visitor_o", "barn_id": BARN, "account_type": "facility", "membership_status": "active", "role": "horse_owner", "source": "invite"}])
    body = client.get(f"{ROOT}/purchasers", headers=h("mgr_o")).json()
    offered = {p["id"]: p["role"] for p in body["people"]}
    assert offered["guest_o"] == "groom" and "visitor_o" not in offered            # staff here by membership, not a boarder
    assert "mgr_o" not in offered                                                  # management purchases anyway
    saved = client.put(f"{ROOT}/purchasers", headers=h("mgr_o"), json={"user_ids": sorted(offered), "version": body["version"]})
    assert saved.status_code == 200, saved.text


def test_only_those_who_designate_are_given_names_and_a_listed_person_who_left_drops_off(client, db, on):
    assert client.put(f"{ROOT}/purchasers", headers=h("mgr_o"), json={"user_ids": ["groom2_o"], "version": 0}).status_code == 200
    staff = client.get(f"{ROOT}/purchasers", headers=h("groom2_o")).json()
    assert staff["people"] == [] and staff["user_ids"] == ["groom2_o"]
    db.users.update_one({"id": "groom2_o"}, {"$set": {"role": "horse_owner"}})
    body = client.get(f"{ROOT}/purchasers", headers=h("mgr_o")).json()
    assert "groom2_o" not in [p["id"] for p in body["people"]] and body["user_ids"] == ["groom2_o"]


def test_a_named_purchaser_gets_the_menu_flag_and_only_an_orders_total(client, db, on):
    me = lambda who: client.get("/api/auth/me", headers=h(who)).json().get("purchase_orders")
    assert me("groom2_o") is False and me("mgr_o") is False                        # management has /inventory
    assert client.put(f"{ROOT}/purchasers", headers=h("mgr_o"), json={"user_ids": ["groom2_o"], "version": 0}).status_code == 200
    assert me("groom2_o") is True and me("groom_o") is False
    vendor = client.post(f"{ROOT}/vendors", headers=h("mgr_o"), json={"name": "Feed Co"}).json()
    made = client.post(f"{ROOT}/purchase-orders", headers=h("groom_o"), json={
        "request_id": "po-view-1", "vendor_id": vendor["id"], "lines": [{"item_id": "inv_grain", "quantity": 2, "unit_price": 10}]}).json()
    assert made["total"] == 20 and "unit_price" not in str(made)                   # even their own, once it's an order
    staff = client.get(f"{ROOT}/purchase-orders", headers=h("groom2_o")).json()[0]
    assert staff["total"] == 20 and "unit_price" not in str(staff)
    assert client.get(f"{ROOT}/purchase-orders", headers=h("mgr_o")).json()[0]["lines"][0]["unit_price"] == 10
    done = client.post(f"{ROOT}/purchase-orders/{made['id']}/actions", headers=h("groom2_o"), json={"action": "approve", "version": made["version"]})
    assert done.status_code == 200 and done.json()["status"] == "approved" and "unit_price" not in str(done.json())


def test_staff_read_stock_without_what_it_costs(client, db, on):
    db.inventory.update_one({"id": "inv_grain"}, {"$set": {"cost_per_unit": 12.5}})
    groom = client.get("/api/inventory", headers=h("groom_o"))
    assert groom.status_code == 200 and "cost_per_unit" not in str(groom.json())
    assert [i for i in groom.json() if i["id"] == "inv_grain"][0]["quantity"] == 10
    manager = client.get("/api/inventory", headers=h("mgr_o")).json()
    assert [i for i in manager if i["id"] == "inv_grain"][0]["cost_per_unit"] == 12.5


def test_with_purchasing_off_nobody_holds_the_menu_flag(client, db):
    db.inventory_purchasers.insert_one({"barn_id": BARN, "user_ids": ["groom2_o"], "version": 1})
    assert client.get("/api/auth/me", headers=h("groom2_o")).json().get("purchase_orders") is False


def test_a_purchaser_is_staff_in_this_barn_and_a_designation_ends_with_that(client, db, on):
    # A groom elsewhere who only boards here is not staff here.
    db.users.insert_one({"id": "visitor_o", "email": "v@example.test", "full_name": "Visitor", "role": "groom", "barn_id": "barn_far",
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": "mv", "user_id": "visitor_o", "barn_id": BARN, "account_type": "facility",
                                       "membership_status": "active", "role": "horse_owner"})
    assert client.put(f"{ROOT}/purchasers", headers=h("mgr_o"), json={"user_ids": ["visitor_o"], "version": 0}).status_code == 422
    assert client.put(f"{ROOT}/purchasers", headers=h("mgr_o"), json={"user_ids": ["groom2_o"], "version": 0}).status_code == 200
    assert client.get(f"{ROOT}/capabilities", headers=h("groom2_o")).json()["can_purchase"] is True
    db.users.update_one({"id": "groom2_o"}, {"$set": {"role": "horse_owner"}})
    assert client.get(f"{ROOT}/capabilities", headers=h("groom2_o")).json()["can_purchase"] is False  # demoted here
    assert client.get(f"{ROOT}/purchasers", headers=h("owner_o")).status_code == 403
