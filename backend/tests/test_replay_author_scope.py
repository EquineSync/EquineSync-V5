"""FF-39-R005: a replayed submission id returns the stored record only to the
person who wrote it. The idempotency key is barn-scoped, so before this anyone
in the barn presenting the same id read the original record back.

In-process against the real app and MongoDB, reusing the WS-D4 world.
"""
from __future__ import annotations

import uuid

from test_field_reliability_d4 import _cwid, _iso, _now, world  # noqa: F401  (fixture)

from task_engine import DEFAULT_TENANT_ID


def _in_use(response):
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "client_write_id_in_use"
    return detail


def test_daily_check_replay_is_returned_only_to_its_author(client, world):
    hid, when, key = world["hid"], _iso(_now()), _cwid()
    body = {"check_type": "water", "status": "ok", "checked_at": when, "client_write_id": key, "queued_at": when}
    first = client.post(f"/api/horse-ledger/{hid}/daily-checks", json=body, headers=world["groom"])
    assert first.status_code == 200, first.text
    again = client.post(f"/api/horse-ledger/{hid}/daily-checks", json=body, headers=world["groom"])
    assert again.json()["duplicate"] is True and again.json()["id"] == first.json()["id"]
    other = client.post(f"/api/horse-ledger/{hid}/daily-checks", json=body, headers=world["mgr"])
    assert first.json()["id"] not in str(_in_use(other))
    assert world["db"].horse_daily_check_logs.count_documents({"client_write_id": key}) == 1


def test_incident_replay_never_discloses_the_report_to_another_person(client, world):
    when, key = _iso(_now()), _cwid()
    body = {"horse_id": world["hid"], "type": "injury", "title": "Private detail", "description": "Only the author",
            "severity": "minor", "occurred_at": when, "client_write_id": key, "queued_at": when}
    first = client.post("/api/incidents", json=body, headers=world["groom"])
    assert first.status_code == 200, first.text
    assert client.post("/api/incidents", json=body, headers=world["groom"]).json()["duplicate"] is True
    detail = _in_use(client.post("/api/incidents", json=body, headers=world["mgr"]))
    assert "Private detail" not in str(detail) and first.json()["id"] not in str(detail)
    assert world["db"].incidents.count_documents({"client_write_id": key}) == 1


def test_medication_log_replay_is_returned_only_to_its_author(client, world):
    when, key = _iso(_now()), _cwid()
    body = {"medication_id": world["mid"], "scheduled_time": when, "status": "given", "notes": "1g",
            "client_write_id": key, "queued_at": when}
    first = client.post("/api/medication-logs", json=body, headers=world["groom"])
    assert first.status_code == 200, first.text
    assert client.post("/api/medication-logs", json=body, headers=world["groom"]).json()["duplicate"] is True
    _in_use(client.post("/api/medication-logs", json=body, headers=world["mgr"]))
    assert world["db"].medication_logs.count_documents({"client_log_id": key}) == 1


def test_task_completion_replay_is_returned_only_to_its_author(client, world):
    db, task_id, key = world["db"], f"task_rs_{uuid.uuid4().hex[:10]}", _cwid()
    db.tasks.insert_one({"id": task_id, "tenant_id": DEFAULT_TENANT_ID, "barn_id": world["bid"], "title": "Hay",
                         "category": "feeding", "status": "open", "due_at": _iso(_now()), "_d4_test": True})
    body = {"client_completion_id": key, "outcome": "done", "completed_at": _iso(_now())}
    first = client.post(f"/api/tasks/{task_id}/complete", json=body, headers=world["groom"])
    assert first.status_code == 200, first.text
    again = client.post(f"/api/tasks/{task_id}/complete", json=body, headers=world["groom"])
    assert again.status_code == 200 and again.json()["deduped"] is True
    _in_use(client.post(f"/api/tasks/{task_id}/complete", json=body, headers=world["mgr"]))
    bulk = client.post("/api/tasks/bulk-complete", headers=world["mgr"],
                       json={"items": [{"task_id": task_id, **body}]})
    assert bulk.status_code == 200 and bulk.json()["results"][0]["ok"] is False
    assert "client_write_id_in_use" in str(bulk.json()["results"][0]["error"])
    assert db.task_completions.count_documents({"client_completion_id": key}) == 1



def test_a_bulk_completion_the_device_sends_again_is_a_replay_for_its_author(client, world):
    """FF-39-R003: the device queue may send a queued bulk completion again (an unanswered try, or an older app
    version's copy). Each item's own completion id makes the second send a replay: the same tasks, one completion each."""
    db = world["db"]
    tasks = [f"task_rb_{uuid.uuid4().hex[:10]}" for _ in range(2)]
    for task_id in tasks:
        db.tasks.insert_one({"id": task_id, "tenant_id": DEFAULT_TENANT_ID, "barn_id": world["bid"], "title": "Hay",
                             "category": "feeding", "status": "open", "due_at": _iso(_now()), "_d4_test": True})
    keys = [_cwid() for _ in tasks]
    body = {"client_completion_id": _cwid(), "shared_note": None,
            "items": [{"task_id": t, "client_completion_id": k, "outcome": "done", "completed_at": _iso(_now())}
                      for t, k in zip(tasks, keys)]}
    first = client.post("/api/tasks/bulk-complete", json=body, headers=world["groom"])
    assert first.status_code == 200, first.text
    assert [(r["ok"], r["deduped"]) for r in first.json()["results"]] == [(True, False), (True, False)]
    again = client.post("/api/tasks/bulk-complete", json=body, headers=world["groom"])
    assert again.status_code == 200, again.text
    assert [(r["ok"], r["deduped"]) for r in again.json()["results"]] == [(True, True), (True, True)]
    for task_id, key in zip(tasks, keys):
        assert db.task_completions.count_documents({"task_id": task_id}) == 1
        assert db.task_completions.count_documents({"client_completion_id": key}) == 1

def test_a_second_reviewer_can_finish_a_community_help_approval_another_reviewer_started(monkeypatch):
    """The approval key `community-help:{report_id}` is minted by the server
    for a shared review, so any authorized reviewer may replay it. Here the
    first reviewer's completion was written but the report update was lost;
    a second reviewer finishes the approval instead of being refused."""
    import test_community_help as chx

    chx._capture_audit(monkeypatch)
    db = chx._seeded_db()
    chx._enable_facility(db)
    chx._opt_in(db, chx.RIDER)
    report = chx._report(db, chx.RIDER, "task-feed").json()["report"]
    db.task_completions.rows.append({
        "id": "comp-first-reviewer", "task_id": "task-feed", "tenant_id": "default", "barn_id": chx.BARN,
        "client_completion_id": f"community-help:{report['id']}", "completed_by_user_id": "trainer-1",
        "voided": False, "outcome": "done",
    })
    r = chx._client(chx.ADMIN, db).post(f"/api/community-help/reports/{report['id']}/approve")
    assert r.status_code == 200, r.text
    assert r.json()["report"]["status"] == "approved"
    assert r.json()["report"]["completion_id"] == "comp-first-reviewer"
    assert len(db.task_completions.rows) == 1
