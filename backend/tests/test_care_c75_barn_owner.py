"""C75 (founder, 3 Nov 2026, "Take recommendations": (a)): the barn owner acknowledges missed care and manages stall
rest, as a barn manager or trainer does. A barn owner of another barn, a groom and a horse owner still cannot. Real
app and MongoDB."""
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
    body = {"reason": "Short-staffed", "action_taken": "Fed at 07:30"}
    assert client.post("/api/care/missed/miss_c75/acknowledge", headers=h("groom_c75"), json=body).status_code == 403
    assert client.post("/api/care/missed/miss_c75/acknowledge", headers=h("bo_other"), json=body).status_code == 404
    done = client.post("/api/care/missed/miss_c75/acknowledge", headers=h("bo_c75"), json=body)
    assert done.status_code == 200, done.text
    assert db.care_misses.find_one({"id": "miss_c75"})["acknowledged_by_user_id"] == "bo_c75"


def test_the_barn_owner_starts_reads_and_ends_stall_rest(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    start = {"reason": "Tendon strain", "turnout": "hand_walk", "hand_walk_minutes": 10}
    assert client.post("/api/horses/h_c75/stall-rest", headers=h("owner_c75"), json=start).status_code == 403
    assert client.post("/api/horses/h_c75/stall-rest", headers=h("bo_other"), json=start).status_code == 404
    started = client.post("/api/horses/h_c75/stall-rest", headers=h("bo_c75"), json=start)
    assert started.status_code == 200, started.text
    assert db.horses.find_one({"id": "h_c75"})["status"] == "stall_rest"
    assert client.get("/api/horses/h_c75/stall-rest", headers=h("bo_c75")).json()["current"]["id"] == started.json()["id"]
    assert [o["id"] for o in client.get("/api/care/stall-rest", headers=h("bo_c75")).json()["orders"]] == [started.json()["id"]]
    assert client.get("/api/care/stall-rest", headers=h("bo_other")).json()["orders"] == []
    ended = client.post("/api/horses/h_c75/stall-rest/end", headers=h("bo_c75"),
                        json={"reason": "Vet cleared", "outcome": "returned_to_work"})
    assert ended.status_code == 200, ended.text
    assert db.horses.find_one({"id": "h_c75"})["status"] == "active"
