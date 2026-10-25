"""FF-39-R013: submitting a task needs valid private evidence. A reference
whose metadata or link no longer matches its preserved file, or a file whose
bytes were never finished, is refused before any official record is
written. Plain (non-turnout) task completion; real isolated MongoDB."""
from __future__ import annotations

import base64
import json
import os
from uuid import uuid4

import httpx
import pytest

from test_input_recovery import config  # noqa: F401  (autouse recovery configuration)
from test_turnout_supported_writers import private_evidence
from test_turnout_truth import fixture, run

pytestmark = pytest.mark.requires_mongo


async def _feed_task_doc(task_id):
    return {"id": task_id, "tenant_id": "default", "barn_id": "barn", "title": task_id, "category": "feeding",
            "status": "scheduled", "linked_horse_ids": ["horse"], "scheduled_at": "2026-10-25T07:00:00+00:00"}


async def _feed_task(db):
    task = {"id": "feed", "tenant_id": "default", "barn_id": "barn", "title": "Morning feed", "category": "feeding",
            "status": "scheduled", "linked_horse_ids": ["horse"], "scheduled_at": "2026-10-25T07:00:00+00:00"}
    await db.tasks.insert_one(dict(task))
    return task


@pytest.mark.parametrize("tamper", ["sha256", "document_url", "draft", "other_task"])
def test_a_changed_evidence_reference_is_refused_before_any_completion(_require_mongo, tamper):
    async def check(db):
        user, _, app = await fixture(db)
        await _feed_task(db)
        refs, _ = await private_evidence(db, user, "feed")
        if tamper == "sha256":
            refs[0]["metadata"]["sha256"] = "0" * 64
        elif tamper == "document_url":
            refs[0]["document_url"] = refs[0]["document_url"].replace("/feed", "/other")
        elif tamper == "draft":
            refs[0]["private_draft_id"] = uuid4().hex
        else:  # a real reference prepared for another task by the same person
            await db.tasks.insert_one(await _feed_task_doc("water"))
            refs, _ = await private_evidence(db, user, "water")
        body = {"client_completion_id": f"evidence-{tamper}", "evidence_attachments": refs}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            result = await client.post("/api/tasks/feed/complete", json=body)
        expected = {"draft": (404, "recovery_not_found"), "other_task": (403, "attachment_target_denied")}.get(
            tamper, (409, "attachment_reference_changed"))
        assert (result.status_code, result.json()["detail"]["code"]) == expected, result.text
        assert await db.task_completions.count_documents({}) == 0
        assert await db.task_evidence.count_documents({}) == 0
        assert (await db.tasks.find_one({"id": "feed"}))["status"] == "scheduled"
    run(check)


def test_unfinished_file_bytes_cannot_be_attached(_require_mongo):
    async def check(db):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from core import input_recovery, recovery_attachments as files, recovery_care_editors
        user, _, _ = await fixture(db)
        await _feed_task(db)
        opened = await input_recovery.RecoveryStore(db).open(user, {
            "adapter": "care_editor_task_evidence", "subject_id": "feed",
            "source_version": recovery_care_editors.SOURCE_VERSION, "record_id": None})
        key, identity = base64.b64decode(opened["key_b64"]), uuid4().hex
        nonce = os.urandom(12)
        manifest = json.dumps({"name": "half.pdf", "type": "application/pdf", "size": 10, "sha256": "0" * 64, "chunks": 1}).encode()
        await files.put_manifest(db, user, opened["draft_id"], identity, {
            "nonce_b64": base64.b64encode(nonce).decode(),
            "ciphertext_b64": base64.b64encode(AESGCM(key).encrypt(nonce, manifest, files.aad(opened["draft_id"], identity, "manifest"))).decode()})
        with pytest.raises(Exception) as refused:
            await files.prepare_reference(db, user, opened["draft_id"], identity, "task_evidence", "feed")
        assert getattr(refused.value, "status_code", None) == 409
        assert refused.value.detail["code"] == "attachment_incomplete"
    run(check)


def test_untampered_evidence_completes_the_plain_task(_require_mongo):
    async def check(db):
        user, _, app = await fixture(db)
        await _feed_task(db)
        refs, _ = await private_evidence(db, user, "feed")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            result = await client.post("/api/tasks/feed/complete", json={"client_completion_id": "evidence-ok", "evidence_attachments": refs})
        assert result.status_code == 200, result.text
        assert await db.task_completions.count_documents({}) == 1
    run(check)
