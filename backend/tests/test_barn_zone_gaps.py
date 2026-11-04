"""A zone nobody chose is never written, and a barn with none is told before it matters.

Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_zg"
ROLES = {"manager_zg": "barn_manager", "trainer_zg": "trainer"}


def h(user="manager_zg", barn=BARN, role=None):
    return {"Authorization": f"Bearer {create_token(user, role or ROLES[user], barn)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def db(isolated_app_database):
    d = isolated_app_database
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN, "email_verified": True,
                            "account_status": "active", "role_status": "active", "minor_status": "adult"})
    return d


def barn(db, **fields):
    db.barns.insert_one({"id": BARN, "name": "Zones", "status": "active", "profile_in_barns": True, **fields})


def stored(db):
    return db.barns.find_one({"id": BARN}).get("timezone")


@pytest.mark.parametrize("zone, seen", [(None, False), ("", False), ("America/Denver", True)])
def test_barn_says_whether_a_zone_was_ever_saved(client, db, zone, seen):
    barn(db, **({} if zone is None else {"timezone": zone}))
    assert ok(client.get("/api/barn", headers=h()))["timezone_stored"] is seen


@pytest.mark.parametrize("sent", [{}, {"timezone": ""}, {"timezone": None}])
def test_put_barn_never_writes_a_zone_nobody_sent(client, db, sent):
    barn(db)
    ok(client.put("/api/barn", headers=h(), json={"name": "Renamed", **sent}))
    assert stored(db) is None


@pytest.mark.parametrize("sent", [{}, {"timezone": ""}, {"timezone": None}])
def test_put_barn_never_overwrites_a_stored_zone(client, db, sent):
    barn(db, timezone="America/Denver")
    ok(client.put("/api/barn", headers=h(), json={"name": "Renamed", **sent}))
    assert stored(db) == "America/Denver"


def test_put_barn_writes_a_zone_someone_sent_and_refuses_a_bad_one(client, db):
    barn(db, timezone="America/Denver")
    ok(client.put("/api/barn", headers=h(), json={"name": "Renamed", "timezone": "America/Chicago"}))
    assert stored(db) == "America/Chicago"
    assert client.put("/api/barn", headers=h(), json={"name": "Renamed", "timezone": "Not/AZone"}).status_code == 422


def test_put_barn_carries_a_legacy_zone_across_the_move(client, db):
    db.barns.insert_one({"id": BARN, "name": "Zones", "status": "active"})
    db.barn.insert_one({"id": BARN, "timezone": "America/Chicago"})
    ok(client.put("/api/barn", headers=h(), json={"name": "Renamed"}))
    assert stored(db) == "America/Chicago" and db.barns.find_one({"id": BARN})["profile_in_barns"] is True


def test_a_provisioned_barn_stores_no_zone(client, db):
    db.users.insert_one({"id": "founder_zg", "email": "founder_zg@example.test", "full_name": "Founder", "role": "admin", "barn_id": "primary",
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    made = client.post("/api/barns", headers=h("founder_zg", "primary", "admin"), json={
        "name": "Provisioned", "admin_email": "provisioned_zg@example.com", "admin_full_name": "Admin", "admin_password": "synthetic-test-only"})
    assert made.status_code in (200, 201), made.text
    row = db.barns.find_one({"name": "Provisioned"})
    assert row and "timezone" not in row


@pytest.mark.parametrize("zone, missing", [(None, True), ("America/Denver", False)])
def test_the_invoice_review_says_when_the_barn_has_no_zone(client, db, zone, missing):
    barn(db, **({} if zone is None else {"timezone": zone}))
    assert ok(client.get("/api/billing/aging-basis", headers=h()))["zone_missing"] is missing


def test_a_trainer_is_not_told_to_set_the_barns_zone(client, db):
    barn(db)
    basis = ok(client.get("/api/billing/aging-basis", headers=h("trainer_zg")))
    assert basis["status"] == "unavailable" and basis["zone_missing"] is False


@pytest.mark.parametrize("zone, missing", [(None, True), ("America/Denver", False)])
def test_the_recurring_screen_says_when_the_barn_has_no_zone(client, db, zone, missing):
    barn(db, **({} if zone is None else {"timezone": zone}))
    assert ok(client.get("/api/billing/settings", headers=h()))["zone_missing"] is missing
    assert ok(client.put("/api/billing/settings", headers=h(), json={"auto_generate_monthly": True}))["zone_missing"] is missing
