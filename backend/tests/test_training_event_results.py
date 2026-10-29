"""FF-17-R011/R012: actual results with a named source, trainer review, deliberate publication; held lanes shown.

Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core import training_events as te
from core.auth import create_token

BARN = "barn_res"
OTHER_BARN = "barn_res_other"
ROOT = "/api/training-events"
ROLES = {"trainer_res": "trainer", "owner_a": "horse_owner", "owner_b": "horse_owner", "other_bm": "barn_manager",
         "parent_res": "parent", "rider_c": "rider"}
FUTURE = (datetime.now(timezone.utc) + timedelta(days=20)).date().isoformat()
PAST = (datetime.now(timezone.utc) - timedelta(days=2)).date().isoformat()


def h(user="trainer_res"):
    barn = OTHER_BARN if user == "other_bm" else BARN
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], barn)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "events,results")


@pytest.fixture
def db(isolated_app_database):
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "Res Barn", "status": "active"}, {"id": OTHER_BARN, "name": "Other", "status": "active"}])
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                            "barn_id": OTHER_BARN if uid == "other_bm" else BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active"})
    d.riders.insert_many([{"id": "r_a", "barn_id": BARN, "full_name": "Ada", "minor_status": "adult", "account_user_id": "owner_a"},
                          {"id": "r_b", "barn_id": BARN, "full_name": "Bea", "minor_status": "adult", "account_user_id": "owner_b"}])
    d.horses.insert_many([{"id": "h_a", "barn_id": BARN, "name": "Apple", "owner_id": "owner_a"},
                          {"id": "h_b", "barn_id": BARN, "name": "Berry", "owner_id": "owner_b"}])
    return d


@pytest.fixture
def event(client, db, on):
    made = ok(client.post(ROOT, headers=h(), json={"request_id": "res-event", "title": "County show", "start_date": FUTURE,
                                                   "divisions": [{"name": "Novice", "capacity": 1, "waitlist": True}]}))
    opened = ok(client.post(f"{ROOT}/{made['id']}/status", headers=h(), json={"request_id": "res-open", "version": made["version"], "status": "open"}))
    for rider, horse in (("r_a", "h_a"), ("r_b", "h_b")):
        ok(client.post(f"{ROOT}/{opened['id']}/entries", headers=h(), json={
            "request_id": f"res-entry-{rider}", "intent": "enter", "rider_id": rider, "horse_id": horse, "division_id": opened["divisions"][0]["id"]}))
    db[te.EVENTS].update_one({"id": opened["id"]}, {"$set": {"start_date": PAST}})  # the show has now happened
    return opened


def entry_of(db, rider):
    return db[te.ENTRIES].find_one({"rider_id": rider, "active": True}, {"_id": 0})


RESULT = {"outcome": "completed", "placing": 2, "class_size": 9, "score": 78.5,
          "source": {"kind": "show_office_results", "reference": "Ring 1 results sheet, posted 14:10"}}


def record(client, event, entry_id, rid="res-rec", version=0, **body):
    return client.put(f"{ROOT}/{event['id']}/entries/{entry_id}/result", headers=h(),
                      json={"request_id": rid, "version": version, **(body or RESULT)})


def staff_row(client, event, entry_id):
    return next(r for r in ok(client.get(f"{ROOT}/{event['id']}/results", headers=h()))["results"] if r["entry_id"] == entry_id)


def family(client, event, user="owner_a"):
    return ok(client.get(f"{ROOT}/{event['id']}/results", headers=h(user)))["results"]


def test_a_result_needs_a_named_source_and_never_comes_from_a_plan_or_ai(client, db, event):
    entry = entry_of(db, "r_a")
    for source in (None, {"kind": "itinerary"}, {"kind": "ai_extraction", "reference": "scan"}, {"kind": "show_office_results"},
                   {"kind": "trainer_observed", "reference": "   "}):
        response = record(client, event, entry["id"], **{**RESULT, "source": source})
        assert response.status_code == 422, source
    assert "ride time" in record(client, event, entry["id"], **{**RESULT, "source": {"kind": "planned"}}).json()["detail"]


def test_the_result_keeps_the_entrys_stable_ids_and_is_versioned(client, db, event):
    entry = entry_of(db, "r_a")
    ok(record(client, event, entry["id"]))
    stored = db.training_event_results.find_one({"entry_id": entry["id"]})
    assert (stored["rider_id"], stored["horse_id"], stored["division_id"]) == ("r_a", "h_a", entry["division_id"])
    row = staff_row(client, event, entry["id"])
    assert row["rider_name"] == "Ada" and row["horse_name"] == "Apple" and row["version"] == 1 and row["result"]["placing"] == 2
    assert ok(record(client, event, entry["id"]))["results"][0]["version"] == 1  # exact replay
    reused = record(client, event, entry["id"], **{**RESULT, "placing": 3})
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "request_id_reused"
    stale = record(client, event, entry["id"], rid="res-rec-2", version=0, **{**RESULT, "placing": 3})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "result_changed"


def test_no_result_before_the_event_starts_or_for_a_cancelled_event(client, db, event):
    entry = entry_of(db, "r_a")
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"start_date": FUTURE}})
    early = record(client, event, entry["id"])
    assert early.status_code == 409 and early.json()["detail"]["code"] == "event_not_started"
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"start_date": PAST, "status": "cancelled"}})
    assert record(client, event, entry["id"]).json()["detail"]["code"] == "event_not_running"


def test_only_an_entered_pair_has_a_result(client, db, event):
    waitlisted = db[te.ENTRIES].find_one({"rider_id": "r_b"})
    assert waitlisted["state"] == "waitlisted"
    refused = record(client, event, waitlisted["id"])
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "not_entered"


@pytest.mark.parametrize("change", [{"placing": 10, "class_size": 9}, {"outcome": "eliminated", "placing": 1}, {"outcome": "won"},
                                    {"score": -1}, {"placing": 1.5}, {"faults": True}, {"time_seconds": "fast"},
                                    {"outcome": "did_not_start", "placing": None, "score": 70}, {"outcome": "did_not_start", "placing": None, "faults": 4}])
def test_result_values_are_checked(client, db, event, change):
    assert record(client, event, entry_of(db, "r_a")["id"], **{**RESULT, **change}).status_code == 422


def test_families_see_nothing_until_staff_publish(client, db, event):
    entry = entry_of(db, "r_a")
    ok(record(client, event, entry["id"]))
    ok(client.put(f"{ROOT}/{event['id']}/entries/{entry['id']}/review", headers=h(),
                  json={"request_id": "res-rev", "version": 1, "feedback": "Lovely rhythm", "next_steps": "Work on the canter lead"}))
    assert family(client, event) == []
    ok(client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/publish-result", headers=h(), json={"request_id": "res-pub", "version": 2}))
    [mine] = family(client, event)
    assert mine["result"]["placing"] == 2 and mine["result"]["source"]["kind"] == "show_office_results"
    assert mine["review"] == {"feedback": "Lovely rhythm", "next_steps": "Work on the canter lead"}
    assert "trainer_res" not in str(mine) and "recorded_by" not in str(mine)
    assert family(client, event, "owner_b") == []
    assert client.get(f"{ROOT}/{event['id']}/results", headers=h("other_bm")).status_code == 404


def test_a_later_edit_does_not_change_what_the_family_reads_until_republished(client, db, event):
    entry = entry_of(db, "r_a")
    ok(record(client, event, entry["id"]))
    ok(client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/publish-result", headers=h(), json={"request_id": "res-pub", "version": 1}))
    assert staff_row(client, event, entry["id"])["published_is_current"] is True
    ok(record(client, event, entry["id"], rid="res-rec-2", version=2, **{**RESULT, "placing": 1}))
    assert staff_row(client, event, entry["id"])["published_is_current"] is False
    assert family(client, event)[0]["result"]["placing"] == 2
    ok(client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/publish-result", headers=h(), json={"request_id": "res-pub-2", "version": 3}))
    assert family(client, event)[0]["result"]["placing"] == 1


def test_review_and_publish_need_a_result_and_staff(client, db, event):
    entry = entry_of(db, "r_a")
    review = client.put(f"{ROOT}/{event['id']}/entries/{entry['id']}/review", headers=h(), json={"request_id": "res-rev", "version": 0, "feedback": "x"})
    assert review.status_code == 409 and review.json()["detail"]["code"] == "no_result"
    publish = client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/publish-result", headers=h(), json={"request_id": "res-pub", "version": 0})
    assert publish.json()["detail"]["code"] == "no_result"
    assert client.put(f"{ROOT}/{event['id']}/entries/{entry['id']}/result", headers=h("owner_a"),
                      json={"request_id": "res-own", "version": 0, **RESULT}).status_code == 403


def test_recording_and_publishing_are_audited(client, db, event):
    entry = entry_of(db, "r_a")
    ok(record(client, event, entry["id"]))
    ok(client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/publish-result", headers=h(), json={"request_id": "res-pub", "version": 1}))
    actions = {row["action"]: row for row in db.audit_log.find({"resource_id": event["id"]})}
    assert actions["training_event.result_recorded"]["metadata"]["source_kind"] == "show_office_results"
    assert "training_event.result_published" in actions


def test_results_need_their_own_switch_and_capabilities_show_held_lanes(client, db, event, monkeypatch):
    caps = ok(client.get(f"{ROOT}/capabilities", headers=h()))
    assert caps["results"] is True and "does not send entries" in caps["held"]["show_office_submission"]
    monkeypatch.setenv("TRAINING_FEATURES", "events")
    assert client.get(f"{ROOT}/{event['id']}/results", headers=h()).status_code == 404
    assert record(client, event, entry_of(db, "r_a")["id"]).status_code == 404
    assert ok(client.get(f"{ROOT}/capabilities", headers=h()))["results"] is False


def _publish(client, event, entry_id, rid, version, user="trainer_res"):
    return client.post(f"{ROOT}/{event['id']}/entries/{entry_id}/publish-result", headers=h(user), json={"request_id": rid, "version": version})


def test_families_cannot_review_or_publish_and_another_barn_cannot_write(client, db, event):
    entry = entry_of(db, "r_a")
    ok(record(client, event, entry["id"]))
    assert client.put(f"{ROOT}/{event['id']}/entries/{entry['id']}/review", headers=h("owner_a"),
                      json={"request_id": "res-rev-own", "version": 1, "feedback": "x"}).status_code == 403
    assert _publish(client, event, entry["id"], "res-pub-own", 1, user="owner_a").status_code == 403
    assert client.put(f"{ROOT}/{event['id']}/entries/{entry['id']}/result", headers=h("other_bm"),
                      json={"request_id": "res-other", "version": 1, **RESULT}).status_code == 404


def test_a_draft_event_has_no_results(client, db, event):
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"status": "draft"}})
    assert record(client, event, entry_of(db, "r_a")["id"]).json()["detail"]["code"] == "event_not_running"


def test_a_withdrawn_pair_cannot_be_published_after_the_fact(client, db, event):
    entry = entry_of(db, "r_a")
    ok(record(client, event, entry["id"]))
    db[te.ENTRIES].update_one({"id": entry["id"]}, {"$set": {"state": "withdrawn", "active": False}})
    refused = _publish(client, event, entry["id"], "res-pub", 1)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "not_entered"


def test_re_saving_the_same_result_keeps_the_published_copy_current(client, db, event):
    entry = entry_of(db, "r_a")
    ok(record(client, event, entry["id"]))
    ok(_publish(client, event, entry["id"], "res-pub", 1))
    ok(record(client, event, entry["id"], rid="res-rec-same", version=2))
    assert staff_row(client, event, entry["id"])["published_is_current"] is True


def test_results_alone_without_events_stay_off(client, db, event, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "results")
    assert client.get(f"{ROOT}/{event['id']}/results", headers=h()).status_code == 404


def test_a_guardian_reads_their_minors_published_result_until_the_link_ends(client, db, event):
    db.student_profiles.insert_one({"id": "sp_teen", "barn_id": BARN, "full_name": "Tia", "minor_status": "minor_13_to_17"})
    db.riders.insert_one({"id": "r_teen", "barn_id": BARN, "full_name": "Tia", "student_profile_id": "sp_teen"})
    db.guardian_links.insert_one({"id": "gl_teen", "barn_id": BARN, "student_profile_id": "sp_teen", "guardian_user_id": "parent_res",
                                  "status": "active", "authority_scopes": ["EVENT_SIGNUP"], "verified_at": "2026-01-01T00:00:00+00:00"})
    db[te.ENTRIES].insert_one({"id": "ent_teen", "event_id": event["id"], "barn_id": BARN, "rider_id": "r_teen", "state": "entered",
                               "active": True, "division_id": event["divisions"][0]["id"], "version": 1})
    ok(record(client, event, "ent_teen", rid="res-teen"))
    ok(_publish(client, event, "ent_teen", "res-teen-pub", 1))
    assert [r["rider_name"] for r in family(client, event, "parent_res")] == ["Tia"]
    db.guardian_links.update_one({"id": "gl_teen"}, {"$set": {"status": "revoked"}})
    assert family(client, event, "parent_res") == []


def test_an_adult_riders_own_login_reads_their_published_result(client, db, event):
    db.riders.update_one({"id": "r_a"}, {"$set": {"account_user_id": "rider_c"}})
    entry = entry_of(db, "r_a")
    ok(record(client, event, entry["id"]))
    ok(_publish(client, event, entry["id"], "res-pub", 1))
    assert [r["rider_name"] for r in family(client, event, "rider_c")] == ["Ada"]


def test_every_result_write_takes_the_event_fence(client, db, event):
    before = db[te.EVENTS].find_one({"id": event["id"]})["admission_revision"]
    ok(record(client, event, entry_of(db, "r_a")["id"]))
    assert db[te.EVENTS].find_one({"id": event["id"]})["admission_revision"] == before + 1
