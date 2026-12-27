"""FF-17-R009: event duties, attendance agreements, accountable outcomes.

Real app and MongoDB.
"""
from __future__ import annotations

import asyncio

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


def test_the_family_read_says_when_a_duty_keeps_the_agreement(client, event):
    """What the withdrawal refuses: an open duty is unassigned first; a recorded one never can be, even in a section
    switched off afterwards, which the family's duty list no longer shows."""
    ok(plan(client, event, "dy-kb-1", attendance_rule="whole_event"))
    ok(agree(client, event, "dy-kb-2", rider_id="r1", scope="whole_event"))
    assert duties(client, event, "owner_dy")["withdrawal_blocked"] == {}
    ok(assign(client, event, item(duties(client, event), "departure")["id"], {"rider_id": "r1"}, "dy-kb-3"))
    assert duties(client, event, "owner_dy")["withdrawal_blocked"] == {"r1": "assigned_duty"}
    ok(outcome(client, event, item(duties(client, event), "departure")["id"], "dy-kb-4", status="done"))
    view = duties(client, event)
    sections = [{"key": s["key"], "title": s["title"], "enabled": s["key"] != "departure",
                 "items": [{"id": i["id"], "label": i["label"]} for i in s["items"]]} for s in view["sections"]]
    ok(plan(client, event, "dy-kb-5", sections=sections))
    family = duties(client, event, "owner_dy")
    assert family["my_duties"] == [] and family["withdrawal_blocked"] == {"r1": "recorded_duty"}
    refused = agree(client, event, "dy-kb-6", rider_id="r1", scope="withdrawn")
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


# ---------------- issue #1733: who may read and who may sign the work-fee terms ----------------

TERMS = "Grooming at shows: $40/day, Terms v1"


def person(db, monkeypatch, uid, role):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    monkeypatch.setitem(ROLES, uid, role)


def guardian_link(db, uid, scopes=("EVENT_SIGNUP",)):
    db.guardian_links.insert_one({"id": f"gl_{uid}", "barn_id": BARN, "student_profile_id": "sp_teen", "guardian_user_id": uid,
                                  "status": "active", "authority_scopes": list(scopes)})


@pytest.fixture
def teen(client, db, event, monkeypatch):
    """A rider of 13 to 17 with a place, their own login, and two guardians who may each sign them up for events."""
    for uid, role in (("teen", "rider"), ("mum", "parent"), ("dad", "parent")):
        person(db, monkeypatch, uid, role)
    db.student_profiles.insert_one({"id": "sp_teen", "barn_id": BARN, "minor_status": "minor_13_to_17", "linked_user_id": "teen"})
    guardian_link(db, "mum")
    guardian_link(db, "dad")
    db.guardian_workflow_consents.insert_one({
        "id": "gc_mum", "barn_id": BARN, "student_profile_id": "sp_teen", "guardian_user_id": "mum", "workflow": "event_signup",
        "scope_reference": f"training_event:{event['id']}", "policy_version": "event-signup-v1", "status": "granted",
        "effective_at": "2026-01-01T00:00:00+00:00", "expires_at": None, "revoked_at": None})
    db.riders.insert_one({"id": "r_teen", "barn_id": BARN, "full_name": "Teen", "student_profile_id": "sp_teen"})
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h(), json={
        "request_id": "dy-teen-in", "intent": "enter", "rider_id": "r_teen", "horse_id": None,
        "division_id": event["divisions"][0]["id"]}))
    return "r_teen"


def with_terms(client, event):
    ok(plan(client, event, "dy-terms", attendance_rule="whole_event", fee_terms_reference=TERMS))


def sign(client, event, user, rider_id):
    return agree(client, event, f"dy-sign-{user}-{rider_id}", user=user, rider_id=rider_id, scope="whole_event", fee_terms_version=1)


def aged_out(db):
    db.student_profiles.update_one({"id": "sp_teen"}, {"$set": {"minor_status": "adult"}})


def account_is_theirs(db):
    """18, and staff have made the rider's own login the account that pays for them. The rider accepted nothing."""
    aged_out(db)
    db.riders.update_one({"id": "r_teen"}, {"$set": {"account_user_id": "teen"}})


