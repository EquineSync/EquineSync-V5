"""FF-24-R001/R006: archive instead of delete, and counted stock corrections.

Real app and MongoDB. Counts are off unless FACILITY_FEATURES names
``inventory_counts``; archiving is always on.
"""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_inv"
USERS = {"manager_inv": "barn_manager", "groom_inv": "groom"}


def h(user="manager_inv", barn=BARN):
    return {"Authorization": f"Bearer {create_token(user, USERS.get(user, 'barn_manager'), barn)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Inventory Barn", "status": "active"})
    db.barns.insert_one({"id": "barn_other", "name": "Other", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.users.insert_one({"id": "manager_other", "email": "mo@example.test", "full_name": "Other", "role": "barn_manager",
                         "barn_id": "barn_other", "email_verified": True, "account_status": "active", "role_status": "active"})
    db.inventory.insert_many([
        {"id": "inv_hay", "barn_id": BARN, "category": "hay", "name": "Timothy", "unit": "bales", "quantity": 40, "reorder_at": 10},
        {"id": "inv_new", "barn_id": BARN, "category": "bedding", "name": "Shavings", "unit": "bags", "quantity": None},
    ])
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "inventory_counts")


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def count(client, item="inv_hay", rid="count-0001", version=0, quantity=32, user="manager_inv", **extra):
    body = {"request_id": rid, "count_version": version, "quantity": quantity, "reason": "Weekly count",
            "observed_at": "2026-10-25T07:00:00-05:00", **extra}
    return client.post(f"/api/inventory/{item}/count", headers=h(user), json=body)


def test_removing_an_item_archives_it_with_an_audit_row(client, db):
    assert client.delete("/api/inventory/inv_hay", headers=h("groom_inv")).status_code == 403
    assert ok(client.delete("/api/inventory/inv_hay", headers=h()))["archived"] is True
    row = db.inventory.find_one({"id": "inv_hay"})
    assert row["archived_at"] and row["archived_by"] == "manager_inv" and row["quantity"] == 40
    assert [i["id"] for i in ok(client.get("/api/inventory", headers=h()))] == ["inv_new"]
    assert db.audit_log.count_documents({"action": "inventory.archived", "resource_id": "inv_hay"}) == 1
    assert ok(client.delete("/api/inventory/inv_hay", headers=h()))["archived"] is False
    assert db.audit_log.count_documents({"action": "inventory.archived"}) == 1
    # Another barn's manager cannot archive it.
    assert ok(client.delete("/api/inventory/inv_new", headers=h("manager_other", "barn_other")))["archived"] is False
    assert "archived_at" not in db.inventory.find_one({"id": "inv_new"})


def test_counts_are_off_without_the_switch(client, db):
    assert count(client).status_code == 404
    caps = ok(client.get("/api/inventory/capabilities", headers=h()))
    assert caps["counts"] is False and {"lots_and_expiry", "purchasing", "receiving", "usage", "waste"} <= set(caps["unavailable"])


def test_a_count_keeps_the_previous_figure_and_why_it_changed(client, db, on):
    item = ok(count(client))["item"]
    assert item["quantity"] == 32 and item["count_version"] == 1
    assert item["quantity_observed_at"] == "2026-10-25T12:00:00+00:00"
    entry = item["count_history"][0]
    assert entry["previous"] == 40 and entry["quantity"] == 32 and entry["reason"] == "Weekly count" and entry["by_user_id"] == "manager_inv"
    again = ok(count(client))
    assert again["replayed"] is True and len(again["item"]["count_history"]) == 1
    assert count(client, quantity=31).status_code == 409  # same id, different count
    stale = count(client, rid="count-0002", version=0, quantity=30)
    assert stale.status_code == 409 and stale.json()["detail"]["current"]["quantity"] == 32
    item = ok(count(client, rid="count-0003", version=1, quantity=None, reason="Bales mixed with another lot"))["item"]
    assert item["quantity"] is None and item["low_stock"] is None and item["count_history"][-1]["previous"] == 32


def test_counts_refuse_bad_input_and_other_barns(client, db, on):
    assert count(client, quantity=-1).status_code == 422
    assert count(client, quantity="lots").status_code == 422
    assert count(client, reason=" ").status_code == 422
    assert count(client, observed_at="2026-10-25T07:00:00").status_code == 422
    assert count(client, observed_at="2099-01-01T00:00:00+00:00").status_code == 422
    assert count(client, user="groom_inv").status_code == 403
    assert client.post("/api/inventory/inv_hay/count", headers=h("manager_other", "barn_other"),
                       json={"request_id": "count-x001", "count_version": 0, "quantity": 1, "reason": "x",
                             "observed_at": "2026-10-25T07:00:00Z"}).status_code == 404
    client.delete("/api/inventory/inv_new", headers=h())
    assert count(client, item="inv_new").status_code == 404
