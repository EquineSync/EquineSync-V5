"""FF-18-R003, the id part: the barn location board matches each stall and
turnout row to a horse by id, so an owner sees their own horses' rows and never
a row that can't be tied to one horse (a shared or unknown name with no stored
id), and staff see such a row marked. Always on. Behind
FACILITY_FEATURES=location_ids, staff also see two horses of the same name apart
and rows carry their horse ids. Real app and MongoDB."""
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


def test_without_the_switch_an_owner_never_sees_a_same_named_horse(client, db):
    stall(client, "A1", "Star")  # stamped Star A while the name was unique
    horse(db, "star_b", "Star", "own_b")
    stall(client, "B1", "Star")  # two horses go by "Star" now: tied to neither
    db.stall_assignments.insert_one({"id": "row_old", "barn_id": BARN, "data": {"stall_id": "C1", "horse_name": "Star", "status": "occupied"}})
    stall(client, "D1", "Comet")
    assert stalls_seen(client, "own_a") == ["A1"]  # before: A1, B1 and C1, matched by name
    assert stalls_seen(client, "own_b") == []  # before: all three; B1 and C1 may be Star B's, but nothing says so
    assert stalls_seen(client, "own_c") == ["D1"]
    assert db.stall_assignments.find_one({"data.stall_id": "A1"})["horse_id"] == "star_a"
    assert db.stall_assignments.find_one({"data.stall_id": "B1"})["horse_id"] is None
    client.post(f"{PASTURES}/records", headers=h(), json={"data": {"pasture": "North", "horse_names": "Star, Comet", "status": "active"}})
    seen = {o: [p["horse_names"] for p in board(client, o, "horse_owner")["pastures"]] for o in ("own_a", "own_b", "own_c")}
    assert seen == {"own_a": [], "own_b": [], "own_c": [["Comet"]]}


def test_without_the_switch_staff_see_unlinked_rows_marked_and_the_board_as_before(client, db):
    stall(client, "A1", "Star")
    horse(db, "star_b", "Star", "own_b")
    stall(client, "B1", "Star")
    client.post(f"{PASTURES}/records", headers=h(), json={"data": {"pasture": "North", "horse_names": "Star", "status": "active"}})
    staff = board(client)
    by_stall = {r["stall_id"]: r for r in staff["stalls"]}
    assert "name_shared" not in by_stall["A1"] and by_stall["B1"]["name_shared"] is True  # A1 is Star A's, by its stored id
    assert all("horse_id" not in r for r in staff["stalls"]) and "horse_ids" not in staff["pastures"][0]
    assert [r["horse_name"] for r in staff["horse_locations"]] == ["Star"]  # same-named horses apart: behind the switch
    assert all("horse_id" not in r for r in staff["horse_locations"])
    db.pasture_schedules.delete_many({})  # stalls only: the entry is whichever stall row came last
    assert board(client)["horse_locations"][0]["name_shared"] is True  # the unlinked B1 came last
    db.stall_assignments.update_one({"data.stall_id": "B1"}, {"$set": {"data.stall_id": "A0"}})  # now it sorts first
    staff = board(client)
    assert staff["horse_locations"][0]["stall_id"] == "A1" and staff["horse_locations"][0]["name_shared"] is True
    assert {r["stall_id"]: r.get("name_shared") for r in staff["stalls"]} == {"A0": True, "A1": None}


def test_an_owner_never_sees_an_unlinked_row_whose_name_another_horse_shares(client, db, on):
    horse(db, "star_b", "Star", "own_b")
    for sid in ("A1", "B1"):  # rows saved before the switch, without ids
        db.stall_assignments.insert_one({"id": f"row_{sid}", "barn_id": BARN, "data": {"stall_id": sid, "horse_name": "Star", "status": "occupied"}})
    assert stalls_seen(client, "own_a") == [] and stalls_seen(client, "own_b") == []
    staff = board(client)
    assert [(r["stall_id"], r["horse_id"], r.get("name_shared")) for r in staff["stalls"]] == [("A1", None, True), ("B1", None, True)]
    assert [r.get("name_shared") for r in staff["horse_locations"]] == [True]
    horse(db, "solo", "Solo", "own_a")
    stall(client, "S1", "Solo")
    owner_rows = board(client, "own_a", "horse_owner")["stalls"]
    assert [r["stall_id"] for r in owner_rows] == ["S1"] and "name_shared" not in owner_rows[0]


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
    saved = db.stall_assignments.find_one({"id": made["id"]})
    assert saved["horse_id"] == "comet" and "horse_id" not in saved["data"]  # the sent id is not kept to be read later
    assert stalls_seen(client, "own_a") == [] and stalls_seen(client, "own_c") == ["C1"]


