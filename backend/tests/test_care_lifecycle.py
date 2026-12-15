"""G1 WS-E care (ES-FEAT-CARE-007 stall rest, -016 care-plan changes, -017
missed care). In-process against the real app."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core.auth import create_token

BARN = "barn_e2"


def _headers(user_id: str, role: str):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "E2 Barn", "status": "active"})
    for uid, role, name in (("e2_admin", "admin", "Ada Admin"), ("e2_mgr", "barn_manager", "Max Manager"), ("e2_groom", "groom", "Gus Groom"),
                            ("e2_owner", "horse_owner", "Olive Owner"), ("e2_other", "horse_owner", "Oscar Other")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": "e2_owner"})


def _iso(dt):
    return dt.isoformat()


def test_missed_care_is_recorded_once_managers_told_and_acknowledged(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin, groom = _headers("e2_admin", "admin"), _headers("e2_groom", "groom")
    now = datetime.now(timezone.utc)
    # one task whose window closed three hours ago, one still in its window, one done late
    for tid, offset, status in (("t_missed", -4, "scheduled"), ("t_live", 0, "scheduled"), ("t_done", -4, "completed")):
        sched = now + timedelta(hours=offset)
        db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "category": "medication", "title": f"Bute for Comet {tid}",
                             "linked_horse_ids": ["h_comet"], "scheduled_at": _iso(sched), "window_start": _iso(sched - timedelta(minutes=30)),
                             "window_end": _iso(sched + timedelta(minutes=120)), "status": status, "priority": "standard", "created_at": _iso(now), "updated_at": _iso(now)})
    assert client.post("/api/care/missed/sweep", headers=groom).status_code == 403
    first = client.post("/api/care/missed/sweep", headers=admin)
    assert first.status_code == 200 and first.json()["stamped"] == 1
    assert client.post("/api/care/missed/sweep", headers=admin).json()["stamped"] == 0  # once
    assert db.tasks.find_one({"id": "t_missed"})["missed_at"] and db.tasks.find_one({"id": "t_live"}).get("missed_at") is None
    told = list(db.notifications.find({"event_type": "care.missed"}))
    assert sorted(n["user_id"] for n in told) == ["e2_admin", "e2_mgr"] and "1 care task missed" in told[0]["title"]

    listed = client.get("/api/care/missed", headers=groom)
    assert listed.status_code == 200
    miss = listed.json()["misses"][0]
    assert miss["task_id"] == "t_missed" and miss["horse_names"] == ["Comet"] and miss["acknowledged_at"] is None
    assert client.post(f"/api/care/missed/{miss['id']}/acknowledge", headers=groom, json={"reason": "x", "action_taken": "y"}).status_code == 403
    assert client.post(f"/api/care/missed/{miss['id']}/acknowledge", headers=admin, json={"reason": "", "action_taken": "y"}).status_code == 422
    ack = client.post(f"/api/care/missed/{miss['id']}/acknowledge", headers=admin, json={"reason": "Staff short at evening feed", "action_taken": "Given at 21:00, vet told"})
    assert ack.status_code == 200 and ack.json()["acknowledged_by_name"] == "Ada Admin"
    assert client.get("/api/care/missed", headers=admin).json()["misses"] == []
    assert len(client.get("/api/care/missed?include_acknowledged=true", headers=admin).json()["misses"]) == 1
    assert client.post(f"/api/care/missed/{miss['id']}/acknowledge", headers=admin, json={"reason": "a", "action_taken": "b"}).status_code == 409
    assert db.audit_log.count_documents({"action": "care.miss_acknowledged"}) == 1


def test_missed_care_names_only_horses_in_this_barn(client, isolated_app_database):
    """A miss names its horses from this barn's records only (the lead, #1994 comment 7701493343). A horse that moved
    to another barn and was renamed there is never named from that barn: it reads "A horse no longer in this barn",
    said once per miss however many moved. A horse still here keeps its name."""
    db = isolated_app_database
    _seed(db)
    db.barns.insert_one({"id": "barn_elsewhere", "name": "Elsewhere", "status": "active"})
    for hid, name in (("h_willow", "Willow"), ("h_ash", "Ash")):
        db.horses.insert_one({"id": hid, "barn_id": BARN, "name": name, "status": "active", "owner_id": "e2_owner"})
    admin, groom = _headers("e2_admin", "admin"), _headers("e2_groom", "groom")
    now = datetime.now(timezone.utc)
    sched = now - timedelta(hours=4)
    for tid, horses in (("t_mixed", ["h_comet", "h_willow", "h_ash"]), ("t_moved", ["h_willow"])):
        db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "category": "turnout", "title": f"Turnout {tid}",
                             "linked_horse_ids": horses, "scheduled_at": _iso(sched), "window_start": _iso(sched - timedelta(minutes=30)),
                             "window_end": _iso(sched + timedelta(minutes=120)), "status": "scheduled", "priority": "standard",
                             "created_at": _iso(now), "updated_at": _iso(now)})
    assert client.post("/api/care/missed/sweep", headers=admin).json()["stamped"] == 2
    named = client.get("/api/care/missed", headers=groom).json()["misses"]
    assert {m["task_id"]: m["horse_names"] for m in named} == {"t_mixed": ["Comet", "Willow", "Ash"], "t_moved": ["Willow"]}

    for hid, name in (("h_willow", "Storm"), ("h_ash", "Blaze")):   # moved to another barn and renamed there
        db.horses.update_one({"id": hid}, {"$set": {"barn_id": "barn_elsewhere", "name": name}})
    listed = client.get("/api/care/missed", headers=groom)
    assert listed.status_code == 200
    assert {m["task_id"]: m["horse_names"] for m in listed.json()["misses"]} == {
        "t_mixed": ["Comet", "A horse no longer in this barn"], "t_moved": ["A horse no longer in this barn"]}
    assert "Storm" not in listed.text and "Blaze" not in listed.text


def test_missed_care_names_every_horse_still_here_whatever_its_record_holds(client, isolated_app_database):
    """The gaps the lead listed on #1996 (comment 7706543935). An archived horse still in this barn keeps its name (no
    status filter, as the pulse has none). A horse whose row is gone reads as no longer here. An empty entry is kept as
    it was. A second row with a horse's id never crowds another horse out. Acknowledged misses are named the same way."""
    db = isolated_app_database
    _seed(db)
    # Two more rows with Comet's id come before Old Timer whichever order they are read in (as inserted, or by id), so
    # a read capped at the number of ids asked for would stop before Old Timer.
    db.horses.insert_many([{"id": "h_comet", "barn_id": BARN, "name": "Comet (copy)", "status": "active"},
                           {"id": "h_comet", "barn_id": BARN, "name": "Comet (copy 2)", "status": "active"},
                           {"id": "h_old", "barn_id": BARN, "name": "Old Timer", "status": "archived"},
                           {"id": "h_gone", "barn_id": BARN, "name": "Gone Soon", "status": "active"}])
    admin, groom = _headers("e2_admin", "admin"), _headers("e2_groom", "groom")
    now = datetime.now(timezone.utc)
    sched = now - timedelta(hours=4)
    for tid, horses in (("t_all", ["h_comet", "h_old", "h_gone"]), ("t_empty", ["", "h_old"])):
        db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "category": "turnout", "title": f"Turnout {tid}",
                             "linked_horse_ids": horses, "scheduled_at": _iso(sched), "window_start": _iso(sched - timedelta(minutes=30)),
                             "window_end": _iso(sched + timedelta(minutes=120)), "status": "scheduled", "priority": "standard",
                             "created_at": _iso(now), "updated_at": _iso(now)})
    assert client.post("/api/care/missed/sweep", headers=admin).json()["stamped"] == 2
    db.horses.delete_one({"id": "h_gone"})
    listed = {m["task_id"]: m for m in client.get("/api/care/missed", headers=groom).json()["misses"]}
    comet = listed["t_all"]["horse_names"][0]
    assert comet in ("Comet", "Comet (copy)", "Comet (copy 2)")   # any row of h_comet: all are this barn's
    assert listed["t_all"]["horse_names"] == [comet, "Old Timer", "A horse no longer in this barn"]
    assert listed["t_all"]["task_title"] == "Turnout task"   # a horse has left: titled by its category
    assert listed["t_empty"]["horse_names"] == ["", "Old Timer"] and listed["t_empty"]["task_title"] == "Turnout t_empty"
    miss = listed["t_all"]
    assert client.post(f"/api/care/missed/{miss['id']}/acknowledge", headers=admin,
                       json={"reason": "Short staffed", "action_taken": "Done at 9"}).status_code == 200
    every = {m["task_id"]: m for m in client.get("/api/care/missed?include_acknowledged=true", headers=groom).json()["misses"]}
    assert every["t_all"]["horse_names"][1:] == ["Old Timer", "A horse no longer in this barn"]
    assert every["t_all"]["task_title"] == "Turnout task" and "Gone Soon" not in str(every)


