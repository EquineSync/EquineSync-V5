"""The founder's vet-name question (6 Nov) gets a saved answer: typed, kept beside the draft, and never sent to a model."""
from __future__ import annotations

import asyncio
import json
import pathlib
import re
from datetime import datetime, timedelta, timezone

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
    assert audits[-1]["metadata"] == {"veterinarian_name_present": True, "official_records_written": False}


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


def test_a_removed_draft_takes_no_answer_and_shows_none():
    db = FakeDb()
    job = _job(db, deleted_at="2026-11-07T00:00:00+00:00")
    with TestClient(app_for(db, USER)) as client:
        assert _post(client, job).status_code == 404
    db = FakeDb()
    job = _job(db, source_id="src_1", certificate_answer={"veterinarian_name": NAME, "entry": "typed"})
    db["ai_draft_sources"].rows.append({"id": "src_1", "barn_id": "barn_1", "user_id": "u_1", "status": "deleted"})
    with TestClient(app_for(db, USER)) as client:
        assert _post(client, job).status_code == 404
        assert client.get("/api/ai/draft-jobs/job_1").status_code == 404
        assert NAME not in client.get("/api/ai/draft-jobs").text


def test_a_rejection_between_read_and_write_keeps_nothing():
    db = FakeDb()
    job = _job(db)
    rows = db["ai_draft_jobs"]
    original = rows.update_one

    async def rejected_first(query, update, **kwargs):
        rows.rows[0]["review_status"] = "rejected"
        return await original(query, update, **kwargs)

    rows.update_one = rejected_first
    with TestClient(app_for(db, USER)) as client:
        assert _post(client, job).status_code == 409
    assert "certificate_answer" not in rows.rows[0]


def test_a_follow_up_prompt_never_holds_the_answer():
    """A follow-up re-reads the last job for the model: it takes named parts of draft_result, and the answer is not one."""
    from core.ai_migration_followup import prepare
    from routes import ai_assistant

    class Db(FakeDb):
        def __getattr__(self, name):
            return self[name]

    db = Db()
    job = _job(db, workflow_id="wf_1", workflow_source_slot_id="slot_1", source_id="src_1", source_sha256="a" * 64,
               certificate_answer={"veterinarian_name": NAME, "entry": "typed"})
    db["ai_draft_sources"].rows.append({"id": "src_1", "barn_id": "barn_1", "user_id": "u_1", "source_type": "care_evidence",
                                        "status": "uploaded", "sha256": "a" * 64})
    body, turn = asyncio.run(prepare(db, {"id": "wf_1", "user_id": "u_1", "barn_id": "barn_1"},
                                     {"id": "slot_1", "job_id": "job_1", "source_type": "care_evidence", "state": "ready"},
                                     {"clarification": "Which horse?", "expected_output_version": ai_assistant._output_version(job)}, None))
    assert "Which horse?" in body.prompt
    assert NAME not in body.prompt and NAME not in str(turn)


def test_no_lane_can_read_the_answer():
    """The field is named by the route, which projects it for its author, and the attach command, which spends it. This catches
    another module naming it, and an AI module turning a job into text under the names used today. It proves no more than that."""
    files = [path for folder in ("core", "services", "routes") for path in (BACKEND / folder).rglob("*.py")] + list(BACKEND.glob("*.py"))
    readers = sorted(str(path.relative_to(BACKEND)) for path in files if "certificate_answer" in path.read_text(encoding="utf-8"))
    assert readers == ["core/document_editor_commands.py", "routes/ai_assistant.py"]
    whole_job = re.compile(r"(?:json\.dumps|str)\(\s*(?:job|_job_projection\()")
    assert not [str(path.relative_to(BACKEND)) for path in files if path.name.startswith("ai_") and whole_job.search(path.read_text(encoding="utf-8"))]


def test_no_lane_reads_who_issued_a_document():
    """The core AI lanes, by the key or through the projection that holds it."""
    named = re.compile(r"""["']issuer["']|safe_document\(""")
    assert not [path.name for path in (BACKEND / "core").glob("ai_*.py") if named.search(path.read_text(encoding="utf-8"))]


def test_the_page_finds_the_question_the_server_asks():
    from services.ai_draft_extractor import VET_NAME_QUESTION
    source = (BACKEND.parent / "frontend/src/components/CertificateVetName.jsx").read_text(encoding="utf-8")
    prefix = re.search(r'text\.startsWith\("([^"]+)"\)', source).group(1)
    assert VET_NAME_QUESTION.startswith(prefix)


def _answered(db, job_id="job_1", source_id="src_1", name=NAME, typed_at=None, certificate=None, **over):
    typed_at = typed_at or datetime.now(timezone.utc).isoformat()
    db["ai_draft_sources"].rows.append({"id": source_id, "barn_id": "barn_1", "user_id": "u_1", "status": "uploaded"})
    db["ai_draft_jobs"].rows.append({
        **_job(FakeDb(), certificate=certificate or {"type": "coggins", "veterinarian_name": None, "veterinarian_name_clear": False}),
        "id": job_id, "source_id": source_id, "updated_at": typed_at,
        "certificate_answer": {"veterinarian_name": name, "entry": "typed", "typed_at": typed_at, **over.pop("answer", {})}, **over})


