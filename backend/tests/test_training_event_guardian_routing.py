"""FF-17-R005: guardian-first routing for training event entries.

Real app and MongoDB. Guardian authority and consent come only from Identity's
guardian_links and guardian_workflow_consents rows, read by the central guard.
"""
from __future__ import annotations

import pytest

from core import training_events as te
from core.auth import create_token

BARN = "barn_gr"
ROOT = "/api/training-events"
ROLES = {"trainer_gr": "trainer", "guardian_gr": "parent", "stranger_gr": "parent", "owner_gr": "horse_owner",
         "teen_gr": "rider", "kid_gr": "rider", "ageless_gr": "rider"}


def h(user):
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
    d.barns.insert_one({"id": BARN, "name": "Guardian Barn", "status": "active"})
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active"})
    d.student_profiles.insert_many([
        {"id": "sp_teen", "barn_id": BARN, "full_name": "Tia Teen", "minor_status": "minor_13_to_17", "linked_user_id": "teen_gr"},
        {"id": "sp_kid", "barn_id": BARN, "full_name": "Kit Kid", "minor_status": "under_13", "linked_user_id": "kid_gr"},
        {"id": "sp_ageless", "barn_id": BARN, "full_name": "Ana Ageless", "linked_user_id": "ageless_gr"},
    ])
    d.riders.insert_many([
        {"id": "r_teen", "barn_id": BARN, "full_name": "Tia Teen", "student_profile_id": "sp_teen"},
        {"id": "r_kid", "barn_id": BARN, "full_name": "Kit Kid", "student_profile_id": "sp_kid"},
        {"id": "r_ageless", "barn_id": BARN, "full_name": "Ana Ageless", "student_profile_id": "sp_ageless"},
        {"id": "r_adult", "barn_id": BARN, "full_name": "Ada Adult", "minor_status": "adult", "account_user_id": "owner_gr"},
    ])
    d.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Horse 1", "status": "active"},
                          {"id": "h2", "barn_id": BARN, "name": "Horse 2", "status": "active", "owner_id": "guardian_gr"},
                          {"id": "h3", "barn_id": BARN, "name": "Horse 3", "status": "active", "owner_id": "owner_gr"}])
    d.guardian_links.insert_many([
        {"id": f"gl_{s}", "barn_id": BARN, "student_profile_id": s, "guardian_user_id": "guardian_gr", "status": "active",
         "authority_scopes": ["EVENT_SIGNUP", "LESSON_PARTICIPATION"], "verified_at": "2026-01-01T00:00:00+00:00"}
        for s in ("sp_teen", "sp_kid")])
    return d


def consent(db, student, event_id, **extra):
    db.guardian_workflow_consents.insert_one({
        "id": f"gc_{student}_{event_id}", "barn_id": BARN, "student_profile_id": student, "guardian_user_id": "guardian_gr",
        "workflow": "event_signup", "scope_reference": f"training_event:{event_id}", "policy_version": "event-signup-v1",
        "status": "granted", "effective_at": "2026-01-01T00:00:00+00:00", "expires_at": None, "revoked_at": None, **extra})


def open_event(client, rid="gr-event", divisions=None):
    body = {"request_id": rid, "title": "Junior show", "divisions": divisions or [
        {"name": "Short stirrup", "capacity": 2, "waitlist": True}, {"name": "Long stirrup", "capacity": 2, "waitlist": False}]}
    event = ok(client.post(ROOT, headers=h("trainer_gr"), json=body))
    return ok(client.post(f"{ROOT}/{event['id']}/status", headers=h("trainer_gr"),
                          json={"request_id": f"{rid}-open", "version": event["version"], "status": "open"}))


def div(event, i):
    return event["divisions"][i]["id"]


def request(client, event, user, rider, rid, horse=None, division=0):
    return client.post(f"{ROOT}/{event['id']}/entry-requests", headers=h(user), json={
        "request_id": rid, "rider_id": rider, "horse_id": horse, "division_id": div(event, division)})


def mine(client, event, user):
    return ok(client.get(f"{ROOT}/{event['id']}", headers=h(user)))["my_entries"]


def staff_entry(client, event, rider):
    rows = [e for e in ok(client.get(f"{ROOT}/{event['id']}", headers=h("trainer_gr")))["entries"] if e["rider_id"] == rider]
    assert len(rows) == 1
    return rows[0]


def admit(client, event, entry, rid):
    return client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/admit", headers=h("trainer_gr"),
                       json={"request_id": rid, "version": entry["version"]})


def review(client, event, entry, rid, decision="approve", user="guardian_gr", **extra):
    return client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/guardian-review", headers=h(user),
                       json={"request_id": rid, "version": entry["version"], "decision": decision, **extra})


