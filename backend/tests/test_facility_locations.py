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


def placement_request(horse, where, key, start=8, end=10, revision=0):
    return {"horse_id": horse, "location_id": where["id"], "revision": revision,
            "request_id": key, "start": f"2090-01-01T{start:02}:00:00Z",
            "end": f"2090-01-01T{end:02}:00:00Z"}


def setup_horses(db, *horses):
    db.horses.insert_many([{"id": horse, "name": horse, "barn_id": BARN,
                            "owner_user_id": "own_loc"} for horse in horses])


def test_concurrent_dated_admissions_replacement_and_peak_load(client, db, on):
    from concurrent.futures import ThreadPoolExecutor

    setup_horses(db, "Ada", "Bea", "Cy", "Dee")
    one, two = place(client, "One", capacity=1), place(client, "Two", capacity=2)
    root = "/api/facility-locations/placements"

    def save(body):
        return client.post(root, headers=h(), json=body)

    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(save, [placement_request(k, one, k) for k in ("Ada", "Bea")]))
    assert sorted(r.status_code for r in responses) == [200, 409]
    winner = next(r.json() for r in responses if r.status_code == 200)
    horse = winner["horse_id"]
    assert save(placement_request(horse, two, "elsewhere")).json()["detail"]["code"] == "horse_already_housed"
    assert save(placement_request("Cy", one, "adjacent", 10, 12)).status_code == 200
    url = root + "/" + winner["placement_id"]
    assert client.put(url, headers=h(), json=placement_request(horse, one, "extend", 8, 11, 1)).status_code == 409
    assert db.facility_placements.find_one({"_id": winner["placement_id"]})["revision"] == 1
    assert client.put(url, headers=h(), json=placement_request(horse, two, "replace", 8, 10, 1)).status_code == 200
    assert save(placement_request("Cy", two, "neighbor", 7, 8)).status_code == 200
    assert save(placement_request("Dee", two, "span", 7, 10)).status_code == 200


def test_concurrent_one_horse_two_locations_and_pending_capacity(client, db, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("FACILITY_FEATURES", "locations,turnout_plans,trainer_authority")
    setup_horses(db, "Ada", "Bea")
    first, second = place(client, "One", capacity=1), place(client, "Two", capacity=1)
    root = "/api/facility-locations/placements"
    authority = "/api/trainer-authority/horses/Bea/facility-care"
    assert client.put(authority, headers=h("own_loc", "horse_owner"),
                      json={"version": 0, "granted": False}).status_code == 200
    def save(body):
        return client.post(root, headers=h(), json=body)

    pending = save(placement_request("Bea", first, "pending")).json()
    assert pending["state"] == "pending"
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(save, [placement_request("Ada", where, where["id"])
                                       for where in (first, second)]))
    assert sorted(r.status_code for r in results) == [200, 409]
    where = next(r.json()["location_id"] for r in results if r.status_code == 200)
    assert client.put(authority, headers=h("own_loc", "horse_owner"),
                      json={"version": 1, "granted": True}).status_code == 200
    approval = client.put(root + "/" + pending["placement_id"], headers=h(),
                          json=placement_request("Bea", {"id": where}, "approve", revision=1))
    assert approval.status_code == 409
    assert db.facility_placements.find_one({"_id": pending["placement_id"]})["state"] == "pending"


def test_undated_and_dated_admissions_in_both_orders(client, db, on):
    setup_horses(db, "Ada", "Bea", "Cy")
    one, two = place(client, "One", capacity=1), place(client, "Two", capacity=1)
    root = "/api/facility-locations/placements"

    def save(horse, where, key):
        return client.post(root, headers=h(), json=placement_request(horse, where, key))

    assert assign(client, "One", "Ada").status_code == 200
    assert save("Bea", one, "full").json()["detail"]["code"] == "location_full"
    assert save("Ada", two, "elsewhere").json()["detail"]["code"] == "horse_already_housed"
    assert save("Cy", two, "book").status_code == 200
    assert assign(client, "Two", "Bea").json()["detail"]["code"] == "location_full"
    assert assign(client, "Spare", "Cy").json()["detail"]["code"] == "horse_already_housed"


