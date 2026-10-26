"""FF-17-R009: event duties, attendance agreements, accountable outcomes.

Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from core import training_events as te
from core.auth import create_token

BARN = "barn_dy"
ROOT = "/api/training-events"
ROLES = {"trainer_dy": "trainer", "groom_dy": "groom", "owner_dy": "horse_owner", "owner2_dy": "horse_owner"}


def h(user="trainer_dy"):
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], BARN)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def code(response):
    return response.json()["detail"]["code"]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "events")


@pytest.fixture
def db(isolated_app_database):
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "DY Barn", "status": "active"})
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active"})
    d.riders.insert_many([{"id": "r1", "barn_id": BARN, "full_name": "Ada", "minor_status": "adult", "account_user_id": "owner_dy"},
                          {"id": "r2", "barn_id": BARN, "full_name": "Bea", "minor_status": "adult", "account_user_id": "owner2_dy"}])
    d.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Horse 1"}, {"id": "h2", "barn_id": BARN, "name": "Horse 2"}])
    return d


@pytest.fixture
def event(client, db, on):
    made = ok(client.post(ROOT, headers=h(), json={"request_id": "dy-event", "title": "Show", "divisions": [{"name": "Open"}]}))
    opened = ok(client.post(f"{ROOT}/{made['id']}/status", headers=h(), json={"request_id": "dy-open", "version": made["version"], "status": "open"}))
    for n in (1, 2):
        ok(client.post(f"{ROOT}/{opened['id']}/entries", headers=h(), json={
            "request_id": f"dy-entry-{n}", "intent": "enter", "rider_id": f"r{n}", "horse_id": f"h{n}", "division_id": opened["divisions"][0]["id"]}))
    return opened


def duties(client, event, user="trainer_dy"):
    return ok(client.get(f"{ROOT}/{event['id']}/duties", headers=h(user)))


def plan(client, event, rid, **body):
    current = duties(client, event)
    return client.put(f"{ROOT}/{event['id']}/duties/plan", headers=h(), json={"request_id": rid, "version": current["version"], **body})


def agree(client, event, rid, user="owner_dy", **body):
    current = duties(client, event)
    return client.post(f"{ROOT}/{event['id']}/duties/attendance", headers=h(user), json={"request_id": rid, "version": current["version"], **body})


def item(view, section, index=0):
    return next(s for s in view["sections"] if s["key"] == section)["items"][index]


def assign(client, event, item_id, assignee, rid):
    current = duties(client, event)
    return client.post(f"{ROOT}/{event['id']}/duties/items/{item_id}/assign", headers=h(),
                       json={"request_id": rid, "version": current["version"], "assignee": assignee})


def outcome(client, event, item_id, rid, user="trainer_dy", **body):
    current = duties(client, event, user)
    return client.post(f"{ROOT}/{event['id']}/duties/items/{item_id}/outcome", headers=h(user),
                       json={"request_id": rid, "version": current["version"], **body})


def test_default_sections_cover_arrival_departure_and_home_return(client, event):
    view = duties(client, event)
    assert [s["key"] for s in view["sections"]] == ["arrival", "departure", "home_return"]
    assert [i["label"] for i in next(s for s in view["sections"] if s["key"] == "home_return")["items"]] == [
        "Unload horses", "Feed and water", "Put away tack", "Clean out the trailer"]
    assert view["attendance_rule"] == "none" and view["summary"]["open"] == 8 and view["version"] == 0


def test_a_section_can_be_switched_off_and_items_edited(client, event):
    view = duties(client, event)
    sections = [{"key": s["key"], "title": s["title"], "enabled": s["key"] != "departure",
                 "items": [{"id": i["id"], "label": i["label"]} for i in s["items"]]} for s in view["sections"]]
    sections[0]["items"].append({"label": "Collect numbers"})
    after = ok(plan(client, event, "dy-plan-1", sections=sections))
    assert after["summary"]["open"] == 8 and len(item(after, "arrival", 3)["id"]) > 4


def test_attendance_follows_the_rule(client, event):
    refused = agree(client, event, "dy-a-0", rider_id="r1", scope="whole_event")
    assert refused.status_code == 409 and code(refused) == "attendance_not_asked"
    ok(plan(client, event, "dy-rule-1", attendance_rule="sections"))
    ok(agree(client, event, "dy-a-1", rider_id="r1", scope="sections", sections=["arrival"]))
    view = duties(client, event)
    ok(assign(client, event, item(view, "arrival")["id"], {"rider_id": "r1"}, "dy-as-1"))
    refused = assign(client, event, item(view, "home_return")["id"], {"rider_id": "r1"}, "dy-as-2")
    assert refused.status_code == 409 and code(refused) == "attendance_not_agreed"
    ok(plan(client, event, "dy-rule-2", attendance_rule="whole_event"))
    refused = assign(client, event, item(view, "arrival", 1)["id"], {"rider_id": "r1"}, "dy-as-3")
    assert refused.status_code == 409  # a section agreement no longer counts
    ok(agree(client, event, "dy-a-2", rider_id="r1", scope="whole_event"))
    ok(assign(client, event, item(view, "home_return")["id"], {"rider_id": "r1"}, "dy-as-4"))


def test_changed_fee_terms_need_a_fresh_agreement(client, event):
    ok(plan(client, event, "dy-fee-1", attendance_rule="sections", fee_terms_reference="Grooming at shows: $40/day, Terms v1"))
    missing = agree(client, event, "dy-f-1", rider_id="r1", scope="sections", sections=["arrival"])
    assert missing.status_code == 409 and code(missing) == "fee_terms_changed"
    ok(agree(client, event, "dy-f-2", rider_id="r1", scope="sections", sections=["arrival"], fee_terms_version=1))
    ok(plan(client, event, "dy-fee-2", fee_terms_reference="Grooming at shows: $45/day, Terms v2"))
    view = duties(client, event)
    assert view["fee_terms"] == {"reference": "Grooming at shows: $45/day, Terms v2", "version": 2}
    refused = assign(client, event, item(view, "arrival")["id"], {"rider_id": "r1"}, "dy-f-3")
    assert refused.status_code == 409 and code(refused) == "attendance_not_agreed"


@pytest.mark.parametrize("assignee,status", [({"user_id": "groom_dy"}, 200), ({"user_id": "owner_dy"}, 422), ({"user_id": "nobody"}, 422),
                                             ({"rider_id": "r1"}, 409), ({"name": "Someone"}, 422)])
def test_assignments_are_accountable_people(client, event, assignee, status):
    view = duties(client, event)
    assert assign(client, event, item(view, "arrival")["id"], assignee, "dy-who").status_code == status


def test_outcomes_need_an_assignee_and_unfinished_duties_stay_open(client, db, event):
    view = duties(client, event)
    first = item(view, "home_return")["id"]
    unassigned = outcome(client, event, first, "dy-o-1", status="done")
    assert unassigned.status_code == 409 and code(unassigned) == "duty_unassigned"
    ok(assign(client, event, first, {"user_id": "groom_dy"}, "dy-o-2"))
    no_evidence = outcome(client, event, first, "dy-o-3", status="not_done")
    assert no_evidence.status_code == 422
    ok(outcome(client, event, first, "dy-o-4", status="done", evidence="Unloaded 18:40"))
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"status": "cancelled"}})
    after = duties(client, event)
    assert after["summary"] == {"open": 7, "done": 1, "not_done": 0, "unassigned": 7}


def test_families_record_their_riders_duties_once_and_staff_correct(client, event):
    ok(plan(client, event, "dy-fam-1", attendance_rule="sections"))
    ok(agree(client, event, "dy-fam-2", rider_id="r1", scope="sections", sections=["home_return"]))
    view = duties(client, event)
    duty = item(view, "home_return", 1)["id"]
    ok(assign(client, event, duty, {"rider_id": "r1"}, "dy-fam-3"))
    stranger = outcome(client, event, duty, "dy-fam-4", user="owner2_dy", status="done")
    assert stranger.status_code == 404
    ok(outcome(client, event, duty, "dy-fam-5", user="owner_dy", status="done", evidence="Fed at 19:00"))
    again = outcome(client, event, duty, "dy-fam-6", user="owner_dy", status="not_done", evidence="oops")
    assert again.status_code == 409 and code(again) == "duty_recorded"
    ok(outcome(client, event, duty, "dy-fam-7", status="not_done", evidence="Hay not given; corrected by trainer"))
    assert item(duties(client, event), "home_return", 1)["status"] == "not_done"


def test_families_see_only_their_own_duties_and_agreements(client, event):
    ok(plan(client, event, "dy-v-1", attendance_rule="sections"))
    ok(agree(client, event, "dy-v-2", rider_id="r1", scope="sections", sections=["arrival"]))
    ok(agree(client, event, "dy-v-3", user="owner2_dy", rider_id="r2", scope="sections", sections=["departure"]))
    view = duties(client, event)
    ok(assign(client, event, item(view, "arrival")["id"], {"rider_id": "r1"}, "dy-v-4"))
    ok(assign(client, event, item(view, "departure")["id"], {"rider_id": "r2"}, "dy-v-5"))
    mine = duties(client, event, user="owner_dy")
    assert [d["rider_id"] for d in mine["my_duties"]] == ["r1"] and list(mine["my_agreements"]) == ["r1"]
    assert "r2" not in str(mine) and "agreements" not in mine
    assert agree(client, event, "dy-v-6", user="owner_dy", rider_id="r2", scope="whole_event").status_code == 404


def test_removing_an_assigned_duty_is_refused(client, event):
    view = duties(client, event)
    first = item(view, "arrival")
    ok(assign(client, event, first["id"], {"user_id": "groom_dy"}, "dy-rm-1"))
    view = duties(client, event)
    sections = [{"key": s["key"], "title": s["title"], "enabled": True,
                 "items": [{"id": i["id"], "label": i["label"]} for i in s["items"] if i["id"] != first["id"]]} for s in view["sections"]]
    refused = plan(client, event, "dy-rm-2", sections=sections)
    assert refused.status_code == 409 and code(refused) == "duty_in_use"


def test_duty_steps_are_versioned_and_idempotent(client, event):
    body = {"request_id": "dy-idem", "version": 0, "attendance_rule": "sections"}
    first = ok(client.put(f"{ROOT}/{event['id']}/duties/plan", headers=h(), json=body))
    again = ok(client.put(f"{ROOT}/{event['id']}/duties/plan", headers=h(), json=body))
    assert first["version"] == again["version"] == 1
    reused = client.put(f"{ROOT}/{event['id']}/duties/plan", headers=h(), json={**body, "attendance_rule": "whole_event"})
    assert reused.status_code == 409 and code(reused) == "request_id_reused"
    stale = client.put(f"{ROOT}/{event['id']}/duties/plan", headers=h(), json={"request_id": "dy-stale", "version": 0, "attendance_rule": "none"})
    assert stale.status_code == 409 and code(stale) == "duties_changed"


def test_participants_cannot_plan_or_assign(client, event):
    assert client.put(f"{ROOT}/{event['id']}/duties/plan", headers=h("owner_dy"),
                      json={"request_id": "dy-p-1", "version": 0, "attendance_rule": "sections"}).status_code == 403



def test_two_first_saves_never_overwrite_each_other(client, db, event, mongo_url):
    import asyncio
    from fastapi import HTTPException
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import training_event_duties as dy
    trainer = {"id": "trainer_dy", "role": "trainer", "barn_id": BARN}

    async def race():
        motor = AsyncIOMotorClient(mongo_url)
        try:
            mdb = motor[db.name]
            async def one(rid, rule):
                try:
                    await dy.set_plan(mdb, trainer, event["id"], {"request_id": rid, "version": 0, "attendance_rule": rule})
                    return "ok"
                except HTTPException as exc:
                    return exc.detail["code"]
            return await asyncio.gather(one("dy-race-a", "sections"), one("dy-race-b", "whole_event"))
        finally:
            motor.close()

    outcomes = asyncio.run(race())
    stored = db[dy.DUTIES].find_one({"event_id": event["id"]})
    assert sorted(outcomes) == ["duties_changed", "ok"] and stored["version"] == 1
    winner = "sections" if outcomes[0] == "ok" else "whole_event"
    assert stored["attendance_rule"] == winner


def test_a_stale_first_save_cannot_overwrite_a_record_created_meanwhile(client, db, event, monkeypatch):
    from core import training_event_duties as dy
    ok(plan(client, event, "dy-made", attendance_rule="whole_event"))
    original = dy._load

    async def stale_load(db_, user, event_id):
        found_event, _ = await original(db_, user, event_id)
        return found_event, dy.default_record(found_event)  # read before the other save landed
    monkeypatch.setattr(dy, "_load", stale_load)
    refused = client.put(f"{ROOT}/{event['id']}/duties/plan", headers=h(),
                         json={"request_id": "dy-stale-first", "version": 0, "attendance_rule": "none"})
    assert refused.status_code == 409 and code(refused) == "duties_changed"
    assert db[dy.DUTIES].find_one({"event_id": event["id"]})["attendance_rule"] == "whole_event"


def test_clearing_and_resetting_fee_terms_never_reuses_a_version(client, event):
    ok(plan(client, event, "dy-fr-1", attendance_rule="sections", fee_terms_reference="Terms A"))
    ok(agree(client, event, "dy-fr-2", rider_id="r1", scope="sections", sections=["arrival"], fee_terms_version=1))
    ok(plan(client, event, "dy-fr-3", fee_terms_reference=None))
    ok(plan(client, event, "dy-fr-4", fee_terms_reference="Terms B"))
    view = duties(client, event)
    assert view["fee_terms"] == {"reference": "Terms B", "version": 2}
    assert [(h_["version"], h_["reference"]) for h_ in view["fee_terms_history"]] == [(1, "Terms A"), (2, "Terms B")]
    refused = assign(client, event, item(view, "arrival")["id"], {"rider_id": "r1"}, "dy-fr-5")
    assert refused.status_code == 409 and code(refused) == "attendance_not_agreed"
    stale = agree(client, event, "dy-fr-6", rider_id="r1", scope="sections", sections=["arrival"], fee_terms_version=1)
    assert stale.status_code == 409 and code(stale) == "fee_terms_changed"


def test_staff_cannot_accept_fee_terms_for_a_family(client, event):
    ok(plan(client, event, "dy-sf-1", attendance_rule="sections", fee_terms_reference="Terms A"))
    refused = agree(client, event, "dy-sf-2", user="trainer_dy", rider_id="r1", scope="sections", sections=["arrival"], fee_terms_version=1)
    assert refused.status_code == 409 and code(refused) == "family_accepts_terms"
    ok(plan(client, event, "dy-sf-3", fee_terms_reference=None))
    ok(agree(client, event, "dy-sf-4", user="trainer_dy", rider_id="r1", scope="whole_event"))
    assert duties(client, event)["agreements"]["r1"]["agreed_by_role"] == "staff"


def test_only_placed_riders_agree_and_a_withdrawn_place_cannot_be_assigned(client, db, event):
    db.riders.insert_one({"id": "r3", "barn_id": BARN, "full_name": "Cy", "minor_status": "adult", "account_user_id": "owner_dy"})
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h(), json={
        "request_id": "dy-int-3", "intent": "interest", "rider_id": "r3", "horse_id": None, "division_id": event["divisions"][0]["id"]}))
    ok(plan(client, event, "dy-pl-1", attendance_rule="whole_event"))
    assert agree(client, event, "dy-pl-2", rider_id="r3", scope="whole_event").status_code == 422
    ok(agree(client, event, "dy-pl-3", rider_id="r1", scope="whole_event"))
    entry = next(e for e in ok(client.get(f"{ROOT}/{event['id']}", headers=h()))["entries"] if e["rider_id"] == "r1")
    ok(client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/withdraw", headers=h(),
                   json={"request_id": "dy-pl-4", "version": entry["version"], "reason": "Lame"}))
    refused = assign(client, event, item(duties(client, event), "arrival")["id"], {"rider_id": "r1"}, "dy-pl-5")
    assert refused.status_code == 409 and code(refused) == "attendance_not_agreed"


def test_an_agreement_with_assigned_duties_cannot_be_withdrawn(client, event):
    ok(plan(client, event, "dy-aw-1", attendance_rule="whole_event"))
    ok(agree(client, event, "dy-aw-2", rider_id="r1", scope="whole_event"))
    ok(assign(client, event, item(duties(client, event), "arrival")["id"], {"rider_id": "r1"}, "dy-aw-3"))
    refused = agree(client, event, "dy-aw-4", rider_id="r1", scope="withdrawn")
    assert refused.status_code == 409 and code(refused) == "agreement_in_use"


def test_a_section_with_open_assigned_duties_cannot_be_switched_off(client, event):
    view = duties(client, event)
    ok(assign(client, event, item(view, "arrival")["id"], {"user_id": "groom_dy"}, "dy-off-1"))
    view = duties(client, event)
    sections = [{"key": s["key"], "title": s["title"], "enabled": s["key"] != "arrival",
                 "items": [{"id": i["id"], "label": i["label"]} for i in s["items"]]} for s in view["sections"]]
    refused = plan(client, event, "dy-off-2", sections=sections)
    assert refused.status_code == 409 and code(refused) == "duty_in_use"


def test_a_minors_own_login_cannot_agree_but_the_guardian_can(client, db, event):
    db.users.insert_one({"id": "teen_dy", "email": "teen_dy@example.test", "full_name": "Teen", "role": "rider", "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    db.users.insert_one({"id": "guardian_dy", "email": "g_dy@example.test", "full_name": "Guardian", "role": "parent", "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    ROLES.update({"teen_dy": "rider", "guardian_dy": "parent"})
    db.student_profiles.insert_one({"id": "sp_teen_dy", "barn_id": BARN, "minor_status": "minor_13_to_17", "linked_user_id": "teen_dy"})
    db.guardian_links.insert_one({"id": "gl_dy", "barn_id": BARN, "student_profile_id": "sp_teen_dy", "guardian_user_id": "guardian_dy",
                                  "status": "active", "authority_scopes": ["EVENT_SIGNUP"]})
    db.guardian_workflow_consents.insert_one({"id": "gc_dy", "barn_id": BARN, "student_profile_id": "sp_teen_dy", "guardian_user_id": "guardian_dy",
                                              "workflow": "event_signup", "scope_reference": f"training_event:{event['id']}",
                                              "policy_version": "event-signup-v1", "status": "granted",
                                              "effective_at": "2026-01-01T00:00:00+00:00", "expires_at": None, "revoked_at": None})
    db.riders.insert_one({"id": "r_teen", "barn_id": BARN, "full_name": "Teen", "student_profile_id": "sp_teen_dy"})
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h(), json={
        "request_id": "dy-teen-entry", "intent": "enter", "rider_id": "r_teen", "horse_id": None, "division_id": event["divisions"][0]["id"]}))
    ok(plan(client, event, "dy-teen-1", attendance_rule="whole_event"))
    assert agree(client, event, "dy-teen-2", user="teen_dy", rider_id="r_teen", scope="whole_event").status_code == 403
    ok(agree(client, event, "dy-teen-3", user="guardian_dy", rider_id="r_teen", scope="whole_event"))


@pytest.mark.parametrize("sections", [[["arrival"]], [{}], [], ["nope"]])
def test_malformed_section_choices_are_refused(client, event, sections):
    ok(plan(client, event, "dy-ms-1", attendance_rule="sections"))
    assert agree(client, event, "dy-ms-2", rider_id="r1", scope="sections", sections=sections).status_code == 422


def test_families_get_not_found_for_a_draft_event(client, db, event):
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"status": "draft"}})
    response = client.post(f"{ROOT}/{event['id']}/duties/attendance", headers=h("owner_dy"),
                           json={"request_id": "dy-draft", "version": 99, "rider_id": "r1", "scope": "whole_event"})
    assert response.status_code == 404


def test_a_staff_correction_keeps_the_earlier_outcome_and_snapshots_terms(client, db, event):
    ok(plan(client, event, "dy-sn-1", attendance_rule="whole_event", fee_terms_reference="Terms A"))
    ok(agree(client, event, "dy-sn-2", rider_id="r1", scope="whole_event", fee_terms_version=1))
    duty = item(duties(client, event), "departure")["id"]
    ok(assign(client, event, duty, {"rider_id": "r1"}, "dy-sn-3"))
    assert item(duties(client, event), "departure")["assignee"] == {"rider_id": "r1", "fee_terms_version": 1}
    ok(outcome(client, event, duty, "dy-sn-4", user="owner_dy", status="done", evidence="Packed"))
    ok(outcome(client, event, duty, "dy-sn-5", status="not_done", evidence="Saddle left behind"))
    after = item(duties(client, event), "departure")
    assert after["status"] == "not_done" and after["previous_outcomes"][0]["status"] == "done"
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"status": "cancelled"}})
    refused = assign(client, event, item(duties(client, event), "arrival")["id"], {"user_id": "groom_dy"}, "dy-sn-6")
    assert refused.status_code == 409 and code(refused) == "event_cancelled"
