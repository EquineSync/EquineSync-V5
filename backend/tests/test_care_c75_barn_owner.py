"""C75 (founder, 3 Nov 2026, "Take recommendations": (a)): the barn owner acknowledges missed care and manages stall
rest, as a barn manager or trainer does, at their own barn. A groom and a horse owner still cannot do either; another
barn's owner sees and touches nothing here. Real app and MongoDB (the editor-command paths: test_care_editor_recovery)."""
from __future__ import annotations

from core.auth import create_token
from core.permissions import CAPABILITIES

BARN, OTHER = "barn_c75", "barn_c75_other"
USERS = {"bo_c75": ("barn_owner", BARN), "groom_c75": ("groom", BARN), "owner_c75": ("horse_owner", BARN),
         "bo_other": ("barn_owner", OTHER)}


def h(user):
    role, barn = USERS[user]
    return {"Authorization": f"Bearer {create_token(user, role, barn)}"}


def _seed(db):
    for barn in (BARN, OTHER):
        db.barns.insert_one({"id": barn, "name": barn, "status": "active"})
    for uid, (role, barn) in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": barn, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "h_c75", "barn_id": BARN, "name": "Rest", "status": "active", "owner_id": "owner_c75"})
    db.care_misses.insert_one({"id": "miss_c75", "barn_id": BARN, "task_id": "t_c75", "horse_ids": ["h_c75"],
                               "category": "feed", "missed_at": "2026-11-03T06:00:00+00:00", "acknowledged_at": None})


def test_both_capabilities_name_the_barn_owner():
    for capability in ("care:acknowledge_miss", "stall_rest:manage"):
        assert CAPABILITIES[capability] == {"admin", "barn_owner", "barn_manager", "trainer"}


def test_the_barn_owner_reads_and_acknowledges_missed_care(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    listed = client.get("/api/care/missed", headers=h("bo_c75"))
    assert listed.status_code == 200, listed.text
    assert [m["id"] for m in listed.json()["misses"]] == ["miss_c75"]
    assert client.get("/api/care/missed", headers=h("bo_other")).json()["misses"] == []
    body = {"reason": "Short-staffed", "action_taken": "Fed at 07:30"}
    assert client.post("/api/care/missed/miss_c75/acknowledge", headers=h("groom_c75"), json=body).status_code == 403
    assert client.post("/api/care/missed/miss_c75/acknowledge", headers=h("owner_c75"), json=body).status_code == 403
    assert client.post("/api/care/missed/miss_c75/acknowledge", headers=h("bo_other"), json=body).status_code == 404
    done = client.post("/api/care/missed/miss_c75/acknowledge", headers=h("bo_c75"), json=body)
    assert done.status_code == 200, done.text
    assert db.care_misses.find_one({"id": "miss_c75"})["acknowledged_by_user_id"] == "bo_c75"


def test_the_barn_owner_starts_reads_and_ends_stall_rest(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    start = {"reason": "Tendon strain", "turnout": "hand_walk", "hand_walk_minutes": 10}
    assert client.post("/api/horses/h_c75/stall-rest", headers=h("owner_c75"), json=start).status_code == 403
    assert client.post("/api/horses/h_c75/stall-rest", headers=h("groom_c75"), json=start).status_code == 403
    assert client.post("/api/horses/h_c75/stall-rest", headers=h("bo_other"), json=start).status_code == 404
    started = client.post("/api/horses/h_c75/stall-rest", headers=h("bo_c75"), json=start)
    assert started.status_code == 200, started.text
    assert db.horses.find_one({"id": "h_c75"})["status"] == "stall_rest"
    assert client.get("/api/horses/h_c75/stall-rest", headers=h("bo_c75")).json()["current"]["id"] == started.json()["id"]
    assert [o["id"] for o in client.get("/api/care/stall-rest", headers=h("bo_c75")).json()["orders"]] == [started.json()["id"]]
    assert client.get("/api/care/stall-rest", headers=h("bo_other")).json()["orders"] == []
    assert client.get("/api/horses/h_c75/stall-rest", headers=h("bo_other")).status_code == 404
    end = {"reason": "Vet cleared", "outcome": "returned_to_work"}
    for outsider, status in (("bo_other", 404), ("groom_c75", 403), ("owner_c75", 403)):
        assert client.post("/api/horses/h_c75/stall-rest/end", headers=h(outsider), json=end).status_code == status
    ended = client.post("/api/horses/h_c75/stall-rest/end", headers=h("bo_c75"), json=end)
    assert ended.status_code == 200, ended.text
    assert db.horses.find_one({"id": "h_c75"})["status"] == "active"


def test_running_the_sweep_now_sweeps_only_the_callers_barn(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    old = "2026-01-01T06:00:00+00:00"
    for tid, barn in (("t_mine", BARN), ("t_theirs", OTHER)):
        db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": barn, "title": tid, "category": "feed",
                             "status": "scheduled", "scheduled_at": old, "window_start": old, "window_end": old,
                             "missed_at": None, "linked_horse_ids": []})
    swept = client.post("/api/care/missed/sweep", headers=h("bo_c75"))
    assert swept.status_code == 200, swept.text
    assert swept.json()["stamped"] == 1
    assert db.tasks.find_one({"id": "t_mine"})["missed_at"] and db.tasks.find_one({"id": "t_theirs"})["missed_at"] is None
    assert not db.care_misses.find_one({"task_id": "t_theirs"})
    assert client.post("/api/care/missed/sweep", headers=h("groom_c75")).status_code == 403