@pytest.mark.parametrize("withdraw_first,withdraw_horse", [(True, "Ada"), (True, "Bea"), (False, "Ada"), (False, "Bea")])
@pytest.mark.parametrize("explicit", [False, True])
def test_replacement_and_authority_withdrawal_commit_order(client, db, monkeypatch, withdraw_first, withdraw_horse, explicit):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from core import turnout_approvals as ta

    monkeypatch.setenv("FACILITY_FEATURES", "locations,turnout_plans,trainer_authority")
    setup_horses(db, "Ada", "Bea")
    where = place(client, "One", capacity=1)
    root = "/api/facility-locations/placements"
    authority_url = f"/api/trainer-authority/horses/{withdraw_horse}/facility-care"
    owner = h("own_loc", "horse_owner")
    if explicit:
        assert client.put(authority_url, headers=owner, json={"granted": True, "version": 0}).status_code == 200
    version = int(explicit)
    original = client.post(root, headers=h(), json=placement_request("Ada", where, "first")).json()
    assert client.get(authority_url, headers=owner).json()["by_default"] is (not explicit)
    assert db.horse_facility_care_authority.count_documents({"barn_id": BARN}) == version
    started, resume, owner_ready = Event(), Event(), Event()
    real_lock, real_set = ta.lock_authority, ta.set_authority

    async def at_write(db, barn, horse, session):
        if horse != withdraw_horse or started.is_set():
            return await real_lock(db, barn, horse, session)
        if not withdraw_first:
            granted = await real_lock(db, barn, horse, session)
        started.set()
        assert await asyncio.to_thread(resume.wait, 15)
        return await real_lock(db, barn, horse, session) if withdraw_first else granted

    async def owner_request(*args):
        owner_ready.set()
        return await real_set(*args)

    monkeypatch.setattr(ta, "lock_authority", at_write)
    monkeypatch.setattr(ta, "set_authority", owner_request)
    with ThreadPoolExecutor(2) as pool:
        saving = pool.submit(client.put, root + "/" + original["placement_id"], headers=h(),
                             json=placement_request("Bea", where, "replace", revision=1))
        try:
            assert started.wait(15)
            withdrawal = pool.submit(client.put, authority_url, headers=owner, json={"granted": False, "version": version})
            assert owner_ready.wait(15)
            if withdraw_first:
                assert withdrawal.result(15).status_code == 200
        finally:
            resume.set()
        assert withdrawal.result(15).status_code == 200
        response = saving.result(15)
    assert response.status_code == 200, response.text
    assert response.json()["state"] == ("pending" if withdraw_first else "approved")
    current = db.facility_placements.find_one({"_id": original["placement_id"]})
    assert current["horse_id"] == ("Ada" if withdraw_first else "Bea")
    assert client.put(authority_url, headers=owner, json={"granted": True, "version": version}).status_code == 409
    assert client.get(authority_url, headers=owner).json()["granted"] is False


@pytest.mark.parametrize("edit_first", [False, True])
@pytest.mark.parametrize("edit", ["retire", "reduce"])
@pytest.mark.parametrize("timing", ["active", "future"])
def test_location_edit_and_approved_placement_commit_in_either_order(
        client, db, on, monkeypatch, edit_first, edit, timing):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from core import facility_locations as locations

    setup_horses(db, "Ada", "Bea")
    where = place(client, "One", capacity=2)
    root = "/api/facility-locations"
    plan_url = root + "/placements"
    kind = {"status": "retired", "reason": "Rebuild"} if edit == "retire" else {"capacity": 1}
    change = {"version": 1, **kind}
    plan = placement_request("Ada", where, "dated")
    if timing == "active":
        plan["start"] = "2000-01-01T00:00:00Z"
    if edit == "reduce":
        assert client.post(plan_url, headers=h(),
                           json={**plan, "horse_id": "Bea", "request_id": "first"}).status_code == 200

    def admit():
        return client.post(plan_url, headers=h(), json=plan)

    def revise():
        return client.patch(root + "/" + where["id"], headers=h(), json=change)

    entered, contender, resume = Event(), Event(), Event()
    real = locations.transaction

    async def transaction(db, barn, callback):
        if entered.is_set():
            contender.set()
            return await real(db, barn, callback)

        async def hold(session):
            entered.set()  # The first normal operation now owns the barn's write fence.
            assert await asyncio.to_thread(resume.wait, 15)
            return await callback(session)
        return await real(db, barn, hold)

    monkeypatch.setattr(locations, "transaction", transaction)
    first, second = (revise, admit) if edit_first else (admit, revise)
    with ThreadPoolExecutor(2) as pool:
        ahead = pool.submit(first)
        try:
            assert entered.wait(15)
            behind = pool.submit(second)
            assert contender.wait(15)
        finally:
            resume.set()
        accepted, refused = ahead.result(20), behind.result(20)
    assert accepted.status_code == 200, accepted.text
    assert refused.status_code == 409, refused.text
    if edit_first:
        assert revise().json()["version"] == accepted.json()["version"]
        assert db.facility_placements.count_documents({"horse_id": "Ada"}) == 0
    else:
        assert admit().json() == accepted.json()
        assert db.facility_locations.find_one({"id": where["id"]})["version"] == 1