def test_teen_drafts_guardian_approves_then_trainer_admits_with_consent(client, db, on):
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "teen-req-1"))
    teen_view = mine(client, event, "teen_gr")
    assert [e["state"] for e in teen_view] == ["requested"]
    held = admit(client, event, staff_entry(client, event, "r_teen"), "early-admit")
    assert held.status_code == 409 and code(held) == "guardian_review_required"
    entry = mine(client, event, "guardian_gr")[0]
    approved = ok(review(client, event, entry, "gr-approve-1", division_id=div(event, 1)))
    after = approved["my_entries"][0]
    assert after["state"] == "awaiting_trainer" and after["division_id"] == div(event, 1)
    no_consent = admit(client, event, staff_entry(client, event, "r_teen"), "admit-no-consent")
    assert no_consent.status_code == 409 and code(no_consent) == "guardian_consent_required"
    assert "Tia" not in no_consent.text
    consent(db, "sp_teen", event["id"])
    entered = ok(admit(client, event, staff_entry(client, event, "r_teen"), "admit-consented"))
    assert staff_entry(client, event, "r_teen")["state"] == "entered" and entered["divisions"][1]["entered"] == 1


def test_guardian_withdrawn_while_the_request_waits_blocks_admission(client, db, on):
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "teen-req-2"))
    ok(review(client, event, mine(client, event, "guardian_gr")[0], "gr-approve-2"))
    consent(db, "sp_teen", event["id"])
    db.guardian_links.update_one({"id": "gl_sp_teen"}, {"$set": {"status": "revoked"}})
    refused = admit(client, event, staff_entry(client, event, "r_teen"), "admit-after-revoke")
    assert refused.status_code == 409 and code(refused) == "guardian_consent_required"
    assert staff_entry(client, event, "r_teen")["state"] == "awaiting_trainer"
    assert mine(client, event, "guardian_gr") == []  # the former guardian no longer sees the child's entry


@pytest.mark.parametrize("change", [{"revoked_at": "2026-02-01T00:00:00+00:00"}, {"status": "revoked"},
                                    {"scope_reference": "training_event:another"}, {"policy_version": "event-signup-v0"},
                                    {"expires_at": "2026-02-01T00:00:00+00:00"}])
def test_consent_must_be_current_and_for_this_event(client, db, on, change):
    event = open_event(client)
    ok(request(client, event, "guardian_gr", "r_teen", "gd-req-1"))
    consent(db, "sp_teen", event["id"], **change)
    refused = admit(client, event, staff_entry(client, event, "r_teen"), "admit-bad-consent")
    assert refused.status_code == 409 and code(refused) == "guardian_consent_required"


def test_under_13_is_guardian_led(client, db, on):
    event = open_event(client)
    refused = request(client, event, "kid_gr", "r_kid", "kid-self")
    assert refused.status_code == 403
    drafted = ok(request(client, event, "guardian_gr", "r_kid", "kid-by-guardian"))
    entry = [e for e in drafted["my_entries"] if e["rider_id"] == "r_kid"][0]
    assert entry["state"] == "awaiting_trainer"
    stored = db[te.ENTRIES].find_one({"id": entry["id"]})
    assert stored["guardian_review"]["drafted"] is True and stored["requested_by"] == {"user_id": "guardian_gr", "as": "guardian"}
    consent(db, "sp_kid", event["id"])
    ok(admit(client, event, staff_entry(client, event, "r_kid"), "kid-admit"))
    assert staff_entry(client, event, "r_kid")["state"] == "entered"


def test_adult_requests_go_straight_to_the_trainer_without_consent(client, db, on):
    event = open_event(client)
    ok(request(client, event, "owner_gr", "r_adult", "adult-req"))
    entry = staff_entry(client, event, "r_adult")
    assert entry["state"] == "awaiting_trainer"
    ok(admit(client, event, entry, "adult-admit"))
    assert staff_entry(client, event, "r_adult")["state"] == "entered"


def test_unknown_age_is_never_routed(client, db, on):
    event = open_event(client)
    refused = request(client, event, "ageless_gr", "r_ageless", "ageless-req")
    assert refused.status_code == 409 and code(refused) == "minor_status_unknown"
    assert db[te.ENTRIES].count_documents({}) == 0


@pytest.mark.parametrize("user,rider", [("stranger_gr", "r_teen"), ("owner_gr", "r_teen"), ("teen_gr", "r_kid"), ("guardian_gr", "r_adult")])
def test_nobody_requests_for_a_rider_they_cannot_act_for(client, db, on, user, rider):
    event = open_event(client)
    assert request(client, event, user, rider, f"bad-{user}-{rider}").status_code == 404
    assert db[te.ENTRIES].count_documents({}) == 0


def test_only_the_riders_guardian_reviews_and_decline_withdraws(client, db, on):
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "teen-req-3"))
    entry = mine(client, event, "teen_gr")[0]
    for user in ("stranger_gr", "teen_gr", "owner_gr"):
        assert review(client, event, entry, f"rv-{user}", user=user).status_code == 404
    declined = ok(review(client, event, entry, "gr-decline", decision="decline"))
    assert declined["my_entries"] == []  # withdrawn entries are not active
    stored = db[te.ENTRIES].find_one({"id": entry["id"]})
    assert stored["state"] == "withdrawn" and stored["active"] is False and stored["guardian_review"]["decision"] == "declined"


