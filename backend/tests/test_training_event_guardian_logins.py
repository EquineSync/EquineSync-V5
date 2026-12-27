"""FF-17-R009: an event's family pages open for a rider's guardian whatever their login's role.

Real app and MongoDB. A login that no role lets in (a barn owner, a veterinarian) reads and writes as a parent login does
for the riders whose events it may decide now, and for nobody else.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import partial

import pytest

from core import training_events as te
from core.auth import create_token

BARN = "barn_gl"
ROOT = "/api/training-events"
ROLES = {"trainer_gl": "trainer", "parent_gl": "parent", "bexparent_gl": "parent", "tia_gl": "rider", "bex_gl": "rider",
         "keeper_gl": "barn_owner", "vet_gl": "veterinarian", "groom_gl": "groom"}
LOGINS = ["keeper_gl", "vet_gl"]  # neither role opens an event page
PAGES = {"event": "", "documents": "/documents", "itinerary": "/itinerary", "duties": "/duties", "logistics": "/logistics",
         "estimate": "/estimate", "results": "/results"}
NOBODYS = {"ended": {"status": "revoked"}, "suspended": {"status": "suspended"},
           "expired": {"expires_at": "2026-01-02T00:00:00+00:00"}, "lessons-only": {"authority_scopes": ["LESSON_PARTICIPATION"]},
           "events-restricted": {"restricted_workflows": ["event_signup"]}}


def h(user="trainer_gl"):
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], BARN)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "events,results")


@pytest.fixture
def db(isolated_app_database):
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "Guardian Logins Barn", "status": "active"})
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active"})
    for name, login in (("tia", "tia_gl"), ("bex", "bex_gl")):
        d.student_profiles.insert_one({"id": f"sp_{name}", "barn_id": BARN, "full_name": name.title(),
                                       "minor_status": "minor_13_to_17", "linked_user_id": login})
        d.riders.insert_one({"id": f"r_{name}", "barn_id": BARN, "full_name": name.title(), "student_profile_id": f"sp_{name}"})
        d.horses.insert_one({"id": f"h_{name}", "barn_id": BARN, "name": f"{name.title()}s Horse", "status": "active"})
    link(d, "parent_gl", "tia")
    link(d, "bexparent_gl", "bex")
    return d


def link(db, user, rider, **extra):
    """``user`` is this rider's guardian now, for events unless ``extra`` says otherwise."""
    db.guardian_links.insert_one({
        "id": f"gl_{user}_{rider}", "barn_id": BARN, "student_profile_id": f"sp_{rider}", "guardian_user_id": user,
        "status": "active", "authority_scopes": ["EVENT_SIGNUP"], "verified_at": "2026-01-01T00:00:00+00:00", **extra})


def change_link(db, user, rider, change):
    assert db.guardian_links.update_one({"id": f"gl_{user}_{rider}"}, {"$set": change}).matched_count == 1


def path(event, page=""):
    return f"{ROOT}/{event['id']}{page}"


def new_event(client, rid, status="open", **extra):
    event = ok(client.post(ROOT, headers=h(), json={"request_id": rid, "title": "County show",
                                                   "divisions": [{"name": "Novice"}, {"name": "Open"}], **extra}))
    if status == "draft":
        return event
    return ok(client.post(path(event, "/status"), headers=h(), json={
        "request_id": f"{rid}-open", "version": event["version"], "status": status}))


def version(client, event, page):
    return ok(client.get(path(event, page), headers=h()))["version"]