def test_capacity_edit_preserves_adjacent_bookings_and_expired_approval_history(client, db, on):
    setup_horses(db, "Ada", "Bea")
    where = place(client, "One", capacity=2)
    root = "/api/facility-locations"
    url = root + "/" + where["id"]
    for horse, start, end in [("Ada", 8, 10), ("Bea", 10, 12)]:
        plan = placement_request(horse, where, horse, start, end)
        assert client.post(root + "/placements", headers=h(), json=plan).status_code == 200
    assert client.patch(url, headers=h(), json={"version": 1, "capacity": 1}).status_code == 200
    assert client.patch(url, headers=h(), json={"version": 2, "status": "retired", "reason": "Rebuild"}).status_code == 409

    old_place = place(client, "Historic", capacity=2)
    old = {**placement_request("Ada", old_place, "past"), "start": "2000-01-01T08:00:00Z", "end": "2000-01-01T10:00:00Z"}
    result = client.post(root + "/placements", headers=h(), json=old).json()
    url = root + "/" + old_place["id"]
    assert client.patch(url, headers=h(), json={"version": 1, "capacity": 1}).status_code == 200
    assert client.patch(url, headers=h(), json={"version": 2, "status": "retired", "reason": "Closed"}).status_code == 200
    assert client.post(root + "/placements", headers=h(), json=old).json() == result
    assert db.facility_placements.find_one({"_id": result["placement_id"]})["approval"] == result["approval"]


def test_capacity_edit_counts_undated_and_dated_horses_together(client, db, on):
    setup_horses(db, "Ada", "Bea")
    where = place(client, "One", capacity=2)
    assert assign(client, "One", "Ada").status_code == 200
    root = "/api/facility-locations"
    ada = placement_request("Ada", where, "same-horse")
    assert client.post(root + "/placements", headers=h(), json=ada).status_code == 200
    url = root + "/" + where["id"]
    limited = client.patch(url, headers=h(), json={"version": 1, "capacity": 1})
    assert limited.status_code == 200, limited.text
    assert client.patch(url, headers=h(), json={"version": 2, "capacity": 2}).status_code == 200
    bea = placement_request("Bea", where, "another-horse")
    assert client.post(root + "/placements", headers=h(), json=bea).status_code == 200
    full = client.patch(url, headers=h(), json={"version": 3, "capacity": 1})
    assert full.status_code == 409
    assert full.json()["detail"]["code"] == "location_full"


@pytest.mark.parametrize("merged", [False, True])
def test_dated_commitments_follow_current_horse_identity(client, db, on, merged):
    setup_horses(db, "Old", "Survivor", "Other")
    where, elsewhere = place(client, "One", capacity=1), place(client, "Two")
    root = "/api/facility-locations"
    plan = {**placement_request("Old", where, "original"), "start": "2001-01-01T00:00:00Z"}
    def book(body):
        return client.post(root + "/placements", headers=h(), json=body)
    saved = book(plan).json()
    transition = ({"lifecycle_state": "merged", "merged_into_horse_id": "Survivor"}
                  if merged else {"archived_at": "2026-01-01T00:00:00Z"})
    db.horses.update_one({"id": "Old"}, {"$set": transition})
    panel = client.get("/api/barn-location-share", headers=h()).json()["planned_occupancy"]
    assert [r["horse_id"] for r in panel["placements"]] == (["Survivor"] if merged else [])
    assert [r["approved"] for r in panel["locations"]] == ([1] if merged else [])
    retire = client.patch(root + "/" + where["id"], headers=h(),
                          json={"version": 1, "status": "retired", "reason": "Closed"})
    if merged:
        assert retire.status_code == 409
        assert retire.json()["detail"]["placement_id"] == saved["placement_id"]
        assert book(placement_request("Other", where, "full")).status_code == 409
        assert book(placement_request("Survivor", elsewhere, "overlap")).status_code == 409
    else:
        assert retire.status_code == 200
    assert book(plan).json() == saved
    assert db.facility_placements.find_one({"_id": saved["placement_id"]})["approval"] == saved["approval"]


