"""FF-17-R004: event transport, stabling and preparation. Planned is never actual.

Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from core import training_event_logistics as lg
from core.auth import create_token

BARN = "barn_lg"
ROOT = "/api/training-events"
ROLES = {"trainer_lg": "trainer", "groom_lg": "groom", "owner_lg": "horse_owner", "gone_lg": "groom"}


def h(user="trainer_lg"):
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
    d.barns.insert_one({"id": BARN, "name": "LG Barn", "status": "active"})
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                            "email_verified": True, "role_status": "active",
                            "account_status": "suspended" if uid == "gone_lg" else "active"})
    d.users.insert_one({"id": "far_lg", "email": "far@example.test", "full_name": "Far", "role": "groom", "barn_id": "barn_far",
                        "email_verified": True, "account_status": "active", "role_status": "active"})
    d.riders.insert_many([{"id": f"r{n}", "barn_id": BARN, "full_name": f"Rider {n}", "minor_status": "adult",
                           **({"account_user_id": "owner_lg"} if n == 1 else {})} for n in (1, 2, 3)])
    d.horses.insert_many([{"id": f"h{n}", "barn_id": BARN, "name": f"Horse {n}"} for n in (1, 2, 3, 4)])
    return d


@pytest.fixture
def event(client, db, on):
    made = ok(client.post(ROOT, headers=h(), json={"request_id": "lg-event", "title": "Show", "start_date": "2026-11-14",
                                                   "divisions": [{"name": "Open"}]}))
    opened = ok(client.post(f"{ROOT}/{made['id']}/status", headers=h(), json={"request_id": "lg-open", "version": made["version"], "status": "open"}))
    for n in (1, 2, 3):
        ok(client.post(f"{ROOT}/{opened['id']}/entries", headers=h(), json={
            "request_id": f"lg-entry-{n}", "intent": "enter", "rider_id": f"r{n}", "horse_id": f"h{n}", "division_id": opened["divisions"][0]["id"]}))
    return opened


def trip(client, event, rid="lg-trip-1", **extra):
    body = {"request_id": rid, "kind": "trailer", "direction": "to_event", "label": "Big rig", "responsible_user_id": "groom_lg",
            "planned_departure_at": "2026-11-14T05:00", "planned_arrival_at": "2026-11-14T07:00", "load": ["h2", "h1"],
            "checklist": [{"label": "Hay nets"}, {"label": "Bridle", "horse_id": "h1", "responsible_user_id": "groom_lg"}], **extra}
    return client.post(f"{ROOT}/{event['id']}/trips", headers=h(), json=body)


def first_trip(client, event, user="trainer_lg"):
    return ok(client.get(f"{ROOT}/{event['id']}/logistics", headers=h(user)))["trips"][0]


def step(client, event, t, path, body, rid, user="trainer_lg"):
    return client.post(f"{ROOT}/{event['id']}/trips/{t['id']}/{path}", headers=h(user), json={"request_id": rid, "version": t["version"], **body})


def test_switch_off_hides_logistics(client, db):
    assert client.get(f"{ROOT}/x/logistics", headers=h()).status_code == 404


def test_a_trip_loads_entered_horses_in_order_and_planned_is_not_actual(client, event):
    view = ok(trip(client, event))
    t = view["trips"][0]
    assert t["load"] == [{"horse_id": "h2", "order": 1}, {"horse_id": "h1", "order": 2}]
    assert t["status"] == {"departed": False, "arrived": False, "horses_loaded": [], "horses_not_loaded": ["h2", "h1"],
                           "checklist_done": 0, "checklist_total": 2}
    assert {"code": "horse_without_transport", "horse_id": "h3"} in view["flags"]


@pytest.mark.parametrize("extra,message", [({"load": ["h4"]}, "entered"), ({"load": ["h1", "h1"]}, "different"),
                                           ({"responsible_user_id": "gone_lg"}, "current"), ({"responsible_user_id": "far_lg"}, "current"),
                                           ({"planned_arrival_at": "2026-11-14T04:00"}, "before"),
                                           ({"planned_departure_at": "14 Nov 5am"}, "local time"), ({"label": ""}, "label"),
                                           ({"checklist": [{"label": "Saddle", "horse_id": "h3"}]}, "on this trip")])
def test_trip_plans_are_validated(client, event, extra, message):
    response = trip(client, event, rid="lg-bad", **extra)
    assert response.status_code == 422 and message in response.text


def test_only_observations_mark_loading_departure_and_arrival(client, event):
    ok(trip(client, event))
    t = first_trip(client, event)
    ok(step(client, event, t, "observations", {"kind": "loaded", "horse_id": "h2", "at": "2026-11-14T05:02"}, "lg-obs-1"))
    t = first_trip(client, event)
    assert t["status"]["horses_loaded"] == ["h2"] and t["status"]["horses_not_loaded"] == ["h1"] and t["status"]["departed"] is False
    wrong = step(client, event, t, "observations", {"kind": "loaded", "horse_id": "h3", "at": "2026-11-14T05:03"}, "lg-obs-2")
    assert wrong.status_code == 422
    whole = step(client, event, t, "observations", {"kind": "arrived", "horse_id": "h2", "at": "2026-11-14T07:00"}, "lg-obs-3")
    assert whole.status_code == 422
    ok(step(client, event, t, "observations", {"kind": "departed", "at": "2026-11-14T05:20"}, "lg-obs-4"))
    t = first_trip(client, event)
    assert t["status"]["departed"] is True and t["status"]["arrived"] is False
    ok(step(client, event, t, "observations", {"kind": "arrived", "at": "2026-11-14T07:40"}, "lg-obs-5"))
    assert first_trip(client, event)["status"]["arrived"] is True


def test_a_correction_keeps_the_original_and_needs_a_reason(client, event):
    ok(trip(client, event))
    t = first_trip(client, event)
    ok(step(client, event, t, "observations", {"kind": "departed", "at": "2026-11-14T05:20"}, "lg-c-1"))
    t = first_trip(client, event)
    original = t["observations"][0]["id"]
    no_reason = step(client, event, t, "observations", {"kind": "departed", "at": "2026-11-14T05:40", "corrects_observation_id": original}, "lg-c-2")
    assert no_reason.status_code == 422
    other_kind = step(client, event, t, "observations", {"kind": "arrived", "at": "2026-11-14T05:40", "note": "x",
                                                         "corrects_observation_id": original}, "lg-c-3")
    assert other_kind.status_code == 409 and code(other_kind) == "observation_not_correctable"
    ok(step(client, event, t, "observations", {"kind": "departed", "at": "2026-11-14T05:40", "note": "Clock was wrong",
                                                "corrects_observation_id": original}, "lg-c-4"))
    observations = first_trip(client, event)["observations"]
    assert len(observations) == 2 and observations[0]["corrected_by"] == observations[1]["id"]
    assert observations[1]["corrects"] == original and observations[0]["at"] == "2026-11-14T05:20"


def test_a_departed_trip_cannot_be_replanned_or_cancelled(client, event):
    ok(trip(client, event))
    t = first_trip(client, event)
    ok(step(client, event, t, "observations", {"kind": "departed", "at": "2026-11-14T05:20"}, "lg-d-1"))
    t = first_trip(client, event)
    replan = client.patch(f"{ROOT}/{event['id']}/trips/{t['id']}", headers=h(), json={"request_id": "lg-d-2", "version": t["version"], "load": ["h1"]})
    assert replan.status_code == 409 and code(replan) == "trip_departed"
    cancel = step(client, event, t, "cancel", {"reason": "Rain"}, "lg-d-3")
    assert cancel.status_code == 409 and code(cancel) == "trip_departed"
    relabel = client.patch(f"{ROOT}/{event['id']}/trips/{t['id']}", headers=h(), json={"request_id": "lg-d-4", "version": t["version"], "label": "Small rig"})
    assert ok(relabel)["trips"][0]["label"] == "Small rig"


def test_several_trips_and_double_loading_is_flagged(client, event):
    ok(trip(client, event))
    view = ok(trip(client, event, rid="lg-trip-2", label="Second", load=["h3", "h1"], checklist=[]))
    assert len(view["trips"]) == 2 and not any(f["code"] == "horse_without_transport" for f in view["flags"])
    assert {"code": "horse_on_two_trips", "horse_id": "h1", "direction": "to_event",
            "trip_ids": sorted(t["id"] for t in view["trips"])} in view["flags"]
    second = view["trips"][1]
    ok(step(client, event, second, "cancel", {"reason": "Merged"}, "lg-cancel-2"))
    flags = ok(client.get(f"{ROOT}/{event['id']}/logistics", headers=h()))["flags"]
    assert {"code": "horse_without_transport", "horse_id": "h3"} in flags and not any(f["code"] == "horse_on_two_trips" for f in flags)


def test_partial_checklist_completion(client, event):
    ok(trip(client, event))
    t = first_trip(client, event)
    item = t["checklist"][1]["id"]
    ok(client.post(f"{ROOT}/{event['id']}/trips/{t['id']}/checklist/{item}", headers=h(), json={"request_id": "lg-ck-1", "version": t["version"], "done": True}))
    t = first_trip(client, event)
    assert t["status"]["checklist_done"] == 1 and t["checklist"][1]["done_by_user_id"] == "trainer_lg"
    ok(client.post(f"{ROOT}/{event['id']}/trips/{t['id']}/checklist/{item}", headers=h(), json={"request_id": "lg-ck-2", "version": t["version"], "done": False}))
    assert first_trip(client, event)["status"]["checklist_done"] == 0


def test_trip_steps_are_versioned_and_idempotent(client, db, event):
    ok(trip(client, event))
    ok(trip(client, event))
    assert db[lg.TRIPS].count_documents({}) == 1
    assert trip(client, event, label="Other").status_code == 409
    t = first_trip(client, event)
    body = {"kind": "departed", "at": "2026-11-14T05:20"}
    ok(step(client, event, t, "observations", body, "lg-idem"))
    ok(step(client, event, t, "observations", body, "lg-idem"))
    assert len(first_trip(client, event)["observations"]) == 1
    stale = step(client, event, t, "observations", {"kind": "arrived", "at": "2026-11-14T07:00"}, "lg-stale")
    assert stale.status_code == 409 and code(stale) == "trip_changed"


def test_stabling_is_versioned_and_only_for_entered_horses(client, event):
    put = lambda horse, body: client.put(f"{ROOT}/{event['id']}/stabling/{horse}", headers=h(), json=body)
    view = ok(put("h1", {"request_id": "lg-st-1", "version": 0, "stall": "B12", "nights": ["2026-11-14", "2026-11-13"], "responsible_user_id": "groom_lg"}))
    assert view["stabling"] == [{"horse_id": "h1", "stall": "B12", "nights": ["2026-11-13", "2026-11-14"], "responsible_user_id": "groom_lg", "version": 1}]
    stale = put("h1", {"request_id": "lg-st-2", "version": 0, "stall": "B13"})
    assert stale.status_code == 409
    assert ok(put("h1", {"request_id": "lg-st-3", "version": 1, "stall": "B13"}))["stabling"][0]["stall"] == "B13"
    assert put("h4", {"request_id": "lg-st-4", "version": 0, "stall": "C1"}).status_code == 422


def test_families_see_only_their_horses_trips_without_details(client, event):
    ok(trip(client, event))
    ok(trip(client, event, rid="lg-trip-3", label="Pony van", load=["h3"], checklist=[]))
    client.put(f"{ROOT}/{event['id']}/stabling/h1", headers=h(), json={"request_id": "lg-st-own", "version": 0, "stall": "A1"})
    client.put(f"{ROOT}/{event['id']}/stabling/h2", headers=h(), json={"request_id": "lg-st-other", "version": 0, "stall": "A2"})
    mine = ok(client.get(f"{ROOT}/{event['id']}/logistics", headers=h("owner_lg")))
    assert [t["label"] for t in mine["trips"]] == ["Big rig"]
    assert mine["trips"][0]["my_horses"] == [{"horse_id": "h1", "order": 2, "loaded": False}]
    assert "h2" not in str(mine["trips"]) and "observations" not in str(mine) and "checklist" not in str(mine)
    assert mine["stabling"] == [{"horse_id": "h1", "stall": "A1", "nights": []}] and mine["flags"] == []
    assert client.post(f"{ROOT}/{event['id']}/trips", headers=h("owner_lg"), json={"request_id": "lg-owner-2", "label": "x"}).status_code == 403



def test_a_mistaken_departure_can_be_retracted_with_a_reason(client, event):
    ok(trip(client, event))
    t = first_trip(client, event)
    ok(step(client, event, t, "observations", {"kind": "departed", "at": "2026-11-14T05:20"}, "lg-r-1"))
    t = first_trip(client, event)
    assert t["status"]["departed"] is True
    original = t["observations"][0]["id"]
    bare = step(client, event, t, "observations", {"kind": "departed", "at": "2026-11-14T05:20", "retract": True}, "lg-r-2")
    assert bare.status_code == 422
    ok(step(client, event, t, "observations", {"kind": "departed", "at": "2026-11-14T05:20", "retract": True,
                                                "corrects_observation_id": original, "note": "Recorded on the wrong trip"}, "lg-r-3"))
    t = first_trip(client, event)
    assert t["status"]["departed"] is False and len(t["observations"]) == 2 and t["observations"][1]["retracted"] is True


def test_an_unloaded_horse_is_no_longer_loaded(client, event):
    ok(trip(client, event))
    t = first_trip(client, event)
    ok(step(client, event, t, "observations", {"kind": "loaded", "horse_id": "h1", "at": "2026-11-14T05:00"}, "lg-u-1"))
    t = first_trip(client, event)
    ok(step(client, event, t, "observations", {"kind": "unloaded", "horse_id": "h1", "at": "2026-11-14T05:10"}, "lg-u-2"))
    assert first_trip(client, event)["status"]["horses_loaded"] == []


def test_a_loaded_horse_cannot_be_dropped_and_a_departed_trip_keeps_its_direction(client, event):
    ok(trip(client, event))
    t = first_trip(client, event)
    ok(step(client, event, t, "observations", {"kind": "loaded", "horse_id": "h1", "at": "2026-11-14T05:00"}, "lg-k-1"))
    t = first_trip(client, event)
    drop = client.patch(f"{ROOT}/{event['id']}/trips/{t['id']}", headers=h(), json={"request_id": "lg-k-2", "version": t["version"], "load": ["h2"]})
    assert drop.status_code == 409 and code(drop) == "horse_loaded"
    ok(step(client, event, t, "observations", {"kind": "departed", "at": "2026-11-14T05:20"}, "lg-k-3"))
    t = first_trip(client, event)
    flip = client.patch(f"{ROOT}/{event['id']}/trips/{t['id']}", headers=h(), json={"request_id": "lg-k-4", "version": t["version"], "direction": "return"})
    assert flip.status_code == 409 and code(flip) == "trip_departed"


@pytest.mark.parametrize("who", ["owner_lg"])
def test_only_staff_can_be_made_responsible(client, event, who):
    response = trip(client, event, rid="lg-owner-resp", responsible_user_id=who)
    assert response.status_code == 422 and "staff" in response.text


def test_only_entered_horses_travel(client, db, event):
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h(), json={
        "request_id": "lg-int", "intent": "interest", "rider_id": "r1", "horse_id": "h4", "division_id": event["divisions"][0]["id"]}))
    assert trip(client, event, rid="lg-int-trip", load=["h4"], checklist=[]).status_code == 422


def test_a_withdrawn_entry_is_flagged_and_does_not_freeze_the_trip(client, event):
    ok(trip(client, event))
    t = first_trip(client, event)
    ok(step(client, event, t, "observations", {"kind": "departed", "at": "2026-11-14T05:20"}, "lg-w-1"))
    leaving = next(e for e in ok(client.get(f"{ROOT}/{event['id']}", headers=h()))["entries"] if e["horse_id"] == "h2")
    ok(client.post(f"{ROOT}/{event['id']}/entries/{leaving['id']}/withdraw", headers=h(),
                   json={"request_id": "lg-w-2", "version": leaving["version"], "reason": "Lame on arrival"}))
    view = ok(client.get(f"{ROOT}/{event['id']}/logistics", headers=h()))
    assert {"code": "load_horse_not_entered", "horse_id": "h2", "trip_id": t["id"]} in view["flags"]
    t = view["trips"][0]
    edited = ok(client.patch(f"{ROOT}/{event['id']}/trips/{t['id']}", headers=h(),
                             json={"request_id": "lg-w-3", "version": t["version"], "notes": "h2 came home early"}))
    assert edited["trips"][0]["notes"] == "h2 came home early"


def test_a_cancelled_event_takes_no_new_plans(client, db, event):
    from core import training_events as te
    ok(trip(client, event))
    t = first_trip(client, event)
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"status": "cancelled"}})
    assert client.patch(f"{ROOT}/{event['id']}/trips/{t['id']}", headers=h(),
                        json={"request_id": "lg-x-1", "version": t["version"], "label": "x"}).json()["detail"]["code"] == "event_cancelled"
    assert client.put(f"{ROOT}/{event['id']}/stabling/h1", headers=h(),
                      json={"request_id": "lg-x-2", "version": 0, "stall": "A"}).json()["detail"]["code"] == "event_cancelled"
    item = t["checklist"][0]["id"]
    assert client.post(f"{ROOT}/{event['id']}/trips/{t['id']}/checklist/{item}", headers=h(),
                       json={"request_id": "lg-x-3", "version": t["version"], "done": True}).json()["detail"]["code"] == "event_cancelled"


def test_families_see_a_cancelled_trip_as_cancelled(client, event):
    ok(trip(client, event))
    t = first_trip(client, event)
    ok(step(client, event, t, "cancel", {"reason": "Truck broke"}, "lg-fc-1"))
    mine = ok(client.get(f"{ROOT}/{event['id']}/logistics", headers=h("owner_lg")))
    assert mine["trips"][0]["cancelled"] is True


def test_corrections_stay_within_one_trip_and_cannot_hit_a_corrected_original(client, event):
    ok(trip(client, event))
    ok(trip(client, event, rid="lg-trip-b", label="Other", load=["h3"], checklist=[]))
    trips = ok(client.get(f"{ROOT}/{event['id']}/logistics", headers=h()))["trips"]
    a, b = trips[0], trips[1]
    ok(step(client, event, b, "observations", {"kind": "departed", "at": "2026-11-14T06:00"}, "lg-xc-1"))
    foreign = ok(client.get(f"{ROOT}/{event['id']}/logistics", headers=h()))["trips"][1]["observations"][0]["id"]
    cross = step(client, event, a, "observations", {"kind": "departed", "at": "2026-11-14T06:00", "note": "x", "corrects_observation_id": foreign}, "lg-xc-2")
    assert cross.status_code == 409
    b = ok(client.get(f"{ROOT}/{event['id']}/logistics", headers=h()))["trips"][1]
    ok(step(client, event, b, "observations", {"kind": "departed", "at": "2026-11-14T06:10", "note": "late", "corrects_observation_id": foreign}, "lg-xc-3"))
    b = ok(client.get(f"{ROOT}/{event['id']}/logistics", headers=h()))["trips"][1]
    again = step(client, event, b, "observations", {"kind": "departed", "at": "2026-11-14T06:20", "note": "x", "corrects_observation_id": foreign}, "lg-xc-4")
    assert again.status_code == 409 and code(again) == "observation_not_correctable"


def test_checklist_ids_must_be_unique_text(client, event):
    ok(trip(client, event))
    t = first_trip(client, event)
    existing = t["checklist"][0]["id"]
    for checklist in ([{"id": existing, "label": "a"}, {"id": existing, "label": "b"}], [{"id": ["x"], "label": "a"}]):
        response = client.patch(f"{ROOT}/{event['id']}/trips/{t['id']}", headers=h(),
                                json={"request_id": f"lg-id-{len(checklist)}", "version": t["version"], "checklist": checklist})
        assert response.status_code == 422