def test_guardian_review_is_versioned_and_idempotent(client, db, on):
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "teen-req-4"))
    entry = mine(client, event, "guardian_gr")[0]
    first = ok(review(client, event, entry, "gr-idem"))
    again = ok(review(client, event, entry, "gr-idem"))
    assert first["my_entries"] == again["my_entries"]
    reused = review(client, event, entry, "gr-idem", decision="decline")
    assert reused.status_code == 409 and code(reused) == "request_id_reused"
    stale = review(client, event, entry, "gr-stale")
    assert stale.status_code == 409 and code(stale) == "entry_changed"


def test_guardian_cannot_move_a_request_onto_an_existing_entry(client, db, on):
    event = open_event(client)
    ok(request(client, event, "guardian_gr", "r_teen", "clash-a", division=1))
    ok(request(client, event, "teen_gr", "r_teen", "clash-b", division=0))
    waiting = [e for e in mine(client, event, "guardian_gr") if e["state"] == "requested"][0]
    clash = review(client, event, waiting, "clash-move", division_id=div(event, 1))
    assert clash.status_code == 409 and code(clash) == "pair_already_active"


def test_staff_entry_of_a_minor_needs_the_same_consent(client, db, on):
    event = open_event(client)
    body = {"request_id": "staff-minor", "intent": "enter", "rider_id": "r_teen", "horse_id": "h1", "division_id": div(event, 0)}
    refused = client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer_gr"), json=body)
    assert refused.status_code == 409 and code(refused) == "guardian_consent_required"
    consent(db, "sp_teen", event["id"])
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer_gr"), json={**body, "request_id": "staff-minor-2"}))
    assert staff_entry(client, event, "r_teen")["state"] == "entered"


def test_a_consented_minor_keeps_their_place_on_the_waitlist(client, db, on):
    event = open_event(client, rid="gr-wait", divisions=[{"name": "Only", "capacity": 1, "waitlist": True}])
    consent(db, "sp_teen", event["id"])
    body = lambda rid, rider, horse: {"request_id": rid, "intent": "enter", "rider_id": rider, "horse_id": horse, "division_id": div(event, 0)}
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer_gr"), json=body("w-adult-1", "r_adult", "h1")))
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer_gr"), json=body("w-teen", "r_teen", "h2")))
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer_gr"), json=body("w-adult-2", "r_adult", "h3")))
    first = staff_entry(client, event, "r_teen")
    assert first["state"] == "waitlisted" and first["waitlist_position"] == 1
    leaving = [e for e in ok(client.get(f"{ROOT}/{event['id']}", headers=h("trainer_gr")))["entries"] if e["state"] == "entered"][0]
    ok(client.post(f"{ROOT}/{event['id']}/entries/{leaving['id']}/withdraw", headers=h("trainer_gr"),
                   json={"request_id": "w-leave", "version": leaving["version"], "reason": "Out"}))
    later = [e for e in ok(client.get(f"{ROOT}/{event['id']}", headers=h("trainer_gr")))["entries"] if e["waitlist_position"] == 2][0]
    jump = admit(client, event, later, "w-jump")
    assert jump.status_code == 409 and code(jump) == "waitlist_order"


def test_rider_logins_see_open_events_and_only_their_own_entries(client, db, on):
    draft = ok(client.post(ROOT, headers=h("trainer_gr"), json={"request_id": "gr-draft", "title": "Draft"}))
    event = open_event(client)
    ok(request(client, event, "owner_gr", "r_adult", "seen-adult"))
    listed = ok(client.get(ROOT, headers=h("teen_gr")))["items"]
    assert [e["id"] for e in listed] == [event["id"]] and draft["id"] not in str(listed)
    assert listed[0]["my_entries"] == [] and "Ada Adult" not in str(listed)
    assert client.post(ROOT, headers=h("teen_gr"), json={"request_id": "teen-create", "title": "x"}).status_code == 403


def test_a_request_waiting_for_the_guardian_cannot_be_admitted_even_with_consent(client, db, on):
    event = open_event(client)
    consent(db, "sp_teen", event["id"])
    ok(request(client, event, "teen_gr", "r_teen", "teen-req-5"))
    held = admit(client, event, staff_entry(client, event, "r_teen"), "admit-before-review")
    assert held.status_code == 409 and code(held) == "guardian_review_required"


@pytest.mark.parametrize("fields", [{"minor_status": "minor_13_to_17"}, {"birthdate": "2016-05-01"}, {}])
def test_a_minor_without_a_student_profile_is_still_guarded(client, db, on, fields):
    db.riders.insert_one({"id": "r_noprofile", "barn_id": BARN, "full_name": "No Profile", **fields})
    event = open_event(client)
    refused = client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer_gr"), json={
        "request_id": "noprofile-enter", "intent": "enter", "rider_id": "r_noprofile", "horse_id": "h1", "division_id": div(event, 0)})
    assert refused.status_code == 409 and code(refused) == "guardian_consent_required"



