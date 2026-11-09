"""FD-27 on the barn-wide care lists (lead, 3 Nov 2026): a custodian the horse's owner removed sees and acknowledges
nothing for that horse, on the missed-care and stall-rest lists and on acknowledge, as the per-horse care reads
already refuse them. Others in the barn are unaffected. Real app and MongoDB (editor path: test_care_editor_recovery;
day plan: test_ai_day_plan)."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_fd27"
USERS = {"mgr_removed": "barn_manager", "mgr_other": "barn_manager", "bo_removed": "barn_owner",
         "trainer_removed": "trainer"}
REMOVED = ["mgr_removed", "bo_removed", "trainer_removed"]


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Fence Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_many([
        {"id": "h_fenced", "barn_id": BARN, "name": "Fenced", "status": "stall_rest", "removed_custodian_user_ids": REMOVED},
        {"id": "h_open", "barn_id": BARN, "name": "Open", "status": "stall_rest"}])
    for hid in ("h_fenced", "h_open"):
        db.care_misses.insert_one({"id": f"miss_{hid}", "barn_id": BARN, "task_id": f"t_{hid}", "horse_ids": [hid],
                                   "category": "feed", "missed_at": "2026-11-03T06:00:00+00:00", "acknowledged_at": None})
        db.stall_rest_orders.insert_one({"id": f"sro_{hid}", "barn_id": BARN, "horse_id": hid, "horse_name": hid,
                                         "reason": "Rest", "started_at": "2026-11-01T00:00:00+00:00", "ended_at": None,
                                         "restrictions": {"turnout": "none"}})
    # A miss naming no horse names no fenced horse: everyone sees it.
    db.care_misses.insert_one({"id": "miss_none", "barn_id": BARN, "task_id": "t_none", "horse_ids": [],
                               "category": "yard", "missed_at": "2026-11-03T04:00:00+00:00", "acknowledged_at": None})
    # A miss naming both horses names the fenced one: it is left out too (only others can acknowledge it).
    db.care_misses.insert_one({"id": "miss_both", "barn_id": BARN, "task_id": "t_both", "horse_ids": ["h_open", "h_fenced"],
                               "category": "feed", "missed_at": "2026-11-03T05:00:00+00:00", "acknowledged_at": None})
    return db


@pytest.mark.parametrize("user", REMOVED)
def test_a_removed_custodian_sees_nothing_for_that_horse_on_the_care_lists(client, db, user):
    misses = client.get("/api/care/missed", headers=h(user))
    assert misses.status_code == 200, misses.text
    assert [m["id"] for m in misses.json()["misses"]] == ["miss_h_open", "miss_none"]
    db.care_misses.update_one({"id": "miss_h_fenced"}, {"$set": {"acknowledged_at": "2026-11-03T07:00:00+00:00"}})
    with_done = client.get("/api/care/missed", headers=h(user), params={"include_acknowledged": "true"})
    assert sorted(m["id"] for m in with_done.json()["misses"]) == ["miss_h_open", "miss_none"]
    orders = client.get("/api/care/stall-rest", headers=h(user))
    assert orders.status_code == 200, orders.text
    assert [o["id"] for o in orders.json()["orders"]] == ["sro_h_open"]


def test_a_removed_custodian_acknowledges_nothing_for_that_horse(client, db):
    body = {"reason": "Short-staffed", "action_taken": "Fed late"}
    for miss in ("miss_h_fenced", "miss_both"):
        assert client.post(f"/api/care/missed/{miss}/acknowledge", headers=h("mgr_removed"), json=body).status_code == 404
        assert db.care_misses.find_one({"id": miss})["acknowledged_at"] is None
    assert client.post("/api/care/missed/miss_h_open/acknowledge", headers=h("mgr_removed"), json=body).status_code == 200


def test_everyone_else_in_the_barn_sees_and_acknowledges_as_before(client, db):
    ids = [m["id"] for m in client.get("/api/care/missed", headers=h("mgr_other")).json()["misses"]]
    assert sorted(ids) == ["miss_both", "miss_h_fenced", "miss_h_open", "miss_none"]
    orders = client.get("/api/care/stall-rest", headers=h("mgr_other")).json()["orders"]
    assert sorted(o["id"] for o in orders) == ["sro_h_fenced", "sro_h_open"]
    done = client.post("/api/care/missed/miss_h_fenced/acknowledge", headers=h("mgr_other"),
                       json={"reason": "Short-staffed", "action_taken": "Fed late"})
    assert done.status_code == 200, done.text


def test_the_missed_care_notice_never_tells_a_removed_custodian_about_that_horse(client, db):
    old = "2026-01-01T06:00:00+00:00"
    for tid, horse, title in (("t_n_fenced", "h_fenced", "Fenced hay"), ("t_n_open", "h_open", "Open hay")):
        db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "title": title, "category": "feed",
                             "status": "scheduled", "scheduled_at": old, "window_start": old, "window_end": old,
                             "missed_at": None, "linked_horse_ids": [horse]})
    assert client.post("/api/care/missed/sweep", headers=h("mgr_other")).json()["stamped"] == 2
    def told(uid):
        return [n for n in db.notifications.find({"user_id": uid, "event_type": "care.missed"}, {"_id": 0})]
    removed, other = told("mgr_removed"), told("mgr_other")
    assert len(removed) == 1 and "Open hay" in removed[0]["summary"] and "Fenced" not in str(removed[0])
    assert "h_fenced" not in str(removed[0]) and removed[0]["title"] == "1 care task missed"
    assert len(other) == 1 and "Fenced hay" in other[0]["summary"] and "Open hay" in other[0]["summary"]
    assert other[0]["title"] == "2 care tasks missed"
    # Only the fenced horse's care missed next: the removed manager is not told at all.
    db.tasks.insert_one({"id": "t_n_fenced2", "tenant_id": "default", "barn_id": BARN, "title": "Fenced water",
                         "category": "feed", "status": "scheduled", "scheduled_at": old, "window_start": old,
                         "window_end": old, "missed_at": None, "linked_horse_ids": ["h_fenced"]})
    assert client.post("/api/care/missed/sweep", headers=h("mgr_other")).json()["stamped"] == 1
    assert len(told("mgr_removed")) == 1 and len(told("mgr_other")) == 2
