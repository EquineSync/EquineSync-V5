"""FD-27 follow-ups (lead, 3 Nov 2026): a custodian the horse's owner removed sees nothing about that horse on the
task board (/tasks, /tasks/today), the watch glance, the deprecated barn board (still mounted: tests pin it) or the
dashboard's stall-rest count. Everyone else in the barn sees as before. Also: community help routes to the horse's
current trainer (trainer_id first, as C79). Real app and MongoDB (shift changes: test_ai_shift_changes)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_fd27b"
USERS = {"mgr_removed": "barn_manager", "mgr_other": "barn_manager", "tr_old": "trainer", "tr_now": "trainer"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Fence Barn B", "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_many([
        {"id": "h_fenced", "barn_id": BARN, "name": "Fenced", "status": "stall_rest",
         "removed_custodian_user_ids": ["mgr_removed"]},
        {"id": "h_open", "barn_id": BARN, "name": "Open", "status": "stall_rest"}])
    now = datetime.now(timezone.utc)
    for tid, horses, when in (("t_fenced", ["h_fenced"], now), ("t_open", ["h_open"], now),
                              ("t_both", ["h_open", "h_fenced"], now), ("t_yard", [], now),
                              ("t_fenced_old", ["h_fenced"], now - timedelta(days=2))):
        db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "title": tid, "category": "feed",
                             "status": "scheduled", "priority": "standard", "scheduled_at": when.isoformat(),
                             "window_start": when.isoformat(), "window_end": (when + timedelta(hours=1)).isoformat(),
                             "linked_horse_ids": horses})
    db.incidents.insert_many([{"id": "i_fenced", "barn_id": BARN, "horse_id": "h_fenced", "title": "Kick", "occurred_at": now.isoformat()},
                              {"id": "i_open", "barn_id": BARN, "horse_id": "h_open", "title": "Cut", "occurred_at": now.isoformat()}])
    return db


def ids(rows):
    return sorted(r["id"] for r in rows)


def today_ids(body):
    found = set()
    def walk(value):
        if isinstance(value, dict):
            if isinstance(value.get("id"), str) and value["id"].startswith("t_"):
                found.add(value["id"])
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
    walk(body)
    return sorted(found)


def test_the_task_board_leaves_out_a_fenced_horses_tasks(client, db):
    removed = client.get("/api/tasks", headers=h("mgr_removed"))
    assert removed.status_code == 200, removed.text
    assert ids(removed.json()["items"]) == ["t_open", "t_yard"]
    assert client.get("/api/tasks", headers=h("mgr_removed"), params={"horse_id": "h_fenced"}).json()["items"] == []
    assert ids(client.get("/api/tasks", headers=h("mgr_other")).json()["items"]) == \
        ["t_both", "t_fenced", "t_fenced_old", "t_open", "t_yard"]
    today = client.get("/api/tasks/today", headers=h("mgr_removed"))
    assert today.status_code == 200, today.text
    assert today_ids(today.json()) == ["t_open", "t_yard"]   # today's, and an overdue one from before, both fenced
    assert "t_fenced_old" in today_ids(client.get("/api/tasks/today", headers=h("mgr_other")).json())


def test_the_watch_glance_counts_and_acknowledges_no_fenced_task_or_alert(client, db, monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "watch")
    db.horse_ledger_alerts.insert_many([{"id": "a_fenced", "barn_id": BARN, "horse_id": "h_fenced", "status": "open"},
                                        {"id": "a_open", "barn_id": BARN, "horse_id": "h_open", "status": "open"}])
    removed = client.get("/api/watch/glance", headers=h("mgr_removed"))
    other = client.get("/api/watch/glance", headers=h("mgr_other"))
    assert removed.status_code == 200 and other.status_code == 200, (removed.text, other.text)
    r, o = removed.json(), other.json()
    assert r["overdue"] + r["due_now"] == o["overdue"] + o["due_now"] - 3   # t_fenced, t_both, t_fenced_old
    assert r["alerts_open"] == 1 and o["alerts_open"] == 2
    ack = lambda kind, tid, rid: client.post("/api/watch/acknowledgements", headers=h("mgr_removed"),
                                             json={"request_id": rid, "target_kind": kind, "target_id": tid})
    for kind, tid, rid in (("task", "t_fenced", "fd27b-ack-1"), ("alert", "a_fenced", "fd27b-ack-2")):
        refused = ack(kind, tid, rid)
        assert refused.status_code == 404 and refused.json()["detail"]["code"] == "watch_unavailable", refused.text
    assert ack("task", "t_open", "fd27b-ack-3").status_code == 201
    assert ack("alert", "a_open", "fd27b-ack-4").status_code == 201


def test_the_barn_board_and_the_dashboard_count_leave_out_a_fenced_horse(client, db):
    today = datetime.now(timezone.utc).date().isoformat()
    db.lessons.insert_many([
        {"id": "l_fenced", "barn_id": BARN, "horse_id": "h_fenced", "start_time": f"{today}T09:00:00+00:00"},
        {"id": "l_sub", "barn_id": BARN, "horse_id": "h_open", "substitute_horse_id": "h_fenced",
         "substitute_horse_name": "Fenced", "start_time": f"{today}T10:00:00+00:00"},
        {"id": "l_ridden", "barn_id": BARN, "horse_id": "h_open", "actual_horse_id": "h_fenced",
         "start_time": f"{today}T11:00:00+00:00"},
        {"id": "l_open", "barn_id": BARN, "horse_id": "h_open", "start_time": f"{today}T12:00:00+00:00"}])
    board = client.get("/api/dashboard/barn-board", headers=h("mgr_removed"))
    assert board.status_code == 200, board.text
    body = board.json()
    assert ids(body["feed"]) == ["t_open", "t_yard"]
    assert ids(body["stall_rest"]) == ["h_open"] and "removed_custodian_user_ids" not in board.text
    assert ids(body["urgent"]) == ["i_open"] and ids(body["lessons"]) == ["l_open"]
    other = client.get("/api/dashboard/barn-board", headers=h("mgr_other")).json()
    assert ids(other["stall_rest"]) == ["h_fenced", "h_open"] and ids(other["urgent"]) == ["i_fenced", "i_open"]
    assert ids(other["lessons"]) == ["l_fenced", "l_open", "l_ridden", "l_sub"]
    summary = client.get("/api/dashboard/summary", headers=h("mgr_removed"))
    assert summary.status_code == 200, summary.text
    assert summary.json()["stall_rest"] == 1
    assert client.get("/api/dashboard/summary", headers=h("mgr_other")).json()["stall_rest"] == 2


def _more_incidents(db):
    now = datetime.now(timezone.utc).isoformat()
    db.incidents.insert_many([{"id": "i_yard", "barn_id": BARN, "title": "Gate broken", "occurred_at": now},
                              {"id": "i_closed", "barn_id": BARN, "horse_id": "h_open", "status": "closed", "title": "Old",
                               "occurred_at": now}])


def test_the_dashboard_summary_counts_no_open_incident_on_a_fenced_horse(client, db, monkeypatch):
    """FD-27, with CARE_DASHBOARD_INCIDENT_FENCE_ENABLED on: the summary's open-incident count leaves out a horse whose
    owner removed the reader, as the barn board's incident list does. An incident that names no horse, and a closed
    one, count as before."""
    monkeypatch.setenv("CARE_DASHBOARD_INCIDENT_FENCE_ENABLED", "true")
    now = datetime.now(timezone.utc).isoformat()
    db.incidents.insert_many([{"id": "i_yard", "barn_id": BARN, "title": "Gate broken", "occurred_at": now},
                              {"id": "i_closed", "barn_id": BARN, "horse_id": "h_open", "status": "closed", "title": "Old",
                               "occurred_at": now}])
    removed = client.get("/api/dashboard/summary", headers=h("mgr_removed"))
    assert removed.status_code == 200, removed.text
    assert removed.json()["open_incidents"] == 2   # i_open and i_yard; never i_fenced
    assert client.get("/api/dashboard/summary", headers=h("mgr_other")).json()["open_incidents"] == 3


def test_with_the_switch_off_the_dashboard_summary_counts_open_incidents_as_before(client, db, monkeypatch):
    monkeypatch.delenv("CARE_DASHBOARD_INCIDENT_FENCE_ENABLED", raising=False)
    _more_incidents(db)
    removed = client.get("/api/dashboard/summary", headers=h("mgr_removed"))
    assert removed.status_code == 200, removed.text
    assert removed.json()["open_incidents"] == 3   # as on main: i_fenced, i_open and i_yard
    assert client.get("/api/dashboard/summary", headers=h("mgr_other")).json()["open_incidents"] == 3


@pytest.mark.parametrize("value,on", [("true", True), (" On ", True), ("1", True), ("YES", True), ("0", False),
                                      ("false", False), ("", False), ("off", False), ("enabled", False)])
def test_the_incident_fence_switch_reads_only_an_explicit_on(value, on):
    from routes.dashboard import INCIDENT_FENCE_ENV, incident_fence_enabled
    assert incident_fence_enabled({INCIDENT_FENCE_ENV: value}) is on
    assert incident_fence_enabled({}) is False


def test_community_help_routes_to_the_current_trainer(client, db):
    from core import community_help
    from core.db import db as app_db
    horse = {"id": "h_open", "trainer_id": "tr_now", "trainer_user_id": "tr_old"}

    async def run():
        return await community_help.assigned_trainer_id(app_db, BARN, horse)
    assert client.portal.call(run) == "tr_now"
    legacy = {"id": "h_open", "trainer_user_id": "tr_old"}

    async def run_legacy():
        return await community_help.assigned_trainer_id(app_db, BARN, legacy)
    assert client.portal.call(run_legacy) == "tr_old"   # a legacy field alone still counts


def test_the_per_horse_task_timeline_is_404_for_a_removed_custodian(client, db):
    assert client.get("/api/horses/h_fenced/timeline", headers=h("mgr_removed")).status_code == 404
    assert client.get("/api/horses/h_open/timeline", headers=h("mgr_removed")).status_code == 200
    assert client.get("/api/horses/h_fenced/timeline", headers=h("mgr_other")).status_code == 200
