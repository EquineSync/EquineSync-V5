"""FF-18-R003, the id part (FACILITY_FEATURES=location_ids): the barn location
board matches each stall and turnout row to a horse by id, so an owner sees
their own horses' rows and never a row whose name another horse of the barn
shares, and staff see two horses of the same name apart. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_lid"
STALLS = "/api/feature-modules/stall-map"
PASTURES = "/api/feature-modules/pasture-schedule"
BOARD = "/api/barn-location-share"


def h(user="mgr_lid", role="barn_manager"):
    return {"Authorization": f"Bearer {create_token(user, role, BARN)}", "Content-Type": "application/json"}


def horse(db, hid, name, owner, **extra):
    db.horses.insert_one({"id": hid, "barn_id": BARN, "name": name, "owner_user_id": owner, **extra})


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Id Barn", "status": "active"})
    for uid, role in (("mgr_lid", "barn_manager"), ("own_a", "horse_owner"), ("own_b", "horse_owner"), ("own_c", "horse_owner")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.barn_location_share_settings.insert_one({"id": "share_lid", "barn_id": BARN, "enabled": True, "title": "Board",
                                                "note": "", "share_path": "/barn-locations"})
    horse(db, "star_a", "Star", "own_a")
    horse(db, "comet", "Comet", "own_c")
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "location_ids")


def stall(client, stall_id, name, **data):
    r = client.post(f"{STALLS}/records", headers=h(), json={"data": {"stall_id": stall_id, "horse_name": name, "status": "occupied", **data}})
    assert r.status_code == 200, r.text
    return r.json()


def board(client, user="mgr_lid", role="barn_manager"):
    r = client.get(BOARD, headers=h(user, role))
    assert r.status_code == 200, r.text
    return r.json()


def stalls_seen(client, owner):
    return sorted(row["stall_id"] for row in board(client, owner, "horse_owner")["stalls"])


def test_without_the_switch_an_owner_is_shown_a_same_named_horse_as_before(client, db):
    horse(db, "star_b", "Star", "own_b")
    stall(client, "A1", "Star")
    stall(client, "B1", "Star")
    assert stalls_seen(client, "own_a") == ["A1", "B1"]  # unchanged with the switch off: matched by name
    assert "horse_id" not in db.stall_assignments.find_one({"data.stall_id": "A1"})
    assert "horse_id" not in board(client)["stalls"][0]


def test_an_owner_never_sees_a_row_whose_name_another_horse_shares(client, db, on):
    horse(db, "star_b", "Star", "own_b")
    for sid in ("A1", "B1"):  # rows saved before the switch, without ids
        db.stall_assignments.insert_one({"id": f"row_{sid}", "barn_id": BARN, "data": {"stall_id": sid, "horse_name": "Star", "status": "occupied"}})
    assert stalls_seen(client, "own_a") == [] and stalls_seen(client, "own_b") == []
    staff = board(client)
    assert [(r["stall_id"], r["horse_id"], r.get("name_shared")) for r in staff["stalls"]] == [("A1", None, True), ("B1", None, True)]
    assert [r.get("name_shared") for r in staff["horse_locations"]] == [True]


def test_a_row_saved_while_the_name_was_unique_keeps_its_horse(client, db, on):
    made = stall(client, "A1", "Star", notes="Corner")
    assert db.stall_assignments.find_one({"id": made["id"]})["horse_id"] == "star_a"
    horse(db, "star_b", "Star", "own_b")  # a second Star arrives later
    assert stalls_seen(client, "own_a") == ["A1"] and stalls_seen(client, "own_b") == []
    edited = client.patch(f"{STALLS}/records/{made['id']}", headers=h(), json={"data": {"notes": "Window side"}})
    assert edited.status_code == 200, edited.text
    assert db.stall_assignments.find_one({"id": made["id"]})["horse_id"] == "star_a"  # a notes edit keeps the horse
    row = board(client)["stalls"][0]
    assert row["horse_id"] == "star_a" and "name_shared" not in row


def test_staff_see_two_horses_of_one_name_apart(client, db, on):
    stall(client, "A1", "Star")  # Star A, while the name was unique
    horse(db, "star_b", "Star", "own_b")
    stall(client, "B1", "Star", horse_id="star_b")  # the request names the horse, and it goes by that name
    located = board(client)["horse_locations"]
    assert sorted((r["horse_name"], r["horse_id"], r["stall_id"]) for r in located) == [("Star", "star_a", "A1"), ("Star", "star_b", "B1")]
    assert stalls_seen(client, "own_a") == ["A1"] and stalls_seen(client, "own_b") == ["B1"]


def test_an_id_sent_for_another_horse_is_not_taken(client, db, on):
    made = stall(client, "C1", "Comet", horse_id="star_a")  # Star A does not go by "Comet"
    assert db.stall_assignments.find_one({"id": made["id"]})["horse_id"] == "comet"
    assert stalls_seen(client, "own_a") == [] and stalls_seen(client, "own_c") == ["C1"]


def test_a_barn_name_only_one_horse_has_tells_them_apart_on_turnout_too(client, db, on):
    horse(db, "star_b", "Star", "own_b", barn_name="Starry")
    stall(client, "B1", "Starry")
    made = client.post(f"{PASTURES}/records", headers=h(), json={"data": {
        "pasture": "North", "group_name": "Mares", "horse_names": "Star, Starry, Comet", "status": "active"}})
    assert made.status_code == 200, made.text
    assert stalls_seen(client, "own_b") == ["B1"]
    seen = {o: [p["horse_names"] for p in board(client, o, "horse_owner")["pastures"]] for o in ("own_a", "own_b", "own_c")}
    assert seen == {"own_a": [], "own_b": [["Starry"]], "own_c": [["Comet"]]}
    staff = board(client)["pastures"][0]
    assert staff["horse_names"] == ["Star", "Starry", "Comet"] and staff["horse_ids"] == [None, "star_b", "comet"]


def test_a_merged_duplicate_reads_as_the_horse_it_was_merged_into(client, db, on):
    horse(db, "star_dup", "Star Duplicate", "own_b")
    made = stall(client, "D1", "Star Duplicate")
    assert db.stall_assignments.find_one({"id": made["id"]})["horse_id"] == "star_dup"
    db.horses.update_one({"id": "star_dup"}, {"$set": {"lifecycle_state": "merged", "merged_into_horse_id": "star_a"}})
    assert stalls_seen(client, "own_a") == ["D1"]  # stall rows stay on the duplicate (merge registry STAYS)
    assert stalls_seen(client, "own_b") == []


def test_with_the_switch_off_a_renamed_row_drops_the_id_it_can_no_longer_keep(client, db, monkeypatch, on):
    made = stall(client, "A1", "Star")
    monkeypatch.setenv("FACILITY_FEATURES", "")
    renamed = client.patch(f"{STALLS}/records/{made['id']}", headers=h(), json={"data": {"horse_name": "Comet"}})
    assert renamed.status_code == 200, renamed.text
    assert db.stall_assignments.find_one({"id": made["id"]})["horse_id"] is None
    monkeypatch.setenv("FACILITY_FEATURES", "location_ids")
    assert stalls_seen(client, "own_a") == [] and stalls_seen(client, "own_c") == ["A1"]
