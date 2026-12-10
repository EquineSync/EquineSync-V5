"""FF-18-R004 (FACILITY_FEATURES=turnout_plans), QR-094: operators, trainers
(their roster) and their designees decide turnout and living locations;
others carry out the plan by its status, kept as move history. Also FF-18-R011:
the locations capabilities name the V3.1 lifecycle boundary. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_tp"
PASTURE = "/api/feature-modules/pasture-schedule"
STALLS = "/api/feature-modules/stall-map"
USERS = {"mgr_tp": "barn_manager", "trainer_tp": "trainer", "groom_tp": "groom", "groom2_tp": "groom"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Turnout Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet", "trainer_user_id": "trainer_tp"})
    db.horses.insert_one({"id": "h_duke", "barn_id": BARN, "name": "Duke"})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")


def block(client, user, **data):
    return client.post(f"{PASTURE}/records", headers=h(user), json={"data": {"pasture": "North", "horse_names": "Comet",
                                                                             "status": "planned", **data}})


def test_without_the_switch_anyone_working_operations_plans(client, db):
    assert block(client, "groom_tp").status_code == 200


def test_only_operators_trainers_and_designees_decide_the_plan(client, db, on):
    assert block(client, "groom_tp").json()["detail"]["code"] == "plan_authority_required"
    assert block(client, "trainer_tp").status_code == 200
    assert block(client, "trainer_tp", horse_names="Duke").json()["detail"]["code"] == "plan_authority_scope"
    assert block(client, "trainer_tp", horse_names="Nobody").json()["detail"]["code"] == "plan_authority_scope"
    made = block(client, "mgr_tp", horse_names="Duke")
    assert made.status_code == 200
    moved = client.patch(f"{PASTURE}/records/{made.json()['id']}", headers=h("groom_tp"), json={"data": {"pasture": "South"}})
    assert moved.status_code == 403
    assert client.post(f"{STALLS}/records", headers=h("groom_tp"), json={"data": {"stall_id": "A1", "horse_name": "Duke"}}).status_code == 403


def test_carrying_out_the_plan_is_open_and_kept_as_history(client, db, on):
    made = block(client, "mgr_tp").json()
    out = client.patch(f"{PASTURE}/records/{made['id']}", headers=h("groom_tp"), json={"data": {"status": "active"}})
    assert out.status_code == 200, out.text
    client.patch(f"{PASTURE}/records/{made['id']}", headers=h("groom_tp"), json={"data": {"status": "complete"}})
    history = db.pasture_schedules.find_one({"id": made["id"]})["move_history"]
    assert [(m["from"], m["to"], m["by_user_id"]) for m in history] == [
        (None, "planned", "mgr_tp"), ("planned", "active", "groom_tp"), ("active", "complete", "groom_tp")]


def test_a_trainers_designee_plans_within_that_roster(client, db, on):
    assert client.post("/api/turnout-plans/designees", headers=h("groom_tp"), json={"user_id": "groom2_tp"}).status_code == 403
    assert client.post("/api/turnout-plans/designees", headers=h("trainer_tp"), json={"user_id": "groom_tp"}).status_code == 200
    assert block(client, "groom_tp").status_code == 200
    assert block(client, "groom_tp", horse_names="Duke").status_code == 403
    client.post("/api/turnout-plans/designees", headers=h("mgr_tp"), json={"user_id": "groom2_tp"})
    assert block(client, "groom2_tp", horse_names="Duke").status_code == 200
    assert client.post("/api/turnout-plans/designees", headers=h("trainer_tp"), json={"user_id": "groom_tp", "revoke": True}).status_code == 200
    assert block(client, "groom_tp").status_code == 403


def test_the_locations_capabilities_name_the_lifecycle_boundary(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "locations")
    caps = client.get("/api/facility-locations/capabilities", headers=h("mgr_tp")).json()
    stages = caps["lifecycle"]["stages"]
    assert len(stages) == 7 and stages[3]["supported"] is True and stages[6]["supported"] is False
    assert caps["lifecycle"]["closure_continuity"]["supported"] is False


def test_housing_or_unhousing_by_status_is_a_plan_change(client, db, on):
    made = client.post(f"{STALLS}/records", headers=h("mgr_tp"), json={"data": {"stall_id": "A1", "horse_name": "Duke", "status": "open"}}).json()
    assert client.patch(f"{STALLS}/records/{made['id']}", headers=h("groom_tp"), json={"data": {"status": "occupied"}}).status_code == 403
    assert client.patch(f"{STALLS}/records/{made['id']}", headers=h("groom_tp"), json={"data": {"notes": "hay net"}}).status_code == 200


def test_designations_follow_the_designator_and_any_operator_can_end_them(client, db, on):
    client.post("/api/turnout-plans/designees", headers=h("trainer_tp"), json={"user_id": "groom_tp"})
    client.post("/api/turnout-plans/designees", headers=h("mgr_tp"), json={"user_id": "groom_tp"})
    assert block(client, "groom_tp", horse_names="Duke").status_code == 200  # the barn-wide designation wins
    db.users.update_one({"id": "mgr_tp"}, {"$set": {"account_status": "suspended"}})
    assert block(client, "groom_tp", horse_names="Duke").status_code == 403  # the manager no longer designates
    assert block(client, "groom_tp").status_code == 200                      # the trainer's roster still counts
    db.users.update_one({"id": "mgr_tp"}, {"$set": {"account_status": "active"}})
    ended = client.post("/api/turnout-plans/designees", headers=h("mgr_tp"), json={"user_id": "groom_tp", "revoke": True})
    assert ended.status_code == 200
    assert block(client, "groom_tp").status_code == 403


def test_a_roster_planner_cannot_plan_a_block_with_no_horses(client, db, on):
    assert block(client, "trainer_tp", horse_names="").status_code == 403
    assert block(client, "mgr_tp", horse_names="").status_code == 200


def test_move_history_keeps_where_the_horses_were(client, db, on):
    made = block(client, "mgr_tp").json()
    client.patch(f"{PASTURE}/records/{made['id']}", headers=h("groom_tp"), json={"data": {"status": "active"}})
    history = db.pasture_schedules.find_one({"id": made["id"]})["move_history"]
    assert history[0]["to"] == "planned" and history[-1]["pasture"] == "North" and history[-1]["horse_names"] == "Comet"


def test_the_horse_records_turnout_group_is_a_plan_field(client, db, on):
    db.users.insert_one({"id": "owner_tp", "email": "o@example.test", "full_name": "Owner", "role": "horse_owner", "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.update_one({"id": "h_duke"}, {"$set": {"owner_id": "owner_tp"}})
    USERS["owner_tp"] = "horse_owner"
    owner = client.patch("/api/horses/h_duke", headers=h("owner_tp"), json={"turnout_group": "Geldings"})
    assert owner.status_code == 403
    assert client.patch("/api/horses/h_duke", headers=h("owner_tp"), json={"color": "Bay"}).status_code == 200
    assert client.patch("/api/horses/h_duke", headers=h("mgr_tp"), json={"turnout_group": "Geldings"}).status_code == 200


# ---- FF-37-R007 needs moves counted by horse: each move and the record keep the resolved ids ----

def test_a_move_keeps_the_horses_ids_beside_their_names(client, db, on):
    made = block(client, "mgr_tp").json()
    row = db.pasture_schedules.find_one({"id": made["id"]})
    assert row["horse_ids"] == ["h_comet"] and row["move_history"][0]["horse_ids"] == ["h_comet"]
    assert row["data"]["horse_names"] == "Comet" and "horse_ids" not in row["data"]  # names stay the record
    moved = client.patch(f"{PASTURE}/records/{made['id']}", headers=h("mgr_tp"), json={"data": {"status": "active", "horse_names": "Duke, Comet"}})
    assert moved.status_code == 200, moved.text  # changing the horses is a plan change: management's
    row = db.pasture_schedules.find_one({"id": made["id"]})
    assert row["horse_ids"] == ["h_duke", "h_comet"] and row["move_history"][-1]["horse_ids"] == ["h_duke", "h_comet"]


def test_a_shared_or_unknown_name_is_never_guessed(client, db, on):
    db.horses.insert_one({"id": "h_comet_old", "barn_id": BARN, "name": "Comet", "archived_at": "2026-01-01T00:00:00+00:00"})
    made = block(client, "mgr_tp").json()
    assert db.pasture_schedules.find_one({"id": made["id"]})["horse_ids"] == ["h_comet"]  # an archived namesake is not a match
    db.horses.insert_one({"id": "h_comet_two", "barn_id": BARN, "name": " comet "})
    shared = block(client, "mgr_tp").json()
    row = db.pasture_schedules.find_one({"id": shared["id"]})
    assert row["horse_ids"] is None and row["move_history"][0]["horse_ids"] is None  # two current Comets: unknown


def test_an_unknown_name_is_unknown_even_when_the_others_resolve(client, db, on):
    unknown = block(client, "mgr_tp", horse_names="Duke, Nobody")
    assert unknown.status_code == 200  # barn management may plan any block; the ids are simply unknown
    row = db.pasture_schedules.find_one({"id": unknown.json()["id"]})
    assert row["horse_ids"] is None and row["data"]["horse_names"] == "Duke, Nobody"
    assert db.pasture_schedules.find_one({"id": block(client, "mgr_tp", horse_names="Duke").json()["id"]})["horse_ids"] == ["h_duke"]


def test_a_merged_namesake_is_not_a_match(client, db, on):
    db.horses.insert_one({"id": "h_duke_merged", "barn_id": BARN, "name": "Duke", "lifecycle_state": "merged"})
    made = block(client, "mgr_tp", horse_names="Duke").json()
    assert db.pasture_schedules.find_one({"id": made["id"]})["horse_ids"] == ["h_duke"]


def test_without_the_switch_no_ids_are_kept(client, db, monkeypatch):
    made = block(client, "mgr_tp").json()
    assert "horse_ids" not in db.pasture_schedules.find_one({"id": made["id"]})
    # Ids kept while the switch was on are not left to go stale while it is off.
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    kept = block(client, "mgr_tp").json()
    monkeypatch.setenv("FACILITY_FEATURES", "")
    client.patch(f"{PASTURE}/records/{kept['id']}", headers=h("mgr_tp"), json={"data": {"status": "active"}})
    assert db.pasture_schedules.find_one({"id": kept["id"]})["horse_ids"] == ["h_comet"]  # same horses: still right
    client.patch(f"{PASTURE}/records/{kept['id']}", headers=h("mgr_tp"), json={"data": {"horse_names": "Duke"}})
    assert db.pasture_schedules.find_one({"id": kept["id"]})["horse_ids"] is None



def _day(offset):
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc).date() + timedelta(days=offset)).isoformat()


def _lesson(db, lid, offset, **extra):
    db.lessons.insert_one({"id": lid, "barn_id": BARN, "trainer_id": "trainer_tp", "horse_id": "h_duke",
                           "start_time": f"{_day(offset)}T15:00:00+00:00", "status": "scheduled", **extra})


def _enrollment(db, eid, state, start, end, **extra):
    # Each with its own create_request_id, as every real enrollment has: training_programs' unique
    # (barn_id, create_request_id) index outlives earlier tests on the shared database.
    db.training_enrollments.insert_one({"id": eid, "create_request_id": f"req_{eid}", "barn_id": BARN, "horse_id": "h_duke", "trainer_user_id": "trainer_tp",
                                        "state": state, "effective_from": start, "effective_to": end,
                                        "create_request_id": f"tp-{eid}", **extra})


def test_a_past_cancelled_or_logged_relationship_grants_no_plan_authority(client, db, on):
    # QR-094: plan authority is "current" program authority. Before this, one old lesson kept it for good.
    from core import turnout_plans as tp
    db.horses.insert_one({"id": "h_echo", "barn_id": BARN, "name": "Echo"})
    _lesson(db, "l_old", -(tp.CURRENT_LESSON_WINDOW_DAYS + 1))
    _lesson(db, "l_far", tp.CURRENT_LESSON_WINDOW_DAYS + 1)
    _lesson(db, "l_cancelled", 1, status="cancelled", cancelled=True)
    _lesson(db, "l_cancel_flag", 2, cancelled=True)
    _lesson(db, "l_deleted", 1, deleted_at="2026-11-01T00:00:00+00:00")
    _lesson(db, "l_handed_over", 1, substitute_trainer_id="mgr_tp")
    _lesson(db, "l_horse_swapped", 1, substitute_horse_id="h_echo")
    _enrollment(db, "e_ended", "ended", _day(-60), _day(-1), ended_from_state="accepted")
    _enrollment(db, "e_lapsed", "accepted", _day(-60), _day(-1))
    _enrollment(db, "e_not_started", "accepted", _day(1), None)
    _enrollment(db, "e_withdrawn", "ended", _day(-10), _day(3), ended_from_state="proposed")
    _enrollment(db, "e_proposed", "proposed", _day(-1), None)
    db.training.insert_one({"id": "t_log", "barn_id": BARN, "trainer_id": "trainer_tp", "horse_id": "h_duke", "date": _day(0)})
    assert block(client, "trainer_tp", horse_names="Duke").json()["detail"]["code"] == "plan_authority_scope"
    assert block(client, "trainer_tp", horse_names="Echo").status_code == 200  # the horse actually used


@pytest.mark.parametrize("current", ["lesson_soon", "lesson_recent", "substitute_teaches", "substitute_horse",
                                     "enrollment", "enrollment_ends_today", "ended_early_still_running"])
def test_a_current_lesson_or_enrollment_grants_plan_authority(client, db, on, current):
    from core import turnout_plans as tp
    if current == "lesson_soon":
        _lesson(db, "l_soon", tp.CURRENT_LESSON_WINDOW_DAYS)
    elif current == "lesson_recent":
        _lesson(db, "l_recent", -tp.CURRENT_LESSON_WINDOW_DAYS)
    elif current == "substitute_teaches":
        _lesson(db, "l_sub", 1, trainer_id="mgr_tp", substitute_trainer_id="trainer_tp")
    elif current == "substitute_horse":
        _lesson(db, "l_sub_horse", 1, horse_id="h_comet", substitute_horse_id="h_duke")
    elif current == "enrollment":
        _enrollment(db, "e_now", "accepted", _day(-10), None)
    elif current == "enrollment_ends_today":
        _enrollment(db, "e_today", "accepted", _day(-10), _day(0))
    else:
        _enrollment(db, "e_ending", "ended", _day(-10), _day(3), ended_from_state="accepted")
    assert block(client, "trainer_tp", horse_names="Duke").status_code == 200


def test_active_roster_edits_preserve_history_and_the_time_whereabouts_became_unknown(client, db, on):
    from datetime import datetime, timezone
    from core.facility_movement_occupancy import recorded_occupancy

    made = block(client, "mgr_tp", status="active", start_time="00:00", end_time="23:59").json()
    url = f"{PASTURE}/records/{made['id']}"
    history = db.pasture_schedules.find_one({"id": made["id"]})["move_history"]

    def change(**data):
        response = client.patch(url, headers=h("mgr_tp"), json={"data": data})
        assert response.status_code == 200, response.text
        row = db.pasture_schedules.find_one({"id": made["id"]})
        assert row["move_history"] == history
        return row

    row = change(horse_names="Duke")
    lost = row["roster_changes"]
    assert {v["horse_id"] for v in lost} == {"h_duke", "h_comet"}
    assert change(notes="Gate checked")["roster_changes"] == lost
    visible = {"h_comet", "h_duke"}
    def observed(row, stays=()):
        return recorded_occupancy([row], stays, visible, datetime.now(timezone.utc), timezone.utc)

    assert observed(row)["unknown"] == 2
    rejoined = change(horse_names="Comet, Duke")
    assert observed(rejoined)["unknown"] == 2
    unresolved = change(horse_names="Comet, unknown horse")
    assert unresolved["horse_ids"] is None
    assert observed(unresolved)["unknown"] == 2
    arrival = {"kind": "arrival", "horse_id": "h_comet",
               "arrival": {"location": "Barn A", "actual_at": datetime.now(timezone.utc).isoformat()}}
    assert observed(change(notes="Late note"), [arrival])["locations"] == [{"location": "Barn A", "horses": 1}]


@pytest.mark.parametrize("closed", ["complete", "weather_hold"])
def test_join_and_leave_preserves_unknown_across_close_and_restart(client, db, on, closed, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from core.facility_movement_occupancy import recorded_occupancy

    made = block(client, "mgr_tp", status="active", start_time="00:00", end_time="23:59").json()
    url = f"{PASTURE}/records/{made['id']}"

    def edit(**data):
        response = client.patch(url, headers=h("mgr_tp"), json={"data": data})
        assert response.status_code == 200, response.text
        return db.pasture_schedules.find_one({"id": made["id"]})

    edit(horse_names="Comet, Duke")
    removed = edit(horse_names="Comet")
    at = datetime.fromisoformat(next(v["at"] for v in removed["roster_changes"] if v["horse_id"] == "h_duke"))
    def location(row, instant):
        arrival = {"horse_id": "h_duke", "kind": "arrival",
                   "arrival": {"location": "Barn A", "actual_at": instant.isoformat()}}
        return recorded_occupancy([row], [arrival], {"h_duke"}, max(datetime.now(timezone.utc), instant),
                                  timezone.utc)

    row = edit(status=closed)
    for snapshot in (row, edit(notes="Late note"), edit(status="active")):
        assert snapshot["roster_changes"] == removed["roster_changes"]
        assert location(snapshot, at - timedelta(seconds=1))["unknown"] == 1
        assert location(snapshot, at + timedelta(microseconds=1))["locations"] == [{"location": "Barn A", "horses": 1}]
    assert all("h_duke" not in (m.get("horse_ids") or []) for m in row["move_history"])

    edit(status="complete")

    # Duke no longer appears on this block or on any observed move. Only the
    # persisted roster-change entry brings this block into his owner's board.
    monkeypatch.setenv("FACILITY_FEATURES", "locations,turnout_plans")
    monkeypatch.setenv("HLC_FEATURES", "arrivals")
    uid = "dukes_owner"
    db.users.insert_one({"id": uid, "barn_id": BARN, "role": "horse_owner", "account_status": "active",
                         "role_status": "active", "email_verified": True, "email": uid + "@example.test"})
    db.horses.update_one({"id": "h_duke"}, {"$set": {"owner_user_id": uid}})
    db.barn_location_share_settings.insert_one({"barn_id": BARN, "enabled": True})
    db.horse_stays.insert_one({"id": "arrived", "kind": "arrival", "horse_id": "h_duke", "barn_id": BARN,
                               "arrival": {"location": "Barn A", "actual_at": (at - timedelta(seconds=1)).isoformat()}})
    def board():
        result = client.get("/api/barn-location-share",
                            headers={"Authorization": f"Bearer {create_token(uid, 'horse_owner', BARN)}"})
        assert result.status_code == 200, result.text
        return result.json()["planned_occupancy"]["actual"]

    actual = board()
    assert actual["unknown"] == 1 and actual["locations"] == []
    db.horse_stays.update_one({"id": "arrived"},
                              {"$set": {"arrival.actual_at": (at + timedelta(microseconds=1)).isoformat()}})
    assert board()["locations"] == [{"location": "Barn A", "horses": 1}]


@pytest.mark.parametrize("tracking", [False, True])
def test_active_destination_edit_waits_for_new_physical_evidence(client, db, on, monkeypatch, tracking):
    from datetime import datetime, timedelta, timezone
    from core.facility_movement_occupancy import recorded_occupancy

    made = block(client, "mgr_tp", status="active", start_time="00:00", end_time="23:59").json()
    url = f"{PASTURE}/records/{made['id']}"
    db.pasture_schedules.update_one({"id": made["id"]}, {"$set": {
        "roster_changes": [{"horse_id": "h_comet", "at": "2001-01-01T12:00:00Z"}]}})
    before = db.pasture_schedules.find_one({"id": made["id"]})
    if not tracking:
        monkeypatch.setenv("FACILITY_FEATURES", "")
    response = client.patch(url, headers=h("mgr_tp"), json={"data": {"pasture": "West"}})
    assert response.status_code == 200, response.text
    row = db.pasture_schedules.find_one({"id": made["id"]})
    assert row["move_history"] == before["move_history"]
    now = datetime.fromisoformat(row["updated_at"]) + timedelta(seconds=1)
    def observed(stays):
        return recorded_occupancy([row], stays, {"h_comet"}, now, timezone.utc)
    earlier = {"kind": "arrival", "horse_id": "h_comet", "arrival": {
        "actual_at": before["move_history"][0]["at"], "location": "Stable"}}
    assert row["roster_changes"] != before["roster_changes"]
    assert observed([earlier])["locations"] == [] and observed([earlier])["unknown"] == 1
    arrival = {"kind": "arrival", "horse_id": "h_comet", "arrival": {"actual_at": now.isoformat(), "location": "South"}}
    assert observed([arrival])["locations"] == [{"location": "South", "horses": 1}]


@pytest.mark.parametrize("legacy", [False, True])
def test_later_plan_end_does_not_renew_start(client, db, on, legacy):
    from datetime import datetime, timezone
    from core.facility_movement_occupancy import recorded_occupancy

    created = block(client, "mgr_tp", status="active", start_time="07:00", end_time="08:00").json()
    q = {"id": created["id"]}
    collection = db.pasture_schedules
    assert collection.find_one(q)["move_history"][0]["end_time"] == "08:00"
    at = "2020-01-01T07:00:00Z"
    collection.update_one(q, {"$set": {"move_history.0.at": at}})
    if legacy:
        collection.update_one(q, {"$unset": {"move_history.0.end_time":"", "move_history.0.start_time":""}})
    before = collection.find_one(q)["move_history"]
    response = client.patch(f"{PASTURE}/records/{created['id']}", headers=h("mgr_tp"), json={"data":{"end_time":"19:00"}})
    assert response.status_code == 200, response.text
    row = collection.find_one(q)
    assert row["move_history"] == before
    cutoff = datetime.now(timezone.utc) if legacy else datetime.fromisoformat("2020-01-01T10:00:00Z")
    result = recorded_occupancy([row], [], {"h_comet"}, cutoff, timezone.utc)
    assert result["unknown" if legacy else "stale"] == 1


@pytest.mark.parametrize("exit_status", ["complete", "weather_hold"])
@pytest.mark.parametrize("legacy", [False, True])
def test_unrecorded_exit_and_restart_do_not_relocate_the_horse(client, db, on, monkeypatch, exit_status, legacy):
    from datetime import datetime, timedelta
    created = block(client, "mgr_tp", status="active", start_time="00:00", end_time="12:00").json()
    q = {"id": created["id"]}
    if legacy:
        db.pasture_schedules.update_one(q, {"$unset": {"move_history.0.start_time":"", "move_history.0.end_time":""}})
    history = db.pasture_schedules.find_one(q)["move_history"]
    monkeypatch.setenv("FACILITY_FEATURES", "")
    def edit(**data):
        r = client.patch(f"{PASTURE}/records/{created['id']}", headers=h("mgr_tp"), json={"data":data})
        assert r.status_code == 200, r.text
        row = db.pasture_schedules.find_one(q)
        assert row["move_history"] == history
        return row
    left = edit(status=exit_status)
    changes = left["roster_changes"]
    assert [row["horse_id"] for row in changes] == ["h_comet"]
    assert edit(end_time="23:59")["roster_changes"] == changes
    assert edit(status="active")["roster_changes"] == changes
    monkeypatch.setenv("FACILITY_FEATURES", "locations,turnout_plans")
    monkeypatch.setenv("HLC_FEATURES", "arrivals")
    def board():
        response = client.get("/api/barn-location-share", headers=h("mgr_tp"))
        assert response.status_code == 200, response.text
        return response.json()["planned_occupancy"]["actual"]
    assert board()["locations"] == []
    assert board()["unknown"] == 2  # Both the affected horse and the unrelated horse with no evidence.
    at = datetime.fromisoformat(changes[0]["at"])
    db.horse_stays.insert_one({"id":"later", "horse_id":"h_comet", "barn_id":BARN, "kind":"arrival",
                               "arrival":{"actual_at":(at + timedelta(microseconds=1)).isoformat(),"location":"Stable"}})
    assert board()["locations"] == [{"location":"Stable","horses":1}]


@pytest.mark.parametrize("legacy_current_roster", [False, True])
@pytest.mark.parametrize("new_roster", ["Duke", "Unresolved"])
def test_notes_after_link_only_merge_preserve_arrival_and_raw_history(client, db, on, monkeypatch, legacy_current_roster, new_roster):
    from datetime import datetime, timezone

    manager = h("mgr_tp")
    created = block(client, "mgr_tp", status="active", start_time="00:00", end_time="23:59").json()
    record = {"id": created["id"]}
    history = db.pasture_schedules.find_one(record)["move_history"]
    assert history[-1]["horse_ids"] == ["h_comet"]
    db.horses.insert_one({"id": "kept", "name": "Comet", "barn_id": BARN})
    merged = client.post("/api/horses/kept/merge", headers=manager,
                         json={"source_horse_id": "h_comet", "reason": "Duplicate profile"})
    assert merged.status_code == 200, merged.text
    # Current-only owner acquired the surviving profile after the link-only merge.
    uid = "current_owner"
    db.users.insert_one({"id": uid, "email": uid+"@example.test", "full_name": uid, "role": "horse_owner", "barn_id": BARN,
                         "account_status": "active", "role_status": "active", "email_verified": True})
    db.horses.update_one({"id":"kept"}, {"$set":{"owner_user_id":uid}})
    db.barn_location_share_settings.insert_one({"barn_id":BARN, "enabled":True})
    owner = {"Authorization": f"Bearer {create_token(uid, 'horse_owner', BARN)}"}
    if legacy_current_roster:
        db.pasture_schedules.update_one(record, {"$set":{"horse_ids":["kept"]}, "$unset":{"roster_changes":""}})
    monkeypatch.setenv("HLC_FEATURES", "arrivals")
    def actual(headers):
        monkeypatch.setenv("FACILITY_FEATURES", "locations,turnout_plans")
        r = client.get("/api/barn-location-share", headers=headers)
        assert r.status_code == 200, r.text
        return r.json()["planned_occupancy"]["actual"]
    def edit(**data):
        monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
        r = client.patch(f"{PASTURE}/records/{created['id']}", headers=manager, json={"data":data})
        assert r.status_code == 200, r.text
        row = db.pasture_schedules.find_one(record)
        assert row["move_history"] == history
        return row
    assert actual(owner)["locations"] == []
    db.horse_stays.insert_one({"id":"later", "kind":"arrival", "barn_id":BARN, "horse_id":"kept", "status":"closed",
                               "arrival":{"actual_at":datetime.now(timezone.utc).isoformat(), "location":"Stable"}})
    snapshot = edit(notes="Water checked")
    assert snapshot["horse_ids"] == ["kept"] and snapshot["roster_changes"] == []
    for reader in (manager, owner):
        assert actual(reader)["locations"] == [{"location":"Stable", "horses":1}]
    changed = edit(horse_names=new_roster)
    assert "kept" in {v["horse_id"] for v in changed["roster_changes"]}
    assert actual(owner)["unknown"] == 1
