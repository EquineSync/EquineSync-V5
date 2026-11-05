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
    refused = client.patch(PROFILE.format("h_duke"), headers=h("groom_cpa"), json={"turnout": {"turnout_group": "X"}})
    assert refused.status_code == 403, refused.text  # staff who carry out the plan: refused, not a missing horse
    owner = client.patch(PROFILE.format("h_comet"), headers=h("owner_cpa"), json={"turnout": {"turnout_group": "X"}})
    assert owner.status_code == 403, owner.text  # the horse's own owner reads the plan and asks for a change
    assert turnout(db, "h_duke")["turnout_group"] == "Mares"


def test_the_people_offered_are_the_people_a_designation_accepts(client, db, on):
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": "barn_far",
                           "email_verified": True, "account_status": "active", "role_status": "active"}
                          for uid, role in (("guest_cpa", "groom"), ("boarder_cpa", "groom"))])
    db.account_memberships.insert_many([
        {"id": "mg", "user_id": "guest_cpa", "barn_id": BARN, "account_type": "facility", "membership_status": "active", "role": "groom", "source": "invite"},
        {"id": "mb", "user_id": "boarder_cpa", "barn_id": BARN, "account_type": "facility", "membership_status": "active", "role": "horse_owner", "source": "invite"}])
    people = client.get("/api/turnout-plans/designees/people", headers=h("mgr_cpa"))
    assert people.status_code == 200, people.text
    offered = {p["id"]: p["role"] for p in people.json()}
    assert offered["guest_cpa"] == "groom" and "boarder_cpa" not in offered       # staff here by membership, not a boarder
    assert not {"mgr_cpa", "own_cpa"} & set(offered)                              # operators plan anyway
    for uid in offered:
        added = client.post("/api/turnout-plans/designees", headers=h("mgr_cpa"), json={"user_id": uid})
        assert added.status_code == 200, added.text
    mine = client.get("/api/turnout-plans/designees/people", headers=h("trainer_cpa")).json()
    assert "trainer_cpa" not in [p["id"] for p in mine] and "groom_cpa" in [p["id"] for p in mine]


def test_under_c72_a_designation_has_no_effect_and_the_card_is_told(client, db, on, monkeypatch):
    caps = lambda who: client.get("/api/turnout-plans/designees/capabilities", headers=h(who)).json()
    assert caps("mgr_cpa") == {"enabled": True, "can_designate": True, "superseded": False}
    assert caps("trainer_cpa")["can_designate"] is True and caps("groom_cpa")["can_designate"] is False
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans,trainer_authority")
    assert caps("mgr_cpa") == {"enabled": True, "can_designate": True, "superseded": True}
    assert client.post("/api/turnout-plans/designees", headers=h("trainer_cpa"), json={"user_id": "groom_cpa"}).status_code == 200
    refused = client.patch(PROFILE.format("h_comet"), headers=h("groom_cpa"), json={"turnout": {"pasture_paddock_assignment": "South"}})
    assert refused.status_code == 403                                             # why it's hidden: the designee has no path
    monkeypatch.delenv("FACILITY_FEATURES")
    assert caps("mgr_cpa") == {"enabled": False, "can_designate": False, "superseded": False}


def test_an_operator_ends_one_persons_designation_or_all_of_them(client, db, on):
    add = lambda who: client.post("/api/turnout-plans/designees", headers=h(who), json={"user_id": "groom_cpa"})
    assert add("trainer_cpa").status_code == 200 and add("mgr_cpa").status_code == 200
    live = lambda: sorted(r["designated_by"] for r in db.turnout_plan_designees.find({"user_id": "groom_cpa", "revoked_at": None}))
    assert client.post("/api/turnout-plans/designees", headers=h("mgr_cpa"),
                       json={"user_id": "groom_cpa", "designated_by": "trainer_cpa", "revoke": True}).status_code == 200
    assert live() == ["mgr_cpa"]
    audited = lambda: sorted(r["metadata"]["designated_by"] for r in db.audit_log.find({"action": "turnout_plans.designee_revoked"}))
    assert audited() == ["trainer_cpa"]                                           # the row that ended, not who ended it
    trainer = client.post("/api/turnout-plans/designees", headers=h("trainer_cpa"),
                          json={"user_id": "groom_cpa", "designated_by": "mgr_cpa", "revoke": True})
    assert trainer.status_code == 409 and live() == ["mgr_cpa"]                   # a trainer ends only their own
    assert add("trainer_cpa").status_code == 200
    assert client.post("/api/turnout-plans/designees", headers=h("mgr_cpa"), json={"user_id": "groom_cpa", "revoke": True}).status_code == 200
    assert live() == []
    assert audited() == ["mgr_cpa", "trainer_cpa", "trainer_cpa"]                 # one row per designation ended


