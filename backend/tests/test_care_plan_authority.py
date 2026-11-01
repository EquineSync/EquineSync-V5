"""FF-08-R002 (QR-094, founder 7 Oct 2026): the Care Ledger's turnout group and turnout location are plan fields. With
FACILITY_FEATURES=turnout_plans, whoever core.turnout_plans gives plan authority (barn owners and managers barn-wide,
a trainer for their roster, a designee within their designator's scope) may change those fields and nothing else;
admin and barn_manager edit the whole care profile as before. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token
from core.recovery_care_editors import SOURCE_VERSION

BARN = "barn_cpa"
USERS = {"mgr_cpa": "barn_manager", "own_cpa": "barn_owner", "trainer_cpa": "trainer", "groom_cpa": "groom",
         "groom2_cpa": "groom", "owner_cpa": "horse_owner"}
PROFILE = "/api/horse-ledger/{}/care-profile"
CHANGES = "/api/horse-ledger/{}/care-plan-changes"


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Plan Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet", "trainer_user_id": "trainer_cpa",
                          "owner_id": "owner_cpa", "status": "active"})
    db.horses.insert_one({"id": "h_duke", "barn_id": BARN, "name": "Duke", "status": "active"})
    for hid in ("h_comet", "h_duke"):
        db.horse_care_profiles.insert_one({
            "id": f"hcp_{hid}", "horse_id": hid, "barn_id": BARN,
            "turnout": {"turnout_group": "Mares", "pasture_paddock_assignment": "North", "buddies": "Juno",
                        "grass_restrictions": "Muzzle"},
            "stall_bedding": {"stall_number": "A1", "bedding_type": "shavings"}})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")


def turnout(db, hid):
    return db.horse_care_profiles.find_one({"horse_id": hid})["turnout"]


def test_without_the_switch_only_admin_and_barn_managers_edit_the_ledger(client, db):
    for user in ("own_cpa", "trainer_cpa", "groom_cpa"):
        r = client.patch(PROFILE.format("h_comet"), headers=h(user), json={"turnout": {"turnout_group": "Geldings"}})
        assert r.status_code == 403, (user, r.text)
    assert client.patch(PROFILE.format("h_comet"), headers=h("mgr_cpa"),
                        json={"turnout": {"turnout_group": "Geldings"}}).status_code == 200
    assert client.get(f"/api/horse-ledger/h_comet", headers=h("trainer_cpa")).json()["plan_fields_editor"] is False


def test_a_trainer_changes_only_the_plan_fields_of_horses_on_their_roster(client, db, on):
    r = client.patch(PROFILE.format("h_comet"), headers=h("trainer_cpa"),
                     json={"turnout": {"turnout_group": "Geldings", "buddies": "Juno", "grass_restrictions": "Muzzle"}})
    assert r.status_code == 200, r.text
    # Only the plan field is written; the rest of the section barn management wrote stays.
    assert turnout(db, "h_comet") == {"turnout_group": "Geldings", "pasture_paddock_assignment": "North",
                                      "buddies": "Juno", "grass_restrictions": "Muzzle"}
    audit = db.horse_ledger_audit.find_one({"horse_id": "h_comet", "actor_user_id": "trainer_cpa"})
    assert audit["field_paths"] == ["turnout.turnout_group"]
    other = client.patch(PROFILE.format("h_comet"), headers=h("trainer_cpa"), json={"turnout": {"buddies": "Duke"}})
    assert other.status_code == 403 and other.json()["detail"]["code"] == "plan_fields_only"
    assert "turnout.buddies" in other.json()["detail"]["message"]
    feed = client.patch(PROFILE.format("h_comet"), headers=h("trainer_cpa"), json={"feeding": {"grain_feed_type": "Oats"}})
    assert feed.status_code == 403
    assert client.patch(PROFILE.format("h_duke"), headers=h("trainer_cpa"),
                        json={"turnout": {"turnout_group": "Geldings"}}).status_code == 403  # not on the roster
    assert turnout(db, "h_duke")["turnout_group"] == "Mares"


def test_barn_owners_plan_barn_wide_and_staff_who_carry_out_the_plan_do_not(client, db, on):
    r = client.patch(PROFILE.format("h_duke"), headers=h("own_cpa"), json={"turnout": {"pasture_paddock_assignment": "Drylot"}})
    assert r.status_code == 200, r.text
    assert turnout(db, "h_duke")["pasture_paddock_assignment"] == "Drylot"
    # Whether a barn stall is a QR-094 living location is open for the founder: it stays with barn managers.
    stall = client.patch(PROFILE.format("h_duke"), headers=h("own_cpa"), json={"stall_bedding": {"stall_number": "B4"}})
    assert stall.status_code == 403 and stall.json()["detail"]["code"] == "plan_fields_only"
    assert db.horse_care_profiles.find_one({"horse_id": "h_duke"})["stall_bedding"]["stall_number"] == "A1"
    for user in ("groom_cpa", "owner_cpa"):
        refused = client.patch(PROFILE.format("h_duke"), headers=h(user), json={"turnout": {"turnout_group": "X"}})
        assert refused.status_code in (403, 404), (user, refused.text)
    assert turnout(db, "h_duke")["turnout_group"] == "Mares"


def test_a_designee_plans_within_the_designators_scope(client, db, on):
    assert client.post("/api/turnout-plans/designees", headers=h("trainer_cpa"), json={"user_id": "groom_cpa"}).status_code == 200
    assert client.patch(PROFILE.format("h_comet"), headers=h("groom_cpa"),
                        json={"turnout": {"pasture_paddock_assignment": "South"}}).status_code == 200
    assert client.patch(PROFILE.format("h_duke"), headers=h("groom_cpa"),
                        json={"turnout": {"pasture_paddock_assignment": "South"}}).status_code == 403
    client.post("/api/turnout-plans/designees", headers=h("trainer_cpa"), json={"user_id": "groom_cpa", "revoke": True})
    assert client.patch(PROFILE.format("h_comet"), headers=h("groom_cpa"),
                        json={"turnout": {"pasture_paddock_assignment": "East"}}).status_code == 403
    assert turnout(db, "h_comet")["pasture_paddock_assignment"] == "South"


def test_a_plan_change_by_a_planner_keeps_its_reason_and_only_the_plan_fields(client, db, on):
    body = {"reason": "Moving to the gelding group", "sections": {"turnout": {"turnout_group": "Geldings", "buddies": "Juno"}}}
    r = client.post(CHANGES.format("h_comet"), headers=h("trainer_cpa"), json=body)
    assert r.status_code == 200, r.text
    change = db.care_plan_changes.find_one({"id": r.json()["id"]})
    assert change["sections"] == {"turnout": {"turnout_group": "Geldings"}}
    assert change["previous"] == {"turnout": {"turnout_group": "Mares"}}
    assert change["changed_paths"] == ["turnout.turnout_group"]
    told = client.post(CHANGES.format("h_comet"), headers=h("trainer_cpa"), json={**body, "notify_owner": True})
    assert told.status_code == 403 and db.owner_updates.count_documents({}) == 0
    other = client.post(CHANGES.format("h_comet"), headers=h("trainer_cpa"),
                        json={"reason": "x", "sections": {"turnout": {"grass_restrictions": "None"}}})
    assert other.status_code == 403 and turnout(db, "h_comet")["grass_restrictions"] == "Muzzle"
    nothing = client.post(CHANGES.format("h_comet"), headers=h("trainer_cpa"),
                          json={"reason": "x", "sections": {"turnout": {"buddies": "Juno"}}})
    assert nothing.status_code == 422  # nothing of the plan changes


def test_barn_managers_keep_whole_section_editing(client, db, on):
    r = client.patch(PROFILE.format("h_comet"), headers=h("mgr_cpa"), json={"turnout": {"buddies": "Duke"}})
    assert r.status_code == 200, r.text
    assert turnout(db, "h_comet") == {"buddies": "Duke"}  # the section editor replaces the section, as before


def test_the_ledger_tells_a_planner_which_fields_they_may_change(client, db, on):
    mine = client.get("/api/horse-ledger/h_comet", headers=h("trainer_cpa")).json()
    assert mine["plan_fields_editor"] is True
    assert mine["plan_fields"] == {"turnout": ["pasture_paddock_assignment", "turnout_group"]}
    assert client.get("/api/horse-ledger/h_duke", headers=h("trainer_cpa")).json()["plan_fields_editor"] is False
    assert client.get("/api/horse-ledger/h_comet", headers=h("mgr_cpa")).json()["plan_fields_editor"] is False
    assert client.get("/api/horse-ledger/h_comet", headers=h("groom_cpa")).json()["plan_fields_editor"] is False


def test_the_care_profile_editor_admits_a_planner_for_plan_sections_only(client, db, on):
    def save(user, record, data, rid):
        src = client.get("/api/editor-sources/care_editor_profile", headers=h(user),
                         params={"subject_id": "h_comet", "record_id": record})
        if src.status_code != 200:
            return src
        return client.post("/api/editor-commands/care_editor_profile/save", headers=h(user), json={
            "request_id": rid, "context": {"subject_id": "h_comet", "record_id": record, "source_version": SOURCE_VERSION},
            "base_version": src.json()["source_version"], "data": data})
    ok = save("trainer_cpa", "turnout", {"turnout": {**turnout(db, "h_comet"), "turnout_group": "Ponies"}}, "cpa-req-1")
    assert ok.status_code == 200, ok.text
    assert turnout(db, "h_comet")["turnout_group"] == "Ponies" and turnout(db, "h_comet")["buddies"] == "Juno"
    assert save("trainer_cpa", "feeding", {"feeding": {"grain_feed_type": "Oats"}}, "cpa-req-2").status_code == 403
    assert save("groom_cpa", "turnout", {"turnout": {"turnout_group": "X"}}, "cpa-req-3").status_code == 403
