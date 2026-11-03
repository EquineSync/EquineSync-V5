"""FF-10-R007, slice 1: what already holds, pinned. Completing or skipping a rehab or care step on a horse on stall
rest never ends the order, changes the horse's status or certifies fitness; only someone who manages stall rest ends
it, as its own decision. The dental, nutrition and clinical-AI lanes stay held, with no route. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core import care_capability_matrix as matrix
from core.auth import create_token

BARN = "barn_r7"
USERS = {"r7_admin": "admin", "r7_groom": "groom", "r7_trainer": "trainer"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "R7 Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "h_r7", "barn_id": BARN, "name": "Rest", "status": "active"})


def _task(db, tid, category):
    at = datetime.now(timezone.utc) - timedelta(minutes=10)
    db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "category": category, "title": f"{category} {tid}",
                         "linked_horse_ids": ["h_r7"], "scheduled_at": at.isoformat(),
                         "window_start": (at - timedelta(minutes=30)).isoformat(),
                         "window_end": (at + timedelta(minutes=120)).isoformat(), "status": "scheduled",
                         "priority": "standard", "payload": {"activity": "hand walk", "minutes": 10},
                         "created_at": at.isoformat(), "updated_at": at.isoformat()})


def test_completing_or_skipping_a_step_never_ends_stall_rest_or_changes_the_horse(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    started = client.post("/api/horses/h_r7/stall-rest", headers=h("r7_admin"),
                          json={"reason": "Tendon strain", "turnout": "hand_walk", "hand_walk_minutes": 10})
    assert started.status_code == 200, started.text
    order_id = started.json()["id"]
    before = db.horses.find_one({"id": "h_r7"}, {"_id": 0, "status": 1, "stall_rest": 1})
    for tid, category in (("r7_walk", "rehab"), ("r7_skip", "rehab"), ("r7_muck", "stall_clean"), ("r7_check", "custom")):
        _task(db, tid, category)
    for tid in ("r7_walk", "r7_muck", "r7_check"):
        r = client.post(f"/api/tasks/{tid}/complete", headers=h("r7_groom"),
                        json={"client_completion_id": f"r7-{tid}-0001", "outcome": "done",
                              "payload_actual": {"minutes": 25, "fit": True, "restrictions_cleared": True}})
        assert r.status_code == 200, r.text
    assert client.post("/api/tasks/r7_skip/skip", headers=h("r7_groom"),
                       json={"client_completion_id": "r7-skip-0001", "reason": "Lame today"}).status_code == 200
    # The horse, its denormalised stall-rest copy and the order are exactly as the order left them.
    assert db.horses.find_one({"id": "h_r7"}, {"_id": 0, "status": 1, "stall_rest": 1}) == before
    assert before["status"] == "stall_rest"
    order = db.stall_rest_orders.find_one({"id": order_id})
    assert order["ended_at"] is None and order["restrictions"] == {"turnout": "hand_walk", "hand_walk_minutes": 10, "notes": ""}
    assert "fit" not in db.horses.find_one({"id": "h_r7"}) and "fitness" not in db.horses.find_one({"id": "h_r7"})


def test_only_someone_who_manages_stall_rest_ends_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert client.post("/api/horses/h_r7/stall-rest", headers=h("r7_admin"),
                       json={"reason": "Abscess", "turnout": "none"}).status_code == 200
    body = {"reason": "Looks sound", "outcome": "returned_to_work"}
    assert client.post("/api/horses/h_r7/stall-rest/end", headers=h("r7_groom"), json=body).status_code == 403
    assert db.horses.find_one({"id": "h_r7"})["status"] == "stall_rest"
    ended = client.post("/api/horses/h_r7/stall-rest/end", headers=h("r7_trainer"), json=body)
    assert ended.status_code == 200, ended.text
    assert db.horses.find_one({"id": "h_r7"})["status"] == "active"


def test_the_dental_nutrition_and_clinical_ai_lanes_stay_held_with_no_route(app):
    row = matrix.action("specialist_clinical_lanes")
    assert row.family == "FF-10" and row.state == matrix.HELD and not row.routes and not row.switch
    assert matrix.state(row, {}) == matrix.HELD
    mounted = {getattr(r, "path", "") for r in app.routes}
    assert not [p for p in mounted if any(word in p.lower() for word in ("dental", "nutrition", "clinical-ai"))]