@pytest.fixture
def full(client, db, on):
    """An event that has happened, with something on every page for Tia and for Bex."""
    day = (datetime.now(timezone.utc) + timedelta(days=30)).date().isoformat()
    event = new_event(client, "gl-full", start_date=day, document_requirements=[
        {"key": "coggins", "kind": "coggins_eia", "purpose": "Show entry"}])
    for rider, guardian in (("tia", "parent_gl"), ("bex", "bexparent_gl")):
        db.guardian_workflow_consents.insert_one({
            "id": f"gc_{rider}", "barn_id": BARN, "student_profile_id": f"sp_{rider}", "guardian_user_id": guardian,
            "workflow": "event_signup", "scope_reference": f"training_event:{event['id']}", "policy_version": "event-signup-v1",
            "status": "granted", "effective_at": "2026-01-01T00:00:00+00:00", "expires_at": None, "revoked_at": None})
        ok(client.post(path(event, "/entries"), headers=h(), json={
            "request_id": f"gl-enter-{rider}", "intent": "enter", "rider_id": f"r_{rider}", "horse_id": f"h_{rider}",
            "division_id": event["divisions"][0]["id"]}))
        ok(client.put(path(event, f"/stabling/h_{rider}"), headers=h(), json={
            "request_id": f"gl-stall-{rider}", "version": 0, "stall": f"{rider.title()} stall"}))
    ok(client.post(path(event, "/trips"), headers=h(), json={
        "request_id": "gl-trip", "label": "Big rig", "direction": "to_event", "responsible_user_id": "groom_gl",
        "planned_departure_at": f"{day}T05:00", "planned_arrival_at": f"{day}T07:00", "load": ["h_tia", "h_bex"], "checklist": []}))
    ok(client.put(path(event, "/estimate"), headers=h(), json={
        "request_id": "gl-costs", "version": 0, "items": [{"kind": "coaching", "amount_cents": 15000, "basis": "per_rider"}]}))
    ok(client.put(path(event, "/duties/plan"), headers=h(), json={
        "request_id": "gl-plan", "version": version(client, event, "/duties"), "attendance_rule": "whole_event"}))
    for rider, guardian in (("tia", "parent_gl"), ("bex", "bexparent_gl")):
        ok(client.post(path(event, "/duties/attendance"), headers=h(guardian), json={
            "request_id": f"gl-agree-{rider}", "version": version(client, event, "/duties"), "rider_id": f"r_{rider}",
            "scope": "whole_event"}))
    items = next(s for s in ok(client.get(path(event, "/duties"), headers=h()))["sections"] if s["key"] == "home_return")["items"]
    for item, rider in zip(items, ("tia", "bex")):
        ok(client.post(path(event, f"/duties/items/{item['id']}/assign"), headers=h(), json={
            "request_id": f"gl-duty-{rider}", "version": version(client, event, "/duties"), "assignee": {"rider_id": f"r_{rider}"}}))
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"start_date": "2026-01-10"}})  # the show has now happened
    for rider in ("tia", "bex"):
        entry = entry_of(db, event, rider)
        ok(client.put(path(event, f"/entries/{entry['id']}/result"), headers=h(), json={
            "request_id": f"gl-res-{rider}", "version": 0, "outcome": "completed", "placing": 2, "class_size": 9, "score": 78.5,
            "source": {"kind": "show_office_results", "reference": "Ring 1 sheet"}}))
        ok(client.post(path(event, f"/entries/{entry['id']}/publish-result"), headers=h(), json={
            "request_id": f"gl-pub-{rider}", "version": 1}))
    return event


def entry_of(db, event, rider):
    return db[te.ENTRIES].find_one({"event_id": event["id"], "rider_id": f"r_{rider}", "active": True}, {"_id": 0})


def about(name, view):
    """What this page says about its reader's riders: the part that names one, and nothing where it names none."""
    return {"event": lambda v: v["my_entries"], "documents": lambda v: v["entries"], "itinerary": lambda v: v["personal"]["entries"],
            "duties": lambda v: v["my_duties"], "logistics": lambda v: v["stabling"], "estimate": lambda v: list(v["parties"]),
            "results": lambda v: v["results"]}[name](view)


def reads(client, event, user):
    """The status each page answers this login with, and the list's."""
    return {"list": client.get(ROOT, headers=h(user)).status_code,
            **{name: client.get(path(event, page), headers=h(user)).status_code for name, page in PAGES.items()}}


