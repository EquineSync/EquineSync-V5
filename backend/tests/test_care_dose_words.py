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


NOON = datetime(2026, 11, 11, 12, 0, tzinfo=timezone.utc)   # a fixed day: the test never crosses midnight


def _task_on(db, task_id, category, scheduled_at):
    db.tasks.insert_one({"id": task_id, "tenant_id": "default", "barn_id": BARN, "title": task_id, "category": category,
                         "status": "scheduled", "scheduled_at": scheduled_at, "linked_horse_ids": ["h_dw"],
                         "priority": "normal", "created_at": scheduled_at, "updated_at": scheduled_at})


def test_the_dashboard_counts_missed_medication_only_by_the_day_it_was_recorded(client, world, monkeypatch):
    db, people = world
    monkeypatch.delenv(doses.ENV)   # the count is not behind the dose switch
    import routes.dashboard as dashboard
    monkeypatch.setattr(dashboard, "_now_utc", lambda: NOON)
    # FF-01-R003: "today" is the barn's own day. This barn stores no zone, so that is core.barn_clock's default (New
    # York): 05:00Z on the 11th to 05:00Z on the 12th.
    _task_on(db, "bute-today", "medication", "2026-11-11T08:00:00+00:00")
    # Due at 11:30 pm on the 10th by the barn's clock, recorded at 12:15 am: after the barn's midnight.
    _task_on(db, "bute-last-night", "medication", "2026-11-11T04:30:00+00:00")
    _task_on(db, "hay-today", "feed", "2026-11-11T08:00:00+00:00")
    for task_id, at in (("bute-today", "2026-11-11T08:10:00+00:00"), ("bute-last-night", "2026-11-11T05:15:00+00:00"),
                        ("hay-today", "2026-11-11T08:10:00+00:00")):
        skipped = client.post(f"/api/tasks/{task_id}/skip", headers=people["groom"],
                              json={"client_completion_id": f"dw-{task_id}", "refused": True, "reason": "would not",
                                    "completed_at": at})
        assert skipped.status_code == 200, skipped.text
    summary = client.get("/api/dashboard/summary", headers=people["manager"])
    assert summary.status_code == 200, summary.text
    assert summary.json()["meds_missed"] == 2   # both doses recorded today; never the refused feed


def test_the_task_list_reads_the_record_that_closed_the_task(client, world):
    """A progress record received after the one that closed the task never speaks for it."""
    db, people = world
    _task(db)
    db.task_completions.insert_many([
        {"id": "c-close", "client_completion_id": "ccid-c-close", "task_id": "dose", "barn_id": BARN, "tenant_id": "default", "outcome": "issue",
         "server_received_at": "2026-11-07T08:00:00+00:00", "voided": False},
        {"id": "c-later", "client_completion_id": "ccid-c-later", "task_id": "dose", "barn_id": BARN, "tenant_id": "default", "outcome": "partial",
         "server_received_at": "2026-11-07T09:00:00+00:00", "voided": False, "progress_record": True}])
    db.tasks.update_one({"id": "dose"}, {"$set": {"status": "completed"}})
    listed = client.get("/api/tasks?category=medication&start=2026-11-06T00:00:00Z&end=2026-11-08T00:00:00Z",
                        headers=people["manager"])
    assert listed.json()["items"][0]["dose_word"] == "error"