def test_families_name_only_their_own_horse(client, db, on):
    event = open_event(client)
    foreign = request(client, event, "owner_gr", "r_adult", "own-horse-1", horse="h2")
    assert foreign.status_code == 422 and "Horse 2" not in foreign.text
    ok(request(client, event, "owner_gr", "r_adult", "own-horse-2", horse="h3"))
    ok(request(client, event, "guardian_gr", "r_teen", "own-horse-3", horse="h2"))
    assert {e["horse_name"] for e in mine(client, event, "guardian_gr")} == {"Horse 2"}


def test_a_draft_event_is_not_found_for_participants(client, db, on):
    draft = ok(client.post(ROOT, headers=h("trainer_gr"), json={"request_id": "gr-draft-2", "title": "Draft",
                                                               "divisions": [{"name": "A"}]}))
    refused = client.post(f"{ROOT}/{draft['id']}/entry-requests", headers=h("owner_gr"), json={
        "request_id": "draft-probe", "rider_id": "r_adult", "division_id": draft["divisions"][0]["id"]})
    assert refused.status_code == 404


def test_legacy_age_only_adult_is_an_adult(client, db, on):
    db.riders.insert_one({"id": "r_aged", "barn_id": BARN, "full_name": "Old Timer", "age": 40, "account_user_id": "owner_gr"})
    event = open_event(client)
    ok(request(client, event, "owner_gr", "r_aged", "aged-req"))
    entry = staff_entry(client, event, "r_aged")
    assert entry["state"] == "awaiting_trainer"
    ok(admit(client, event, entry, "aged-admit"))


@pytest.mark.parametrize("fields", [{"minor_status": "adult", "birthdate": "2014-03-01"}, {"minor_status": "adult", "student_profile_id": "sp_teen"}])
def test_a_rider_who_is_a_minor_by_profile_or_birthdate_is_never_named(client, db, on, fields):
    db.riders.insert_one({"id": "r_tricky", "barn_id": BARN, "full_name": "Tricky Minor", **fields})
    event = open_event(client, rid="gr-roster")
    ok(client.patch(f"{ROOT}/{event['id']}", headers=h("trainer_gr"),
                    json={"request_id": "gr-release", "version": event["version"], "roster_visibility": "names_released"}))
    db[te.ENTRIES].insert_one({"id": "tee_tricky", "barn_id": BARN, "event_id": event["id"], "division_id": div(event, 0),
                               "rider_id": "r_tricky", "horse_id": None, "horse_key": "", "state": "entered", "active": True,
                               "version": 1, "confirmation": {"state": "not_recorded"}, "created_at": "x", "create_request_id": "seed-tricky"})
    view = ok(client.get(f"{ROOT}/{event['id']}", headers=h("owner_gr")))
    assert view["divisions"][0]["entered"] == 1 and "Tricky" not in str(view)


def test_staff_see_when_a_placed_minor_lost_guardian_authority(client, db, on):
    event = open_event(client)
    consent(db, "sp_teen", event["id"])
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer_gr"), json={
        "request_id": "flag-enter", "intent": "enter", "rider_id": "r_teen", "horse_id": None, "division_id": div(event, 0)}))
    assert staff_entry(client, event, "r_teen")["guardian_authority_current"] is True
    db.guardian_workflow_consents.update_one({"student_profile_id": "sp_teen"}, {"$set": {"revoked_at": "2026-03-01T00:00:00+00:00"}})
    assert staff_entry(client, event, "r_teen")["guardian_authority_current"] is False


@pytest.mark.parametrize("change", [{"authority_scopes": ["LESSON_PARTICIPATION"]}, {"suspended": True},
                                    {"restricted_workflows": ["event_signup"]}, {"status": "pending"}])
def test_a_guardian_link_without_current_event_signup_authority_cannot_review(client, db, on, change):
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "teen-req-scope"))
    entry = mine(client, event, "teen_gr")[0]
    db.guardian_links.update_one({"id": "gl_sp_teen"}, {"$set": change})
    assert review(client, event, entry, "scope-review").status_code == 404


def test_rider_logins_cannot_use_staff_writes(client, db, on):
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "teen-req-staff"))
    entry = mine(client, event, "teen_gr")[0]
    base = f"{ROOT}/{event['id']}"
    for path, body in ((f"{base}/entries", {"request_id": "rl-enter", "intent": "enter", "rider_id": "r_teen", "division_id": div(event, 0)}),
                       (f"{base}/entries/{entry['id']}/admit", {"request_id": "rl-admit", "version": entry["version"]}),
                       (f"{base}/entries/{entry['id']}/withdraw", {"request_id": "rl-wd", "version": entry["version"], "reason": "x"}),
                       (f"{base}/status", {"request_id": "rl-status", "version": event["version"], "status": "closed"}),
                       (f"{ROOT}/interest", {"request_id": "rl-season", "rider_id": "r_teen", "selections": []})):
        assert client.post(path, headers=h("teen_gr"), json=body).status_code == 403, path


