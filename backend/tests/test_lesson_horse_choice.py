"""FF-15-R004: Select a lesson horse (founder QR-115, QR-117), behind TRAINING_FEATURES=lesson_horse_choice.

Opt-in for each rider: the trainer enables it for that rider and keeps their approved-horse list (the trainer's own).
The family sees only the rider's current approved horses for that trainer and may name one on a request; approving
the request books that horse through every check a booking makes. Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from core import lesson_horse_choice
from test_lesson_booking_requests import BARN, ask, db, decide, h, ok, opening  # noqa: F401 (shared fixtures)


@pytest.fixture(autouse=True)
def _on(db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,lesson_horse_choice")
    db.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Apple"}, {"id": "h2", "barn_id": BARN, "name": "Berry"},
                           {"id": "h_old", "barn_id": BARN, "name": "Retired", "status": "archived"},
                           {"id": "h_far", "barn_id": "barn_other", "name": "Elsewhere"}])


def _set(client, rider="r_a", user="trainer_br", **body):
    return client.put(f"/api/lesson-horse-choices/{rider}", headers=h(user),
                      json={"enabled": True, "horse_ids": ["h1", "h2"], "version": 0, **body})


def _family(client, rider="r_a", user="rider_br", trainer="trainer_br"):
    return client.get("/api/my-lessons/horse-choices", headers=h(user), params={"rider_id": rider, "trainer_user_id": trainer})


def test_with_the_switch_off_there_is_nothing_and_a_request_names_no_horse(client, db, opening, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    assert _set(client).status_code == 404 and _family(client).status_code == 404
    assert client.get("/api/lesson-horse-choices/r_a", headers=h("trainer_br")).status_code == 404
    assert ask(client, opening, horse_id="h1").status_code == 422
    ok(ask(client, opening))                                            # a request without a horse is as before


def test_the_trainer_opts_a_rider_in_and_the_family_sees_only_that_riders_current_horses(client, db):
    view = ok(_set(client))
    assert (view["enabled"], view["horse_ids"], view["version"], view["label"]) == (True, ["h1", "h2"], 1, "Select a lesson horse")
    seen = ok(_family(client))
    assert seen["enabled"] is True and seen["label"] == "Select a lesson horse"
    assert seen["horses"] == [{"id": "h1", "name": "Apple"}, {"id": "h2", "name": "Berry"}]
    assert ok(_family(client, rider="r_b", user="rider_b")) == {"rider_id": "r_b", "trainer_user_id": "trainer_br",
                                                                 "label": "Select a lesson horse", "enabled": False, "horses": []}
    assert ok(_family(client, trainer="trainer_2"))["enabled"] is False   # another trainer's list is not enabled by this one


def test_a_horse_no_longer_current_drops_out_of_what_the_family_sees(client, db):
    ok(_set(client))
    db.horses.update_one({"id": "h2"}, {"$set": {"archived_at": "2026-11-01T00:00:00Z"}})
    assert [x["id"] for x in ok(_family(client))["horses"]] == ["h1"]


def test_only_the_trainer_keeps_the_list_and_only_current_horses_of_the_barn(client, db):
    assert _set(client, user="manager_br").status_code == 403
    assert _set(client, user="rider_br").status_code == 403
    assert client.get("/api/lesson-horse-choices/r_a", headers=h("manager_br")).status_code == 403
    for bad in (["h_far"], ["h_old"], ["nope"]):
        assert _set(client, horse_ids=bad).status_code == 422
    assert _set(client, rider="r_nope").status_code == 404


def test_a_stale_version_is_refused_and_disabling_keeps_the_list(client, db):
    ok(_set(client))
    assert _set(client, horse_ids=["h1"], version=0).status_code == 409   # someone changed it since this was read
    off = ok(_set(client, enabled=False, version=1))
    assert off["enabled"] is False and off["horse_ids"] == ["h1", "h2"] and off["version"] == 2
    assert ok(_family(client))["enabled"] is False
    stale = _set(client, horse_ids=["h1"], version=1)                    # read before the change to version 2
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "version_changed", stale.text
    assert ok(client.get("/api/lesson-horse-choices/r_a", headers=h("trainer_br")))["horse_ids"] == ["h1", "h2"]


def test_a_minors_own_login_cannot_read_their_choices_and_their_guardian_can(client, db):
    ok(_set(client, rider="r_m"))
    assert _family(client, rider="r_m", user="minor_br").status_code == 403
    assert [x["id"] for x in ok(_family(client, rider="r_m", user="guardian_br"))["horses"]] == ["h1", "h2"]


def test_the_family_names_an_approved_horse_and_the_approval_books_it(client, db, opening):
    ok(_set(client))
    req = ok(ask(client, opening, horse_id="h2"))
    assert (req["horse_id"], req["horse_name"]) == ("h2", "Berry")
    done = ok(decide(client, req, decision="approve"))
    assert db.lessons.find_one({"id": done["lesson_id"]})["horse_id"] == "h2"


@pytest.mark.parametrize("case", ["not_on_list", "disabled", "archived", "other_trainers_list"])
def test_a_horse_not_on_the_riders_current_list_is_refused(client, db, opening, case):
    if case == "disabled":
        ok(_set(client, enabled=False))
    elif case == "archived":
        db[lesson_horse_choice.COLLECTION].insert_one(
            {"_id": f"{BARN}:trainer_br:r_a", "barn_id": BARN, "trainer_user_id": "trainer_br", "rider_id": "r_a",
             "enabled": True, "horse_ids": ["h_old"], "version": 1})
    elif case == "other_trainers_list":
        ok(_set(client, user="trainer_2"))                              # the opening is trainer_br's
    else:
        ok(_set(client, horse_ids=["h1"]))
    response = ask(client, opening, horse_id="h_old" if case == "archived" else "h2")
    assert response.status_code == 409 and response.json()["detail"]["code"] == "horse_not_approved", response.text
    assert db.lesson_booking_requests.count_documents({}) == 0


def test_an_approved_horse_never_bypasses_a_safety_stop(client, db, opening):
    ok(_set(client))
    req = ok(ask(client, opening, horse_id="h1"))
    db.safety_stops.insert_one({"id": "stop_h1", "barn_id": BARN, "subject_type": "horse", "subject_id": "h1", "status": "active"})
    refused = decide(client, req, decision="approve")
    assert refused.status_code == 409 and "Safety Stop" in refused.text, refused.text
    assert db.lessons.count_documents({}) == 0


@pytest.mark.parametrize("change", ["removed", "disabled", "archived", "switch_off", "owner_removed_the_trainer"])
def test_a_choice_that_stopped_being_current_before_approval_is_not_booked(client, db, opening, monkeypatch, change):
    """The approver is asked to assign a horse (or none) instead; the family's choice is never booked stale."""
    ok(_set(client))
    req = ok(ask(client, opening, horse_id="h2"))
    if change == "removed":
        ok(_set(client, horse_ids=["h1"], version=1))
    elif change == "disabled":
        ok(_set(client, enabled=False, version=1))
    elif change == "archived":
        db.horses.update_one({"id": "h2"}, {"$set": {"status": "archived"}})
    elif change == "switch_off":
        monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    else:
        db.horses.update_one({"id": "h2"}, {"$set": {"removed_custodian_user_ids": ["trainer_br"]}})
    refused = decide(client, req, decision="approve")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "horse_no_longer_approved", refused.text
    assert db.lessons.count_documents({}) == 0
    done = ok(decide(client, req, rid="br-dec-2", decision="approve", lesson={"horse_id": None}))   # staff assign none
    assert db.lessons.find_one({"id": done["lesson_id"]}).get("horse_id") is None