def writes(client, db, event, user, rider="tia", rid="gl-w"):
    """The status each thing a family may do answers this login with, asked as the page asks it."""
    entry = entry_of(db, event, rider)
    duty = next(i for s in ok(client.get(path(event, "/duties"), headers=h()))["sections"] for i in s["items"]
                if (i.get("assignee") or {}).get("rider_id") == f"r_{rider}")
    asked = {
        "request": client.post(path(event, "/entry-requests"), headers=h(user), json={
            "request_id": f"{rid}-request", "rider_id": f"r_{rider}", "horse_id": None, "division_id": event["divisions"][1]["id"]}),
        "review": client.post(path(event, f"/entries/{entry['id']}/guardian-review"), headers=h(user), json={
            "request_id": f"{rid}-review", "version": entry["version"], "decision": "approve"}),
        "attendance": client.post(path(event, "/duties/attendance"), headers=h(user), json={
            "request_id": f"{rid}-attend", "version": version(client, event, "/duties"), "rider_id": f"r_{rider}",
            "scope": "whole_event"}),
        "limit": client.put(path(event, "/budget"), headers=h(user), json={
            "request_id": f"{rid}-limit", "version": version(client, event, "/estimate"), "rider_id": f"r_{rider}", "max_cents": 20000}),
        "outcome": client.post(path(event, f"/duties/items/{duty['id']}/outcome"), headers=h(user), json={
            "request_id": f"{rid}-done", "version": version(client, event, "/duties"), "status": "done"})}
    return {name: response.status_code for name, response in asked.items()}


# ---------------- The pages open, as they do for a parent ----------------

@pytest.mark.parametrize("login", LOGINS)
def test_each_page_answers_a_guardian_of_any_role_as_it_answers_a_parent(client, db, full, login):
    link(db, login, "tia")
    assert ok(client.get(ROOT, headers=h(login))) == ok(client.get(ROOT, headers=h("parent_gl")))
    for name, page in PAGES.items():
        theirs, parents = (ok(client.get(path(full, page), headers=h(user))) for user in (login, "parent_gl"))
        assert theirs == parents, name
        assert len(about(name, theirs)) == 1, (name, theirs)  # Tia's, and there is one of Bex's as well
        assert "bex" not in str(theirs).lower(), name


@pytest.mark.parametrize("login", LOGINS)
def test_a_guardian_of_any_role_never_gets_the_staff_view(client, db, full, login):
    link(db, login, "tia")
    page = ok(client.get(path(full), headers=h(login)))
    assert page["can_manage"] is False and "entries" not in page and "notes" not in page and "origin" not in page
    assert ok(client.get(path(full, "/documents"), headers=h(login)))["can_review"] is False
    assert "items" not in ok(client.get(path(full, "/estimate"), headers=h(login)))
    draft = new_event(client, "gl-draft", status="draft")
    assert set(reads(client, draft, login).values()) == {200, 404} and reads(client, draft, login)["list"] == 200
    assert draft["id"] not in str(ok(client.get(ROOT, headers=h(login))))


@pytest.mark.parametrize("login", LOGINS)
def test_a_guardian_of_any_role_does_what_a_parent_does(client, db, full, login):
    link(db, login, "tia")
    theirs = writes(client, db, full, login)
    # Tia's entry is past review, so that one answers a conflict; it isn't refused.
    assert theirs == {"request": 200, "review": 409, "attendance": 200, "limit": 200, "outcome": 200}


# ---------------- Only for a guardian who may decide the rider's events now ----------------

@pytest.mark.parametrize("login", LOGINS)
def test_without_a_guardian_link_every_page_refuses_as_it_did(client, db, full, login):
    db.riders.insert_one({"id": "r_ada", "barn_id": BARN, "full_name": "Ada", "minor_status": "adult", "account_user_id": login})
    assert set(reads(client, full, login).values()) == {403}  # billed for a rider, and no rider's guardian
    assert set(writes(client, db, full, login).values()) == {403}


@pytest.mark.parametrize("change", NOBODYS)
@pytest.mark.parametrize("login", LOGINS)
def test_a_link_that_does_not_decide_events_now_opens_nothing(client, db, full, login, change):
    link(db, login, "tia")
    assert set(reads(client, full, login).values()) == {200}
    change_link(db, login, "tia", NOBODYS[change])
    assert set(reads(client, full, login).values()) == {403}  # on the very next read
    assert set(writes(client, db, full, login).values()) == {403}


def test_a_link_to_one_rider_never_opens_anothers_pages(client, db, full):
    """The barn owner decides Tia's events, only lessons for Bex, and is billed for Ada."""
    link(db, "keeper_gl", "tia")
    link(db, "keeper_gl", "bex", authority_scopes=["LESSON_PARTICIPATION"])
    db.riders.insert_one({"id": "r_ada", "barn_id": BARN, "full_name": "Ada", "minor_status": "adult", "account_user_id": "keeper_gl"})
    ok(client.post(path(full, "/entries"), headers=h(), json={
        "request_id": "gl-enter-ada", "intent": "enter", "rider_id": "r_ada", "horse_id": None, "division_id": full["divisions"][1]["id"]}))
    for name, page in PAGES.items():
        view = ok(client.get(path(full, page), headers=h("keeper_gl")))
        assert len(about(name, view)) == 1, name
        assert not {"r_bex", "r_ada", "h_bex"} & set(str(view).replace("'", " ").split()), name
    others = writes(client, db, full, "keeper_gl", rider="bex")
    assert set(others.values()) == {404}, others