@pytest.mark.parametrize("direct", [False, True])
def test_superseding_source_reconciles_competing_proposals(client, db, monkeypatch, direct):
    monkeypatch.setenv("FACILITY_FEATURES", "locations,turnout_plans,trainer_authority")
    setup_horses(db, "Ada", "Bea")
    where = place(client, "One")
    root = "/api/facility-locations/placements"
    original = {**placement_request("Ada", where, "first"), "start": "2001-01-01T00:00:00Z"}
    source = client.post(root, headers=h(), json=original).json()
    url = root + "/" + source["placement_id"]
    def grant(version, granted):
        assert client.put("/api/trainer-authority/horses/Bea/facility-care", headers=h("own_loc", "horse_owner"),
                          json={"version": version, "granted": granted}).status_code == 200
    grant(0, False)
    change = {**original, "revision": 1, "horse_id": "Bea", "request_id": "propose"}
    winner = client.put(url, headers=h(), json=change).json()
    competing = {**change, "request_id": "compete"}
    loser = client.put(url, headers=h(), json=competing).json()
    grant(1, True)
    approve_url = url if direct else root + "/" + winner["placement_id"]
    approval = client.put(approve_url, headers=h(), json={**change, "request_id": "approve"})
    assert approval.status_code == 200, approval.text
    assert db.facility_placements.find_one({"_id": loser["placement_id"]})["state"] == "superseded"
    assert client.put(url, headers=h(), json=competing).json() == loser
    board = client.get("/api/barn-location-share", headers=h()).json()["planned_occupancy"]
    assert [r["placement_id"] for r in board["placements"]] == [approval.json()["placement_id"]]
    assert [(r["complete"], r["approved"], r["pending"]) for r in board["locations"]] == [(True, 1, 0)]


@pytest.mark.parametrize("legacy", [False, True])
def test_undated_assignment_does_not_block_past_booking(client, db, on, legacy):
    setup_horses(db, "Ada", "Bea")
    one, two = place(client, "One", capacity=1), place(client, "Two")
    row = assign(client, "One", "Ada").json()
    if legacy:
        db.stall_assignments.update_one({"id": row["id"]}, {"$unset": {"created_at": "", "updated_at": "", "occupying_since": ""}})
    root = "/api/facility-locations/placements"
    for horse, where in [("Ada", two), ("Bea", one)]:
        past = {**placement_request(horse, where, horse), "start": "2000-01-01T09:00:00Z", "end": "2000-01-01T10:00:00Z"}
        assert client.post(root, headers=h(), json=past).status_code == 200
        assert client.post(root, headers=h(), json=placement_request(horse, where, horse+"-future")).status_code == 409


@pytest.mark.parametrize("edit", [{"name": "Spare"}, {"name": "Spare", "capacity": 1}])
def test_rename_checks_proposed_name_and_id_bookings(client, db, on, edit):
    setup_horses(db, "Ada", "Bea")
    where = place(client, "One", capacity=2 if "capacity" in edit else 1)
    assert assign(client, "Spare", "Ada").status_code == 200
    assert client.post("/api/facility-locations/placements", headers=h(),
                       json=placement_request("Bea", where, "dated")).status_code == 200
    r = client.patch("/api/facility-locations/"+where["id"], headers=h(), json={"version": 1, **edit})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "location_full"
    assert db.facility_locations.find_one({"id": where["id"]})["name"] == "One"