def responsibility(db, payer="teen", **changes):
    aged_out(db)
    db.billing_responsibilities.insert_one({
        "id": f"br_{payer}", "barn_id": BARN, "payer_user_id": payer, "rider_id": "r_teen", "student_profile_id": None, "horse_id": None,
        "status": "active", "version": 1, "accepted_version": 1, "effective_from": "2026-01-01", "effective_through": None, **changes})


def responsibility_is_theirs(db):
    responsibility(db)


def responsibility_names_their_profile(db):
    responsibility(db, rider_id=None, student_profile_id="sp_teen")


def responsibility_is_for_their_own_services(db):
    """The barn's form stores no rider for "The payer's own services"."""
    responsibility(db, rider_id=None)


def responsibility_is_only_offered(db):
    responsibility(db, status="pending", accepted_version=None)


def responsibility_has_ended(db):
    responsibility(db, effective_through="2026-01-31")


def responsibility_is_for_another_rider(db):
    responsibility(db, rider_id="r1")


def responsibility_is_for_a_horse(db):
    responsibility(db, rider_id=None, horse_id="h1")


def agreement(db, payer="teen", **changes):
    aged_out(db)
    db.trainer_billing_agreements.insert_one({"id": f"ta_{payer}", "barn_id": BARN, "program_id": "p1", "status": "active", "versions": [{
        "version": 1, "status": "accepted", "payer_user_id": payer, "accepted_by": payer, "beneficiary": {"kind": "rider", "id": "r_teen"},
        "source_hash": "terms-1", "accepted_source_hash": "terms-1", "effective_from": "2026-01-01", "effective_through": None, **changes}]})


def agreement_is_theirs(db):
    agreement(db)


def agreement_names_their_profile(db):
    agreement(db, beneficiary={"kind": "student", "id": "sp_teen"})


def agreement_is_only_offered(db):
    agreement(db, status="pending", accepted_by=None, accepted_source_hash=None)


def agreement_was_accepted_for_other_terms(db):
    agreement(db, accepted_source_hash="terms-0")


def agreement_was_accepted_by_someone_else(db):
    agreement(db, accepted_by="mum")


def agreement_is_for_another_rider(db):
    agreement(db, beneficiary={"kind": "rider", "id": "r1"})


def both_pay(db):
    """The rider has accepted a responsibility, and one guardian still holds their own accepted agreement."""
    responsibility(db)
    agreement(db, payer="mum")


def both_paid(db):
    responsibility(db)
    agreement(db, payer="mum", effective_through="2026-01-31")


def mum_pays_her_own_services(db):
    responsibility(db)
    responsibility(db, payer="mum", rider_id=None)


def mum_holds_the_account(db):
    responsibility(db)
    db.riders.update_one({"id": "r_teen"}, {"$set": {"account_user_id": "mum"}})


def an_archived_row(db, **fields):
    db.riders.insert_one({"id": "r_old", "barn_id": BARN, "full_name": "Teen", "student_profile_id": "sp_teen",
                          "archived_at": "2026-06-01T00:00:00+00:00", **fields})


def dads_account_is_on_an_archived_row(db):
    """An ended row bills no one, so it keeps no guardian in."""
    responsibility(db)
    an_archived_row(db, account_user_id="dad")


def responsibility_names_an_archived_row(db):
    """Nor does a responsibility for an ended row hand anything over."""
    an_archived_row(db)
    responsibility(db, rider_id="r_old")


def aged_out_scope_missing(db):
    aged_out(db)
    scope_missing(db)


def aged_out_without_guardians(db):
    aged_out(db)
    db.guardian_links.update_many({"student_profile_id": "sp_teen"}, {"$set": {"status": "revoked"}})


def scope_missing(db):
    db.guardian_links.update_one({"id": "gl_mum"}, {"$set": {"authority_scopes": ["LESSON_PARTICIPATION"]}})


def link_ended(db):
    db.guardian_links.update_one({"id": "gl_mum"}, {"$set": {"status": "revoked"}})


NOBODY = {"may_read_fee_terms": False, "may_sign": False, "needs_own_billing": False}
BOTH = {"may_read_fee_terms": True, "may_sign": True, "needs_own_billing": False}
WAITS = {**NOBODY, "needs_own_billing": True}  # an adult rider, before they take over their own billing