def test_an_unconsented_minor_on_the_waitlist_does_not_block_the_queue(client, db, on):
    event = open_event(client, rid="gr-wait-2", divisions=[{"name": "Only", "capacity": 1, "waitlist": True}])
    consent(db, "sp_teen", event["id"])
    body = lambda rid, rider, horse: {"request_id": rid, "intent": "enter", "rider_id": rider, "horse_id": horse, "division_id": div(event, 0)}
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer_gr"), json=body("u-adult-1", "r_adult", "h1")))
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer_gr"), json=body("u-teen", "r_teen", "h2")))
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer_gr"), json=body("u-adult-2", "r_adult", "h3")))
    db.guardian_workflow_consents.update_one({"student_profile_id": "sp_teen"}, {"$set": {"revoked_at": "2026-03-01T00:00:00+00:00"}})
    leaving = [e for e in ok(client.get(f"{ROOT}/{event['id']}", headers=h("trainer_gr")))["entries"] if e["state"] == "entered"][0]
    ok(client.post(f"{ROOT}/{event['id']}/entries/{leaving['id']}/withdraw", headers=h("trainer_gr"),
                   json={"request_id": "u-leave", "version": leaving["version"], "reason": "Out"}))
    later = [e for e in ok(client.get(f"{ROOT}/{event['id']}", headers=h("trainer_gr")))["entries"] if e["waitlist_position"] == 2][0]
    ok(admit(client, event, later, "u-next"))



def test_missing_and_foreign_horses_get_the_same_answer(client, db, on):
    event = open_event(client)
    missing = request(client, event, "owner_gr", "r_adult", "probe-missing", horse="h_nope")
    foreign = request(client, event, "owner_gr", "r_adult", "probe-foreign", horse="h2")
    assert missing.status_code == foreign.status_code == 422 and missing.json() == foreign.json()


def test_the_guardian_flag_is_staff_only_and_only_for_minors(client, db, on):
    event = open_event(client, rid="gr-flag-2", divisions=[{"name": "Only", "capacity": 1, "waitlist": True}])
    consent(db, "sp_teen", event["id"])
    for rid, rider in (("fl-adult", "r_adult"), ("fl-teen", "r_teen")):
        ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer_gr"), json={
            "request_id": rid, "intent": "enter", "rider_id": rider, "horse_id": None, "division_id": div(event, 0)}))
    assert "guardian_authority_current" not in staff_entry(client, event, "r_adult")
    teen = staff_entry(client, event, "r_teen")
    assert teen["state"] == "waitlisted" and teen["guardian_authority_current"] is True
    for user in ("guardian_gr", "teen_gr", "owner_gr"):
        assert "guardian_authority_current" not in str(ok(client.get(f"{ROOT}/{event['id']}", headers=h(user))))


# ---------------- Who may review, as the page is told (FF-17-R009) ----------------

def may_review(client, event, user, rider="r_teen"):
    """What this person's page and list say about reviewing the rider's one entry, which must agree."""
    page = ok(client.get(f"{ROOT}/{event['id']}", headers=h(user)))
    listed = [e for e in ok(client.get(ROOT, headers=h(user)))["items"] if e["id"] == event["id"]][0]
    said = [[e.get("can_review") for e in view["entries" if view["can_manage"] else "my_entries"] if e["rider_id"] == rider]
            for view in (page, listed)]
    assert said[0] == said[1] and len(said[0]) == 1
    return said[0][0]


def guardian_too(db, user, student="sp_teen"):
    """This login is the rider's guardian as well, with the same authority, whatever its role."""
    link = db.guardian_links.find_one({"id": f"gl_{student}"}, {"_id": 0})
    db.guardian_links.insert_one({**link, "id": f"gl_{student}_{user}", "guardian_user_id": user})


def test_a_waiting_request_says_who_may_review_it(client, db, on):
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "cr-req"))
    assert {user: may_review(client, event, user) for user in ("guardian_gr", "teen_gr", "trainer_gr")} == {
        "guardian_gr": True, "teen_gr": False, "trainer_gr": False}
    ok(review(client, event, mine(client, event, "guardian_gr")[0], "cr-approve"))
    assert [may_review(client, event, user) for user in ("guardian_gr", "teen_gr", "trainer_gr")] == [False] * 3


@pytest.mark.parametrize("login", ["owner_gr", "trainer_gr"])
def test_a_guardian_whose_login_is_not_a_parents_is_told_they_may_review_and_may(client, db, on, login):
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "cr-login"))
    guardian_too(db, login)
    assert may_review(client, event, login) is True
    entry = db[te.ENTRIES].find_one({"rider_id": "r_teen"}, {"_id": 0})
    after = ok(review(client, event, entry, "cr-login-approve", user=login))
    rows = [e for e in after["entries" if after["can_manage"] else "my_entries"] if e["rider_id"] == "r_teen"]
    assert [(e["state"], e.get("can_review")) for e in rows] == [("awaiting_trainer", False)]


def test_only_their_own_riders_request_is_theirs_to_review(client, db, on):
    """A trainer who is one rider's guardian sees every waiting request, and may review that rider's alone."""
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "cr-one"))
    db.student_profiles.insert_one({"id": "sp_other", "barn_id": BARN, "full_name": "Oli Other", "minor_status": "minor_13_to_17",
                                    "linked_user_id": "ageless_gr"})
    db.riders.insert_one({"id": "r_otherteen", "barn_id": BARN, "full_name": "Oli Other", "student_profile_id": "sp_other"})
    ok(request(client, event, "ageless_gr", "r_otherteen", "cr-two"))
    guardian_too(db, "trainer_gr")
    assert (may_review(client, event, "trainer_gr"), may_review(client, event, "trainer_gr", "r_otherteen")) == (True, False)