@pytest.mark.parametrize("merge_first", [False, True])
def test_merge_and_conflicting_placement_share_commit_order(client, db, on, monkeypatch, merge_first):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from core import facility_locations as locations

    setup_horses(db, "Old", "Kept")
    one, two = place(client, "One"), place(client, "Two")
    root = "/api/facility-locations/placements"
    assert client.post(root, headers=h(), json=placement_request("Kept", one, "existing")).status_code == 200
    def admit():
        return client.post(root, headers=h(), json=placement_request("Old", two, "proposed"))
    def merge():
        return client.post("/api/horses/Kept/merge", headers=h(), json={"source_horse_id": "Old", "reason": "Duplicate"})

    locked, contender, release = Event(), Event(), Event()
    real = locations.lock_fence
    async def hold(db, barn, session):
        if locked.is_set():
            contender.set()
            return await real(db, barn, session)
        await real(db, barn, session)
        locked.set()
        assert await asyncio.to_thread(release.wait, 15)
    monkeypatch.setattr(locations, "lock_fence", hold)
    first, second = (merge, admit) if merge_first else (admit, merge)
    with ThreadPoolExecutor(2) as pool:
        ahead = pool.submit(first)
        try:
            assert locked.wait(15)
            behind = pool.submit(second)
            assert contender.wait(15)
        finally:
            release.set()
        winner, loser = ahead.result(20), behind.result(20)
    assert winner.status_code == 200, winner.text
    if merge_first:
        assert loser.status_code == 404, loser.text
        assert db.facility_placements.count_documents({"horse_id": "Old"}) == 0
    else:
        assert loser.status_code == 409 and loser.json()["detail"]["code"] == "horse_already_housed"
        assert db.horses.find_one({"id": "Old"}).get("lifecycle_state") != "merged"
        adjacent = placement_request("Old", two, "adjacent", 10, 12, revision=1)
        assert client.put(root+"/"+winner.json()["placement_id"], headers=h(), json=adjacent).status_code == 200
        assert merge().status_code == 200


def test_replacement_preserves_original_choice_after_link_only_merge(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "locations,turnout_plans,trainer_authority")
    setup_horses(db, "Old", "Kept")
    where = place(client, "One")
    root = "/api/facility-locations/placements"
    initial = client.post(root, headers=h(), json=placement_request("Old", where, "before")).json()
    assert client.put("/api/trainer-authority/horses/Old/facility-care", headers=h("own_loc", "horse_owner"),
                      json={"version": 0, "granted": False}).status_code == 200
    merge = client.post("/api/horses/Kept/merge", headers=h(), json={"source_horse_id":"Old", "reason":"Duplicate"})
    assert merge.status_code == 200, merge.text
    changed = placement_request("Kept", where, "change", revision=1)
    proposal = client.put(root+"/"+initial["placement_id"], headers=h(), json=changed).json()
    assert proposal["state"] == "pending" and proposal["replaces"]["horse_id"] == "Old"
    retry = client.put(root+"/"+proposal["placement_id"], headers=h(), json={**changed, "request_id":"consider"})
    assert retry.json()["state"] == "pending"
    assert db.facility_placements.find_one({"_id":initial["placement_id"]})["state"] == "approved"


@pytest.mark.parametrize("same_place", [True, False])
def test_merge_checks_other_profiles_open_stall_against_approved_plan(client, db, on, same_place):
    setup_horses(db, "Old", "Kept")
    where = place(client, "One")
    assert assign(client, "One" if same_place else "Spare", "Old").status_code == 200
    assert client.post("/api/facility-locations/placements", headers=h(),
                       json=placement_request("Kept", where, "existing")).status_code == 200
    merged = client.post("/api/horses/Kept/merge", headers=h(), json={"source_horse_id": "Old", "reason": "Duplicate"})
    assert merged.status_code == (200 if same_place else 409), merged.text


