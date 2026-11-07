"""P1 scheduling conflict guards for task and medication-log scheduling."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from core.auth import create_token


def _iso_at(hour: int, minute: int = 0) -> str:
    return (
        datetime(2026, 4, 2, hour, minute, tzinfo=timezone.utc)
        .isoformat()
    )


def _headers(db, *, barn_id: str = "primary", role: str = "admin") -> dict[str, str]:
    user_id = f"sched_guard_{barn_id}_{uuid.uuid4().hex}"
    db.users.insert_one(
        {
            "id": user_id,
            "email": f"{user_id}@example.test",
            "full_name": f"Scheduling Guard {barn_id}",
            "role": role,
            "barn_id": barn_id,
            "email_verified": True,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    return {"Authorization": f"Bearer {create_token(user_id, role, barn_id)}"}


def _task_payload(*, scheduled_at: str, title: str = "AM Feed") -> dict:
    return {
        "category": "feed",
        "title": title,
        "scheduled_at": scheduled_at,
        "window_minutes_before": 15,
        "window_minutes_after": 45,
    }


def _seed_horse_and_medication(client, headers: dict[str, str]) -> tuple[str, str]:
    horse = client.post(
        "/api/horses",
        headers=headers,
        # FD-2026-10-02-43 item 1: management names the owner; here, themselves.
        json={"name": "Scheduling Guard Horse", "breed": "TB", "age": 8,
              "owner_id": client.get("/api/auth/me", headers=headers).json()["id"]},
    )
    assert horse.status_code == 200, horse.text
    med = client.post(
        "/api/medications",
        headers=headers,
        json={
            "horse_id": horse.json()["id"],
            "name": "Bute",
            "dosage": "1g",
            "frequency": "daily",
        },
    )
    assert med.status_code == 200, med.text
    return horse.json()["id"], med.json()["id"]


def test_task_create_rejects_same_barn_overlap_and_accepts_explicit_override(
    client, isolated_app_database
):
    headers = _headers(isolated_app_database)
    first = client.post(
        "/api/tasks",
        headers=headers,
        json=_task_payload(scheduled_at=_iso_at(8), title="First task"),
    )
    assert first.status_code == 200, first.text

    conflict = client.post(
        "/api/tasks",
        headers=headers,
        json=_task_payload(scheduled_at=_iso_at(8, 30), title="Overlap task"),
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "schedule_conflict_review_required"
    assert conflict.json()["detail"]["overlaps"][0]["id"] == first.json()["task"]["id"]

    override = client.post(
        "/api/tasks",
        headers=headers,
        json={
            **_task_payload(scheduled_at=_iso_at(8, 30), title="Accepted overlap"),
            "allow_schedule_conflict": True,
            # G1 WS-E (ES-FEAT-TASKS-013): an override is recorded with its reason.
            "conflict_override_reason": "Same groom covers both; the second waits ten minutes",
        },
    )
    assert override.status_code == 200, override.text
    task = override.json()["task"]
    assert task["schedule_conflict_override_reason"].startswith("Same groom")
    assert task["schedule_conflict_state"] == "override_accepted"
    assert task["schedule_conflict_details"]["overlaps"][0]["id"] == first.json()["task"]["id"]


def test_task_patch_rejects_overlap_without_leaking_other_barn_tasks(
    client, isolated_app_database
):
    primary_headers = _headers(isolated_app_database, barn_id="primary")
    other_headers = _headers(isolated_app_database, barn_id="schedule_other_barn")

    primary_anchor = client.post(
        "/api/tasks",
        headers=primary_headers,
        json=_task_payload(scheduled_at=_iso_at(9), title="Primary anchor"),
    )
    assert primary_anchor.status_code == 200, primary_anchor.text

    other_same_time = client.post(
        "/api/tasks",
        headers=other_headers,
        json=_task_payload(scheduled_at=_iso_at(9), title="Other barn same slot"),
    )
    assert other_same_time.status_code == 200, other_same_time.text

    movable = client.post(
        "/api/tasks",
        headers=primary_headers,
        json=_task_payload(scheduled_at=_iso_at(14), title="Move me"),
    )
    assert movable.status_code == 200, movable.text
    movable_id = movable.json()["task"]["id"]

    blocked = client.patch(
        f"/api/tasks/{movable_id}",
        headers=primary_headers,
        json={"scheduled_at": _iso_at(9, 15)},
    )
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["overlaps"][0]["id"] == primary_anchor.json()["task"]["id"]
    assert other_same_time.json()["task"]["id"] not in {
        row["id"] for row in blocked.json()["detail"]["overlaps"]
    }

    accepted = client.patch(
        f"/api/tasks/{movable_id}",
        headers=primary_headers,
        json={"scheduled_at": _iso_at(9, 15), "allow_schedule_conflict": True},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["task"]["schedule_conflict_state"] == "override_accepted"


def test_medication_log_create_conflict_preserves_idempotent_retry(
    client, isolated_app_database
):
    headers = _headers(isolated_app_database)
    _, med_id = _seed_horse_and_medication(client, headers)
    client_log_id = f"clid_{uuid.uuid4().hex}"
    payload = {
        "medication_id": med_id,
        "scheduled_time": _iso_at(10),
        "status": "scheduled",
        "client_log_id": client_log_id,
    }
    first = client.post("/api/medication-logs", headers=headers, json=payload)
    assert first.status_code == 200, first.text

    retry = client.post(
        "/api/medication-logs",
        headers=headers,
        json={**payload, "status": "given"},
    )
    assert retry.status_code == 200
    assert retry.json()["id"] == first.json()["id"]
    assert retry.json()["status"] == "scheduled"

    conflict = client.post(
        "/api/medication-logs",
        headers=headers,
        json={**payload, "client_log_id": f"clid_{uuid.uuid4().hex}"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["reason"] == "medication_schedule_overlap"

    override = client.post(
        "/api/medication-logs",
        headers=headers,
        json={
            **payload,
            "client_log_id": f"clid_{uuid.uuid4().hex}",
            "allow_schedule_conflict": True,
        },
    )
    assert override.status_code == 200, override.text
    assert override.json()["schedule_conflict_state"] == "override_accepted"


def test_medication_log_patch_rejects_overlap_and_accepts_explicit_override(
    client, isolated_app_database
):
    headers = _headers(isolated_app_database)
    _, med_id = _seed_horse_and_medication(client, headers)
    first = client.post(
        "/api/medication-logs",
        headers=headers,
        json={"medication_id": med_id, "scheduled_time": _iso_at(11), "status": "scheduled"},
    )
    assert first.status_code == 200, first.text
    second = client.post(
        "/api/medication-logs",
        headers=headers,
        json={"medication_id": med_id, "scheduled_time": _iso_at(12), "status": "scheduled"},
    )
    assert second.status_code == 200, second.text

    blocked = client.patch(
        f"/api/medication-logs/{second.json()['id']}",
        headers=headers,
        json={"scheduled_time": _iso_at(11), "reason": "moved to the morning round"},
    )
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["overlaps"][0]["id"] == first.json()["id"]

    accepted = client.patch(
        f"/api/medication-logs/{second.json()['id']}",
        headers=headers,
        json={"scheduled_time": _iso_at(11), "allow_schedule_conflict": True, "reason": "moved to the morning round"},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["schedule_conflict_state"] == "override_accepted"