def test_of_a_riders_two_requests_only_the_one_still_waiting_is_offered(client, db, on):
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "cr-first"))
    ok(review(client, event, mine(client, event, "guardian_gr")[0], "cr-first-approve"))
    ok(request(client, event, "teen_gr", "r_teen", "cr-second", division=1))
    assert {e["state"]: e.get("can_review") for e in mine(client, event, "guardian_gr")} == {"awaiting_trainer": False, "requested": True}


@pytest.mark.parametrize("change", [{"authority_scopes": ["LESSON_PARTICIPATION"]}, {"restricted_workflows": ["event_signup"]}])
def test_a_guardian_without_event_signup_authority_is_offered_no_review(client, db, on, change):
    """They still see the request, and the review itself refuses them."""
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "cr-limited"))
    db.guardian_links.update_one({"id": "gl_sp_teen"}, {"$set": change})
    assert may_review(client, event, "guardian_gr") is False
    assert review(client, event, mine(client, event, "guardian_gr")[0], "cr-limited-review").status_code == 404


# ---------------- At 18 (FF-17-R009) ----------------
# Turning 18 changes only the messages between a rider and their trainer. A guardian goes on requesting and reviewing
# entries until the rider has taken over the billing and that guardian pays nothing for them.

AT_18_UNREADABLE = {"detail": "Your access to this rider could not be checked. Try again."}


def turns_18(db):
    db.student_profiles.update_one({"id": "sp_teen"}, {"$set": {"minor_status": "adult"}})


def pays(db, payer):
    """``payer`` has accepted paying for Tia, by a billing responsibility that is current today."""
    db.billing_responsibilities.insert_one({
        "id": f"br_{payer}", "barn_id": BARN, "payer_user_id": payer, "rider_id": "r_teen", "student_profile_id": None,
        "horse_id": None, "status": "active", "version": 1, "accepted_version": 1, "effective_from": "2026-01-01",
        "effective_through": None})


def another_guardian(db):
    """Tia's second guardian, with the same authority."""
    link = db.guardian_links.find_one({"id": "gl_sp_teen"}, {"_id": 0})
    db.guardian_links.insert_one({**link, "id": "gl_second", "guardian_user_id": "stranger_gr"})
    return "stranger_gr"


def billed_for_her(db, user):
    """The barn's account for Tia, an adult on every record: it sees her entries, and isn't her guardian."""
    db.riders.update_one({"id": "r_teen"}, {"$set": {"account_user_id": user, "minor_status": "adult"}})


def refusal(response):
    return response.status_code, response.json()


def test_a_guardian_requests_for_a_rider_who_is_18_until_the_rider_takes_over_the_billing(client, db, on):
    event = open_event(client)
    turns_18(db)
    requested = request(client, event, "guardian_gr", "r_teen", "g18-req")
    assert requested.status_code == 200, requested.text
    entry = staff_entry(client, event, "r_teen")
    stored = db[te.ENTRIES].find_one({"id": entry["id"]})
    assert entry["state"] == "awaiting_trainer" and stored["requested_by"] == {"user_id": "guardian_gr", "as": "guardian"}
    assert stored["guardian_review"]["drafted"] is True
    ok(admit(client, event, entry, "g18-admit"))  # an adult's admission needs no guardian consent
    pays(db, "teen_gr")  # her own login accepts paying for herself
    late = request(client, event, "guardian_gr", "r_teen", "g18-late", division=1)
    assert refusal(late) == (404, {"detail": "Rider not found"})
    assert db[te.ENTRIES].count_documents({}) == 1
    ok(request(client, event, "teen_gr", "r_teen", "g18-own", division=1))


@pytest.mark.parametrize("decision, state", [("approve", "awaiting_trainer"), ("decline", "withdrawn")])
def test_a_request_still_waiting_when_the_rider_turns_18_is_reviewed_by_their_guardian(client, db, on, decision, state):
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "b18-req"))
    turns_18(db)
    entry = mine(client, event, "guardian_gr")[0]
    reviewed = review(client, event, entry, "b18-review", decision=decision)
    assert reviewed.status_code == 200, reviewed.text
    stored = db[te.ENTRIES].find_one({"id": entry["id"]})
    assert (stored["state"], stored["guardian_review"]["by_user_id"]) == (state, "guardian_gr")


def test_once_the_rider_takes_over_only_a_guardian_who_still_pays_requests_and_reviews(client, db, on):
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "p18-req"))
    turns_18(db)
    stopped = another_guardian(db)
    pays(db, "teen_gr")
    pays(db, "guardian_gr")
    entry = mine(client, event, "teen_gr")[0]
    assert refusal(review(client, event, entry, "p18-stopped", user=stopped)) == (404, {"detail": "Entry not found"})
    assert refusal(request(client, event, stopped, "r_teen", "p18-stopped-req", division=1)) == (404, {"detail": "Rider not found"})
    assert db[te.ENTRIES].find_one({"id": entry["id"]})["state"] == "requested"
    reviewed, requested = (review(client, event, entry, "p18-review"),
                           request(client, event, "guardian_gr", "r_teen", "p18-req-2", division=1))
    assert (reviewed.status_code, requested.status_code) == (200, 200), (reviewed.text, requested.text)


