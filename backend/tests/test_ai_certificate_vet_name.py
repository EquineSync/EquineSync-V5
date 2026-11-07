"""The founder's vet-name question (6 Nov) gets a saved answer: typed, kept beside the draft, and never sent to a model."""
from __future__ import annotations

import json
import pathlib

import pytest
from fastapi.testclient import TestClient

from routes.ai_assistant import _output_version
from test_ai_draft_pipeline import FakeDb, app_for

BACKEND = pathlib.Path(__file__).resolve().parents[1]
NAME = "Dr. Ines Calder, DVM"
USER = {"id": "u_1", "role": "horse_owner", "barn_id": "barn_1", "email": "owner@example.test"}


def _job(db, **over):
    certificate = over.pop("certificate", {"type": "coggins", "veterinarian_name": None, "veterinarian_name_clear": False})
    job = {"id": "job_1", "barn_id": "barn_1", "user_id": "u_1", "source_type": "care_evidence", "status": "draft_ready",
           "review_status": "pending_review", "source_id": None, "created_at": "2026-11-07T00:00:00+00:00",
           "draft_result": {"draft_only": True, "care_evidence": {"observations": [], "certificate": certificate}}, **over}
    db["ai_draft_jobs"].rows.append(job)
    return job


def _post(client, job, **over):
    body = {"expected_output_version": _output_version(job), "veterinarian_name": NAME, **over}
    return client.post(f"/api/ai/draft-jobs/{job['id']}/certificate-vet-name", json=body)


def test_the_answer_is_saved_beside_the_draft_and_marked_typed():
    db, audits = FakeDb(), []
    job = _job(db)
    before = _output_version(job)
    with TestClient(app_for(db, USER, audit_sink=audits)) as client:
        saved = _post(client, job, veterinarian_name=f"  Dr. Ines\n{' '}Calder, DVM ")
        assert saved.status_code == 200, saved.text
        assert saved.json()["job"]["certificate_answer"]["veterinarian_name"] == NAME
        assert saved.json()["job"]["certificate_answer"]["entry"] == "typed"
        assert client.get("/api/ai/draft-jobs/job_1").json()["job"]["certificate_answer"]["veterinarian_name"] == NAME
    row = db["ai_draft_jobs"].rows[0]
    assert NAME not in str(row["draft_result"])
    assert _output_version(row) == before, "the answer must not make the reviewed draft stale"
    assert audits[-1]["action"] == "ai.draft_job.certificate_vet_name"
    assert NAME not in str(audits[-1]["metadata"]) and audits[-1]["metadata"]["veterinarian_name_present"] is True


def test_typing_it_again_replaces_it():
    db = FakeDb()
    job = _job(db)
    with TestClient(app_for(db, USER)) as client:
        assert _post(client, job).status_code == 200
        assert _post(client, job, veterinarian_name="Dr. M. Pell").json()["job"]["certificate_answer"]["veterinarian_name"] == "Dr. M. Pell"


@pytest.mark.parametrize("name", ["", "   ", "\n\t", "Dr\x00Pell", "Dr\ud800Pell", "x" * 161])
def test_nothing_but_a_written_name_is_kept(name):
    db = FakeDb()
    job = _job(db)
    with TestClient(app_for(db, USER)) as client:
        response = client.post("/api/ai/draft-jobs/job_1/certificate-vet-name",
                               content=('{"expected_output_version":"%s","veterinarian_name":%s}'
                                        % (_output_version(job), json.dumps(name))).encode(),
                               headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert "certificate_answer" not in db["ai_draft_jobs"].rows[0]


@pytest.mark.parametrize("certificate", [{"type": "coggins", "veterinarian_name": "Dr. Read", "veterinarian_name_clear": True}, None])
def test_a_draft_that_did_not_ask_takes_no_answer(certificate):
    db = FakeDb()
    job = _job(db, certificate=certificate)
    with TestClient(app_for(db, USER)) as client:
        assert _post(client, job).status_code == 409
    assert "certificate_answer" not in db["ai_draft_jobs"].rows[0]


@pytest.mark.parametrize("over,status", [({"user_id": "someone_else"}, 404), ({"barn_id": "barn_2"}, 404),
                                         ({"source_type": "invoice"}, 404), ({"review_status": "rejected"}, 409)])
def test_only_the_person_with_the_open_draft_can_answer(over, status):
    db = FakeDb()
    job = _job(db, **over)
    with TestClient(app_for(db, USER)) as client:
        assert _post(client, job).status_code == status
    assert "certificate_answer" not in db["ai_draft_jobs"].rows[0]


def test_a_stale_draft_is_refused():
    db = FakeDb()
    job = _job(db)
    with TestClient(app_for(db, USER)) as client:
        assert _post(client, job, expected_output_version="a" * 64).status_code == 409


def test_a_rider_cannot_answer():
    db = FakeDb()
    job = _job(db)
    with TestClient(app_for(db, {**USER, "role": "rider"})) as client:
        assert _post(client, job).status_code == 403


def test_no_model_bound_code_can_read_the_answer():
    """The answer is read in one place, the route that shows it to its author. A lane reaching for it fails here."""
    readers = sorted(str(path.relative_to(BACKEND)) for folder in ("core", "services", "routes")
                     for path in (BACKEND / folder).rglob("*.py") if "certificate_answer" in path.read_text(encoding="utf-8"))
    assert readers == ["routes/ai_assistant.py"]


def test_a_document_says_its_issuer_was_typed_only_when_there_is_one():
    from core.horse_documents import SAFE_FIELDS, issuer_fields
    assert issuer_fields("  " + NAME + " ") == {"issuer": NAME, "issuer_entry": "typed"}
    assert issuer_fields("   ") == {"issuer": None, "issuer_entry": None}
    assert issuer_fields(None) == {"issuer": None, "issuer_entry": None}
    assert "issuer_entry" in SAFE_FIELDS


def test_both_ways_of_adding_a_document_use_the_one_rule():
    for module in ("core/horse_documents.py", "core/document_editor_commands.py"):
        assert "issuer_fields(" in (BACKEND / module).read_text(encoding="utf-8"), module
