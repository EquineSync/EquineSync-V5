"""G1 A14 (V5F-068): an owner's arena request is a structured service request
that the barn approves into an arena booking; the schedule is private for
every role until the barn publishes. In-process."""
from __future__ import annotations

from core.auth import create_token

BARN = "barn_a14"


def _headers(user_id: str, role: str):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "A14 Barn", "status": "active"})
    for uid, role, name in (("a14_admin", "admin", "Ada Admin"), ("a14_owner", "horse_owner", "Olive Owner"), ("a14_other", "horse_owner", "Oscar Other")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "horse_a14", "barn_id": BARN, "name": "Comet", "status": "active", "owner_user_id": "a14_owner"})


ARENA = {"horse_id": "horse_a14", "type": "arena_use", "details": "Flatwork before the show", "arena_name": "Indoor",
         "requested_date": "2026-10-04", "requested_time": "09:00", "rental_duration": "1_hour"}


def test_owner_arena_request_is_approved_into_a_booking(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin, owner, other = _headers("a14_admin", "admin"), _headers("a14_owner", "horse_owner"), _headers("a14_other", "horse_owner")

    # another owner in the barn cannot request on this horse, and learns nothing
    assert client.post("/api/service-requests", headers=other, json=ARENA).status_code == 404
    # the structure is validated for owners the same as for staff
    assert client.post("/api/service-requests", headers=owner, json={**ARENA, "requested_time": None}).status_code == 422

    created = client.post("/api/service-requests", headers=owner, json=ARENA)
    assert created.status_code == 200, created.text
    sr = created.json()
    assert sr["status"] == "pending" and sr["type"] == "arena_use" and sr["requester_name"] == "Olive Owner" and sr["horse_name"] == "Comet"

    # the owner sees it in their own list; the barn sees it pending (the bell reads this list)
    assert [r["id"] for r in client.get("/api/service-requests", headers=owner).json()] == [sr["id"]]
    assert [r["id"] for r in client.get("/api/service-requests", headers=other).json()] == []
    pending = [r for r in client.get("/api/service-requests", headers=admin).json() if r["status"] == "pending"]
    assert [r["id"] for r in pending] == [sr["id"]]

    # before the barn publishes, the schedule is private for everyone: no "Live" for the admin, 403 for the owner
    board = client.get("/api/arena-schedule-share", headers=admin)
    assert board.status_code == 200 and board.json()["share"]["enabled"] is False and board.json()["share_state"]["state"] == "private"
    assert client.get("/api/arena-schedule-share", headers=owner).status_code == 403

    # approval books the arena from the request's own fields
    approved = client.post(f"/api/service-requests/{sr['id']}/approve", headers=admin)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    blocks = list(db.arena_schedule_blocks.find({"barn_id": BARN}))
    assert len(blocks) == 1
    data = blocks[0]["data"]
    assert data["source_request_id"] == sr["id"] and data["status"] == "reserved" and data["visibility"] == "shared_with_owners"
    assert (data["arena_name"], data["date"], data["start_time"], data["end_time"], data["horse_name"]) == ("Indoor", "2026-10-04", "09:00", "10:00", "Comet")

    # once published, owners see availability without private request associations
    assert client.post("/api/arena-schedule-share", headers=admin, json={"enabled": True, "title": "Arena Schedule", "note": ""}).status_code == 200
    shared = client.get("/api/arena-schedule-share", headers=owner)
    assert shared.status_code == 200 and shared.json()["share"]["enabled"] is True
    expected_availability = [{
        "id": blocks[0]["id"], "arena_name": "Indoor", "date": "2026-10-04",
        "start_time": "09:00", "end_time": "10:00", "title": "Reserved", "status": "reserved",
    }]
    assert shared.json()["blocks"] == expected_availability
    other_shared = client.get("/api/arena-schedule-share", headers=other)
    assert other_shared.status_code == 200
    assert other_shared.json()["blocks"] == expected_availability

    # staff retain the request linkage and horse identity needed to manage the booking
    staff_shared = client.get("/api/arena-schedule-share", headers=admin)
    assert staff_shared.status_code == 200 and staff_shared.json()["share"]["enabled"] is True
    assert [b["source_request_id"] for b in staff_shared.json()["blocks"]] == [sr["id"]]
    assert [b["horse_name"] for b in staff_shared.json()["blocks"]] == ["Comet"]