@pytest.mark.parametrize("reader,rider_id,change,access,status", [
    ("owner_dy", "r1", None, BOTH, 200),               # an adult rider's own account
    ("mum", "r_teen", None, BOTH, 200),                # a minor's guardian
    ("dad", "r_teen", None, BOTH, 200),                # and their other guardian
    ("teen", "r_teen", None, NOBODY, 403),             # the minor's own login
    ("mum", "r_teen", aged_out, BOTH, 200),            # turning 18 changes nothing here by itself
    ("dad", "r_teen", aged_out, BOTH, 200),
    ("teen", "r_teen", aged_out, WAITS, 403),
    ("mum", "r_teen", aged_out_scope_missing, NOBODY, 403),   # nor does it widen a guardian's authority
    ("teen", "r_teen", account_is_theirs, WAITS, 403),        # an account staff set hands nothing over
    ("mum", "r_teen", account_is_theirs, BOTH, 200),
    ("teen", "r_teen", responsibility_is_theirs, BOTH, 200),  # the rider signs once they have accepted their own billing
    ("mum", "r_teen", responsibility_is_theirs, NOBODY, 403), # and only then does the guardian stop
    ("teen", "r_teen", responsibility_names_their_profile, BOTH, 200),
    ("teen", "r_teen", responsibility_is_for_their_own_services, BOTH, 200),
    ("mum", "r_teen", responsibility_is_for_their_own_services, NOBODY, 403),
    ("teen", "r_teen", agreement_is_theirs, BOTH, 200),
    ("mum", "r_teen", agreement_is_theirs, NOBODY, 403),
    ("teen", "r_teen", agreement_names_their_profile, BOTH, 200),
    ("teen", "r_teen", both_pay, BOTH, 200),                  # while a guardian still pays too, both may
    ("mum", "r_teen", both_pay, BOTH, 200),
    ("dad", "r_teen", both_pay, NOBODY, 403),                 # but not the guardian who pays nothing
    ("mum", "r_teen", both_paid, NOBODY, 403),                # nor one whose own agreement has ended
    ("mum", "r_teen", mum_pays_her_own_services, NOBODY, 403),
    ("mum", "r_teen", mum_holds_the_account, BOTH, 200),      # the account keeps a guardian in, never puts one out
    ("dad", "r_teen", mum_holds_the_account, NOBODY, 403),
    ("dad", "r_teen", dads_account_is_on_an_archived_row, NOBODY, 403),
    ("teen", "r_teen", responsibility_names_an_archived_row, WAITS, 403),
    ("mum", "r_teen", responsibility_names_an_archived_row, BOTH, 200),
    *[(who, "r_teen", nothing_accepted, access, status)
      for nothing_accepted in (responsibility_is_only_offered, responsibility_has_ended, responsibility_is_for_another_rider,
                               responsibility_is_for_a_horse, agreement_is_only_offered, agreement_was_accepted_for_other_terms,
                               agreement_was_accepted_by_someone_else, agreement_is_for_another_rider)
      for who, access, status in (("mum", BOTH, 200), ("teen", WAITS, 403))],
    ("teen", "r_teen", aged_out_without_guardians, BOTH, 200),          # an adult with no guardian signs for themselves
    ("mum", "r_teen", scope_missing, NOBODY, 403),     # a guardian not trusted with event sign-up
    ("mum", "r_teen", link_ended, None, 404),          # a guardian whose link has ended has no rider here at all
    ("owner2_dy", "r_teen", None, None, 404),          # nor does another family
])
def test_the_read_says_who_may_read_and_sign_and_the_write_agrees(client, db, event, teen, reader, rider_id, change, access, status):
    with_terms(client, event)
    if change:
        change(db)
    view = duties(client, event, reader)
    assert view["my_riders"].get(rider_id) == access
    # The family's screen relies on this: only a reader of the terms may agree to them, for every rider in the answer.
    assert all(a["may_read_fee_terms"] for a in view["my_riders"].values() if a["may_sign"]), view["my_riders"]
    assert sign(client, event, reader, rider_id).status_code == status
    signed = db.training_event_duties.find_one({"event_id": event["id"]})["agreements"]
    assert (rider_id in signed) is bool(access and access["may_sign"]) is (status == 200)


@pytest.mark.parametrize("reader,change", [("teen", None), ("teen", aged_out), ("groom_dy", None), ("mum", responsibility_is_theirs), ("mum", scope_missing), ("mum", link_ended)])
def test_the_terms_reach_only_a_reader_who_may_read_them(client, db, event, teen, reader, change):
    with_terms(client, event)
    if change:
        change(db)
    view = duties(client, event, reader)
    assert view["fee_terms"] is None and view["fee_terms_withheld"] is True
    assert TERMS not in str(view)


