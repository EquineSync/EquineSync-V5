"""C72 (lead, 3 Nov; founder 11:33Z "Turnout is the barn or trainer's decision"): with
FACILITY_FEATURES=turnout_plans,trainer_authority, a new horse's stall and turnout group are set by barn management or
by a trainer where no one else manages the barn, never by the owner side. Turnout time may be set by whoever adds the
horse. With the switches off nothing changes. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_nhl"
USERS = {"owner_o": "horse_owner", "owner_q": "horse_owner", "mgr_m": "barn_manager", "trainer_t": "trainer"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "New Horse Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(),
                             "role": role, "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans,trainer_authority")


def add(client, user, **fields):
    body = {"name": "Pip", **({"owner_id": "owner_o"} if USERS[user] != "horse_owner" else {}), **fields}
    return client.post("/api/horses", headers=h(user), json=body)


def caps(client, user):
    return client.get("/api/trainer-authority/capabilities", headers=h(user)).json()


def test_with_the_switches_off_an_owner_still_sets_location(client, db):
    out = add(client, "owner_o", stall="B4", turnout_group="Geldings")
    assert out.status_code == 200 and out.json()["stall"] == "B4"
    assert caps(client, "owner_o")["sets_location"] is True


def test_an_owner_adds_a_horse_without_location_but_may_set_its_turnout_time(client, db, on):
    refused = add(client, "owner_o", stall="B4")
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "turnout_location_is_the_barns"
    assert refused.json()["detail"]["fields"] == ["stall"]
    assert db.horses.count_documents({}) == 0
    out = add(client, "owner_q", turnout_schedule="night", stall="", turnout_group=None)
    assert out.status_code == 200 and out.json()["turnout_schedule"] == "night"
    assert caps(client, "owner_o")["sets_location"] is False


def test_barn_management_sets_a_new_horses_location(client, db, on):
    out = add(client, "mgr_m", stall="B4", turnout_group="Geldings")
    assert out.status_code == 200 and (out.json()["stall"], out.json()["turnout_group"]) == ("B4", "Geldings")
    assert caps(client, "mgr_m")["sets_location"] is True


def test_a_trainer_sets_location_only_where_no_one_else_manages_the_barn(client, db, on):
    assert add(client, "trainer_t", turnout_group="Geldings").json()["detail"]["code"] == "turnout_location_is_the_barns"
    assert caps(client, "trainer_t")["sets_location"] is False
    db.users.delete_one({"id": "mgr_m"})
    assert add(client, "trainer_t", turnout_group="Geldings").status_code == 200
    assert caps(client, "trainer_t")["sets_location"] is True
