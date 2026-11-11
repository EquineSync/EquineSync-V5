"""Founder C58, slice 3: where a dose is read, it says the founder's word (administered, partial, not given, refused,
error), where CARE_DOSE_OUTCOMES_ENABLED is on; a dormant read is shaped as before. And the dashboard's missed doses
count medication only. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timezone


from core import care_dose_list
from core import care_dose_outcomes as doses
from test_care_dose_outcomes import BARN, _complete, _task, world  # noqa: F401  (world is a fixture)


def _timeline(client, who):
    response = client.get("/api/horses/h_dw/timeline", headers=who)
    assert response.status_code == 200, response.text
    return [e for e in response.json()["items"] if e.get("category") == "medication"]


def _error_dose(client, people):
    made = _complete(client, people["groom"], outcome="issue", payload_actual={"amount": "4 g"}, notes="gave twice")
    assert made.status_code == 200, made.text
    return made.json()["completion"]["id"]


def test_staff_and_the_owner_read_the_word_on_the_timeline(client, world):
    db, people = world
    _task(db)
    _error_dose(client, people)
    for who in ("manager", "owner"):
        (event,) = [e for e in _timeline(client, people[who]) if e["event_type"] == "task.completed"]
        assert event["outcome_word"] == "error"


def test_with_the_switch_off_the_timeline_is_shaped_as_before(client, world, monkeypatch):
    db, people = world
    _task(db)
    monkeypatch.delenv(doses.ENV)
    assert _complete(client, people["groom"], outcome="done").status_code == 200
    assert all("outcome_word" not in e for e in _timeline(client, people["manager"]))


def test_a_corrected_event_says_the_word_it_was_corrected_to(monkeypatch):
    event = {"category": "medication", "event_type": "task.outcome_corrected",
             "payload_snapshot": {"before": "done", "after": "refused"}}
    monkeypatch.delenv(doses.ENV, raising=False)
    assert doses.word_for_event(event) is None
    monkeypatch.setenv(doses.ENV, "1")
    assert doses.word_for_event(event) == "refused"
    assert doses.word_for_event({**event, "category": "feed"}) is None
    assert doses.word_for_event({"category": "medication", "event_type": "task.completed",
                                 "payload_snapshot": {}}) == "administered"   # a completion with no outcome
    assert doses.word_for_event({"category": "medication", "event_type": "task.created",
                                 "payload_snapshot": {"outcome": "done"}}) is None


def test_the_task_list_says_the_word_of_a_recorded_dose(client, world, monkeypatch):
    db, people = world
    _task(db)
    _error_dose(client, people)
    listed = client.get("/api/tasks?category=medication&start=2026-11-06T00:00:00Z&end=2026-11-08T00:00:00Z",
                        headers=people["manager"])
    assert listed.status_code == 200, listed.text
    (task,) = listed.json()["items"]
    assert task["dose_word"] == "error"
    monkeypatch.delenv(doses.ENV)
    again = client.get("/api/tasks?category=medication&start=2026-11-06T00:00:00Z&end=2026-11-08T00:00:00Z",
                       headers=people["manager"])
    assert "dose_word" not in again.json()["items"][0]


def test_the_owner_dose_list_says_the_word(client, world, monkeypatch):
    db, people = world
    monkeypatch.setenv(care_dose_list.ENV, "1")
    _task(db)
    _error_dose(client, people)
    listed = client.get("/api/horse-ledger/h_dw/medications-given", headers=people["owner"])
    assert listed.status_code == 200, listed.text
    (row,) = listed.json()["items"]
    assert (row["outcome"], row["outcome_word"]) == ("issue", "error")


def _today_task(db, task_id, category):
    db.tasks.insert_one({"id": task_id, "tenant_id": "default", "barn_id": BARN, "title": task_id, "category": category,
                         "status": "scheduled", "scheduled_at": datetime.now(timezone.utc).isoformat(),   # now: the skip's day "linked_horse_ids": ["h_dw"], "priority": "normal",
                         "created_at": datetime.now(timezone.utc).isoformat(),
                         "updated_at": datetime.now(timezone.utc).isoformat()})


def test_the_dashboard_counts_missed_medication_only(client, world, monkeypatch):
    db, people = world
    monkeypatch.delenv(doses.ENV)   # the count is not behind the dose switch
    _today_task(db, "bute-today", "medication")
    _today_task(db, "hay-today", "feed")
    for task_id in ("bute-today", "hay-today"):
        skipped = client.post(f"/api/tasks/{task_id}/skip", headers=people["groom"],
                              json={"client_completion_id": f"dw-{task_id}", "refused": True, "reason": "would not"})
        assert skipped.status_code == 200, skipped.text
    summary = client.get("/api/dashboard/summary", headers=people["manager"])
    assert summary.status_code == 200, summary.text
    assert summary.json()["meds_missed"] == 1   # the refused feed is not a missed medication