@pytest.mark.parametrize("reader,change", [("owner_dy", None), ("mum", None), ("dad", None), ("mum", aged_out), ("teen", responsibility_is_theirs)])
def test_a_reader_who_may_read_the_terms_gets_their_text_and_version(client, db, event, teen, reader, change):
    with_terms(client, event)
    if change:
        change(db)
    view = duties(client, event, reader)
    assert view["fee_terms"] == {"reference": TERMS, "version": 1} and view["fee_terms_withheld"] is False


def test_an_event_without_terms_withholds_nothing(client, event, teen):
    ok(plan(client, event, "dy-no-terms", attendance_rule="whole_event"))
    view = duties(client, event, "teen")
    assert view["fee_terms"] is None and view["fee_terms_withheld"] is False
    # Attendance alone follows the same rule: the guardian agrees, not the minor.
    assert view["my_riders"] == {"r_teen": NOBODY} and duties(client, event, "mum")["my_riders"] == {"r_teen": BOTH}


def test_a_rider_with_no_place_or_an_event_that_asks_no_attendance_cannot_be_signed_for(client, db, event):
    db.riders.insert_one({"id": "r3", "barn_id": BARN, "full_name": "Cy", "minor_status": "adult", "account_user_id": "owner_dy"})
    with_terms(client, event)
    view = duties(client, event, "owner_dy")["my_riders"]
    assert view == {"r1": BOTH, "r3": {**BOTH, "may_sign": False}}
    assert sign(client, event, "owner_dy", "r3").status_code == 422
    ok(plan(client, event, "dy-none", attendance_rule="none"))
    assert duties(client, event, "owner_dy")["my_riders"]["r1"] == {**BOTH, "may_sign": False}
    refused = sign(client, event, "owner_dy", "r1")
    assert refused.status_code == 409 and code(refused) == "attendance_not_asked"


def test_the_answer_after_signing_carries_the_same_access(client, event, teen):
    with_terms(client, event)
    signed = ok(sign(client, event, "mum", "r_teen"))
    assert signed["my_riders"] == {"r_teen": BOTH} and signed["fee_terms"]["reference"] == TERMS
    assert signed["my_agreements"]["r_teen"]["fee_terms_version"] == 1


def test_only_a_reader_of_the_terms_learns_which_version_an_agreement_was_for(client, event, teen):
    with_terms(client, event)
    ok(sign(client, event, "mum", "r_teen"))
    assert duties(client, event, "mum")["my_agreements"]["r_teen"]["fee_terms_version"] == 1
    seen = duties(client, event, "teen")["my_agreements"]["r_teen"]
    assert seen["scope"] == "whole_event" and "fee_terms_version" not in seen


def test_staff_read_the_terms_and_still_cannot_sign_them(client, event, teen):
    with_terms(client, event)
    view = duties(client, event)
    assert view["fee_terms"] == {"reference": TERMS, "version": 1} and "my_riders" not in view
    refused = sign(client, event, "trainer_dy", "r_teen")
    assert refused.status_code == 409 and code(refused) == "family_accepts_terms"


def test_a_parent_can_withdraw_until_the_adult_rider_takes_over_the_billing(client, db, event, teen):
    with_terms(client, event)
    aged_out(db)
    ok(sign(client, event, "mum", "r_teen"))
    assert agree(client, event, "dy-wd-1", user="teen", rider_id="r_teen", scope="withdrawn").status_code == 403
    ok(agree(client, event, "dy-wd-2", user="mum", rider_id="r_teen", scope="withdrawn"))
    responsibility_is_theirs(db)
    ok(sign(client, event, "teen", "r_teen"))
    assert agree(client, event, "dy-wd-3", user="mum", rider_id="r_teen", scope="withdrawn").status_code == 403
    ok(agree(client, event, "dy-wd-4", user="teen", rider_id="r_teen", scope="withdrawn"))


def test_a_refused_adult_rider_is_told_how_to_take_over_and_a_guardian_is_not(client, db, event, teen):
    with_terms(client, event)
    step = "Ask your barn to send you a billing responsibility. You accept it on My Bills."
    assert step not in sign(client, event, "teen", "r_teen").json()["detail"]  # a minor has nothing to take over
    responsibility_is_theirs(db)
    assert step not in sign(client, event, "mum", "r_teen").json()["detail"]
    db.billing_responsibilities.delete_many({})
    assert sign(client, event, "teen", "r_teen").json()["detail"].endswith(step)


