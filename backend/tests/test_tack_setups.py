"""FF-25-R001/R003 (FACILITY_FEATURES=tack_setups), QR-084 / TE-R01..R04:
saved horse setups with any number of items, kept by the horse's owner,
trainer or management, shared with riders as names and locations only.
Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_tack"
ROOT = "/api/tack-setups"
USERS = {"mgr_t": "barn_manager", "trainer_t": "trainer", "owner_t": "horse_owner", "owner2_t": "horse_owner",
         "rider_t": "rider", "groom_t": "groom"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Tack Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet", "owner_user_id": "owner_t", "trainer_user_id": "trainer_t",
                          "rider_user_id": "rider_t"})
    db.horses.insert_one({"id": "h_duke", "barn_id": BARN, "name": "Duke", "owner_user_id": "owner2_t"})
    db.equipment_items.insert_one({"id": "eq_saddle", "barn_id": BARN, "data": {"name": "Jump saddle"}})
    db.equipment_items.insert_one({"id": "eq_far", "barn_id": "barn_far", "data": {"name": "Far saddle"}})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "tack_setups")


ITEMS = [{"label": "Jump saddle", "equipment_item_id": "eq_saddle", "storage": "Saddle rack 3", "adjustment_notes": "Girth hole 4"},
         {"label": "Half pad", "storage": None}, {"label": "Rear riser"}, {"label": "Jump boots", "quantity_text": "2"}]


def make(client, user="owner_t", rid="setup-0001", **body):
    return client.post(ROOT, headers=h(user), json={"request_id": rid, "horse_id": "h_comet", "name": "Show jumping",
                                                    "activity": "show jumping", "items": ITEMS, **body})


def test_switch_off_hides_setups(client, db):
    assert client.get(f"{ROOT}/capabilities", headers=h("owner_t")).json() == {"enabled": False, "unavailable": {}}
    assert make(client).status_code == 404


def test_an_owner_keeps_setups_with_as_many_items_as_needed(client, db, on):
    made = make(client)
    assert made.status_code == 200, made.text
    setup = made.json()
    assert [i["label"] for i in setup["items"]] == ["Jump saddle", "Half pad", "Rear riser", "Jump boots"]
    assert setup["items"][1]["storage"] is None  # unknown stays unknown
    assert make(client).json()["id"] == setup["id"]  # a resend creates nothing new
    assert make(client, user="owner2_t", rid="setup-0002").status_code == 403  # not their horse
    assert make(client, user="groom_t", rid="setup-0003").status_code == 403
    assert make(client, rid="setup-0004", items=[{"label": "Far", "equipment_item_id": "eq_far"}]).status_code == 422
    variant = make(client, rid="setup-0005", name="Dressage", activity="dressage", items=[{"label": "Dressage saddle"}])
    assert variant.status_code == 200
    assert {s["name"] for s in client.get(ROOT, params={"horse_id": "h_comet"}, headers=h("owner_t")).json()} == {"Show jumping", "Dressage"}


def test_a_trainers_setups_are_their_own_and_management_sees_all(client, db, on):
    make(client)
    trainer = make(client, user="trainer_t", rid="setup-t001", name="Schooling")
    assert trainer.status_code == 200
    assert [s["name"] for s in client.get(ROOT, params={"horse_id": "h_comet"}, headers=h("trainer_t")).json()] == ["Schooling"]
    assert len(client.get(ROOT, params={"horse_id": "h_comet"}, headers=h("mgr_t")).json()) == 2
    edit = client.patch(f"{ROOT}/{trainer.json()['id']}", headers=h("owner_t"), json={"version": 1, "name": "Mine now"})
    assert edit.status_code == 403


def test_a_rider_sees_only_names_and_where_to_find_them(client, db, on):
    setup = make(client, shared_with=["rider_t"]).json()
    shared = client.get(f"{ROOT}/shared", headers=h("rider_t")).json()
    assert shared == [{"id": setup["id"], "horse_name": "Comet", "name": "Show jumping", "activity": "show jumping",
                       "items": [{"label": i["label"], "quantity_text": i.get("quantity_text"), "storage": i.get("storage"),
                                  "adjustment_notes": i.get("adjustment_notes")} for i in ITEMS]}]
    assert make(client, rid="setup-0009", shared_with=["groom_t"]).status_code == 422  # riders only
    assert client.get(ROOT, params={"horse_id": "h_comet"}, headers=h("rider_t")).status_code == 403


def test_edits_name_the_version_and_archiving_hides_the_setup(client, db, on):
    setup = make(client, shared_with=["rider_t"]).json()
    edited = client.patch(f"{ROOT}/{setup['id']}", headers=h("owner_t"), json={"version": 1, "items": [{"label": "Bridle", "storage": "Hook 7"}]})
    assert edited.status_code == 200 and edited.json()["version"] == 2
    stale = client.patch(f"{ROOT}/{setup['id']}", headers=h("owner_t"), json={"version": 1, "name": "x"})
    assert stale.status_code == 409 and stale.json()["detail"]["current"]["version"] == 2
    assert client.patch(f"{ROOT}/{setup['id']}", headers=h("mgr_t"), json={"version": 2, "archive": True}).status_code == 200
    assert client.get(f"{ROOT}/shared", headers=h("rider_t")).json() == []


def test_sharing_follows_the_horse_and_ends_with_the_makers_authority(client, db, on):
    db.users.insert_one({"id": "rider2_t", "email": "r2@example.test", "full_name": "Other rider", "role": "rider", "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    USERS["rider2_t"] = "rider"
    assert [r["id"] for r in client.get(f"{ROOT}/riders", params={"horse_id": "h_comet"}, headers=h("owner_t")).json()] == ["rider_t"]
    assert make(client, rid="setup-share-2", shared_with=["rider2_t"]).status_code == 422  # not this horse's rider
    assert {r["id"] for r in client.get(f"{ROOT}/riders", params={"horse_id": "h_comet"}, headers=h("mgr_t")).json()} == {"rider_t", "rider2_t"}
    setup = make(client, user="trainer_t", rid="setup-share-1", shared_with=["rider_t"]).json()
    assert len(client.get(f"{ROOT}/shared", headers=h("rider_t")).json()) == 1
    db.horses.update_one({"id": "h_comet"}, {"$unset": {"trainer_user_id": ""}})  # off the trainer's roster
    assert client.get(f"{ROOT}/shared", headers=h("rider_t")).json() == []
    assert client.patch(f"{ROOT}/{setup['id']}", headers=h("trainer_t"), json={"version": 1, "name": "x"}).status_code == 403
    assert client.patch(f"{ROOT}/{setup['id']}", headers=h("trainer_t"), json={"version": 1, "shared_with": []}).status_code == 200


def test_a_manager_cannot_rewrite_someone_elses_setup_and_archived_horses_are_refused(client, db, on):
    setup = make(client).json()
    assert client.patch(f"{ROOT}/{setup['id']}", headers=h("mgr_t"), json={"version": 1, "name": "Mine"}).status_code == 403
    db.horses.insert_one({"id": "h_gone", "barn_id": BARN, "name": "Gone", "owner_user_id": "owner_t", "archived_at": "2026-01-01"})
    assert make(client, rid="setup-gone-1", horse_id="h_gone").status_code == 404