def test_stall_first_occupied_after_creation_supports_a_prior_placement(client, db, on):
    setup_horses(db, "Ada")
    one, two = place(client, "One"), place(client, "Two")
    stall = assign(client, "One", "Ada", status="open").json()
    db.stall_assignments.update_one({"id": stall["id"]}, {"$set": {"created_at": "2000-01-01T00:00:00Z"}})
    version = version_of(client, stall["id"])
    r = client.patch(f"{STALLS}/records/{stall['id']}", headers=h(**{"If-Match":version}), json={"data":{"status":"occupied"}})
    assert r.status_code == 200, r.text
    past = {**placement_request("Ada", two, "past"), "start":"2001-01-01T08:00:00Z", "end":"2001-01-01T09:00:00Z"}
    assert client.post("/api/facility-locations/placements", headers=h(), json=past).status_code == 200
    assert client.post("/api/facility-locations/placements", headers=h(),
                       json=placement_request("Ada", two, "future")).status_code == 409


@pytest.mark.parametrize("configured", [True, False])
@pytest.mark.parametrize("locations_on", [True, False])
def test_two_open_stalls_hold_merge_until_one_is_ended(client, db, on, monkeypatch, configured, locations_on):
    setup_horses(db, "Old", "Kept")
    if configured:
        place(client, "One")
        place(client, "Two")
    if not locations_on:
        monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    old = assign(client, "One", "Old").json()
    kept = assign(client, "Two", "Kept").json()
    def merge():
        return client.post("/api/horses/Kept/merge", headers=h(), json={"source_horse_id": "Old", "reason": "Duplicate"})
    fence = db.facility_location_revisions.find_one({"_id": BARN})
    if not locations_on:
        accepted = merge()
        assert accepted.status_code == 200, accepted.text
        assert db.facility_location_revisions.find_one({"_id": BARN}) == fence
        assert db.stall_assignments.count_documents({"archived_at": {"$exists": False}}) == 2
        return
    rejected = merge()
    message = rejected.json()["detail"]["message"]
    assert all(word in message for word in ("One", "Two", "authorized", "end one", "retrying"))
    assert rejected.status_code == 409 and rejected.json()["detail"]["code"] == "horse_already_housed"
    assert db.horse_merges.count_documents({"source_horse_id":"Old"}) == 0
    assert db.stall_assignments.count_documents({"archived_at":{"$exists": False}}) == 2
    ended = client.delete(f"{STALLS}/records/{old['id']}?reason=Duplicate%20entry",
                          headers=h(**{"If-Match":version_of(client, old["id"])}))
    assert ended.status_code == 200, ended.text
    merged = merge()
    assert merged.status_code == 200, merged.text
    archived = db.stall_assignments.find_one({"id":old["id"]})
    assert archived["archived_at"] and archived["horse_id"] == "Old"
    assert db.stall_assignments.find_one({"id":kept["id"]})["horse_id"] == "Kept"


@pytest.mark.parametrize("locations_on", [True, False])
def test_shared_stall_name_and_configured_id_are_one_place_at_merge(client, db, on, monkeypatch, locations_on):
    setup_horses(db, "Old", "Kept")
    assert assign(client, "Spare", "Old").status_code == 200
    place(client, "Spare", capacity=2)
    assert assign(client, "Spare", "Kept").status_code == 200
    if not locations_on:
        monkeypatch.delenv("FACILITY_FEATURES")
    merged = client.post("/api/horses/Kept/merge", headers=h(), json={"source_horse_id":"Old","reason":"Duplicate"})
    assert merged.status_code == 200, merged.text


@pytest.mark.parametrize("locations_on", [True, False])
def test_merge_checks_existing_dated_placements_under_the_placement_switch(client, db, on, monkeypatch, locations_on):
    setup_horses(db, "Old", "Kept")
    endpoint = "/api/facility-locations/placements"
    for horse in ("Old", "Kept"):
        plan = placement_request(horse, place(client, horse+" stall"), horse)
        assert client.post(endpoint, headers=h(), json=plan).json()["state"] == "approved"
    if not locations_on:
        monkeypatch.setenv("FACILITY_FEATURES", "location_ids")
        assert client.post(endpoint, headers=h(), json=plan).status_code == 404
    merged = client.post("/api/horses/Kept/merge", headers=h(), json={"source_horse_id": "Old", "reason": "Duplicate"})
    assert merged.status_code == (409 if locations_on else 200), merged.text
    if locations_on:
        assert merged.json()["detail"]["code"] == "horse_already_housed"
    assert db.facility_placements.count_documents({"state":"approved"}) == 2