def _offers(db, user=USER):
    with TestClient(app_for(db, user)) as client:
        return client.get("/api/ai/draft-jobs/certificate-answers").json()["answers"]


def test_an_unused_answer_is_offered_to_its_author_alone():
    db = FakeDb()
    _answered(db, certificate={"type": "health_certificate", "veterinarian_name": None, "veterinarian_name_clear": False})
    assert [(row["job_id"], row["veterinarian_name"], row["certificate_type"]) for row in _offers(db)] == [("job_1", NAME, "health_certificate")]
    assert list(_offers(db)[0]) == ["job_id", "veterinarian_name", "certificate_type", "typed_at"]
    assert _offers(db, {**USER, "id": "someone_else"}) == []
    assert _offers(db, {**USER, "barn_id": "barn_2"}) == []
    assert _offers(db, {**USER, "role": "rider"}) != [] and _offers(db, {**USER, "id": "a_rider", "role": "rider"}) == []


def test_a_follow_up_offers_the_latest_answer_once():
    db = FakeDb()
    _answered(db, job_id="older", name="Dr. Older", typed_at="2026-11-07T01:00:00+00:00")
    _answered(db, job_id="newer", name="Dr. Newer", typed_at="2026-11-07T02:00:00+00:00")
    for row in db["ai_draft_jobs"].rows:
        row["certificate_answer"]["typed_at"] = datetime.now(timezone.utc).isoformat() if row["id"] == "newer" else (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    assert [row["job_id"] for row in _offers(db)] == ["newer"]


@pytest.mark.parametrize("over", [{"certificate_filed": {"document_id": "hdoc_1", "veterinarian_name": NAME}}, {"deleted_at": "2026-11-07T00:00:00+00:00"}])
def test_a_spent_or_removed_answer_is_not_offered(over):
    db = FakeDb()
    _answered(db, **over)
    assert _offers(db) == []


def test_a_name_on_a_rejected_draft_is_still_offered():
    db = FakeDb()
    _answered(db, review_status="rejected")
    assert [row["job_id"] for row in _offers(db)] == ["job_1"]


def test_once_any_draft_of_a_certificate_is_filed_none_of_its_names_is_offered_or_taken():
    db = FakeDb()
    _answered(db, job_id="filed", certificate_filed={"document_id": "hdoc_1", "veterinarian_name": NAME}, typed_at=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())
    _answered(db, job_id="follow_up")
    assert _offers(db) == []
    db["ai_draft_jobs"].rows[1].pop("certificate_answer")
    with TestClient(app_for(db, USER)) as client:
        refused = _post(client, db["ai_draft_jobs"].rows[1])
    assert refused.status_code == 409 and "Correct it there" in refused.text
    assert "certificate_answer" not in db["ai_draft_jobs"].rows[1]


def test_an_old_answer_stops_being_offered():
    db = FakeDb()
    _answered(db, job_id="old", source_id="s1", typed_at=(datetime.now(timezone.utc) - timedelta(days=31)).isoformat())
    _answered(db, job_id="new", source_id="s2", typed_at=(datetime.now(timezone.utc) - timedelta(days=29)).isoformat())
    assert [row["job_id"] for row in _offers(db)] == ["new"]


def test_at_most_five_are_offered_newest_first():
    db = FakeDb()
    now = datetime.now(timezone.utc)
    for index in range(7):
        _answered(db, job_id=f"j{index}", source_id=f"s{index}", typed_at=(now - timedelta(hours=index)).isoformat())
    assert [row["job_id"] for row in _offers(db)] == ["j0", "j1", "j2", "j3", "j4"]


def test_a_name_already_on_a_document_can_only_be_corrected_there():
    db = FakeDb()
    _answered(db, certificate_filed={"document_id": "hdoc_1", "veterinarian_name": NAME})
    job = db["ai_draft_jobs"].rows[0]
    with TestClient(app_for(db, USER)) as client:
        assert _post(client, job).status_code == 409
    assert job["certificate_answer"]["veterinarian_name"] == NAME


def test_a_document_says_its_issuer_was_typed_only_when_there_is_one():
    from core.horse_documents import SAFE_FIELDS, issuer_fields
    assert issuer_fields("  " + NAME + " ") == {"issuer": NAME, "issuer_entry": "typed"}
    assert issuer_fields("   ") == {"issuer": None, "issuer_entry": None}
    assert issuer_fields(None) == {"issuer": None, "issuer_entry": None}
    assert "issuer_entry" in SAFE_FIELDS


def test_an_older_document_reads_as_typed_too():
    from core.horse_documents import safe_document
    assert safe_document({"id": "d", "issuer": "State Lab"})["issuer_entry"] == "typed"
    assert safe_document({"id": "d"})["issuer_entry"] is None