def test_on_turnout_a_shared_name_is_shown_to_no_owner_and_a_barn_name_is_matched(client, db, on):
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
    horse(db, "star_dup2", "Star Copy", "own_b")
    stall(client, "D2", "Star Copy")
    db.horses.update_one({"id": "star_dup"}, {"$set": {"lifecycle_state": "merged", "merged_into_horse_id": "star_a"}})
    db.horses.update_one({"id": "star_dup2"}, {"$set": {"lifecycle_state": "merged", "merged_into_horse_id": "star_dup"}})
    assert stalls_seen(client, "own_a") == ["D1", "D2"]  # stall rows stay on the duplicate (merge registry STAYS), two hops too
    assert stalls_seen(client, "own_b") == []
    db.horses.update_one({"id": "star_a"}, {"$set": {"archived_at": "2026-11-01T00:00:00Z"}})
    assert stalls_seen(client, "own_a") == []  # a merge target since archived is no one's current horse


def test_without_the_switch_a_renamed_row_is_matched_again(client, db):
    made = stall(client, "A1", "Star")
    renamed = client.patch(f"{STALLS}/records/{made['id']}", headers=h(), json={"data": {"horse_name": "Comet"}})
    assert renamed.status_code == 200, renamed.text
    assert db.stall_assignments.find_one({"id": made["id"]})["horse_id"] == "comet"
    assert stalls_seen(client, "own_a") == [] and stalls_seen(client, "own_c") == ["A1"]


def test_an_edit_that_names_the_horse_by_id_relinks_the_row(client, db, on):
    made = stall(client, "A1", "Star")  # Star A, while the name was unique
    horse(db, "star_b", "Star", "own_b")
    relinked = client.patch(f"{STALLS}/records/{made['id']}", headers=h(), json={"data": {"horse_id": "star_b"}})
    assert relinked.status_code == 200, relinked.text
    assert db.stall_assignments.find_one({"id": made["id"]})["horse_id"] == "star_b"
    assert stalls_seen(client, "own_a") == [] and stalls_seen(client, "own_b") == ["A1"]
    wrong = client.patch(f"{STALLS}/records/{made['id']}", headers=h(), json={"data": {"horse_id": "comet"}})  # Comet isn't "Star"
    saved = db.stall_assignments.find_one({"id": made["id"]})
    assert wrong.status_code == 200 and saved["horse_id"] == "star_b" and saved["data"]["horse_id"] == "star_b"  # ignored: the row's own id stays
    assert stalls_seen(client, "own_b") == ["A1"] and stalls_seen(client, "own_c") == []
    db.stall_assignments.update_one({"id": made["id"]}, {"$unset": {"horse_id": ""}})  # as if saved before the switch
    db.horses.update_one({"id": "comet"}, {"$set": {"name": "Star"}})  # Comet later goes by "Star" too
    assert stalls_seen(client, "own_c") == []  # the id once sent for it is gone, so the row doesn't drift to Comet


def test_with_the_switch_on_a_rename_matches_the_row_again(client, db, on):
    made = stall(client, "A1", "Star")
    renamed = client.patch(f"{STALLS}/records/{made['id']}", headers=h(), json={"data": {"horse_name": "Comet"}})
    assert renamed.status_code == 200, renamed.text
    assert db.stall_assignments.find_one({"id": made["id"]})["horse_id"] == "comet"
    assert stalls_seen(client, "own_a") == [] and stalls_seen(client, "own_c") == ["A1"]


def test_turnout_ids_stored_while_a_name_was_unique_are_kept(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "location_ids,turnout_plans")
    made = client.post(f"{PASTURES}/records", headers=h(), json={"data": {"pasture": "North", "horse_names": "Star, Comet", "status": "active"}})
    assert made.status_code == 200, made.text
    assert db.pasture_schedules.find_one({"id": made.json()["id"]})["horse_ids"] == ["star_a", "comet"]
    horse(db, "star_b", "Star", "own_b")  # a second Star arrives
    seen = {o: [p["horse_names"] for p in board(client, o, "horse_owner")["pastures"]] for o in ("own_a", "own_b", "own_c")}
    assert seen == {"own_a": [["Star"]], "own_b": [], "own_c": [["Comet"]]}
    db.pasture_schedules.update_one({"id": made.json()["id"]}, {"$set": {"horse_ids": ["star_a"]}})  # no longer one per name
    seen = {o: [p["horse_names"] for p in board(client, o, "horse_owner")["pastures"]] for o in ("own_a", "own_c")}
    assert seen == {"own_a": [], "own_c": [["Comet"]]}  # matched by name again: the shared "Star" goes to no one