def test_only_those_who_designate_can_read_the_people(client, db, on):
    assert client.get("/api/turnout-plans/designees/people", headers=h("groom_cpa")).status_code == 403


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


def test_a_plan_field_sent_unchanged_is_neither_written_nor_recorded(client, db, on):
    r = client.patch(PROFILE.format("h_comet"), headers=h("trainer_cpa"),
                     json={"turnout": {"turnout_group": "Geldings", "pasture_paddock_assignment": "North"}})
    assert r.status_code == 200, r.text
    audit = db.horse_ledger_audit.find_one({"horse_id": "h_comet", "actor_user_id": "trainer_cpa"})
    assert audit["field_paths"] == ["turnout.turnout_group"]  # the location did not move, so none is recorded
    same = client.post(CHANGES.format("h_comet"), headers=h("trainer_cpa"),
                       json={"reason": "No change", "sections": {"turnout": {"turnout_group": "Geldings"}}})
    assert same.status_code == 422 and db.care_plan_changes.count_documents({}) == 0


def test_a_designee_must_still_be_barn_staff_and_their_designator_still_in_role(client, db, on):
    assert client.post("/api/turnout-plans/designees", headers=h("own_cpa"), json={"user_id": "groom2_cpa"}).status_code == 200
    assert client.patch(PROFILE.format("h_duke"), headers=h("groom2_cpa"),
                        json={"turnout": {"turnout_group": "A"}}).status_code == 200
    # The designee's role changes to owner without offboarding: they carry out the plan, they do not edit it.
    db.users.update_one({"id": "groom2_cpa"}, {"$set": {"role": "horse_owner"}})
    USERS["groom2_cpa"] = "horse_owner"
    try:
        assert client.patch(PROFILE.format("h_duke"), headers=h("groom2_cpa"),
                            json={"turnout": {"turnout_group": "B"}}).status_code in (403, 404)
    finally:
        USERS["groom2_cpa"] = "groom"
        db.users.update_one({"id": "groom2_cpa"}, {"$set": {"role": "groom"}})
    # The designator leaves the role: the designation gives nothing.
    db.users.update_one({"id": "own_cpa"}, {"$set": {"role": "groom"}})
    assert client.patch(PROFILE.format("h_duke"), headers=h("groom2_cpa"),
                        json={"turnout": {"turnout_group": "C"}}).status_code == 403
    assert turnout(db, "h_duke")["turnout_group"] == "A"


def test_a_section_stored_as_null_takes_the_plan_field(client, db, on):
    db.horse_care_profiles.update_one({"horse_id": "h_comet"}, {"$set": {"turnout": None}})
    r = client.patch(PROFILE.format("h_comet"), headers=h("trainer_cpa"), json={"turnout": {"turnout_group": "Ponies"}})
    assert r.status_code == 200, r.text
    assert turnout(db, "h_comet") == {"turnout_group": "Ponies"}


def _editor(client, user, adapter, record, data, rid):
    params = {"subject_id": "h_comet", **({"record_id": record} if record else {})}
    src = client.get(f"/api/editor-sources/{adapter}", headers=h(user), params=params)
    assert src.status_code == 200, src.text
    context = {"subject_id": "h_comet", "source_version": SOURCE_VERSION, **({"record_id": record} if record else {})}
    return client.post(f"/api/editor-commands/{adapter}/save", headers=h(user), json={
        "request_id": rid, "context": context, "base_version": src.json()["source_version"], "data": data})


def test_a_planners_plan_change_editor_command_records_only_the_plan(client, db, on):
    r = _editor(client, "trainer_cpa", "care_editor_plan_change", None,
                {"reason": "New group", "sections": {"turnout": {"turnout_group": "Geldings", "buddies": "Juno"}}},
                "cpa-plan-change-1")
    assert r.status_code == 200, r.text
    change = db.care_plan_changes.find_one({"horse_id": "h_comet"})
    assert change["sections"] == {"turnout": {"turnout_group": "Geldings"}}


def test_a_refused_planner_draft_is_rejected_before_its_command_is_claimed(client, db, on):
    r = _editor(client, "trainer_cpa", "care_editor_profile", "turnout",
                {"turnout": {**turnout(db, "h_comet"), "buddies": "Nope"}}, "cpa-refused-1")
    assert r.status_code == 403, r.text
    pending = [row for row in db.registered_editor_command_receipts.find({}) if "cpa-refused-1" in str(row)
               and row.get("state") == "pending"]
    assert pending == []  # nothing claimed and left pending: the editor can show the refusal and let it go
    assert turnout(db, "h_comet")["buddies"] == "Juno"
