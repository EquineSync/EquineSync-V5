"""Founder B7 phase 1 (FACILITY_FEATURES=owner_tack): a person's own tack list,
kept with them, not with a barn. The barn where an item is kept sees it only while
the owner still belongs there. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_ot"
OTHER = "barn_ot_other"
ROOT = "/api/owner-tack"
USERS = {"owner_ot": ("horse_owner", BARN), "owner2_ot": ("horse_owner", BARN), "groom_ot": ("groom", BARN),
         "mgr_ot": ("barn_manager", BARN), "mgr_other_ot": ("barn_manager", OTHER)}


def h(user):
    role, barn = USERS[user]
    return {"Authorization": f"Bearer {create_token(user, role, barn)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    for barn in (BARN, OTHER):
        db.barns.insert_one({"id": barn, "name": barn, "status": "active"})
    for uid, (role, barn) in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": barn,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "owner_tack")


def add(client, user="owner_ot", rid="tack-0001", **body):
    return client.post(ROOT, headers=h(user), json={"request_id": rid, "name": "Close-contact saddle", "category": "saddle",
                                                    "condition": "good", "notes": "Flocked in May", **body})


def test_switch_off_hides_owner_tack(client, db):
    assert client.get(f"{ROOT}/capabilities", headers=h("owner_ot")).json()["enabled"] is False
    assert client.get(ROOT, headers=h("owner_ot")).status_code == 404
    assert add(client).status_code == 404


def test_an_owner_keeps_their_own_tack_without_the_barn(client, db, on):
    made = add(client, kept_at_barn_id=BARN)
    assert made.status_code == 200, made.text
    item = made.json()
    assert item["name"] == "Close-contact saddle" and item["kept_at_barn_id"] == BARN and item["version"] == 1
    assert add(client, kept_at_barn_id=BARN).json()["id"] == item["id"]  # a resend adds nothing
    assert add(client, name="Different").status_code == 409  # same request id, different item
    assert [r["id"] for r in client.get(ROOT, headers=h("owner_ot")).json()] == [item["id"]]
    assert client.get(ROOT, headers=h("owner2_ot")).json() == []  # nobody else's list shows it
    # Only the owner changes it, on the version they read.
    assert client.patch(f"{ROOT}/{item['id']}", headers=h("owner2_ot"), json={"version": 1, "name": "Mine now"}).status_code == 404
    assert client.patch(f"{ROOT}/{item['id']}", headers=h("mgr_ot"), json={"version": 1, "name": "Barn's now"}).status_code == 404
    stale = client.patch(f"{ROOT}/{item['id']}", headers=h("owner_ot"), json={"version": 5, "condition": "fair"})
    assert stale.status_code == 409
    fixed = client.patch(f"{ROOT}/{item['id']}", headers=h("owner_ot"), json={"version": 1, "condition": "needs_repair"})
    assert fixed.status_code == 200 and fixed.json()["condition"] == "needs_repair" and fixed.json()["version"] == 2
    gone = client.post(f"{ROOT}/{item['id']}/archive", headers=h("owner_ot"), json={"version": 2})
    assert gone.status_code == 200 and client.get(ROOT, headers=h("owner_ot")).json() == []


def test_tack_is_kept_only_at_a_barn_the_owner_belongs_to(client, db, on):
    assert add(client, kept_at_barn_id=OTHER).status_code == 422
    assert add(client, rid="tack-0002", category="spaceship").status_code == 422
    assert add(client, rid="tack-0003", name="  ").status_code == 422


def test_the_barn_sees_client_tack_kept_there_but_never_the_owners_notes(client, db, on):
    add(client, kept_at_barn_id=BARN)
    add(client, user="owner2_ot", rid="tack-0004", name="Spare bridle", category="bridle", kept_at_barn_id=None)
    here = client.get(f"{ROOT}/kept-here", headers=h("groom_ot"))
    assert here.status_code == 200
    rows = here.json()
    assert [r["name"] for r in rows] == ["Close-contact saddle"] and rows[0]["owner_name"] == "owner_ot"
    assert "notes" not in rows[0]  # the owner's notes stay the owner's
    assert client.get(f"{ROOT}/kept-here", headers=h("owner2_ot")).status_code == 403  # staff only
    assert client.get(f"{ROOT}/kept-here", headers=h("mgr_other_ot")).json() == []  # another barn sees nothing


def test_after_a_move_the_old_barn_never_reads_the_owners_tack(client, db, on):
    item = add(client, kept_at_barn_id=BARN).json()
    assert len(client.get(f"{ROOT}/kept-here", headers=h("mgr_ot")).json()) == 1
    # The owner leaves for another barn; the item still says it is kept at the old one.
    db.users.update_one({"id": "owner_ot"}, {"$set": {"barn_id": OTHER}})
    assert db.owner_tack_items.find_one({"id": item["id"]})["kept_at_barn_id"] == BARN
    assert client.get(f"{ROOT}/kept-here", headers=h("mgr_ot")).json() == []  # the old barn sees nothing
    assert client.get(f"{ROOT}/kept-here", headers=h("groom_ot")).json() == []
    # The record went with them: still theirs, and the new barn sees it once it is kept there.
    USERS["owner_ot"] = ("horse_owner", OTHER)
    try:
        mine = client.get(ROOT, headers=h("owner_ot")).json()
        assert [r["id"] for r in mine] == [item["id"]]
        moved = client.patch(f"{ROOT}/{item['id']}", headers=h("owner_ot"), json={"version": 1, "kept_at_barn_id": OTHER})
        assert moved.status_code == 200, moved.text
        assert [r["id"] for r in client.get(f"{ROOT}/kept-here", headers=h("mgr_other_ot")).json()] == [item["id"]]
    finally:
        USERS["owner_ot"] = ("horse_owner", BARN)


def test_a_private_workspace_is_not_where_tack_is_kept(client, db, on):
    from core.barn_joining import private_workspace_id
    private = private_workspace_id({"id": "owner_ot"})
    refused = add(client, rid="tack-0009", kept_at_barn_id=private)
    assert refused.status_code == 422 and "private workspace" in refused.text
