"""Gate C1 - CI-runnable cross-barn isolation proof.

This complements the broader Phase 4E live integration suite with an in-process
FastAPI/TestClient proof that GitHub's `-m "not live"` backend gate can run
without a separately deployed API.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone, timedelta

from core.auth import create_token

TENANT = "default"


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today_at(hour: int) -> str:
    return (
        datetime.now(timezone.utc)
        .replace(hour=hour, minute=0, second=0, microsecond=0)
        .isoformat()
    )


def _headers(db, *, barn_id: str, role: str = "admin") -> dict[str, str]:
    user_id = f"gate_c1_{barn_id}_{uuid.uuid4().hex}"
    db.users.insert_one(
        {
            "id": user_id,
            "email": f"{user_id}@example.test",
            "full_name": f"Gate C1 {barn_id}",
            "role": role,
            "barn_id": barn_id,
            "email_verified": True,
            "created_at": _iso(),
        }
    )
    return {"Authorization": f"Bearer {create_token(user_id, role, barn_id)}"}


def _pair_headers(db) -> tuple[dict[str, str], dict[str, str]]:
    return _headers(db, barn_id="primary"), _headers(db, barn_id="gate_c1_barn_b")


def _ids(payload) -> set[str]:
    if isinstance(payload, dict) and "items" in payload:
        rows = payload["items"]
    else:
        rows = payload
    return {row["id"] for row in rows}


def _insert_pair(db, collection: str, *, a: dict, b: dict) -> tuple[str, str]:
    suffix = uuid.uuid4().hex
    a_id = f"gate_c1_a_{collection}_{suffix}"
    b_id = f"gate_c1_b_{collection}_{suffix}"
    db[collection].insert_many(
        [
            {"id": a_id, "barn_id": "primary", "created_at": _iso(), **a},
            {"id": b_id, "barn_id": "gate_c1_barn_b", "created_at": _iso(), **b},
        ]
    )
    return a_id, b_id


def test_gate_c1_horse_read_and_write_fences_run_in_ci(client, app_database):
    a_headers, b_headers = _pair_headers(app_database)
    a_horse, b_horse = _insert_pair(
        app_database,
        "horses",
        a={"name": "Gate C1 A Horse", "status": "active", "wellness_score": 80},
        b={"name": "Gate C1 B Horse", "status": "active", "wellness_score": 90},
    )

    a_list = _ids(client.get("/api/horses", headers=a_headers).json())
    b_list = _ids(client.get("/api/horses", headers=b_headers).json())
    assert a_horse in a_list and b_horse not in a_list
    assert b_horse in b_list and a_horse not in b_list

    for actor_headers, victim_id in ((a_headers, b_horse), (b_headers, a_horse)):
        assert (
            client.get(f"/api/horses/{victim_id}", headers=actor_headers).status_code
            == 404
        )
        before = app_database.horses.find_one({"id": victim_id}, {"_id": 0})
        patched = client.patch(
            f"/api/horses/{victim_id}",
            headers=actor_headers,
            json={"name": "Gate C1 Hijack"},
        )
        assert patched.status_code == 404
        assert app_database.horses.find_one({"id": victim_id}, {"_id": 0}) == before

    own_patch = client.patch(
        f"/api/horses/{a_horse}",
        headers=a_headers,
        json={"barn_id": "gate_c1_barn_b", "name": "Gate C1 Updated"},
    )
    assert own_patch.status_code == 200
    assert own_patch.json()["barn_id"] == "primary"
    assert app_database.horses.find_one({"id": a_horse})["barn_id"] == "primary"


def test_gate_c1_domain_lists_are_barn_scoped_in_ci(client, app_database):
    a_headers, b_headers = _pair_headers(app_database)
    today = datetime.now(timezone.utc).date().isoformat()
    cases = [
        ("/api/owners", "owners", {"full_name": "A Owner"}, {"full_name": "B Owner"}),
        ("/api/riders", "riders", {"full_name": "A Rider"}, {"full_name": "B Rider"}),
        (
            "/api/medications",
            "medications",
            {
                "horse_id": "a_horse",
                "name": "A Med",
                "dosage": "1g",
                "frequency": "daily",
            },
            {
                "horse_id": "b_horse",
                "name": "B Med",
                "dosage": "1g",
                "frequency": "daily",
            },
        ),
        (
            "/api/vet-records",
            "vet_records",
            {"horse_id": "a_horse", "type": "exam", "title": "A Vet", "date": today},
            {"horse_id": "b_horse", "type": "exam", "title": "B Vet", "date": today},
        ),
        (
            "/api/injuries",
            "injuries",
            {"horse_id": "a_horse", "title": "A Injury", "status": "active"},
            {"horse_id": "b_horse", "title": "B Injury", "status": "active"},
        ),
        (
            "/api/wellness",
            "wellness",
            {"horse_id": "a_horse", "appetite": 5},
            {"horse_id": "b_horse", "appetite": 5},
        ),
        (
            "/api/lessons",
            "lessons",
            {"rider_id": "a_rider", "start_time": _today_at(10)},
            {"rider_id": "b_rider", "start_time": _today_at(10)},
        ),
        (
            "/api/training",
            "training",
            {"horse_id": "a_horse", "date": today},
            {"horse_id": "b_horse", "date": today},
        ),
        (
            "/api/messages",
            "messages",
            {"subject": "A", "body": "A"},
            {"subject": "B", "body": "B"},
        ),
        (
            "/api/service-requests",
            "service_requests",
            {"horse_id": "a_horse", "type": "vet", "status": "pending"},
            {"horse_id": "b_horse", "type": "vet", "status": "pending"},
        ),
        (
            "/api/incidents",
            "incidents",
            {
                "horse_id": "a_horse",
                "type": "fall",
                "title": "A",
                "status": "open",
                "occurred_at": _iso(),
            },
            {
                "horse_id": "b_horse",
                "type": "fall",
                "title": "B",
                "status": "open",
                "occurred_at": _iso(),
            },
        ),
        (
            "/api/invoices",
            "invoices",
            {
                "owner_id": "a_owner",
                "status": "open",
                "items": [],
                "total": 100.0,
                "due_date": today,
            },
            {
                "owner_id": "b_owner",
                "status": "open",
                "items": [],
                "total": 200.0,
                "due_date": today,
            },
        ),
        (
            "/api/invites",
            "invites",
            {
                "email": "gate_c1_a@example.test",
                "role": "groom",
                "status": "pending",
                "token_hash": "a",
            },
            {
                "email": "gate_c1_b@example.test",
                "role": "groom",
                "status": "pending",
                "token_hash": "b",
            },
        ),
    ]

    for endpoint, collection, a_doc, b_doc in cases:
        a_id, b_id = _insert_pair(app_database, collection, a=a_doc, b=b_doc)
        a_ids = _ids(client.get(endpoint, headers=a_headers).json())
        b_ids = _ids(client.get(endpoint, headers=b_headers).json())
        assert a_id in a_ids and b_id not in a_ids, f"A-side leak on {endpoint}"
        assert b_id in b_ids and a_id not in b_ids, f"B-side leak on {endpoint}"


def test_gate_c1_dashboard_and_task_engine_are_barn_scoped_in_ci(client, app_database):
    a_headers, b_headers = _pair_headers(app_database)
    a_horse, b_horse = _insert_pair(
        app_database,
        "horses",
        a={"name": "A Horse", "status": "stall_rest", "wellness_score": 80},
        b={"name": "B Horse", "status": "stall_rest", "wellness_score": 90},
    )
    a_lesson, b_lesson = _insert_pair(
        app_database,
        "lessons",
        a={"rider_id": "a_rider", "start_time": _today_at(11)},
        b={"rider_id": "b_rider", "start_time": _today_at(11)},
    )
    a_incident, b_incident = _insert_pair(
        app_database,
        "incidents",
        a={
            "horse_id": a_horse,
            "type": "fall",
            "title": "A",
            "status": "open",
            "occurred_at": _iso(),
        },
        b={
            "horse_id": b_horse,
            "type": "fall",
            "title": "B",
            "status": "open",
            "occurred_at": _iso(),
        },
    )
    a_task, b_task = _insert_pair(
        app_database,
        "tasks",
        a={
            "tenant_id": TENANT,
            "category": "feed",
            "title": "A Task",
            "status": "scheduled",
            "scheduled_at": _today_at(8),
            "window_end": _today_at(12),
            "linked_horse_ids": [a_horse],
        },
        b={
            "tenant_id": TENANT,
            "category": "feed",
            "title": "B Task",
            "status": "scheduled",
            "scheduled_at": _today_at(8),
            "window_end": _today_at(12),
            "linked_horse_ids": [b_horse],
        },
    )

    assert (
        client.get("/api/dashboard/summary", headers=a_headers).json()["total_horses"]
        == 1
    )
    assert (
        client.get("/api/dashboard/summary", headers=b_headers).json()["total_horses"]
        == 1
    )

    a_board = client.get("/api/dashboard/barn-board", headers=a_headers).json()
    b_board = client.get("/api/dashboard/barn-board", headers=b_headers).json()
    assert {row["id"] for row in a_board["lessons"]} == {a_lesson}
    assert {row["id"] for row in b_board["lessons"]} == {b_lesson}
    assert {row["id"] for row in a_board["stall_rest"]} == {a_horse}
    assert {row["id"] for row in b_board["stall_rest"]} == {b_horse}
    assert b_incident not in {row["id"] for row in a_board["urgent"]}
    assert a_incident not in {row["id"] for row in b_board["urgent"]}

    a_tasks = _ids(
        client.get("/api/tasks?category=feed&limit=100", headers=a_headers).json()
    )
    b_tasks = _ids(
        client.get("/api/tasks?category=feed&limit=100", headers=b_headers).json()
    )
    assert a_task in a_tasks and b_task not in a_tasks
    assert b_task in b_tasks and a_task not in b_tasks


def test_gate_c1_cross_barn_mutations_404_without_side_effects_in_ci(
    client, app_database
):
    a_headers, b_headers = _pair_headers(app_database)
    a_invoice, b_invoice = _insert_pair(
        app_database,
        "invoices",
        a={
            "owner_id": "a_owner",
            "status": "open",
            "items": [],
            "total": 100.0,
            "due_date": "2026-03-01",
        },
        b={
            "owner_id": "b_owner",
            "status": "open",
            "items": [],
            "total": 200.0,
            "due_date": "2026-03-01",
        },
    )
    a_invite, b_invite = _insert_pair(
        app_database,
        "invites",
        a={
            "email": "gate_c1_revoke_a@example.test",
            "role": "groom",
            "status": "pending",
            "token_hash": "a",
            "sends": [],
        },
        b={
            "email": "gate_c1_revoke_b@example.test",
            "role": "groom",
            "status": "pending",
            "token_hash": "b",
            "sends": [],
        },
    )
    a_task, b_task = _insert_pair(
        app_database,
        "tasks",
        a={
            "tenant_id": TENANT,
            "category": "custom",
            "title": "A Task",
            "status": "scheduled",
            "scheduled_at": _today_at(9),
            "window_end": _today_at(12),
            "linked_horse_ids": [],
        },
        b={
            "tenant_id": TENANT,
            "category": "custom",
            "title": "B Task",
            "status": "scheduled",
            "scheduled_at": _today_at(9),
            "window_end": _today_at(12),
            "linked_horse_ids": [],
        },
    )

    for actor_headers, victim_invoice in (
        (a_headers, b_invoice),
        (b_headers, a_invoice),
    ):
        before = app_database.invoices.find_one({"id": victim_invoice}, {"_id": 0})
        assert (
            client.post(
                f"/api/invoices/{victim_invoice}/pay", headers=actor_headers
            ).status_code
            == 404
        )
        assert (
            app_database.invoices.find_one({"id": victim_invoice}, {"_id": 0}) == before
        )

    for actor_headers, victim_invite in ((a_headers, b_invite), (b_headers, a_invite)):
        before = app_database.invites.find_one({"id": victim_invite}, {"_id": 0})
        assert (
            client.post(
                f"/api/invites/{victim_invite}/revoke", headers=actor_headers
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/invites/{victim_invite}/resend", headers=actor_headers
            ).status_code
            == 404
        )
        assert (
            app_database.invites.find_one({"id": victim_invite}, {"_id": 0}) == before
        )

    for actor_headers, victim_task in ((a_headers, b_task), (b_headers, a_task)):
        before = app_database.tasks.find_one({"id": victim_task}, {"_id": 0})
        assert (
            client.patch(
                f"/api/tasks/{victim_task}",
                headers=actor_headers,
                json={"title": "Hijack"},
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/tasks/{victim_task}/complete",
                headers=actor_headers,
                json={"client_completion_id": uuid.uuid4().hex, "outcome": "done"},
            ).status_code
            == 404
        )
        assert app_database.tasks.find_one({"id": victim_task}, {"_id": 0}) == before
        assert (
            app_database.task_completions.count_documents({"task_id": victim_task}) == 0
        )
        assert app_database.task_events.count_documents({"task_id": victim_task}) == 0


def test_gate_c1_test_inventory_stays_ci_selected():
    allowlist = "backend/tests/live_test_allowlist.txt"
    selectors = open(allowlist, encoding="utf-8").read()
    assert (
        "backend/tests/test_gate_c1_cross_barn_isolation_ci_proof.py" not in selectors
    )