def test_stall_rest_order_drives_the_horse_status_and_the_owner_reads_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin, groom, owner, other = _headers("e2_admin", "admin"), _headers("e2_groom", "groom"), _headers("e2_owner", "horse_owner"), _headers("e2_other", "horse_owner")
    assert client.post("/api/horses/h_comet/stall-rest", headers=groom, json={"reason": "x"}).status_code == 403
    assert client.post("/api/horses/h_comet/stall-rest", headers=admin, json={"reason": " "}).status_code == 422
    assert client.post("/api/horses/h_comet/stall-rest", headers=admin, json={"reason": "Suspensory strain", "turnout": "hand_walk"}).status_code == 422
    started = client.post("/api/horses/h_comet/stall-rest", headers=admin, json={"reason": "Suspensory strain", "turnout": "hand_walk", "hand_walk_minutes": 10, "review_date": "2026-10-07", "restrictions_notes": "cold hose twice daily"})
    assert started.status_code == 200, started.text
    assert started.json()["restrictions"] == {"turnout": "hand_walk", "hand_walk_minutes": 10, "notes": "cold hose twice daily"}
    horse = db.horses.find_one({"id": "h_comet"})
    assert horse["status"] == "stall_rest" and horse["stall_rest"]["review_date"] == "2026-10-07"
    assert client.post("/api/horses/h_comet/stall-rest", headers=admin, json={"reason": "again", "turnout": "none"}).status_code == 409

    assert [o["horse_id"] for o in client.get("/api/care/stall-rest", headers=groom).json()["orders"]] == ["h_comet"]
    mine = client.get("/api/horses/h_comet/stall-rest", headers=owner)
    assert mine.status_code == 200 and mine.json()["current"]["reason"] == "Suspensory strain" and mine.json()["status"] == "stall_rest"
    assert client.get("/api/horses/h_comet/stall-rest", headers=other).status_code == 404

    assert client.post("/api/horses/h_comet/stall-rest/end", headers=admin, json={"reason": "", "outcome": "returned_to_work"}).status_code == 422
    ended = client.post("/api/horses/h_comet/stall-rest/end", headers=admin, json={"reason": "Vet cleared on review", "outcome": "returned_to_work"})
    assert ended.status_code == 200 and ended.json()["ended_by_name"] == "Ada Admin"
    horse = db.horses.find_one({"id": "h_comet"})
    assert horse["status"] == "active" and "stall_rest" not in horse
    assert client.post("/api/horses/h_comet/stall-rest/end", headers=admin, json={"reason": "x"}).status_code == 409
    view = client.get("/api/horses/h_comet/stall-rest", headers=owner).json()
    assert view["current"] is None and len(view["history"]) == 1 and view["history"][0]["end_reason"] == "Vet cleared on review"
    assert db.audit_log.count_documents({"action": {"$in": ["stall_rest.started", "stall_rest.ended"]}}) == 2