def test_a_horse_whose_owner_removed_the_trainer_is_never_shown_or_accepted(client, db):
    db.horses.update_one({"id": "h2"}, {"$set": {"removed_custodian_user_ids": ["trainer_br"]}})
    assert _set(client).status_code == 422                               # the trainer cannot name it
    ok(_set(client, horse_ids=["h1"]))
    db.lesson_horse_choices.update_one({}, {"$set": {"horse_ids": ["h1", "h2"]}})   # a list saved before the removal
    mine = ok(client.get("/api/lesson-horse-choices/r_a", headers=h("trainer_br")))
    assert [x["id"] for x in mine["horses"]] == ["h1"] and mine["horse_ids"] == ["h1"]   # nothing names it
    assert "h2" not in str(mine)
    assert [x["id"] for x in ok(_family(client))["horses"]] == ["h1"]
    ok(_set(client, horse_ids=mine["horse_ids"], version=mine["version"]))   # what was read can be saved back


def test_the_approver_may_assign_another_horse(client, db, opening):
    ok(_set(client))
    req = ok(ask(client, opening, horse_id="h1"))
    done = ok(decide(client, req, decision="approve", lesson={"horse_id": "h2"}))
    assert db.lessons.find_one({"id": done["lesson_id"]})["horse_id"] == "h2"