def test_training_rights_lent_to_a_guardian_do_not_open_the_staff_view(client, db, full):
    """Managing training by delegation is not a right to read these pages, and a guardian link doesn't make it one."""
    until = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    ok(client.post("/api/delegations", headers=h(), json={
        "to_user_id": "keeper_gl", "capabilities": ["training:write"], "ends_at": until, "reason": "Covering the show"}), 201)
    before = reads(client, full, "keeper_gl")
    assert set(before.values()) == {403}
    link(db, "keeper_gl", "tia")
    assert reads(client, full, "keeper_gl") == before
    assert acts_for(client, "keeper_gl") == []  # so the app doesn't offer pages that would refuse


@pytest.mark.parametrize("gone", [{"account_status": "deleted"}, {"barn_id": "barn_next"}], ids=["account-deleted", "at-another-barn"])
def test_the_riders_a_login_decides_for_are_a_current_members(client, db, on, gone):
    from core import training_event_guardians as guardians
    from core.db import db as app_db
    link(db, "keeper_gl", "tia")
    decides = partial(client.portal.call, guardians.event_signup_riders, app_db, {"id": "keeper_gl", "barn_id": BARN})
    assert [rider["id"] for rider in decides()] == ["r_tia"]
    db.users.update_one({"id": "keeper_gl"}, {"$set": gone})
    assert decides() == []


# ---------------- Money, horse names and turning 18 follow their own rules ----------------

def test_a_guardian_of_any_role_who_does_not_pay_sees_no_costs(client, db, full):
    """Tia is 18 and has taken over her billing. Her guardians still see her entry, and none of what it costs."""
    link(db, "keeper_gl", "tia")
    assert list(ok(client.get(path(full, "/estimate"), headers=h("keeper_gl")))["parties"]) == ["r_tia"]
    turns_18(db)
    pays(db, "tia_gl")
    for user in ("keeper_gl", "parent_gl"):
        costs = ok(client.get(path(full, "/estimate"), headers=h(user)))
        assert (costs["parties"], costs["my_budgets"]) == ({}, {}), user
        assert len(ok(client.get(path(full), headers=h(user)))["my_entries"]) == 1, user
    limit = {"request_id": "gl-limit", "version": version(client, full, "/estimate"), "rider_id": "r_tia", "max_cents": 5000}
    assert client.put(path(full, "/budget"), headers=h("keeper_gl"), json=limit).status_code == 404


def test_a_horse_that_removed_this_login_is_not_named_to_it(client, db, full):
    from core.horse_ledger_grants import REMOVED_FIELD
    link(db, "keeper_gl", "tia")
    db.horses.update_one({"id": "h_tia"}, {"$set": {REMOVED_FIELD: ["keeper_gl"]}})
    named = {user: ok(client.get(path(full), headers=h(user)))["my_entries"][0]["horse_name"] for user in ("keeper_gl", "parent_gl")}
    assert named == {"keeper_gl": "Horse no longer listed", "parent_gl": "Tias Horse"}


def turns_18(db):
    db.student_profiles.update_one({"id": "sp_tia"}, {"$set": {"minor_status": "adult"}})


def pays(db, payer):
    db.billing_responsibilities.insert_one({
        "id": f"br_{payer}", "barn_id": BARN, "payer_user_id": payer, "rider_id": "r_tia", "student_profile_id": None,
        "horse_id": None, "status": "active", "version": 1, "accepted_version": 1, "effective_from": "2026-01-01",
        "effective_through": None})


def waiting(client, event, user):
    """What this login's page and list say of Tia's one entry, which must agree: its state, and whether they may review it."""
    page = ok(client.get(path(event), headers=h(user)))
    listed = next(e for e in ok(client.get(ROOT, headers=h(user)))["items"] if e["id"] == event["id"])
    said = [[(e["state"], e["can_review"]) for e in view["entries" if view["can_manage"] else "my_entries"]] for view in (page, listed)]
    assert said[0] == said[1] and len(said[0]) == 1
    return said[0][0]


