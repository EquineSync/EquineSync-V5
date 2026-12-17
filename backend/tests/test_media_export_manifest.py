"""FF-31-R010: the export manifest of a horse's original documents includes
exactly what the requester can download today (the export never widens
access), lists everything left out with the reason, names the classes it
does not yet cover, and carries each original's size and checksum.

In-process with the CI MongoDB and the local storage stub, on the A9
fixtures, behind COMMS_FEATURES=media_export.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_horse_documents_a9 import PDF, _upload, world  # noqa: E402,F401,F811


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "media_export")


def _every_state(client, world):
    """A document in each state the download route treats differently."""
    db, hid, owner, mgr = world["db"], world["hid"], world["owner"], world["mgr"]
    kept = _upload(client, owner, hid, kind="coggins_eia")
    declined = _upload(client, owner, hid, kind="cvi")
    assert client.post(f"/api/horses/{hid}/documents/{declined['id']}/decline", headers=mgr, json={"reason": "Blurry"}).status_code == 200
    old = _upload(client, owner, hid, kind="vaccination_certificate")
    r = client.post(f"/api/horses/{hid}/documents/upload-intent", headers=owner,
                    json={**PDF, "kind": "vaccination_certificate", "supersedes_document_id": old["id"], "correction_reason": "Rescan"})
    new = r.json()["document"]
    assert client.post(f"/api/horses/{hid}/documents/{new['id']}/confirm", headers=owner, json={"byte_size": PDF["byte_size"]}).status_code == 200
    revoked = _upload(client, owner, hid, kind="coggins_eia")
    assert client.post(f"/api/horses/{hid}/documents/{revoked['id']}/revoke", headers=owner, json={"reason": "Wrong horse"}).status_code == 200
    pending = client.post(f"/api/horses/{hid}/documents/upload-intent", headers=owner, json={**PDF, "kind": "coggins_eia"}).json()["document"]
    archived = _upload(client, owner, hid, kind="coggins_eia")
    db.horse_documents.update_one({"id": archived["id"]}, {"$set": {"archived_at": "2026-10-27T00:00:00+00:00"}})
    return {"kept": kept["id"], "declined": declined["id"], "superseded": old["id"], "replacement": new["id"],
            "revoked": revoked["id"], "pending": pending["id"], "archived": archived["id"]}


def test_the_manifest_includes_exactly_what_each_reader_can_download(client, world, on):
    hid = world["hid"]
    ids = _every_state(client, world)
    for who in ("owner", "mgr", "prov"):
        headers = world[who]
        r = client.get(f"/api/horses/{hid}/documents/export-manifest", headers=headers)
        assert r.status_code == 200, (who, r.text)
        manifest = r.json()
        included = {e["id"] for e in manifest["included"]}
        omitted = {e["id"]: e["reason"] for e in manifest["omitted"]}
        assert included.isdisjoint(omitted)
        for name, doc_id in ids.items():
            served = client.get(f"/api/horses/{hid}/documents/{doc_id}/download", headers=headers).status_code == 200
            assert (doc_id in included) == served, (who, name)
        # FF-31-R006: a version replaced by a correction is history, and its file is served by neither path.
        assert included == {ids["kept"], ids["declined"], ids["replacement"]}
        # Only what the documents list already shows this reader is named: history,
        # and their own unfinished upload. Archived rows are never named.
        expected = {ids["revoked"]: "revoked: no longer served",
                    ids["superseded"]: "earlier version kept privately: not served"}
        if who == "owner":
            expected[ids["pending"]] = "upload not confirmed"
        assert omitted == expected, who
        assert manifest["complete"] is True and manifest["counts"] == {"included": 3, "omitted": len(expected)}
        assert "barn_id" not in manifest and ids["archived"] not in str(manifest)
        assert [c["class"] for c in manifest["not_yet_covered"]] == ["provider_document"]
        assert r.headers["cache-control"] == "no-store, private"
    assert client.get(f"/api/horses/{hid}/documents/export-manifest", headers=world["other"]).status_code == 404


def test_each_original_carries_its_size_checksum_and_a_link(client, world, on):
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid, kind="coggins_eia")
    db.horse_documents.update_one({"id": doc["id"]}, {"$set": {"sha256": "a" * 64, "storage_etag": "etag-1",
                                                               "storage_verified_at": "2026-10-27T10:00:00+00:00"}})
    manifest = client.get(f"/api/horses/{hid}/documents/export-manifest", headers=world["owner"]).json()
    [entry] = manifest["included"]
    assert entry["byte_size"] == PDF["byte_size"] and entry["mime_type"] == PDF["mime_type"] and entry["filename"]
    assert entry["checksum"] == {"sha256": "a" * 64, "sha256_source": "uploader", "storage_etag": "etag-1",
                                 "storage_verified_at": "2026-10-27T10:00:00+00:00"}
    assert entry["url"] and entry["url_ttl_minutes"] == 15 and "storage_key" not in entry
    assert "storage_key" not in str(manifest)


def test_a_file_kept_in_private_recovery_is_listed_only_when_it_can_be_served(client, world, on):
    db, hid = world["db"], world["hid"]
    base = {"horse_id": hid, "barn_id": db.horses.find_one({"id": hid})["barn_id"], "kind": "coggins_eia",
            "filename": "recovered.pdf", "mime_type": "application/pdf", "byte_size": 10, "sha256": "b" * 64,
            "storage_provider": "protected_recovery", "created_at": "2026-10-27T00:00:00+00:00"}
    db.horse_documents.insert_many([
        {**base, "id": "rec-live", "status": "uploaded", "private_draft_id": "draft-one", "private_attachment_id": "att-one"},
        {**base, "id": "rec-gone", "status": "uploaded", "private_draft_id": "draft-two", "private_attachment_id": "att-two"},
        {**base, "id": "rec-noids", "status": "uploaded"},
        {**base, "id": "rec-oldpolicy", "status": "uploaded", "private_draft_id": "draft-three", "private_attachment_id": "att-three"},
        {**base, "id": "rec-old", "status": "superseded", "private_draft_id": "draft-one", "private_attachment_id": "att-one"}])
    import os
    current = os.environ["INPUT_RECOVERY_RETENTION_POLICY_ID"]
    db.private_input_recovery.insert_many([{"draft_id": "draft-one", "retention_policy_id": current},
                                           {"draft_id": "draft-two", "retention_policy_id": current},
                                           {"draft_id": "draft-three", "retention_policy_id": "an-older-policy"}])
    db.private_recovery_attachments.insert_many([{"_id": "draft-one:att-one", "state": "ready"}, {"_id": "draft-two:att-two", "state": "receiving"},
                                                 {"_id": "draft-three:att-three", "state": "ready"}])
    manifest = client.get(f"/api/horses/{hid}/documents/export-manifest", headers=world["owner"]).json()
    live = next(e for e in manifest["included"] if e["id"] == "rec-live")
    assert live["download_path"] == f"/horses/{hid}/documents/rec-live/download" and "url" not in live
    assert live["checksum"]["sha256_source"] == "server"
    reasons = {e["id"]: e["reason"] for e in manifest["omitted"]}
    assert reasons["rec-gone"] == reasons["rec-noids"] == reasons["rec-oldpolicy"] == "retained file unavailable"
    assert client.get(f"/api/horses/{hid}/documents/rec-oldpolicy/download", headers=world["owner"]).status_code == 409
    assert reasons["rec-old"] == "earlier version kept privately: not served"
    assert client.get(f"/api/horses/{hid}/documents/rec-gone/download", headers=world["owner"]).status_code == 404
    assert "private" not in str(manifest["included"]) and "draft-one" not in str(manifest) and "att-one" not in str(manifest)


def test_a_capped_export_says_it_is_not_complete(client, world, on, monkeypatch):
    from core import media_export
    monkeypatch.setattr(media_export, "MAX_FILES", 1)
    first = _upload(client, world["owner"], world["hid"], kind="coggins_eia")
    world["db"].horse_documents.update_one({"id": first["id"]}, {"$set": {"created_at": "2026-01-01T00:00:00+00:00"}})
    newest = _upload(client, world["owner"], world["hid"], kind="cvi")
    manifest = client.get(f"/api/horses/{world['hid']}/documents/export-manifest", headers=world["owner"]).json()
    assert manifest["complete"] is False and [e["id"] for e in manifest["included"]] == [newest["id"]]
    assert manifest["truncated_after"]


def test_the_export_is_audited_without_links(client, world, on):
    db, hid = world["db"], world["hid"]
    _upload(client, world["owner"], hid, kind="coggins_eia")
    assert client.get(f"/api/horses/{hid}/documents/export-manifest", headers=world["mgr"]).status_code == 200
    row = db.audit_log.find_one({"action": "horse.documents.exported"})
    assert row and row["resource_id"] == hid
    assert row["metadata"]["included"] == 1 and row["metadata"]["omitted"] == 0 and row["metadata"]["complete"] is True
    assert row["metadata"]["document_ids"] == [d["id"] for d in db.horse_documents.find({"horse_id": hid})]
    assert row["barn_id"] == db.horses.find_one({"id": hid})["barn_id"]
    assert "http" not in str(row["metadata"])


def test_switched_off_the_export_is_absent(client, world, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    _upload(client, world["owner"], world["hid"], kind="coggins_eia")
    assert client.get(f"/api/horses/{world['hid']}/documents/export-manifest", headers=world["owner"]).status_code == 404


def test_the_documents_list_offers_export_only_while_switched_on(client, world, monkeypatch):
    hid = world["hid"]
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    assert "can_export" not in client.get(f"/api/horses/{hid}/documents", headers=world["owner"]).json()
    monkeypatch.setenv("COMMS_FEATURES", "media_export")
    assert client.get(f"/api/horses/{hid}/documents", headers=world["owner"]).json()["can_export"] is True