def _by_opening(client, opening_id, rider="r_a", user="rider_br"):
    return client.get("/api/my-lessons/horse-choices", headers=h(user), params={"rider_id": rider, "opening_id": opening_id})


def test_the_family_reads_the_horses_by_an_opening_and_never_learns_the_trainers_id(client, db, opening):
    ok(_set(client))
    seen = ok(_by_opening(client, opening["id"]))
    assert seen == {"rider_id": "r_a", "opening_id": opening["id"], "label": "Select a lesson horse", "enabled": True,
                    "horses": [{"id": "h1", "name": "Apple"}, {"id": "h2", "name": "Berry"}]}
    ok(_set(client, user="trainer_2", horse_ids=["h1"]))                  # the opening is trainer_br's: trainer_2's list is not it
    db[lesson_horse_choice.COLLECTION].update_one({"_id": f"{BARN}:trainer_br:r_a"}, {"$set": {"enabled": False}})
    assert ok(_by_opening(client, opening["id"])) == {"rider_id": "r_a", "opening_id": opening["id"],
                                                      "label": "Select a lesson horse", "enabled": False, "horses": []}


def test_the_trainer_is_named_one_way_only(client, db, opening):
    both = client.get("/api/my-lessons/horse-choices", headers=h(),
                      params={"rider_id": "r_a", "trainer_user_id": "trainer_br", "opening_id": opening["id"]})
    neither = client.get("/api/my-lessons/horse-choices", headers=h(), params={"rider_id": "r_a"})
    for response in (both, neither):
        assert response.status_code == 422 and response.json()["detail"] == "Name the trainer one way: trainer_user_id or opening_id.", response.text
    empty = client.get("/api/my-lessons/horse-choices", headers=h(), params={"rider_id": "r_a", "trainer_user_id": ""})
    assert empty.status_code == 422 and empty.json()["detail"] == "trainer_user_id is required.", empty.text


@pytest.mark.parametrize("case", ["archived", "not_for_this_rider", "trainer_left", "unknown", "other_barn"])
def test_an_opening_the_rider_could_not_ask_for_is_not_found(client, db, opening, case):
    ok(_set(client))
    opening_id = opening["id"]
    if case == "archived":
        db.lesson_openings.update_one({"id": opening_id}, {"$set": {"status": "archived"}})
    elif case == "not_for_this_rider":
        opening_id = ok(client.post("/api/lesson-openings", headers=h("trainer_br"), json={
            "request_id": "br-open-named", "weekday": 0, "start": "15:00", "duration_min": 30, "valid_from": "2026-01-05",
            "audience": {"kind": "riders", "rider_ids": ["r_b"]}}))["id"]
    elif case == "trainer_left":
        db.users.update_one({"id": "trainer_br"}, {"$set": {"account_status": "disabled"}})
    elif case == "unknown":
        opening_id = "lop_nope"
    else:
        db.lesson_openings.update_one({"id": opening_id}, {"$set": {"barn_id": "barn_other"}})
    response = _by_opening(client, opening_id)
    assert response.status_code == 404 and response.json()["detail"] == "Opening not found", response.text


def test_a_minors_own_login_learns_nothing_by_an_opening(client, db, opening):
    ok(_set(client, rider="r_m"))
    assert _by_opening(client, "lop_nope", rider="r_m", user="minor_br").status_code == 403   # refused before the opening is read
    assert [x["id"] for x in ok(_by_opening(client, opening["id"], rider="r_m", user="guardian_br"))["horses"]] == ["h1", "h2"]
