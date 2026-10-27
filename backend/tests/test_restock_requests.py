"""FF-24-R008 (FACILITY_FEATURES=restock_requests), QR-059: staff or a
configured threshold raise a need; the purchaser approves, combines,
assigns and tracks Requested -> Approved -> Ordered -> Received; nothing
places an order or changes stock. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_rst"
ROOT = "/api/restock-requests"


def h(user="groom_rst", role="groom"):
    return {"Authorization": f"Bearer {create_token(user, role, BARN)}", "Content-Type": "application/json"}


M = ("mgr_rst", "barn_manager")


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Restock Barn", "status": "active"})
    for uid, role in (("mgr_rst", "barn_manager"), ("groom_rst", "groom"), ("own_rst", "horse_owner")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.inventory.insert_many([
        {"id": "inv_low", "barn_id": BARN, "name": "Shavings", "quantity": 4, "reorder_at": 5},
        {"id": "inv_unknown", "barn_id": BARN, "name": "Fly spray", "quantity": None, "reorder_at": 2},
        {"id": "inv_none", "barn_id": BARN, "name": "Hay", "quantity": 1, "reorder_at": 0},
        {"id": "inv_ok", "barn_id": BARN, "name": "Grain", "quantity": 9, "reorder_at": 3},
    ])
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "restock_requests")


def raise_(client, rid="rst-req-0001", user=("groom_rst", "groom"), **body):
    return client.post(ROOT, headers=h(*user), json={"request_id": rid, "kind": "equipment", "item_label": "Broom", **body})


def act(client, row, action, **extra):
    return client.post(f"{ROOT}/{row['id']}/actions", headers=h(*M), json={"action": action, "version": row["version"], **extra})


def test_switch_off_hides_everything_but_capabilities(client, db):
    assert client.get(f"{ROOT}/capabilities", headers=h()).json()["enabled"] is False
    assert raise_(client).status_code == 404


def test_staff_raise_a_manual_request_once_per_request_id(client, db, on):
    made = raise_(client)
    assert made.status_code == 200 and made.json()["status"] == "requested" and made.json()["source"] == "manual"
    assert raise_(client).json()["id"] == made.json()["id"] and db.restock_requests.count_documents({}) == 1
    assert raise_(client, item_label="Rake").status_code == 409
    assert raise_(client, rid="rst-own-0001", user=("own_rst", "horse_owner")).status_code == 403
    linked = raise_(client, rid="rst-req-0002", kind="supply", item_label=None, inventory_item_id="inv_ok")
    assert linked.json()["item_label"] == "Grain"


def test_thresholds_raise_only_from_confirmed_counts_and_only_once(client, db, on):
    first = client.post(f"{ROOT}/from-thresholds", headers=h()).json()
    assert len(first["raised"]) == 1 and first["skipped_unknown_quantity"] == 1
    row = db.restock_requests.find_one({"source": "threshold"})
    assert row["inventory_item_id"] == "inv_low"
    assert client.post(f"{ROOT}/from-thresholds", headers=h()).json()["raised"] == []


def test_the_purchaser_moves_requests_through_their_states_and_stock_is_untouched(client, db, on):
    row = raise_(client).json()
    assert client.post(f"{ROOT}/{row['id']}/actions", headers=h(), json={"action": "approve", "version": 1}).status_code == 403
    assert act(client, row, "order").status_code == 409
    row = act(client, row, "approve").json()
    row = act(client, row, "assign", assignee_id="groom_rst").json()
    assert row["assignee"]["user_id"] == "groom_rst"
    assert act(client, row, "assign", assignee_id="own_rst").status_code == 422
    row = act(client, row, "order").json()
    row = act(client, row, "receive").json()
    assert row["status"] == "received" and [h_["action"] for h_ in row["history"]] == ["requested", "approve", "assign", "order", "receive"]
    assert db.inventory.find_one({"id": "inv_ok"})["quantity"] == 9
    stale = client.post(f"{ROOT}/{row['id']}/actions", headers=h(*M), json={"action": "receive", "version": 1})
    assert stale.status_code == 409 and stale.json()["detail"]["current"]["status"] == "received"


def test_duplicates_combine_and_a_decline_needs_a_reason(client, db, on):
    a = raise_(client).json()
    b = raise_(client, rid="rst-req-0003").json()
    combined = act(client, b, "combine", into_id=a["id"]).json()
    assert combined["status"] == "combined" and combined["combined_into"] == a["id"]
    assert act(client, a, "decline").status_code == 422
    assert act(client, a, "decline", reason="We have spares").json()["status"] == "declined"
    client.post(f"{ROOT}/from-thresholds", headers=h())
    low = db.restock_requests.find_one({"source": "threshold"}, {"_id": 0})
    act(client, low, "decline", reason="Order placed elsewhere")
    assert len(client.post(f"{ROOT}/from-thresholds", headers=h()).json()["raised"]) == 1  # a closed request frees the item
