"""FF-17-R001/R002: training events, copy-safe templates, entries and admission.

Real app and MongoDB (replica set, for the admission transaction). The
feature is off unless TRAINING_FEATURES names ``events``.
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import training_events as te
from core.auth import create_token

BARN = "barn_te"
ROOT = "/api/training-events"
USERS = {"admin_te": "admin", "trainer_te": "trainer", "owner_te": "horse_owner", "owner2_te": "horse_owner",
         "groom_te": "groom"}


def h(user="trainer_te", barn=BARN):
    return {"Authorization": f"Bearer {create_token(user, USERS.get(user, 'trainer'), barn)}", "Content-Type": "application/json"}


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Events Barn", "status": "active"})
    db.barns.insert_one({"id": "barn_other", "name": "Other Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.users.insert_one({"id": "trainer_other", "email": "to@example.test", "full_name": "Other", "role": "trainer",
                         "barn_id": "barn_other", "email_verified": True, "account_status": "active", "role_status": "active"})
    db.riders.insert_many([
        {"id": "r1", "barn_id": BARN, "full_name": "Ada Rider", "minor_status": "adult", "account_user_id": "owner_te"},
        {"id": "r2", "barn_id": BARN, "full_name": "Bea Rider", "minor_status": "adult", "account_user_id": "owner2_te"},
        {"id": "r3", "barn_id": BARN, "full_name": "Cy Rider", "minor_status": "adult"},
        {"id": "r_foreign", "barn_id": "barn_other", "full_name": "Foreign", "minor_status": "adult"},
    ])
    db.horses.insert_many([{"id": f"h{n}", "barn_id": BARN, "name": f"Horse {n}", "status": "active"} for n in (1, 2, 3)]
                          + [{"id": "h_foreign", "barn_id": "barn_other", "name": "Foreign", "status": "active"}])


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "events")


@pytest.fixture
def db(isolated_app_database):
    seed(isolated_app_database)
    return isolated_app_database


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def event_body(rid="ev-create-1", **extra):
    body = {"request_id": rid, "title": "Autumn Classic", "discipline": "hunter", "kind": "show",
            "start_date": "2026-11-14", "end_date": "2026-11-15", "location": "Show grounds", "notes": "Private trainer notes",
            "sections": [{"key": "arrival", "title": "Arrival and check-in", "optional": False},
                         {"key": "duties", "title": "Barn duties", "optional": True}],
            "divisions": [{"name": "Cross rails", "capacity": 2, "waitlist": True},
                          {"name": "Hunter 2'6", "capacity": 1, "waitlist": False}],
            "capacity": None}
    body.update(extra)
    return body


def make_open(client, user="trainer_te", **extra):
    event = ok(client.post(ROOT, headers=h(user), json=event_body(**extra)))
    return ok(client.post(f"{ROOT}/{event['id']}/status", headers=h(user),
                          json={"request_id": f"open-{event['id'][-8:]}", "version": event["version"], "status": "open"}))


def div(event, index):
    return event["divisions"][index]["id"]


def enter(client, event, rid, rider="r1", horse="h1", division=0, intent="enter", user="trainer_te"):
    return client.post(f"{ROOT}/{event['id']}/entries", headers=h(user), json={
        "request_id": f"entry-{rid}", "intent": intent, "rider_id": rider, "horse_id": horse, "division_id": div(event, division)})


def entry_of(view, rider, division_id=None):
    rows = [e for e in view["entries"] if e["rider_id"] == rider and (division_id is None or e["division_id"] == division_id)]
    assert len(rows) == 1, view["entries"]
    return rows[0]


def current(client, event, user="trainer_te"):
    return ok(client.get(f"{ROOT}/{event['id']}", headers=h(user)))


# ------------------------------------------------------------- switch

def test_switch_off_hides_everything_but_capabilities(client, db):
    caps = ok(client.get(f"{ROOT}/capabilities", headers=h()))
    assert caps["available"] is False and caps["creation_paths"]["blank"] is False
    for method, path in (("get", ROOT), ("post", ROOT), ("get", f"{ROOT}/x"), ("get", "/api/training-event-templates"),
                         ("post", f"{ROOT}/x/entries"), ("post", f"{ROOT}/interest")):
        response = getattr(client, method)(path, headers=h(), **({"json": {}} if method == "post" else {}))
        assert response.status_code == 404, (method, path, response.text)
    assert db[te.EVENTS].count_documents({}) == 0


def test_capabilities_name_the_unbuilt_ai_path(client, db, on):
    caps = ok(client.get(f"{ROOT}/capabilities", headers=h()))
    assert caps["available"] is True
    assert caps["creation_paths"] == {"blank": True, "template": True, "ai_guided": False}
    assert "not available" in caps["unavailable"]["ai_guided"]
    refused = client.post(ROOT, headers=h(), json=event_body(creation_path="ai_guided"))
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "creation_path_unavailable"


# ------------------------------------------------------------- events

def test_blank_event_is_a_versioned_draft_with_exact_retry(client, db, on):
    first = ok(client.post(ROOT, headers=h(), json=event_body()))
    assert first["status"] == "draft" and first["version"] == 1 and first["origin"] == {"kind": "blank"}
    assert [d["name"] for d in first["divisions"]] == ["Cross rails", "Hunter 2'6"]
    assert all(d["id"].startswith("div_") for d in first["divisions"])
    again = ok(client.post(ROOT, headers=h(), json=event_body()))
    assert again["id"] == first["id"] and db[te.EVENTS].count_documents({}) == 1
    reused = client.post(ROOT, headers=h(), json=event_body(title="Different"))
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "request_id_reused"


@pytest.mark.parametrize("change,message", [
    ({"title": ""}, "title"), ({"start_date": "14/11/2026"}, "start_date"), ({"end_date": "2026-11-01"}, "end_date"),
    ({"kind": "race"}, "kind"), ({"capacity": 0}, "capacity"), ({"divisions": [{"name": "A"}, {"name": "a"}]}, "unique"),
    ({"divisions": [{"name": "A", "capacity": True}]}, "capacity"), ({"sections": [{"key": "Bad Key", "title": "x"}]}, "section key"),
    ({"divisions": [{"id": "div_made_up", "name": "A"}]}, "Unknown division"), ({"roster_visibility": "everyone"}, "roster_visibility"),
])
def test_event_fields_are_validated(client, db, on, change, message):
    response = client.post(ROOT, headers=h(), json=event_body(**change))
    assert response.status_code == 422 and message in response.text


@pytest.mark.parametrize("user", ["owner_te", "groom_te"])
def test_only_training_staff_create_and_participants_never_see_drafts(client, db, on, user):
    assert client.post(ROOT, headers=h(user), json=event_body()).status_code == 403
    draft = ok(client.post(ROOT, headers=h(), json=event_body()))
    assert ok(client.get(ROOT, headers=h(user)))["items"] == []
    assert client.get(f"{ROOT}/{draft['id']}", headers=h(user)).status_code == 404


def test_other_barn_cannot_read_or_change_an_event(client, db, on):
    event = make_open(client)
    assert client.get(f"{ROOT}/{event['id']}", headers=h("trainer_other", "barn_other")).status_code == 404
    assert client.patch(f"{ROOT}/{event['id']}", headers=h("trainer_other", "barn_other"),
                        json={"request_id": "foreign-edit", "version": event["version"], "title": "x"}).status_code == 404


def test_stale_edit_is_refused_and_exact_retry_is_idempotent(client, db, on):
    event = ok(client.post(ROOT, headers=h(), json=event_body()))
    edited = ok(client.patch(f"{ROOT}/{event['id']}", headers=h(), json={"request_id": "edit-one", "version": 1, "title": "Renamed"}))
    assert edited["version"] == event["version"] + 1 and edited["title"] == "Renamed"
    replay = ok(client.patch(f"{ROOT}/{event['id']}", headers=h(), json={"request_id": "edit-one", "version": 1, "title": "Renamed"}))
    assert replay["version"] == 2
    stale = client.patch(f"{ROOT}/{event['id']}", headers=h(), json={"request_id": "edit-two", "version": 1, "title": "Lost update"})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "event_changed"
    assert stale.json()["detail"]["current"]["title"] == "Renamed"


def test_status_moves(client, db, on):
    event = ok(client.post(ROOT, headers=h(), json=event_body()))
    refused = client.post(f"{ROOT}/{event['id']}/status", headers=h(), json={"request_id": "close-draft", "version": 1, "status": "closed"})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "status_move_refused"
    opened = ok(client.post(f"{ROOT}/{event['id']}/status", headers=h(), json={"request_id": "open-it", "version": 1, "status": "open"}))
    ok(enter(client, opened, "entry-cancel-block"))
    blocked = client.post(f"{ROOT}/{event['id']}/status", headers=h(), json={"request_id": "cancel-it", "version": 2, "status": "cancelled"})
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "event_has_entries"
    assert current(client, opened)["status"] == "open"  # the refused cancel changed nothing
    entry = entry_of(current(client, opened), "r1")
    ok(client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/withdraw", headers=h(),
                   json={"request_id": "wd-before-cancel", "version": entry["version"], "reason": "Lame"}))
    version = current(client, opened)["version"]
    cancelled = ok(client.post(f"{ROOT}/{event['id']}/status", headers=h(), json={"request_id": "cancel-now", "version": version, "status": "cancelled"}))
    assert cancelled["status"] == "cancelled"
    edit = client.patch(f"{ROOT}/{event['id']}", headers=h(), json={"request_id": "edit-cancelled", "version": cancelled["version"], "title": "x"})
    assert edit.status_code == 409 and edit.json()["detail"]["code"] == "event_cancelled"


def test_caps_cannot_drop_below_entered_and_used_divisions_stay(client, db, on):
    event = make_open(client)
    ok(enter(client, event, "cap-a", rider="r1"))
    ok(enter(client, event, "cap-b", rider="r2", horse="h2"))
    view = current(client, event)
    lower = [{**d, "capacity": 1} if i == 0 else d for i, d in enumerate(
        [{k: d[k] for k in ("id", "name", "capacity", "waitlist")} for d in view["divisions"]])]
    refused = client.patch(f"{ROOT}/{event['id']}", headers=h(), json={"request_id": "lower-cap", "version": view["version"], "divisions": lower})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "capacity_below_entered"
    removed = [{k: d[k] for k in ("id", "name", "capacity", "waitlist")} for d in view["divisions"][1:]]
    refused = client.patch(f"{ROOT}/{event['id']}", headers=h(), json={"request_id": "drop-div", "version": view["version"], "divisions": removed})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "division_in_use"
    event_cap = client.patch(f"{ROOT}/{event['id']}", headers=h(), json={"request_id": "event-cap", "version": view["version"], "capacity": 1})
    assert event_cap.status_code == 409 and event_cap.json()["detail"]["code"] == "capacity_below_entered"
    assert current(client, event)["version"] == view["version"]  # refused edits wrote nothing


# ------------------------------------------------------------ templates

def test_template_copies_structure_only_and_events_get_their_own_ids(client, db, on):
    event = make_open(client)
    ok(enter(client, event, "tpl-entry"))
    template = ok(client.post(f"{ROOT}/{event['id']}/template", headers=h(), json={"request_id": "tpl-copy-1", "name": "Hunter show"}))
    stored = db[te.TEMPLATES].find_one({"id": template["id"]}, {"_id": 0})
    for private in ("notes", "location", "start_date", "end_date", "title", "entries", "roster_visibility"):
        assert private not in template and private not in stored
    assert "Private trainer notes" not in str(stored) and "Ada Rider" not in str(stored) and "Show grounds" not in str(stored)
    assert not db[te.ENTRIES].find_one({"event_id": {"$ne": event["id"]}})
    assert [d["name"] for d in template["divisions"]] == ["Cross rails", "Hunter 2'6"]
    assert all("id" not in d for d in template["divisions"])
    made = ok(client.post(ROOT, headers=h(), json={"request_id": "from-tpl-1", "title": "Spring Classic", "template_id": template["id"],
                                                  "template_version": template["version"], "start_date": "2027-04-10"}))
    assert made["origin"] == {"kind": "template", "template_id": template["id"], "template_version": 1}
    assert [d["name"] for d in made["divisions"]] == ["Cross rails", "Hunter 2'6"]
    assert {d["id"] for d in made["divisions"]}.isdisjoint({d["id"] for d in event["divisions"]})
    assert made["entries"] == [] and made["notes"] is None and made["location"] is None


def test_template_version_and_shape_are_checked(client, db, on):
    template = ok(client.post("/api/training-event-templates", headers=h(), json={
        "request_id": "tpl-new-1", "name": "Clinic", "kind": "clinic", "divisions": [{"name": "Group A", "capacity": 6}]}))
    stale = client.post(ROOT, headers=h(), json={"request_id": "tpl-stale", "title": "X", "template_id": template["id"], "template_version": 9})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "template_changed"
    mixed = client.post(ROOT, headers=h(), json={"request_id": "tpl-mixed", "title": "X", "template_id": template["id"],
                                                 "template_version": 1, "divisions": [{"name": "Other"}]})
    assert mixed.status_code == 422


def test_editing_a_template_does_not_change_events_made_from_it(client, db, on):
    template = ok(client.post("/api/training-event-templates", headers=h(), json={
        "request_id": "tpl-edit-1", "name": "Clinic", "divisions": [{"name": "Group A", "capacity": 6}]}))
    made = ok(client.post(ROOT, headers=h(), json={"request_id": "tpl-made-1", "title": "Clinic day", "template_id": template["id"], "template_version": 1}))
    edited = ok(client.patch(f"/api/training-event-templates/{template['id']}", headers=h(), json={
        "request_id": "tpl-edit-2", "version": 1, "divisions": [{"name": "Group B", "capacity": 3}]}))
    assert edited["version"] == 2 and edited["divisions"][0]["name"] == "Group B"
    assert [d["name"] for d in current(client, made)["divisions"]] == ["Group A"]
    stale = client.patch(f"/api/training-event-templates/{template['id']}", headers=h(), json={"request_id": "tpl-edit-3", "version": 1, "name": "x"})
    assert stale.status_code == 409


# -------------------------------------------------------- entries/admission

def test_cap_then_ordered_waitlist_then_full(client, db, on):
    event = make_open(client)
    ok(enter(client, event, "wl-1", rider="r1", horse="h1"))
    ok(enter(client, event, "wl-2", rider="r2", horse="h2"))
    ok(enter(client, event, "wl-3", rider="r3", horse="h3"))
    ok(enter(client, event, "wl-4", rider="r1", horse="h2"))
    view = current(client, event)
    states = sorted((e["state"], e["waitlist_position"]) for e in view["entries"])
    assert states == [("entered", None), ("entered", None), ("waitlisted", 1), ("waitlisted", 2)]
    assert view["divisions"][0]["entered"] == 2 and view["divisions"][0]["waitlisted"] == 2
    ok(enter(client, event, "nw-1", rider="r1", division=1))
    full = enter(client, event, "nw-2", rider="r2", horse="h2", division=1)
    assert full.status_code == 409 and full.json()["detail"]["code"] == "division_full"


def test_event_wide_cap_applies_across_divisions(client, db, on):
    event = make_open(client, rid="ev-cap-total", capacity=1)
    ok(enter(client, event, "tot-1", rider="r1"))
    second = ok(enter(client, event, "tot-2", rider="r2", horse="h2"))  # division 0 has room but the event does not
    assert entry_of(second, "r2")["state"] == "waitlisted"
    refused = enter(client, event, "tot-3", rider="r3", horse="h3", division=1)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "division_full"


def test_interest_holds_no_place_and_cannot_jump_the_waitlist(client, db, on):
    event = make_open(client)
    ok(enter(client, event, "int-1", rider="r3", horse="h3", intent="interest"))
    ok(enter(client, event, "int-2", rider="r1"))
    ok(enter(client, event, "int-3", rider="r2", horse="h2"))
    view = current(client, event)
    assert view["divisions"][0]["entered"] == 2 and view["divisions"][0]["interested"] == 1
    ok(enter(client, event, "int-4", rider="r1", horse="h2"))  # waitlisted #1
    interested = entry_of(current(client, event), "r3")
    admitted = ok(client.post(f"{ROOT}/{event['id']}/entries/{interested['id']}/admit", headers=h(),
                              json={"request_id": "admit-int", "version": interested["version"]}))
    after = entry_of(admitted, "r3")
    assert after["state"] == "waitlisted" and after["waitlist_position"] == 2


def test_withdraw_frees_a_place_but_fills_nothing_and_order_holds(client, db, on):
    event = make_open(client)
    for rid, rider, horse in (("o-1", "r1", "h1"), ("o-2", "r2", "h2"), ("o-3", "r3", "h3"), ("o-4", "r1", "h2")):
        ok(enter(client, event, rid, rider=rider, horse=horse))
    view = current(client, event)
    first = next(e for e in view["entries"] if e["waitlist_position"] == 1)
    second = next(e for e in view["entries"] if e["waitlist_position"] == 2)
    entered = next(e for e in view["entries"] if e["state"] == "entered")
    ok(client.post(f"{ROOT}/{event['id']}/entries/{entered['id']}/withdraw", headers=h(),
                   json={"request_id": "req-o-wd", "version": entered["version"], "reason": "Horse lame"}))
    after = current(client, event)
    assert after["divisions"][0]["entered"] == 1 and after["divisions"][0]["waitlisted"] == 2  # nothing auto-promoted
    jump = client.post(f"{ROOT}/{event['id']}/entries/{second['id']}/admit", headers=h(), json={"request_id": "o-jump", "version": second["version"]})
    assert jump.status_code == 409 and jump.json()["detail"]["code"] == "waitlist_order"
    admitted = ok(client.post(f"{ROOT}/{event['id']}/entries/{first['id']}/admit", headers=h(),
                              json={"request_id": "o-head", "version": first["version"]}))
    assert next(e for e in admitted["entries"] if e["id"] == first["id"])["state"] == "entered"
    still_full = client.post(f"{ROOT}/{event['id']}/entries/{second['id']}/admit", headers=h(), json={"request_id": "o-next", "version": second["version"]})
    assert still_full.status_code == 409 and still_full.json()["detail"]["code"] == "division_full"


def test_one_active_entry_per_pair_and_division_but_divisions_are_independent(client, db, on):
    event = make_open(client)
    ok(enter(client, event, "pair-1"))
    duplicate = enter(client, event, "pair-2")
    assert duplicate.status_code == 409 and duplicate.json()["detail"]["code"] == "pair_already_active"
    other_division = ok(enter(client, event, "pair-3", division=1))
    rows = [e for e in other_division["entries"] if e["rider_id"] == "r1"]
    assert len(rows) == 2 and {r["division_id"] for r in rows} == {div(event, 0), div(event, 1)}
    first = entry_of(other_division, "r1", div(event, 0))
    ok(client.post(f"{ROOT}/{event['id']}/entries/{first['id']}/withdraw", headers=h(), json={"request_id": "pair-wd", "version": first["version"], "reason": "Change"}))
    ok(enter(client, event, "pair-4"))  # re-entering after withdrawal is allowed


def test_exact_entry_retry_and_reused_request_id(client, db, on):
    event = make_open(client)
    ok(enter(client, event, "retry-1"))
    ok(enter(client, event, "retry-1"))
    assert db[te.ENTRIES].count_documents({"event_id": event["id"]}) == 1
    reused = enter(client, event, "retry-1", rider="r2", horse="h2")
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "request_id_reused"


def test_stale_entry_change_is_refused_and_exact_retry_is_idempotent(client, db, on):
    event = make_open(client)
    entry = entry_of(ok(enter(client, event, "st-1")), "r1")
    body = {"request_id": "req-st-wd", "version": entry["version"], "reason": "Sick"}
    ok(client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/withdraw", headers=h(), json=body))
    ok(client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/withdraw", headers=h(), json=body))
    stale = client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/withdraw", headers=h(),
                        json={"request_id": "st-wd2", "version": entry["version"], "reason": "Again"})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "entry_changed"


@pytest.mark.parametrize("rider,horse", [("r_foreign", "h1"), ("r1", "h_foreign"), ("nobody", None), ("r1", 7)])
def test_entries_need_this_barns_rider_and_horse(client, db, on, rider, horse):
    event = make_open(client)
    response = enter(client, event, "foreign-pair", rider=rider, horse=horse)
    assert response.status_code == 422 and db[te.ENTRIES].count_documents({}) == 0


def test_entries_need_an_open_event(client, db, on):
    draft = ok(client.post(ROOT, headers=h(), json=event_body()))
    response = enter(client, draft, "draft-entry")
    assert response.status_code == 409 and response.json()["detail"]["code"] == "event_not_open"


def test_participants_cannot_write_entries(client, db, on):
    event = make_open(client)
    assert enter(client, event, "owner-entry", user="owner_te").status_code == 403


def test_confirmation_is_per_entry_and_only_for_entered_pairs(client, db, on):
    event = make_open(client)
    ok(enter(client, event, "cf-1", rider="r1"))
    view = ok(enter(client, event, "cf-2", rider="r1", division=1))
    a, b = entry_of(view, "r1", div(event, 0)), entry_of(view, "r1", div(event, 1))
    confirmed = ok(client.post(f"{ROOT}/{event['id']}/entries/{a['id']}/confirmation", headers=h(),
                               json={"request_id": "req-cf-a", "version": a["version"], "state": "confirmed", "note": "Office email 12 Nov"}))
    assert entry_of(confirmed, "r1", div(event, 0))["confirmation"]["state"] == "confirmed"
    assert entry_of(confirmed, "r1", div(event, 1))["confirmation"]["state"] == "not_recorded"
    assert "submitted" not in te.CONFIRMATIONS
    ok(enter(client, event, "cf-3", rider="r2", horse="h2"))
    waiting = entry_of(ok(enter(client, event, "cf-4", rider="r3", horse="h3")), "r3")
    refused = client.post(f"{ROOT}/{event['id']}/entries/{waiting['id']}/confirmation", headers=h(),
                          json={"request_id": "req-cf-w", "version": waiting["version"], "state": "confirmed"})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "entry_not_entered"


# ------------------------------------------------------------ projections

def test_participants_see_counts_and_their_own_entries_only(client, db, on):
    event = make_open(client)
    ok(enter(client, event, "pv-1", rider="r1"))
    ok(enter(client, event, "pv-2", rider="r2", horse="h2"))
    ok(enter(client, event, "pv-3", rider="r3", horse="h3"))
    mine = ok(client.get(f"{ROOT}/{event['id']}", headers=h("owner_te")))
    assert mine["divisions"][0]["entered"] == 2 and mine["divisions"][0]["waitlisted"] == 1
    assert "interested" not in mine["divisions"][0] and "entries" not in mine and "notes" not in mine
    assert [e["rider_name"] for e in mine["my_entries"]] == ["Ada Rider"] and mine["my_entries"][0]["state"] == "entered"
    assert mine["roster"] is None
    assert "Bea Rider" not in str(mine) and "Cy Rider" not in str(mine) and "r2" not in str(mine)
    staff = current(client, event)
    assert {e["rider_name"] for e in staff["entries"]} == {"Ada Rider", "Bea Rider", "Cy Rider"}


def test_released_roster_shows_entered_names_only(client, db, on):
    event = make_open(client, rid="ev-released", roster_visibility="names_released")
    ok(enter(client, event, "rl-1", rider="r1"))
    ok(enter(client, event, "rl-2", rider="r2", horse="h2"))
    ok(enter(client, event, "rl-3", rider="r3", horse="h3"))  # waitlisted: not on the released roster
    mine = ok(client.get(f"{ROOT}/{event['id']}", headers=h("owner_te")))
    assert mine["roster"] == [{"division_id": div(event, 0), "rider_name": "Bea Rider", "horse_name": "Horse 2"}]
    assert "Cy Rider" not in str(mine)


def test_a_removed_account_link_removes_my_entries(client, db, on):
    event = make_open(client)
    ok(enter(client, event, "rv-1", rider="r1"))
    assert len(ok(client.get(f"{ROOT}/{event['id']}", headers=h("owner_te")))["my_entries"]) == 1
    db.riders.update_one({"id": "r1"}, {"$unset": {"account_user_id": ""}})
    after = ok(client.get(f"{ROOT}/{event['id']}", headers=h("owner_te")))
    assert after["my_entries"] == [] and "Ada Rider" not in str(after)


# ---------------------------------------------------------- season interest

def test_season_interest_records_each_event_independently(client, db, on):
    a = make_open(client, rid="ev-season-a")
    b = make_open(client, rid="ev-season-b")
    closed = make_open(client, rid="ev-season-c")
    ok(client.post(f"{ROOT}/{closed['id']}/status", headers=h(), json={"request_id": "close-c", "version": closed["version"], "status": "closed"}))
    result = ok(client.post(f"{ROOT}/interest", headers=h(), json={
        "request_id": "season-1", "rider_id": "r1", "horse_id": "h1",
        "selections": [{"event_id": a["id"], "division_id": div(a, 0)}, {"event_id": b["id"], "division_id": div(b, 1)},
                       {"event_id": closed["id"], "division_id": div(closed, 0)}]}))
    assert [r["outcome"] for r in result["results"]] == ["recorded", "recorded", "not_recorded"]
    assert result["results"][2]["code"] == "event_not_open"
    assert db[te.ENTRIES].count_documents({"state": "interested"}) == 2
    again = ok(client.post(f"{ROOT}/interest", headers=h(), json={
        "request_id": "season-1", "rider_id": "r1", "horse_id": "h1",
        "selections": [{"event_id": a["id"], "division_id": div(a, 0)}, {"event_id": b["id"], "division_id": div(b, 1)},
                       {"event_id": closed["id"], "division_id": div(closed, 0)}]}))
    assert [r["outcome"] for r in again["results"]] == ["recorded", "recorded", "not_recorded"]
    assert db[te.ENTRIES].count_documents({"state": "interested"}) == 2


# ------------------------------------------------------------ concurrency

@pytest.mark.parametrize("waitlist", [True, False])
def test_concurrent_final_place_goes_to_exactly_one_entry(client, db, on, mongo_url, waitlist):
    event = make_open(client, rid=f"ev-race-{waitlist}", divisions=[{"name": "Only", "capacity": 1, "waitlist": waitlist}])
    trainer = {"id": "trainer_te", "role": "trainer", "barn_id": BARN}

    async def race():
        motor = AsyncIOMotorClient(mongo_url)
        try:
            mdb = motor[db.name]
            async def one(n, rider, horse):
                try:
                    await te.create_entry(mdb, trainer, event["id"], {"request_id": f"race-{waitlist}-{n}", "intent": "enter",
                                                                     "rider_id": rider, "horse_id": horse, "division_id": div(event, 0)})
                    return "ok"
                except HTTPException as exc:
                    return exc.detail["code"] if isinstance(exc.detail, dict) else exc.detail
            return await asyncio.gather(*(one(n, r, hh) for n, (r, hh) in enumerate([("r1", "h1"), ("r2", "h2"), ("r3", "h3")])))
        finally:
            motor.close()

    outcomes = asyncio.run(race())
    rows = list(db[te.ENTRIES].find({"event_id": event["id"]}, {"_id": 0}))
    assert sum(1 for r in rows if r["state"] == "entered") == 1
    if waitlist:
        assert outcomes == ["ok", "ok", "ok"]
        assert sorted(r["waitlist_position"] for r in rows if r["state"] == "waitlisted") == [1, 2]
    else:
        assert sorted(outcomes) == ["division_full", "division_full", "ok"] and len(rows) == 1


def test_a_freed_place_goes_to_the_waitlist_not_a_newcomer(client, db, on):
    event = make_open(client)
    for rid, rider, horse in (("fq-1", "r1", "h1"), ("fq-2", "r2", "h2"), ("fq-3", "r3", "h3")):
        ok(enter(client, event, rid, rider=rider, horse=horse))
    ok(enter(client, event, "fq-int", rider="r1", horse="h3", intent="interest"))
    view = current(client, event)
    leaving = next(e for e in view["entries"] if e["state"] == "entered")
    ok(client.post(f"{ROOT}/{event['id']}/entries/{leaving['id']}/withdraw", headers=h(),
                   json={"request_id": "fq-withdraw", "version": leaving["version"], "reason": "Moved"}))
    ok(enter(client, event, "fq-new", rider="r2", horse="h1"))
    newcomer = next(e for e in current(client, event)["entries"] if e["rider_id"] == "r2" and e["horse_id"] == "h1")
    assert newcomer["state"] == "waitlisted" and newcomer["waitlist_position"] == 2
    interested = next(e for e in current(client, event)["entries"] if e["state"] == "interested")
    admitted = ok(client.post(f"{ROOT}/{event['id']}/entries/{interested['id']}/admit", headers=h(),
                              json={"request_id": "fq-admit", "version": interested["version"]}))
    assert next(e for e in admitted["entries"] if e["id"] == interested["id"])["state"] == "waitlisted"
    assert admitted["divisions"][0]["entered"] == 1  # the freed place is still open for the waitlist head



# ------------------------------------------------------- review additions

def test_reused_request_id_with_a_different_body_is_refused_everywhere(client, db, on):
    event = make_open(client)
    view = ok(enter(client, event, "ru-1"))
    entry = entry_of(view, "r1")
    edit = {"request_id": "ru-edit", "version": view["version"], "title": "One"}
    ok(client.patch(f"{ROOT}/{event['id']}", headers=h(), json=edit))
    reused = client.patch(f"{ROOT}/{event['id']}", headers=h(), json={**edit, "title": "Two"})
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "request_id_reused"
    confirm = {"request_id": "ru-confirm", "version": entry["version"], "state": "confirmed", "note": "first"}
    after = ok(client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/confirmation", headers=h(), json=confirm))
    reused = client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/confirmation", headers=h(), json={**confirm, "note": "second"})
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "request_id_reused"
    withdraw = {"request_id": "ru-withdraw", "version": entry_of(after, "r1")["version"], "reason": "Lame"}
    ok(client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/withdraw", headers=h(), json=withdraw))
    reused = client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/withdraw", headers=h(), json={**withdraw, "reason": "Other"})
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "request_id_reused"
    template = ok(client.post("/api/training-event-templates", headers=h(), json={"request_id": "ru-tpl-new", "name": "T"}))
    tpl_edit = {"request_id": "ru-tpl-edit", "version": template["version"], "name": "T2"}
    ok(client.patch(f"/api/training-event-templates/{template['id']}", headers=h(), json=tpl_edit))
    reused = client.patch(f"/api/training-event-templates/{template['id']}", headers=h(), json={**tpl_edit, "name": "T3"})
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "request_id_reused"
    stored = db[te.ENTRIES].find_one({"id": entry["id"]})
    assert stored["withdrawn_reason"] == "Lame" and stored["confirmation"]["note"] == "first"


def test_versions_must_be_whole_numbers(client, db, on):
    event = ok(client.post(ROOT, headers=h(), json=event_body()))
    response = client.patch(f"{ROOT}/{event['id']}", headers=h(), json={"request_id": "bool-version", "version": True, "title": "x"})
    assert response.status_code == 422


def test_create_from_template_retry_survives_a_template_edit(client, db, on):
    template = ok(client.post("/api/training-event-templates", headers=h(), json={
        "request_id": "tr-tpl-new", "name": "Clinic", "kind": "clinic", "divisions": [{"name": "Group A"}]}))
    body = {"request_id": "tr-make", "title": "Day one", "template_id": template["id"], "template_version": 1}
    made = ok(client.post(ROOT, headers=h(), json=body))
    ok(client.patch(f"/api/training-event-templates/{template['id']}", headers=h(), json={"request_id": "tr-tpl-edit", "version": 1, "name": "New"}))
    again = ok(client.post(ROOT, headers=h(), json=body))
    assert again["id"] == made["id"] and db[te.EVENTS].count_documents({}) == 1


def test_what_the_person_types_overrides_template_defaults(client, db, on):
    template = ok(client.post("/api/training-event-templates", headers=h(), json={
        "request_id": "ov-tpl-new", "name": "Show", "kind": "show", "discipline": "hunter", "capacity": 10}))
    made = ok(client.post(ROOT, headers=h(), json={"request_id": "ov-make", "title": "Schooling day", "template_id": template["id"],
                                                  "template_version": 1, "kind": "schooling", "capacity": 4}))
    assert made["kind"] == "schooling" and made["capacity"] == 4 and made["discipline"] == "hunter"
    assert made["roster_visibility"] == "count_only"


def test_event_cap_waiter_is_not_jumped_by_another_division(client, db, on):
    event = make_open(client, rid="ev-jump", capacity=2,
                      divisions=[{"name": "A", "capacity": 5, "waitlist": True}, {"name": "B", "capacity": 5, "waitlist": False}])
    ok(enter(client, event, "jp-1", rider="r1", horse="h1", division=0))
    ok(enter(client, event, "jp-2", rider="r2", horse="h2", division=0))
    waiting = entry_of(ok(enter(client, event, "jp-3", rider="r3", horse="h3", division=0)), "r3")
    assert waiting["state"] == "waitlisted"
    leaving = entry_of(current(client, event), "r1")
    ok(client.post(f"{ROOT}/{event['id']}/entries/{leaving['id']}/withdraw", headers=h(),
                   json={"request_id": "jp-withdraw", "version": leaving["version"], "reason": "Out"}))
    jump = enter(client, event, "jp-4", rider="r1", horse="h2", division=1)  # B has room and no waitlist
    assert jump.status_code == 409 and jump.json()["detail"]["code"] == "division_full"
    admitted = ok(client.post(f"{ROOT}/{event['id']}/entries/{waiting['id']}/admit", headers=h(),
                              json={"request_id": "jp-admit", "version": waiting["version"]}))
    assert entry_of(admitted, "r3")["state"] == "entered"


@pytest.fixture
def minor(db):
    db.riders.insert_one({"id": "r_minor", "barn_id": BARN, "full_name": "Kid Rider", "minor_status": "minor_13_to_17"})
    db.riders.insert_one({"id": "r_unknown", "barn_id": BARN, "full_name": "Ageless Rider"})


@pytest.mark.parametrize("rider", ["r_minor", "r_unknown"])
def test_minors_are_interest_only_until_guardian_routing_exists(client, db, on, minor, rider):
    event = make_open(client)
    refused = enter(client, event, f"mn-{rider}", rider=rider)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "guardian_routing_required"
    interest = entry_of(ok(enter(client, event, f"mi-{rider}", rider=rider, intent="interest")), rider)
    admit = client.post(f"{ROOT}/{event['id']}/entries/{interest['id']}/admit", headers=h(),
                        json={"request_id": f"ma-{rider}", "version": interest["version"]})
    assert admit.status_code == 409 and admit.json()["detail"]["code"] == "guardian_routing_required"
    assert db[te.ENTRIES].find_one({"id": interest["id"]})["state"] == "interested"


def test_released_roster_never_names_minors(client, db, on, minor):
    event = make_open(client, rid="ev-roster-minor", roster_visibility="names_released",
                      divisions=[{"name": "Open", "capacity": None, "waitlist": False}])
    ok(enter(client, event, "rm-1", rider="r2", horse="h2"))
    db[te.ENTRIES].insert_one({**db[te.ENTRIES].find_one({"rider_id": "r2"}, {"_id": 0}), "id": "tee_minor_seeded",
                                "rider_id": "r_minor", "horse_id": "h3", "horse_key": "h3", "create_request_id": "seeded-minor"})
    mine = ok(client.get(f"{ROOT}/{event['id']}", headers=h("owner_te")))
    assert [r["rider_name"] for r in mine["roster"]] == ["Bea Rider"]
    assert mine["divisions"][0]["entered"] == 2 and "Kid Rider" not in str(mine)


def test_participants_see_confirmation_state_but_not_the_staff_note(client, db, on):
    event = make_open(client)
    entry = entry_of(ok(enter(client, event, "nt-1", rider="r1")), "r1")
    ok(client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/confirmation", headers=h(),
                   json={"request_id": "nt-confirm", "version": entry["version"], "state": "confirmed", "note": "Office email 12 Nov"}))
    mine = ok(client.get(f"{ROOT}/{event['id']}", headers=h("owner_te")))
    assert mine["my_entries"][0]["confirmation"] == {"state": "confirmed"}
    assert "Office email" not in str(mine) and "trainer_te" not in str(mine)
    assert entry_of(current(client, event), "r1")["confirmation"]["note"] == "Office email 12 Nov"


def test_participant_in_another_barn_sees_nothing(client, db, on):
    event = make_open(client)
    db.users.insert_one({"id": "owner_other", "email": "oo@example.test", "full_name": "Other Owner", "role": "horse_owner",
                         "barn_id": "barn_other", "email_verified": True, "account_status": "active", "role_status": "active"})
    headers = {"Authorization": f"Bearer {create_token('owner_other', 'horse_owner', 'barn_other')}", "Content-Type": "application/json"}
    assert ok(client.get(ROOT, headers=headers))["items"] == []
    assert client.get(f"{ROOT}/{event['id']}", headers=headers).status_code == 404


@pytest.mark.parametrize("value", [{"$ne": None}, ["x"], 5])
def test_ids_from_the_client_cannot_be_query_operators(client, db, on, value):
    make_open(client)
    template = client.post(ROOT, headers=h(), json={"request_id": "inj-tpl", "title": "X", "template_id": value, "template_version": 1})
    assert template.status_code == 422
    season = ok(client.post(f"{ROOT}/interest", headers=h(), json={
        "request_id": "inj-season", "rider_id": "r1", "selections": [{"event_id": value, "division_id": "d"}]}))
    assert season["results"][0]["outcome"] == "not_recorded"
    assert db[te.ENTRIES].count_documents({}) == 0


def _run(mongo_url, db, calls):
    async def go():
        motor = AsyncIOMotorClient(mongo_url)
        try:
            mdb = motor[db.name]
            async def one(fn, *args):
                try:
                    await fn(mdb, *args)
                    return "ok"
                except HTTPException as exc:
                    return exc.detail["code"] if isinstance(exc.detail, dict) else exc.detail
            return await asyncio.gather(*(one(fn, *args) for fn, *args in calls))
        finally:
            motor.close()
    return asyncio.run(go())


TRAINER = {"id": "trainer_te", "role": "trainer", "barn_id": BARN}


def test_concurrent_admits_of_the_waitlist_head_admit_it_once(client, db, on, mongo_url):
    event = make_open(client, rid="ev-head-race", divisions=[{"name": "Only", "capacity": 1, "waitlist": True}])
    ok(enter(client, event, "hr-1", rider="r1"))
    head = entry_of(ok(enter(client, event, "hr-2", rider="r2", horse="h2")), "r2")
    leaving = entry_of(current(client, event), "r1")
    ok(client.post(f"{ROOT}/{event['id']}/entries/{leaving['id']}/withdraw", headers=h(),
                   json={"request_id": "hr-withdraw", "version": leaving["version"], "reason": "Out"}))
    outcomes = _run(mongo_url, db, [(te.admit_entry, TRAINER, event["id"], head["id"], {"request_id": f"hr-admit-{n}", "version": head["version"]})
                                    for n in range(3)])
    assert outcomes.count("ok") == 1 and set(outcomes) <= {"ok", "entry_changed", "entry_not_waiting"}
    stored = db[te.ENTRIES].find_one({"id": head["id"]})
    assert stored["state"] == "entered" and stored["version"] == head["version"] + 1


def test_cap_edit_racing_an_admission_never_ends_over_the_cap(client, db, on, mongo_url):
    event = make_open(client, rid="ev-cap-race", divisions=[{"name": "Only", "capacity": 2, "waitlist": False}])
    ok(enter(client, event, "cr-1", rider="r1"))
    view = current(client, event)
    lowered = [{"id": view["divisions"][0]["id"], "name": "Only", "capacity": 1, "waitlist": False}]
    outcomes = _run(mongo_url, db, [
        (te.update_event, TRAINER, event["id"], {"request_id": "cr-edit", "version": view["version"], "divisions": lowered}),
        (te.create_entry, TRAINER, event["id"], {"request_id": "cr-enter", "intent": "enter", "rider_id": "r2", "horse_id": "h2",
                                                 "division_id": view["divisions"][0]["id"]}),
    ])
    stored = db[te.EVENTS].find_one({"id": event["id"]})
    entered = db[te.ENTRIES].count_documents({"event_id": event["id"], "state": "entered"})
    assert entered <= stored["divisions"][0]["capacity"], (outcomes, entered, stored["divisions"])
    assert outcomes.count("ok") == 1


def test_other_division_waiter_does_not_block_while_the_event_has_room(client, db, on):
    event = make_open(client, rid="ev-not-binding", capacity=10,
                      divisions=[{"name": "A", "capacity": 3, "waitlist": False}, {"name": "B", "capacity": 1, "waitlist": True}])
    ok(enter(client, event, "nb-1", rider="r1", horse="h1", division=1))
    waiting = entry_of(ok(enter(client, event, "nb-2", rider="r2", horse="h2", division=1)), "r2")
    assert waiting["state"] == "waitlisted"  # waits on B's own cap
    view = current(client, event)
    raised = [{k: d[k] for k in ("id", "name", "capacity", "waitlist")} for d in view["divisions"]]
    raised[1]["capacity"] = 5  # B now has room; its waiter waits for staff to admit it
    ok(client.patch(f"{ROOT}/{event['id']}", headers=h(), json={"request_id": "nb-raise", "version": view["version"], "divisions": raised}))
    newcomer = ok(enter(client, event, "nb-3", rider="r3", horse="h3", division=0))
    assert entry_of(newcomer, "r3")["state"] == "entered"  # 8 places free: B's waiter is not owed this one


def test_a_waiter_who_cannot_be_admitted_does_not_hold_the_queue(client, db, on, minor):
    event = make_open(client, rid="ev-stuck-head", divisions=[{"name": "Only", "capacity": 1, "waitlist": True}])
    ok(enter(client, event, "sh-1", rider="r1"))
    seeded = {**db[te.ENTRIES].find_one({"rider_id": "r1"}, {"_id": 0}), "id": "tee_stuck", "rider_id": "r_minor", "horse_id": "h3",
              "horse_key": "h3", "state": "waitlisted", "waitlist_position": 1, "waitlist_seq": 1, "create_request_id": "seeded-stuck"}
    db[te.ENTRIES].insert_one(seeded)
    adult = entry_of(ok(enter(client, event, "sh-2", rider="r2", horse="h2")), "r2")
    assert adult["state"] == "waitlisted" and adult["waitlist_position"] == 2
    leaving = entry_of(current(client, event), "r1")
    ok(client.post(f"{ROOT}/{event['id']}/entries/{leaving['id']}/withdraw", headers=h(),
                   json={"request_id": "sh-withdraw", "version": leaving["version"], "reason": "Out"}))
    admitted = ok(client.post(f"{ROOT}/{event['id']}/entries/{adult['id']}/admit", headers=h(),
                              json={"request_id": "sh-admit", "version": adult["version"]}))
    assert entry_of(admitted, "r2")["state"] == "entered"


def test_closed_event_says_closed_before_any_rider_rule(client, db, on, minor):
    event = make_open(client, rid="ev-closed-minor")
    ok(client.post(f"{ROOT}/{event['id']}/status", headers=h(), json={"request_id": "close-minor", "version": event["version"], "status": "closed"}))
    response = enter(client, event, "cm-1", rider="r_minor")
    assert response.status_code == 409 and response.json()["detail"]["code"] == "event_not_open"


def test_null_fields_inherit_the_template(client, db, on):
    template = ok(client.post("/api/training-event-templates", headers=h(), json={"request_id": "nl-tpl-new", "name": "C", "kind": "clinic"}))
    made = ok(client.post(ROOT, headers=h(), json={"request_id": "nl-make", "title": "Clinic", "template_id": template["id"],
                                                  "template_version": 1, "kind": None}))
    assert made["kind"] == "clinic"