def test_the_account_an_adult_rider_is_billed_to_reviews_only_as_their_guardian(client, db, on):
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "a18-req"))
    turns_18(db)
    db.riders.update_one({"id": "r_teen"}, {"$set": {"account_user_id": "owner_gr"}})
    entry = mine(client, event, "teen_gr")[0]
    assert refusal(review(client, event, entry, "a18-owner", user="owner_gr")) == (404, {"detail": "Entry not found"})
    db.riders.update_one({"id": "r_teen"}, {"$set": {"account_user_id": "guardian_gr"}})
    pays(db, "teen_gr")
    reviewed = review(client, event, entry, "a18-guardian")
    assert reviewed.status_code == 200, reviewed.text


def test_at_18_the_page_offers_the_review_to_the_guardians_who_may_still_give_it(client, db, on):
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "s18-req"))
    turns_18(db)
    stopped = another_guardian(db)
    billed_for_her(db, "owner_gr")
    people = ("guardian_gr", stopped, "owner_gr", "teen_gr")
    assert [may_review(client, event, user) for user in people] == [True, True, False, False]
    pays(db, "teen_gr")
    pays(db, "guardian_gr")
    assert [may_review(client, event, user) for user in people] == [True, False, False, False]


def test_when_who_pays_cannot_be_read_the_guardian_keeps_the_review_and_is_told_why_it_is_refused(client, db, on, monkeypatch):
    """The page loads. Nobody else is offered the review: only a guardian's answer depends on who pays."""
    from pymongo.errors import AutoReconnect
    from core import rider_billing
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "v18-req"))
    turns_18(db)
    billed_for_her(db, "owner_gr")

    async def unreadable(*args, **kwargs):
        raise AutoReconnect("synthetic outage")
    monkeypatch.setattr(rider_billing, "accepted_payers", unreadable)
    page = client.get(f"{ROOT}/{event['id']}", headers=h("guardian_gr"))
    assert page.status_code == 200, page.text
    assert [may_review(client, event, user) for user in ("guardian_gr", "owner_gr", "teen_gr", "trainer_gr")] == [True] + [False] * 3
    entry = mine(client, event, "guardian_gr")[0]
    assert refusal(review(client, event, entry, "v18-review")) == (503, AT_18_UNREADABLE)


@pytest.mark.parametrize("change", [{"authority_scopes": ["LESSON_PARTICIPATION"]}, {"status": "revoked"},
                                    {"restricted_workflows": ["event_signup"]}])
def test_at_18_a_guardian_still_needs_current_event_signup_authority(client, db, on, change):
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "l18-req"))
    turns_18(db)
    entry = mine(client, event, "teen_gr")[0]
    db.guardian_links.update_one({"id": "gl_sp_teen"}, {"$set": change})
    assert review(client, event, entry, "l18-review").status_code == 404
    assert request(client, event, "guardian_gr", "r_teen", "l18-late", division=1).status_code == 404


def test_when_who_pays_cannot_be_read_the_guardian_is_refused_and_nothing_is_saved(client, db, on, monkeypatch):
    """Not "not found": that would tell a guardian who still has access that they have none."""
    from pymongo.errors import AutoReconnect
    from core import rider_billing
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "u18-req"))
    turns_18(db)
    entry = mine(client, event, "guardian_gr")[0]
    before = list(db[te.ENTRIES].find({}, {"_id": 0}))

    async def unreadable(*args, **kwargs):
        raise AutoReconnect("synthetic outage")
    monkeypatch.setattr(rider_billing, "accepted_payers", unreadable)
    refused = (review(client, event, entry, "u18-review"), request(client, event, "guardian_gr", "r_teen", "u18-late", division=1))
    assert [refusal(r) for r in refused] == [(503, AT_18_UNREADABLE)] * 2
    assert list(db[te.ENTRIES].find({}, {"_id": 0})) == before
    own = request(client, event, "teen_gr", "r_teen", "u18-own", division=1)
    assert own.status_code == 200, own.text  # the rider's own request never depends on who pays


def states(client, event):
    """The state of each entry Tia has, as the trainer's page, their withdrawal preview, her page and her itinerary read it."""
    page = [e for e in ok(client.get(f"{ROOT}/{event['id']}", headers=h("trainer_gr")))["entries"] if e["rider_id"] == "r_teen"]
    preview = ok(client.get(f"{ROOT}/{event['id']}/withdrawal-preview", headers=h("trainer_gr")))["affected"]
    itinerary = ok(client.get(f"{ROOT}/{event['id']}/itinerary", headers=h("teen_gr")))["personal"]["entries"]
    return [state for rows in (page, preview, mine(client, event, "teen_gr"), itinerary)
            for state in sorted(row["state"] for row in rows)]


