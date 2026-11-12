"""FF-18-R001/R002/R006/R008/R009/R010: facility locations, lifecycle,
assignment checks and versioned stall writes (FACILITY_FEATURES=locations).
Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_loc"
STALLS = "/api/feature-modules/stall-map"


def h(user="mgr_loc", role="barn_manager", **extra):
    return {"Authorization": f"Bearer {create_token(user, role, BARN)}", "Content-Type": "application/json", **extra}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Location Barn", "status": "active"})
    for uid, role in (("mgr_loc", "barn_manager"), ("groom_loc", "groom"), ("own_loc", "horse_owner"), ("bo_loc", "barn_owner")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "locations")


def place(client, name, kind="stall", **body):
    r = client.post("/api/facility-locations", headers=h(), json={"request_id": "req-" + name.replace(" ", "-").lower(),
                                                                   "name": name, "kind": kind, "parent_id": None, "capacity": None, **body})
    assert r.status_code == 200, r.text
    return r.json()


def assign(client, stall, horse, **data):
    return client.post(f"{STALLS}/records", headers=h(), json={"data": {"stall_id": stall, "horse_name": horse, "status": "occupied", **data}})


def version_of(client, record_id):
    return next(r for r in client.get(STALLS, headers=h()).json()["records"] if r["id"] == record_id)["record_version"]


def test_without_the_switch_nothing_is_new(client, db):
    assert client.get("/api/facility-locations/capabilities", headers=h()).json() == {"enabled": False}
    assert client.get("/api/facility-locations", headers=h()).status_code == 404
    assert assign(client, "A1", "Comet").status_code == 200
    assert assign(client, "A2", "Comet").status_code == 200  # unchanged: no checks
    assert "record_version" not in client.get(STALLS, headers=h()).json()["records"][0]


def test_locations_have_stable_ids_a_hierarchy_and_replay(client, db, on):
    wing = place(client, "North Wing", kind="wing")
    stall = place(client, "A1", parent_id=wing["id"], capacity=1)
    assert stall["parent_id"] == wing["id"] and stall["status"] == "active"
    again = client.post("/api/facility-locations", headers=h(), json={"request_id": "req-a1", "name": "A1", "kind": "stall",
                                                                       "parent_id": wing["id"], "capacity": 1})
    assert again.json()["id"] == stall["id"] and db.facility_locations.count_documents({}) == 2
    clash = client.post("/api/facility-locations", headers=h(), json={"request_id": "req-other", "name": " a1 ", "kind": "stall",
                                                                       "parent_id": None, "capacity": None})
    assert clash.status_code == 409
    cycle = client.patch(f"/api/facility-locations/{wing['id']}", headers=h(), json={"version": 1, "parent_id": stall["id"]})
    assert cycle.status_code == 422
    assert client.post("/api/facility-locations", headers=h("own_loc", "horse_owner"),
                       json={"request_id": "req-own", "name": "X", "kind": "stall", "parent_id": None, "capacity": None}).status_code == 403
    assert client.get("/api/facility-locations", headers=h("own_loc", "horse_owner")).status_code == 403


def test_a_status_change_needs_a_reason_and_tells_staff(client, db, on):
    stall = place(client, "B2")
    assert client.patch(f"/api/facility-locations/{stall['id']}", headers=h(), json={"version": 1, "status": "unavailable"}).status_code == 422
    changed = client.patch(f"/api/facility-locations/{stall['id']}", headers=h(),
                           json={"version": 1, "status": "unavailable", "reason": "Broken door latch"})
    assert changed.status_code == 200 and changed.json()["notified"] == 2  # groom and barn owner, not the actor or owner
    notes = list(db.notifications.find({"event_id": stall["id"]}))
    assert {n["user_id"] for n in notes} == {"groom_loc", "bo_loc"} and "Broken door latch" in notes[0]["summary"]
    stale = client.patch(f"/api/facility-locations/{stall['id']}", headers=h(), json={"version": 1, "status": "active", "reason": "Fixed"})
    assert stale.status_code == 409 and stale.json()["detail"]["current"]["version"] == 2


def test_assignments_respect_status_capacity_and_one_place_per_horse(client, db, on):
    closed = place(client, "C1")
    client.patch(f"/api/facility-locations/{closed['id']}", headers=h(), json={"version": 1, "status": "unavailable", "reason": "Repair"})
    assert assign(client, "C1", "Comet").json()["detail"]["code"] == "location_unavailable"
    quarantine = place(client, "Q1")
    client.patch(f"/api/facility-locations/{quarantine['id']}", headers=h(), json={"version": 1, "status": "quarantined", "reason": "Strangles"})
    assert assign(client, "Q1", "Comet").json()["detail"]["code"] == "location_restricted"
    held = assign(client, "Q1", "Comet", location_override_reason="Comet is the isolated horse")
    assert held.status_code == 200 and held.json()["data"]["location_id"] == quarantine["id"]
    assert assign(client, "Spare", "comet").json()["detail"]["code"] == "horse_already_housed"
    paddock = place(client, "Paddock 2", kind="paddock", capacity=1)
    assert assign(client, "Paddock 2", "Duke").status_code == 200
    assert assign(client, "paddock 2", "Echo").json()["detail"]["code"] == "location_full"
    loose = assign(client, "Overflow", "Fable")
    assert loose.status_code == 200 and loose.json()["data"]["location_configured"] is False
    caps = client.get("/api/facility-locations/capabilities", headers=h()).json()
    assert caps["unlinked_stalls"] == ["Overflow"] and "place_ontology" in caps["unavailable"]


def test_an_assignment_is_history_ended_with_a_reason_and_versioned(client, db, on):
    place(client, "D1")
    record = assign(client, "D1", "Comet").json()
    version = version_of(client, record["id"])
    assert client.patch(f"{STALLS}/records/{record['id']}", headers=h(), json={"data": {"notes": "x"}}).status_code == 428
    moved = client.patch(f"{STALLS}/records/{record['id']}", headers=h(**{"If-Match": version}), json={"data": {"stall_id": "D2"}})
    assert moved.status_code == 409 and moved.json()["detail"]["code"] == "assignment_is_history"
    noted = client.patch(f"{STALLS}/records/{record['id']}", headers=h(**{"If-Match": version}), json={"data": {"notes": "Hay net"}})
    assert noted.status_code == 200, noted.text
    version = version_of(client, record["id"])
    assert client.delete(f"{STALLS}/records/{record['id']}", headers=h(**{"If-Match": version})).status_code == 422
    ended = client.delete(f"{STALLS}/records/{record['id']}?reason=Moved%20to%20pasture", headers=h(**{"If-Match": version}))
    assert ended.status_code == 200
    row = db.stall_assignments.find_one({"id": record["id"]})
    assert row["archived_at"] and row["ended_reason"] == "Moved to pasture"
    assert assign(client, "D2", "Comet").status_code == 200  # the horse is free to move now


def test_retiring_needs_the_place_empty_and_a_used_name_is_not_renamed(client, db, on):
    stall = place(client, "E1")
    assign(client, "E1", "Comet")
    assert client.patch(f"/api/facility-locations/{stall['id']}", headers=h(), json={"version": 1, "name": "E-One"}).json()["detail"]["code"] == "location_in_use"
    retired = client.patch(f"/api/facility-locations/{stall['id']}", headers=h(), json={"version": 1, "status": "retired", "reason": "Demolished"})
    assert retired.json()["detail"]["code"] == "location_occupied"


def test_pasture_writes_are_versioned_and_barn_owners_see_the_board(client, db, on):
    made = client.post("/api/feature-modules/pasture-schedule/records", headers=h(), json={"data": {"pasture": "North"}}).json()
    assert client.patch(f"/api/feature-modules/pasture-schedule/records/{made['id']}", headers=h(), json={"data": {"status": "active"}}).status_code == 428
    assert client.get("/api/barn-location-share", headers=h("bo_loc", "barn_owner")).status_code == 200


def test_a_staying_occupant_can_be_edited_after_the_place_is_restricted(client, db, on):
    stall = place(client, "F1")
    record = assign(client, "F1", "Comet").json()
    client.patch(f"/api/facility-locations/{stall['id']}", headers=h(), json={"version": 1, "status": "quarantined", "reason": "Comet is ill"})
    moved = client.patch(f"{STALLS}/records/{record['id']}", headers=h(**{"If-Match": version_of(client, record["id"])}),
                         json={"data": {"row": 2, "notes": "Isolation"}})
    assert moved.status_code == 200, moved.text


def test_leaving_a_place_is_an_end_not_a_status_edit(client, db, on):
    place(client, "G1")
    record = assign(client, "G1", "Comet").json()
    opened = client.patch(f"{STALLS}/records/{record['id']}", headers=h(**{"If-Match": version_of(client, record["id"])}),
                          json={"data": {"status": "open"}})
    assert opened.status_code == 409 and opened.json()["detail"]["code"] == "assignment_end_required"


def test_a_retired_place_is_refused_and_parents_keep_their_children(client, db, on):
    wing = place(client, "West", kind="wing")
    stall = place(client, "H1", parent_id=wing["id"])
    held = client.patch(f"/api/facility-locations/{wing['id']}", headers=h(), json={"version": 1, "status": "retired", "reason": "Closed"})
    assert held.status_code == 409 and held.json()["detail"]["code"] == "location_has_children"
    assert client.patch(f"/api/facility-locations/{stall['id']}", headers=h(), json={"version": 1, "status": "retired", "reason": "Gone"}).status_code == 200
    assert assign(client, "H1", "Comet").json()["detail"]["code"] == "location_unavailable"
    same = client.patch(f"/api/facility-locations/{wing['id']}", headers=h(), json={"version": 1, "name": "West"})
    assert same.status_code == 200 and same.json()["version"] == 1  # nothing changed, nothing bumped


def test_one_place_per_horse_matches_ids_and_names(client, db, on):
    # The ids name real horses of the barn: an id that names none is not kept on the row (FF-18-R003).
    for hid in ("horse_comet", "horse_other_comet"):
        db.horses.insert_one({"id": hid, "barn_id": BARN, "name": "Comet"})
    assert assign(client, "J1", "Comet", horse_id="horse_comet").status_code == 200
    assert assign(client, "J2", "comet").json()["detail"]["code"] == "horse_already_housed"
    assert assign(client, "J3", "Comet", horse_id="horse_other_comet").status_code == 200


def test_stall_rows_are_not_edited_through_the_workspace_editor(client, db, on):
    # Only equipment and arena rows are registered there (core/recovery_workspace.py), so
    # every stall write goes through the checked routes above.
    place(client, "K1")
    record = assign(client, "K1", "Comet").json()
    body = {"request_id": "end-k1-0001", "base_version": "x",
            "context": {"subject_id": "stall-map", "record_id": None, "source_version": "everyday-editor:v1"},
            "data": {"target_id": record["id"], "data": {"end_reason": "Sold"}}}
    assert client.post("/api/editor-commands/workspace_module/archive", headers=h(), json=body).status_code == 422
    assert db.stall_assignments.find_one({"id": record["id"]}).get("archived_at") is None


def test_places_nest_at_most_four_levels(client, db, on):
    # Found by the Facilities stage-1 write smoke on staging (31 Oct): a fifth level was accepted.
    barn = place(client, "Main barn", kind="barn")
    wing = place(client, "North wing", kind="wing", parent_id=barn["id"])
    area = place(client, "Feed area", kind="area", parent_id=wing["id"])
    stall = place(client, "N1", parent_id=area["id"])  # the fourth level is allowed
    assert stall["parent_id"] == area["id"]
    fifth = client.post("/api/facility-locations", headers=h(), json={"request_id": "req-fifth", "name": "Too deep",
                                                                       "kind": "stall", "parent_id": stall["id"], "capacity": None})
    assert fifth.status_code == 422 and "4 levels" in fifth.text
    # A move counts the levels below the place too: a two-level branch under the third level would make five.
    branch = place(client, "Annex", kind="wing")
    place(client, "Annex stall", parent_id=branch["id"])
    too_deep = client.patch(f"/api/facility-locations/{branch['id']}", headers=h(), json={"version": 1, "parent_id": area["id"]})
    assert too_deep.status_code == 422 and "4 levels" in too_deep.text
    fits = client.patch(f"/api/facility-locations/{branch['id']}", headers=h(), json={"version": 1, "parent_id": wing["id"]})
    assert fits.status_code == 200, fits.text  # wing > annex > annex stall under the barn: four levels