def test_with_facility_locations_on_another_horse_in_an_occupied_stall_is_refused_and_a_wrong_id_is_dropped(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "locations,location_ids")  # the R006 fence path
    made = stall(client, "A1", "Star")
    assert db.stall_assignments.find_one({"id": made["id"]})["horse_id"] == "star_a"
    horse(db, "star_b", "Star", "own_b")

    def patch(data):
        rows = client.get(STALLS, headers=h()).json()["records"]
        version = next(r for r in rows if r["id"] == made["id"])["record_version"]
        return client.patch(f"{STALLS}/records/{made['id']}", headers={**h(), "If-Match": version}, json={"data": data})

    same = patch({"horse_id": "star_a"})  # the row's own horse, named by id: not a different horse
    assert same.status_code == 200, same.text
    assert db.stall_assignments.find_one({"id": made["id"]})["horse_id"] == "star_a"
    moved = patch({"horse_id": "star_b"})  # another horse in an occupied stall: end this one and start a new one (R006)
    assert moved.status_code == 409 and moved.json()["detail"]["code"] == "assignment_is_history"
    wrong = patch({"horse_id": "comet", "notes": "Window"})  # Comet isn't "Star": the id is dropped, the edit kept
    assert wrong.status_code == 200, wrong.text
    saved = db.stall_assignments.find_one({"id": made["id"]})
    assert saved["data"]["notes"] == "Window" and saved["data"]["horse_id"] == "star_a" and saved["horse_id"] == "star_a"  # comet not kept
    assert stalls_seen(client, "own_a") == ["A1"] and stalls_seen(client, "own_b") == []


def test_with_facility_locations_on_two_horses_of_one_name_are_housed_and_keep_their_ids(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "locations,location_ids")
    stall(client, "A1", "Star")  # Star A, stamped while the name was unique; its data carries no id
    horse(db, "star_b", "Star", "own_b")
    second = stall(client, "B1", "Star", horse_id="star_b")  # not "already housed": A1 is Star A, by its stored id
    assert db.stall_assignments.find_one({"id": second["id"]})["horse_id"] == "star_b"
    rows = client.get(STALLS, headers=h()).json()["records"]
    version = next(r for r in rows if r["id"] == second["id"])["record_version"]
    edited = client.patch(f"{STALLS}/records/{second['id']}", headers={**h(), "If-Match": version},
                          json={"data": {"horse_id": "comet", "notes": "Window"}})  # a wrong id: ignored, the edit kept
    assert edited.status_code == 200, edited.text
    saved = db.stall_assignments.find_one({"id": second["id"]})
    assert saved["data"]["horse_id"] == "star_b" and saved["horse_id"] == "star_b" and saved["data"]["notes"] == "Window"
    assert stalls_seen(client, "own_a") == ["A1"] and stalls_seen(client, "own_b") == ["B1"]


def test_with_the_switch_off_the_one_place_check_reads_names_as_before(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "locations")
    stall(client, "A1", "Star")  # stamped Star A; its data carries no id
    horse(db, "star_b", "Star", "own_b")
    r = client.post(f"{STALLS}/records", headers=h(), json={"data": {"stall_id": "B1", "horse_name": "Star", "horse_id": "star_b", "status": "occupied"}})
    # By name, as on main: the stored id on A1 is read by the fence only with location_ids (then this is allowed).
    assert r.status_code == 409 and r.json()["detail"]["code"] == "horse_already_housed"


def test_a_stamped_stall_row_does_not_open_the_stall_module_to_its_owner(client, db):
    # The board is the owner's way to see a stall; the module list (with staff notes) stays as it was.
    stall(client, "A1", "Star", notes="Kicks the door")
    assert db.stall_assignments.find_one({"data.stall_id": "A1"})["horse_id"] == "star_a"
    assert client.get(STALLS, headers=h("own_a", "horse_owner")).status_code == 403