GUARDIANS_TURN, TRAINERS_TURN = ["requested"] * 4, ["awaiting_trainer"] * 4


def test_a_waiting_request_is_the_riders_own_once_they_take_over_the_billing(client, db, on):
    """It reads and is admitted as a request an adult sends. What was stored when it was sent doesn't change."""
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "o18-req"))
    turns_18(db)
    entry = staff_entry(client, event, "r_teen")
    assert states(client, event) == GUARDIANS_TURN
    early = admit(client, event, entry, "o18-early")  # 18, but her guardian still acts for her
    assert early.status_code == 409 and code(early) == "guardian_review_required"
    pays(db, "teen_gr")
    assert states(client, event) == TRAINERS_TURN
    assert db[te.ENTRIES].find_one({"id": entry["id"]})["state"] == "requested"
    admitted = admit(client, event, entry, "o18-admit")
    assert admitted.status_code == 200, admitted.text
    assert states(client, event) == ["entered"] * 4


def test_only_the_waiting_request_becomes_the_riders_own_and_her_other_entry_reads_as_it_is(client, db, on):
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "s18-req"))
    turns_18(db)
    pays(db, "teen_gr")
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h("trainer_gr"), json={
        "request_id": "s18-enter", "intent": "enter", "rider_id": "r_teen", "horse_id": None, "division_id": div(event, 1)}))
    assert states(client, event) == ["awaiting_trainer", "entered"] * 4


def test_a_waiting_request_goes_on_waiting_for_a_guardian_who_still_pays(client, db, on):
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "k18-req"))
    turns_18(db)
    another_guardian(db)  # who pays nothing
    pays(db, "teen_gr")
    pays(db, "guardian_gr")
    entry = staff_entry(client, event, "r_teen")
    refused = admit(client, event, entry, "k18-admit")
    assert refused.status_code == 409 and code(refused) == "guardian_review_required"
    assert states(client, event) == GUARDIANS_TURN
    db.billing_responsibilities.update_one({"id": "br_guardian_gr"}, {"$set": {"status": "ended"}})
    assert states(client, event) == TRAINERS_TURN


@pytest.mark.parametrize("gone", ["link", "account", "barn"])
def test_an_adults_request_does_not_wait_for_a_guardian_who_can_no_longer_review(client, db, on, gone):
    """She hasn't taken over the billing, but her guardian's link has ended, or their account, or their place in this
    barn. Deleting an account ends it before its links. Moving barns with a horse ends no link."""
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "n18-req"))
    if gone == "link":
        db.guardian_links.update_one({"id": "gl_sp_teen"}, {"$set": {"status": "revoked"}})
    elif gone == "account":
        db.users.update_one({"id": "guardian_gr"}, {"$set": {"account_status": "deleted"}})
    else:
        db.users.update_one({"id": "guardian_gr"}, {"$set": {"barn_id": "barn_next", "role": "horse_owner"}})
    entry = staff_entry(client, event, "r_teen")
    minor = admit(client, event, entry, "n18-minor")  # a minor's request always waits for a guardian
    assert minor.status_code == 409 and code(minor) == "guardian_review_required"
    assert states(client, event) == GUARDIANS_TURN
    turns_18(db)
    assert states(client, event) == TRAINERS_TURN
    admitted = admit(client, event, entry, "n18-admit")
    assert admitted.status_code == 200, admitted.text


def test_when_who_pays_cannot_be_read_a_waiting_request_is_not_admitted_and_the_page_still_loads(client, db, on, monkeypatch):
    from pymongo.errors import AutoReconnect
    from core import rider_billing
    event = open_event(client)
    ok(request(client, event, "teen_gr", "r_teen", "x18-req"))
    ok(request(client, event, "owner_gr", "r_adult", "x18-other"))  # another family's, which nothing holds back
    turns_18(db)
    pays(db, "teen_gr")
    entry = staff_entry(client, event, "r_teen")
    before = list(db[te.ENTRIES].find({}, {"_id": 0}))
    reads = rider_billing.accepted_payers

    async def unreadable(*args, **kwargs):
        raise AutoReconnect("synthetic outage")
    monkeypatch.setattr(rider_billing, "accepted_payers", unreadable)
    assert refusal(admit(client, event, entry, "x18-admit")) == (503, AT_18_UNREADABLE)
    assert list(db[te.ENTRIES].find({}, {"_id": 0})) == before
    page, listed = client.get(f"{ROOT}/{event['id']}", headers=h("trainer_gr")), client.get(ROOT, headers=h("trainer_gr"))
    assert (page.status_code, listed.status_code) == (200, 200), (page.text, listed.text)
    for entries in (page.json()["entries"], listed.json()["items"][0]["entries"]):
        assert {e["rider_id"]: e["state"] for e in entries} == {"r_teen": "requested", "r_adult": "awaiting_trainer"}
    monkeypatch.setattr(rider_billing, "accepted_payers", reads)
    admitted = admit(client, event, entry, "x18-again")
    assert admitted.status_code == 200, admitted.text