def _told(client, headers, horse_id, body):
    """FF-11-R005: telling the owner sends the copy, version and readers the owner preview showed."""
    shown = client.post(f"/api/horse-ledger/{horse_id}/care-plan-changes/owner-preview", headers=headers,
                        json={k: v for k, v in body.items() if k != "notify_owner"})
    assert shown.status_code == 200, shown.text
    shown = shown.json()
    return {**body, "notify_owner": True, "owner_copy": shown["body"], "owner_reviewed_version": shown["reviewed_version"],
            "owner_audience_user_ids": shown["audience_user_ids"]}


def test_care_plan_change_keeps_prior_values_tells_the_owner_and_projects_owner_safe_fields(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin, groom, owner, other = _headers("e2_admin", "admin"), _headers("e2_groom", "groom"), _headers("e2_owner", "horse_owner"), _headers("e2_other", "horse_owner")
    db.horse_care_profiles.insert_one({"id": "hcp_1", "horse_id": "h_comet", "barn_id": BARN, "feeding": {"grain_feed_type": "Senior", "amount_value": 1, "amount_unit": "scoop", "staff_only_warnings": "bolts feed"}})
    body = {"sections": {"feeding": {"grain_feed_type": "Senior low-starch", "staff_only_warnings": "bolts feed; use slow bowl"}}, "reason": "Vet advised lower starch after the laminitis scare", "effective_date": "2026-09-24", "notify_owner": True}
    assert client.post("/api/horse-ledger/h_comet/care-plan-changes", headers=groom, json=body).status_code == 403
    assert client.post("/api/horse-ledger/h_comet/care-plan-changes", headers=admin, json={**body, "reason": ""}).status_code == 422
    assert client.post("/api/horse-ledger/h_comet/care-plan-changes", headers=admin, json={**body, "sections": {"feeding": {"not_a_field": 1}}}).status_code == 422
    made = client.post("/api/horse-ledger/h_comet/care-plan-changes", headers=admin, json=_told(client, admin, "h_comet", body))
    assert made.status_code == 200, made.text
    change = made.json()
    assert change["previous"] == {"feeding": {"grain_feed_type": "Senior", "staff_only_warnings": "bolts feed"}} and change["effective_date"] == "2026-09-24"
    profile = db.horse_care_profiles.find_one({"horse_id": "h_comet"})
    assert profile["feeding"]["grain_feed_type"] == "Senior low-starch" and profile["feeding"]["amount_value"] == 1  # untouched keys stay
    update = db.owner_updates.find_one({"id": change["owner_update_id"]})
    assert update["status"] == "published" and "feeding" in update["body"] and "lower starch" in update["body"] and "slow bowl" not in update["body"]
    assert db.horse_ledger_audit.count_documents({"horse_id": "h_comet", "action": "care_plan_changed"}) == 1

    staff = client.get("/api/horse-ledger/h_comet/care-plan-changes", headers=groom).json()
    assert staff["owner_view"] is False and staff["changes"][0]["previous"]["feeding"]["staff_only_warnings"] == "bolts feed"
    mine = client.get("/api/horse-ledger/h_comet/care-plan-changes", headers=owner)
    assert mine.status_code == 200 and mine.json()["owner_view"] is True
    row = mine.json()["changes"][0]
    # Founder, 31 Oct 2026 15:21Z: the owner sees every field a change touched; values wait for the notes release.
    assert row["fields"] == {"feeding": ["grain_feed_type", "staff_only_warnings"]} and "previous" not in row and "sections" not in row and row["reason"].startswith("Vet advised")
    assert "slow bowl" not in mine.text and "bolts feed" not in mine.text
    assert client.get("/api/horse-ledger/h_comet/care-plan-changes", headers=other).status_code == 404
    # a change to a section owners never saw values for is shown too, by field name only
    client.post("/api/horse-ledger/h_comet/care-plan-changes", headers=admin, json={"sections": {"stall_bedding": {"stall_safety_notes": "kicks the wall"}}, "reason": "New stall", "notify_owner": False})
    seen = client.get("/api/horse-ledger/h_comet/care-plan-changes", headers=owner)
    newest = seen.json()["changes"][0]
    assert newest["fields"] == {"stall_bedding": ["stall_safety_notes"]} and "kicks the wall" not in seen.text
    assert newest["reason"] is None and "New stall" not in seen.text  # a reason the owner was never shown stays held
    told = client.post("/api/horse-ledger/h_comet/care-plan-changes", headers=admin, json=_told(client, admin, "h_comet", {"sections": {"stall_bedding": {"stall_safety_notes": "twitch"}}, "reason": "R" * 600, "notify_owner": True}))
    assert told.status_code == 200
    told_row = client.get("/api/horse-ledger/h_comet/care-plan-changes", headers=owner).json()["changes"][0]
    assert told_row["reason"] == "R" * 400  # what the owner update already carried, no more
    assert len(client.get("/api/horse-ledger/h_comet/care-plan-changes", headers=admin).json()["changes"]) == 3
