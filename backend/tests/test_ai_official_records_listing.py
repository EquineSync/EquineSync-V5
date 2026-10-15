"""G1 A15 (V5F-143, AI-012, V5F-137): reviewed official records are read back
with their provenance, and a draft job carries its source's provenance."""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_ai_draft_pipeline import FakeDb, app_for  # noqa: E402

MANAGER = {"id": "u_1", "role": "barn_manager", "barn_id": "barn_1", "email": "founder@example.test"}


def _save_ticket(client):
    created = client.post("/api/ai/draft-jobs", json={
        "source_type": "training_note",
        "source_text": "Stall 4 latch is loose; fix before Friday.",
        "requested_output": "draft_records",
    })
    assert created.status_code == 201, created.text
    job = created.json()["job"]
    saved = client.post(f"/api/ai/draft-jobs/{job['id']}/official-save", json={
        "expected_output_version": job["output_version"],
        "idempotency_key": "test-save-intent",
        "lane": "work_task_repair",
        "items": [{"name": "Fix stall 4 latch", "title": "Fix stall 4 latch", "category": "repair", "priority": "critical",
                   "due_date": "2026-10-01", "source_confidence": 0.9, "review_status": "reviewed"}],
        "reviewer_note": "Private reviewer note about Zoe Spoon.",
    })
    assert saved.status_code == 200, saved.text
    return job, saved.json()


def test_reviewed_work_tickets_are_listed_with_provenance_and_no_private_note():
    db = FakeDb()
    with TestClient(app_for(db, MANAGER)) as client:
        job, saved = _save_ticket(client)
        listed = client.get("/api/ai/draft-jobs/official-records?lane=work_task_repair")
        assert listed.status_code == 200, listed.text
        body = listed.json()
        assert body["collection"] == "ai_work_repair_tickets"
        assert [r["id"] for r in body["records"]] == [saved["saved_records"][0]["id"]]
        row = body["records"][0]
        assert row["name"] == "Fix stall 4 latch" and row["status"] == "open" and row["priority"] == "critical" and row["due_date"] == "2026-10-01"
        assert row["provenance"]["source_draft_job_id"] == job["id"]
        assert row["provenance"]["source_type"] == "training_note"
        assert row["provenance"]["reviewer_role"] == "barn_manager"
        assert row["provenance"]["ai_assisted"] is True and "source_hash" in row["provenance"]
        assert "Zoe Spoon" not in listed.text and "reviewer_note" not in listed.text
        # the other lane is empty, and an unknown lane is refused
        assert client.get("/api/ai/draft-jobs/official-records?lane=inventory_supply").json()["records"] == []
        assert client.get("/api/ai/draft-jobs/official-records?lane=health").status_code == 422


def test_a_parent_may_not_read_official_records():
    db = FakeDb()
    parent = {**MANAGER, "id": "u_2", "role": "parent"}
    with TestClient(app_for(db, parent)) as client:
        assert client.get("/api/ai/draft-jobs/official-records?lane=work_task_repair").status_code == 403


def test_a_job_carries_its_source_provenance_without_the_text():
    db = FakeDb()
    with TestClient(app_for(db, MANAGER)) as client:
        job, _ = _save_ticket(client)
        listed = client.get("/api/ai/draft-jobs?limit=5")
        assert listed.status_code == 200
        row = next(j for j in listed.json()["jobs"] if j["id"] == job["id"])
        assert row["source"]["source_type"] == "training_note" and row["source"]["sha256"]
        assert "latch is loose" not in listed.text
        one = client.get(f"/api/ai/draft-jobs/{job['id']}")
        assert one.status_code == 200 and one.json()["job"]["source"]["id"] == row["source"]["id"]
