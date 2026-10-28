"""Founder B7 phase 3 (FACILITY_FEATURES=horse_equipment_links,owner_tack): a horse's
equipment row may link to its owner's own tack record; the ledger's rows are not
changed. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_hel"
ROOT = "/api/horse-equipment-links"
USERS = {"groom_hel": "groom", "owner_hel": "horse_owner", "owner2_hel": "horse_owner", "rider_hel": "rider"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Link Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet", "owner_user_id": "owner_hel"})
    db.horse_equipment.insert_one({"id": "eq_saddle", "horse_id": "h_comet", "barn_id": BARN, "category": "saddle", "label": "Jump saddle"})
    db.owner_tack_items.insert_one({"id": "otk_here", "create_request_id": "seed-otk_here", "owner_user_id": "owner_hel", "name": "Close-contact saddle", "category": "saddle",
                                    "condition": "good", "notes": "Private", "kept_at_barn_id": BARN, "version": 1})
    db.owner_tack_items.insert_one({"id": "otk_home", "create_request_id": "seed-otk_home", "owner_user_id": "owner_hel", "name": "Spare saddle", "category": "saddle",
                                    "condition": "fair", "notes": "Private", "kept_at_barn_id": None, "version": 1})
    db.owner_tack_items.insert_one({"id": "otk_other", "create_request_id": "seed-otk_other", "owner_user_id": "owner2_hel", "name": "Not theirs", "category": "saddle",
                                    "kept_at_barn_id": BARN, "version": 1})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "owner_tack,horse_equipment_links")


def link(client, user, item, equipment="eq_saddle"):
    return client.put(f"{ROOT}/h_comet/{equipment}", headers=h(user), json={"owner_tack_item_id": item})


def test_switch_off_hides_links(client, db):
    assert client.get(f"{ROOT}/capabilities", headers=h("groom_hel")).json()["enabled"] is False
    assert client.get(f"{ROOT}/h_comet", headers=h("groom_hel")).status_code == 404


def test_staff_link_an_owners_tack_kept_here_and_see_it_current(client, db, on):
    assert [i["id"] for i in client.get(f"{ROOT}/h_comet/linkable", headers=h("groom_hel")).json()] == ["otk_here"]
    made = link(client, "groom_hel", "otk_here")
    assert made.status_code == 200, made.text
    assert made.json()["item"] == {"name": "Close-contact saddle", "category": "saddle", "condition": "good"}
    assert "Private" not in made.text
    assert link(client, "groom_hel", "otk_home").status_code == 422   # kept with the owner, not here
    assert link(client, "groom_hel", "otk_other").status_code == 422  # not this horse's owner
    assert link(client, "groom_hel", "otk_here", equipment="eq_missing").status_code == 404
    db.owner_tack_items.update_one({"id": "otk_here"}, {"$set": {"condition": "needs_repair"}})
    [row] = client.get(f"{ROOT}/h_comet", headers=h("groom_hel")).json()
    assert row["item"]["condition"] == "needs_repair" and row["available"] is True  # read through, not copied
    assert db.horse_equipment.find_one({"id": "eq_saddle"}).get("owner_tack_item_id") is None  # the ledger row is unchanged


def test_the_owner_links_their_own_tack_and_others_cannot(client, db, on):
    assert {i["id"] for i in client.get(f"{ROOT}/h_comet/linkable", headers=h("owner_hel")).json()} == {"otk_here", "otk_home"}
    assert link(client, "owner_hel", "otk_home").status_code == 200
    assert link(client, "rider_hel", "otk_home").status_code == 403  # not staff, not the horse's owner
    assert link(client, "owner2_hel", "otk_other").status_code == 403


def test_a_link_says_so_when_the_item_is_no_longer_here(client, db, on):
    link(client, "groom_hel", "otk_here")
    db.users.update_one({"id": "owner_hel"}, {"$set": {"barn_id": "barn_elsewhere"}})  # the owner has left the barn
    [row] = client.get(f"{ROOT}/h_comet", headers=h("groom_hel")).json()
    assert row["available"] is False and row["item"] is None  # nothing about it is shown any more


def test_unlinking_removes_only_the_link(client, db, on):
    link(client, "groom_hel", "otk_here")
    gone = client.put(f"{ROOT}/h_comet/eq_saddle", headers=h("groom_hel"), json={"owner_tack_item_id": None})
    assert gone.status_code == 200 and client.get(f"{ROOT}/h_comet", headers=h("groom_hel")).json() == []
    assert db.owner_tack_items.find_one({"id": "otk_here"}) and db.horse_equipment.find_one({"id": "eq_saddle"})


def test_a_removed_custodian_is_told_the_horse_does_not_exist(client, db, on):
    db.horses.update_one({"id": "h_comet"}, {"$set": {"removed_custodian_user_ids": ["groom_hel"]}})
    assert client.get(f"{ROOT}/h_comet", headers=h("groom_hel")).status_code == 404
    assert client.get(f"{ROOT}/h_comet/linkable", headers=h("groom_hel")).status_code == 404
    assert link(client, "groom_hel", "otk_here").status_code == 404