def mum_holds_another_riders_account(db):
    responsibility(db)
    db.riders.update_one({"id": "r1"}, {"$set": {"account_user_id": "mum"}})


def mum_holds_the_account_in_another_barn(db):
    responsibility(db)
    db.riders.insert_one({"id": "r_away", "barn_id": "barn_away", "full_name": "Teen", "student_profile_id": "sp_teen", "account_user_id": "mum"})


@pytest.mark.parametrize("change,stops", [
    (aged_out, {"mum": False, "dad": False}),
    (account_is_theirs, {"mum": False, "dad": False}),
    (responsibility_is_theirs, {"mum": True, "dad": True}),
    (both_pay, {"mum": False, "dad": True}),
    (mum_holds_the_account, {"mum": False, "dad": True}),   # the barn bills her: a job that asks only this keeps her too
    (mum_holds_another_riders_account, {"mum": True, "dad": True}),
    (mum_holds_the_account_in_another_barn, {"mum": True, "dad": True}),
    (dads_account_is_on_an_archived_row, {"mum": True, "dad": True}),
    (responsibility_names_an_archived_row, {"mum": False, "dad": False}),
])
def test_the_shared_rule_says_which_guardians_stop(client, db, event, teen, change, stops):
    from core import db as database, rider_billing
    change(db)
    student = db.student_profiles.find_one({"id": "sp_teen"}, {"_id": 0})
    assert {who: client.portal.call(rider_billing.guardian_stops, database.db, BARN, student, who) for who in stops} == stops


@pytest.mark.parametrize("change,keeps", [
    (lambda db: None, {"mum": True, "dad": True}),        # a rider under 18: every guardian keeps
    (aged_out, {"mum": True, "dad": True}),               # 18, and the rider has taken over nothing
    (responsibility_is_theirs, {"mum": False, "dad": False}),
    (both_pay, {"mum": True, "dad": False}),              # a guardian who still pays part keeps their place
])
def test_a_guardian_who_still_pays_for_an_adult_rider_keeps_everything_but_the_messages(client, db, event, teen, change, keeps):
    """The rule each training read asks once a guardian's link is no longer ended at 18."""
    from core import db as database, rider_billing
    change(db)
    student = db.student_profiles.find_one({"id": "sp_teen"}, {"_id": 0})
    assert {who: client.portal.call(rider_billing.guardian_keeps, database.db, BARN, student, who) for who in keeps} == keeps


@pytest.mark.parametrize("broken", ["users", "riders", "billing_responsibilities", "trainer_billing_agreements"])
def test_a_failed_read_of_who_pays_raises_and_never_answers(broken):
    from core import rider_billing

    class Rows:
        def __init__(self, name):
            self.name = name

        def find(self, *args, **kwargs):
            return self

        async def to_list(self, length=None):
            if self.name == broken:
                raise ConnectionError(self.name)
            return []

    class Store(dict):
        __getattr__ = __missing__ = lambda self, name: Rows(name)

    student = {"id": "sp_teen", "linked_user_id": "teen"}
    for asked in (rider_billing.taken_over(Store(), BARN, student), rider_billing.guardian_stops(Store(), BARN, student, "mum")):
        with pytest.raises(ConnectionError):
            asyncio.run(asked)


def test_a_failed_read_of_the_billed_account_raises(monkeypatch):
    """Past the payers (the rider has taken over, and this guardian pays nothing), only the rider rows decide."""
    from core import rider_billing

    async def payers(db, barn_id, student):
        return {"teen"}

    monkeypatch.setattr(rider_billing, "accepted_payers", payers)
    asked = []

    class Rows:
        def __init__(self, name):
            self.name = name

        def find(self, query, *args, **kwargs):
            asked.append((self.name, query.get("account_user_id")))
            return self

        async def to_list(self, length=None):
            if self.name == "riders":
                raise ConnectionError(self.name)
            return []

    class Store(dict):
        __getattr__ = __missing__ = lambda self, name: Rows(name)

    with pytest.raises(ConnectionError):
        asyncio.run(rider_billing.guardian_stops(Store(), BARN, {"id": "sp_teen", "linked_user_id": "teen"}, "mum"))
    assert ("riders", "mum") in asked