@pytest.mark.parametrize("login", LOGINS)
def test_an_adult_riders_request_waits_for_a_guardian_of_any_role_who_opens_it_and_reviews_it(client, db, on, login):
    db.guardian_links.delete_one({"id": "gl_parent_gl_tia"})  # this login is Tia's only guardian
    link(db, login, "tia")
    event = new_event(client, "gl-wait")
    ok(client.post(path(event, "/entry-requests"), headers=h("tia_gl"), json={
        "request_id": "gl-ask", "rider_id": "r_tia", "horse_id": None, "division_id": event["divisions"][0]["id"]}))
    turns_18(db)
    assert waiting(client, event, login) == ("requested", True) and waiting(client, event, "trainer_gl") == ("requested", False)
    entry = entry_of(db, event, "tia")
    after = ok(client.post(path(event, f"/entries/{entry['id']}/guardian-review"), headers=h(login), json={
        "request_id": "gl-approve", "version": entry["version"], "decision": "approve"}))
    assert [(e["state"], e["can_review"]) for e in after["my_entries"]] == [("awaiting_trainer", False)]


@pytest.mark.parametrize("login", LOGINS)
def test_when_that_guardians_link_ends_the_request_stops_waiting_and_the_page_refuses(client, db, on, login):
    db.guardian_links.delete_one({"id": "gl_parent_gl_tia"})
    link(db, login, "tia")
    event = new_event(client, "gl-stop")
    ok(client.post(path(event, "/entry-requests"), headers=h("tia_gl"), json={
        "request_id": "gl-ask", "rider_id": "r_tia", "horse_id": None, "division_id": event["divisions"][0]["id"]}))
    turns_18(db)
    assert waiting(client, event, "trainer_gl") == ("requested", False)
    change_link(db, login, "tia", {"status": "revoked"})
    assert waiting(client, event, "trainer_gl") == ("awaiting_trainer", False)
    assert set(reads(client, event, login).values()) == {403}


# ---------------- What the app's menu is told ----------------

def acts_for(client, user):
    return ok(client.get(f"{ROOT}/capabilities", headers=h(user)))["acts_for"]


TIA = {"id": "r_tia", "full_name": "Tia"}


def test_a_link_at_another_barn_names_nobody_here_and_opens_nothing(client, db, full):
    """The barn owner is a guardian for events too, of a rider at a second barn. That says nothing about this one."""
    db.barns.insert_one({"id": "barn_two", "name": "Second Barn", "status": "active"})
    db.student_profiles.insert_one({"id": "sp_cy", "barn_id": "barn_two", "full_name": "Cy", "minor_status": "minor_13_to_17"})
    db.riders.insert_one({"id": "r_cy", "barn_id": "barn_two", "full_name": "Cy", "student_profile_id": "sp_cy"})
    link(db, "keeper_gl", "cy", barn_id="barn_two")
    assert acts_for(client, "keeper_gl") == []
    assert set(reads(client, full, "keeper_gl").values()) == {403}
    link(db, "keeper_gl", "tia")
    assert acts_for(client, "keeper_gl") == [TIA]  # and Cy is still not among them


def test_the_app_is_told_which_riders_this_login_acts_for(client, db, on, monkeypatch):
    logins = ("keeper_gl", "vet_gl", "groom_gl", "trainer_gl", "tia_gl")
    assert {user: acts_for(client, user) for user in logins} == {user: [] for user in logins}
    assert acts_for(client, "parent_gl") == [TIA]
    for user in ("keeper_gl", "vet_gl", "groom_gl"):
        link(db, user, "tia")
        link(db, user, "bex", authority_scopes=["LESSON_PARTICIPATION"])
    assert [acts_for(client, user) for user in ("keeper_gl", "vet_gl", "groom_gl")] == [[TIA]] * 3
    change_link(db, "keeper_gl", "tia", {"status": "revoked"})
    assert acts_for(client, "keeper_gl") == []
    monkeypatch.setenv("TRAINING_FEATURES", "")
    assert acts_for(client, "vet_gl") == []  # nothing to show while events are off
