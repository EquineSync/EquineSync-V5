"""FF-16-R008 slice 1: the approved rider rubric (founder 2026-10-31T10:23Z) and each barn's rubric settings.

Real app and MongoDB.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from core.auth import create_token

BARN = "barn_rr"
ROLES = {"trainer_rr": "trainer", "manager_rr": "barn_manager", "owner_rr": "barn_owner", "parent_rr": "parent",
         "rider_rr": "rider", "horse_owner_rr": "horse_owner", "groom_rr": "groom", "other_rr": "barn_manager"}


def h(user="manager_rr"):
    barn = "barn_rr_other" if user == "other_rr" else BARN
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], barn)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "assessments")
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "RR", "status": "active", "timezone": "UTC"},
                         {"id": "barn_rr_other", "name": "O", "status": "active", "timezone": "UTC"}])
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                            "barn_id": "barn_rr_other" if uid == "other_rr" else BARN, "email_verified": True,
                            "account_status": "active", "role_status": "active", "minor_status": "adult"})
    return d


def discipline(rubric, key):
    return next(d for d in rubric["disciplines"] if d["key"] == key)


def put(client, rid, version, user="manager_rr", **body):
    return client.put("/api/rider-rubric/settings", headers=h(user), json={"request_id": rid, "version": version, **body})


HEIGHTS = {"jumping": {"2": 50, "3": 75, "4": 90, "5": 105}}


def test_without_the_switch_nothing_answers(client, db, monkeypatch):
    monkeypatch.delenv("TRAINING_FEATURES")
    assert client.get("/api/rider-rubric", headers=h()).status_code == 404
    assert client.get("/api/rider-rubric/settings", headers=h()).status_code == 404
    assert put(client, "rr-off-1", 0, heights=HEIGHTS).status_code == 404


def test_the_approved_rubric_with_default_heights(client, db):
    r = ok(client.get("/api/rider-rubric", headers=h("trainer_rr")))
    assert r["rubric_version"] == "rider-rubric-2026-10-31-v2" and r["settings_version"] == 0
    assert r["ratings"] == ["not_shown", "developing", "secure"] and "Secure on one assessment" in r["achieved_rule"]
    assert "two assessments on different days" in r["mastered_rule"] and "same day count once" in r["mastered_rule"]  # C33
    assert [d["key"] for d in r["disciplines"]] == ["flatwork", "jumping", "horse_care", "dressage", "cross_country", "western", "eventing"]
    assert all([lv["level"] for lv in d["levels"]] == [1, 2, 3, 4, 5] for d in r["disciplines"])
    assert all(3 <= len(lv["criteria"]) <= 5 for d in r["disciplines"] for lv in d["levels"])
    jumping = discipline(r, "jumping")["levels"]
    assert jumping[1]["criteria"][0]["text"] == "Small grid and cross-poles (45 cm)" and jumping[1]["height_cm"] == 45
    assert [lv.get("height_cm") for lv in jumping] == [None, 45, 70, 85, 100]
    assert discipline(r, "cross_country")["levels"][4]["criteria"][0]["text"] == "Course of 100 cm (Novice/Training-like)"
    assert "{height}" not in str(r)
    assert discipline(r, "eventing")["requires_achieved"] == ["dressage", "jumping", "cross_country"]
    assert "at level N or above" in r["eventing_rule"]
    # The approved wording, criterion by criterion, where splitting a cell needed care.
    text = lambda key, level: [c["text"] for c in discipline(r, key)["levels"][level - 1]["criteria"]]
    assert text("jumping", 1) == ["Two-point at walk and trot", "Trot poles straight", "Trot poles in rhythm"]
    assert text("flatwork", 5)[2] == "Flying changes where trained" and text("horse_care", 3)[0] == "Boots or bandages"
    assert text("western", 5)[0] == "Spins with cadence (a full reining pattern element)" and text("western", 5)[-1] == "Explains the aids"
    assert text("dressage", 4)[0] == "Rides a Second-level-style test"
    assert "not the certifications of any riding body" in r["orientation_only"]


@pytest.mark.parametrize("user", ["parent_rr", "horse_owner_rr", "rider_rr", "groom_rr"])
def test_only_assessors_and_management_read_the_rubric(client, db, user):
    assert client.get("/api/rider-rubric", headers=h(user)).status_code == 403


def test_management_sets_heights_versioned_with_history_and_replays_once(client, db):
    assert ok(client.get("/api/rider-rubric", headers=h("owner_rr")))["settings_version"] == 0  # barn owners read it too
    first = ok(put(client, "rr-set-1", 0, heights=HEIGHTS))
    assert first["version"] == 1 and first["heights"]["jumping"] == HEIGHTS["jumping"]
    assert first["heights"]["cross_country"] == {"2": 45, "3": 70, "4": 85, "5": 100}  # untouched discipline keeps its defaults
    assert first["history"][0]["version"] == 0 and first["history"][0]["heights"]["jumping"]["2"] == 45
    assert first["history"][0]["until"] == first["updated_at"] and first["history"][0]["ended_by_user_id"] == "manager_rr"
    assert ok(put(client, "rr-set-1", 0, heights=HEIGHTS))["version"] == 1  # exact replay
    assert put(client, "rr-set-1", 0, heights={"jumping": {"2": 40, "3": 75, "4": 90, "5": 105}}).json()["detail"]["code"] == "request_id_reused"
    assert put(client, "rr-set-2", 0, heights=HEIGHTS).json()["detail"]["code"] == "rubric_settings_changed"  # stale version
    assert put(client, "rr-set-3", 1, heights=HEIGHTS).json()["detail"]["code"] == "no_change"
    rubric = ok(client.get("/api/rider-rubric", headers=h("trainer_rr")))
    assert rubric["settings_version"] == 1 and discipline(rubric, "jumping")["levels"][1]["criteria"][0]["text"] == "Small grid and cross-poles (50 cm)"
    assert ok(client.get("/api/rider-rubric", headers=h("other_rr")))["settings_version"] == 0  # another barn keeps its own
    assert put(client, "rr-set-4", 1, user="trainer_rr", heights=HEIGHTS).status_code == 403
    assert client.get("/api/rider-rubric/settings", headers=h("trainer_rr")).status_code == 403  # settings are management's
    second = ok(put(client, "rr-set-5", 1, user="owner_rr", disciplines_off=["western"]))  # barn owners manage it too
    assert second["version"] == 2 and [h_["version"] for h_ in second["history"]] == [0, 1]
    assert second["history"][1]["heights"]["jumping"] == HEIGHTS["jumping"] and second["history"][1]["until"] == second["updated_at"]
    third = ok(put(client, "rr-set-6", 2, heights={"cross_country": {"2": 40, "3": 60, "4": 80, "5": 95}}))
    assert third["heights"]["cross_country"]["5"] == 95 and third["heights"]["jumping"] == HEIGHTS["jumping"]


@pytest.mark.parametrize("body", [
    {"heights": {"jumping": {"2": 50, "3": 50, "4": 90, "5": 105}}},   # must rise with each level
    {"heights": {"jumping": {"2": 10, "3": 75, "4": 90, "5": 105}}},   # below 20 cm
    {"heights": {"jumping": {"2": 50, "3": 75, "4": 90, "5": 250}}},   # above 200 cm
    {"heights": {"jumping": {"2": 50, "3": 75, "4": 90}}},             # a level missing
    {"heights": {"jumping": {"1": 30, "2": 50, "3": 75, "4": 90, "5": 105}}},
    {"heights": {"jumping": {"2": 50.5, "3": 75, "4": 90, "5": 105}}},
    {"heights": {"jumping": {"2": True, "3": 75, "4": 90, "5": 105}}},
    {"heights": {"dressage": {"2": 50, "3": 75, "4": 90, "5": 105}}},  # dressage has no heights
    {"disciplines_off": ["polo"]}, {"disciplines_off": ["western", "western"]}, {"disciplines_off": "western"},
    {"disciplines_off": ["dressage"]},                                 # Eventing needs its phases
    {"colour": "blue"},
])
def test_settings_that_do_not_say_one_thing_are_refused(client, db, body):
    assert put(client, "rr-bad-1", 0, **body).status_code == 422
    assert ok(client.get("/api/rider-rubric/settings", headers=h()))["version"] == 0


def test_switching_a_phase_off_takes_eventing_with_it(client, db):
    ok(put(client, "rr-off-2", 0, disciplines_off=["cross_country", "eventing"]))
    keys = [d["key"] for d in ok(client.get("/api/rider-rubric", headers=h("trainer_rr")))["disciplines"]]
    assert "cross_country" not in keys and "eventing" not in keys and "jumping" in keys


def test_two_first_saves_at_once_leave_one_version(client, db):
    # Whichever way the two interleave (the duplicate-key path or the version check), one wins.
    bodies = [("rr-race-a", {"jumping": {"2": 50, "3": 75, "4": 90, "5": 105}}),
              ("rr-race-b", {"jumping": {"2": 55, "3": 75, "4": 90, "5": 105}})]
    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(lambda b: put(client, b[0], 0, heights=b[1]).status_code, bodies))
    assert codes == [200, 409]
    assert db.rider_rubric_settings.count_documents({}) == 1
    assert ok(client.get("/api/rider-rubric/settings", headers=h()))["version"] == 1


def test_a_first_save_that_lost_the_race_is_refused_not_merged(client, db, monkeypatch):
    from core import rider_rubric as rr
    real = rr.settings
    ok(put(client, "rr-dup-a", 0, heights=HEIGHTS))
    async def stale(database, barn_id):  # the second writer read before the first one saved
        return rr.default_settings(barn_id)
    monkeypatch.setattr(rr, "settings", stale)
    lost = put(client, "rr-dup-b", 0, heights={"jumping": {"2": 55, "3": 75, "4": 90, "5": 105}})
    assert lost.status_code == 409 and lost.json()["detail"]["code"] == "rubric_settings_changed"
    monkeypatch.setattr(rr, "settings", real)
    assert ok(client.get("/api/rider-rubric/settings", headers=h()))["heights"]["jumping"]["2"] == 50


def test_a_later_save_that_lost_the_race_is_refused_and_a_won_retry_replays(client, db, monkeypatch):
    from core import rider_rubric as rr
    real = rr.settings
    first = ok(put(client, "rr-late-1", 0, heights=HEIGHTS))
    ok(put(client, "rr-late-2", 1, disciplines_off=["western"]))
    calls = []
    async def stale(database, barn_id):  # read before the version-2 save
        calls.append(1)
        return {**first, "request_log": []} if len(calls) == 1 else await real(database, barn_id)
    monkeypatch.setattr(rr, "settings", stale)
    lost = put(client, "rr-late-3", 1, disciplines_off=["western", "eventing"])
    assert lost.status_code == 409 and lost.json()["detail"]["code"] == "rubric_settings_changed"
    calls.clear()
    replay = put(client, "rr-late-2", 1, disciplines_off=["western"])  # the winning request, retried from a stale read
    assert replay.status_code == 200 and replay.json()["version"] == 2

