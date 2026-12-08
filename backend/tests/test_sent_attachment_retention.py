"""The sent attachment's uploader can remove it and recover that generation for 30 days."""
from datetime import datetime, timedelta

import pytest

from test_message_attachment_confirm_bind import BARN, _confirm, _headers, _intent, _seed

UPLOADER = "ma_admin"
RECIPIENT = "ma_groom"
MANAGER = "another_admin"


@pytest.fixture
def sent(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": MANAGER, "email": "manager@example.test", "role": "admin", "barn_id": BARN,
                         "role_status": "active", "account_status": "active", "email_verified": True})
    actor = _headers(UPLOADER, "admin")
    attachment = _intent(client, actor)
    assert _confirm(client, actor, attachment, sha256="a" * 64).status_code == 200
    response = client.post("/api/messages", headers=actor, json={
        "body": "Bring Comet in", "subject": "Farrier Friday", "attachment_ids": [attachment],
        "to_user_id": RECIPIENT})
    assert response.status_code == 200, response.text
    return response.json()["id"], attachment


def command(client, sent, action, data, actor=UPLOADER, **headers):
    message, attachment = sent
    return client.post(f"/api/messages/{message}/attachments/{attachment}/{action}",
                       headers={**_headers(actor, "groom" if actor == RECIPIENT else "admin"), **headers}, json=data)


def remove(client, sent, previous=None, request_id="remove-first"):
    return command(client, sent, "remove", {"request_id": request_id, "previous_generation": previous})


def restore(client, sent, generation, actor=UPLOADER):
    return command(client, sent, "restore", {"generation": generation}, actor)


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def visible(client, sent, expected):
    message, attachment = sent
    reader = _headers(RECIPIENT, "groom")
    rows = ok(client.get("/api/messages", headers=reader))
    row = next(item for item in rows if item["id"] == message)
    assert row["body"] == "Bring Comet in"
    assert [item["id"] for item in row["attachments"]] == ([attachment] if expected else [])
    download = client.get(f"/api/messages/{message}/attachments/{attachment}/download", headers=reader)
    assert download.status_code == (200 if expected else 404)
    assert ("url" in download.json()) is expected


def test_lost_ack_replays_the_committed_receipt_and_new_removal_has_a_fresh_generation(client, isolated_app_database, sent):
    files = isolated_app_database.message_attachments
    key = {"id": sent[1]}
    visible(client, sent, True)
    assert remove(client, sent).status_code == 200  # Client loses the response body.
    snapshot = files.find_one(key)
    receipt = snapshot["retention_removal"]
    generation = receipt["generation"]
    assert datetime.fromisoformat(receipt["removed_at"]).utcoffset() == timedelta(0)
    assert snapshot["removal_generation"] == generation
    visible(client, sent, False)
    assert ok(remove(client, sent)) == receipt
    assert files.find_one(key) == snapshot
    assert remove(client, sent, request_id="different-command").status_code == 409
    recovered = ok(restore(client, sent, generation))
    assert recovered["generation"] == generation
    restored = files.find_one(key)
    assert "retention_removal" not in restored
    assert ok(restore(client, sent, generation)) == recovered
    assert files.find_one(key) == restored
    visible(client, sent, True)
    later = ok(remove(client, sent, generation, "remove-second"))
    assert later["generation"] != generation and later["removed_at"] >= receipt["removed_at"]
    after = files.find_one(key)
    assert restore(client, sent, generation).status_code == 409
    assert remove(client, sent).status_code == 409
    assert files.find_one(key) == after
    visible(client, sent, False)


@pytest.mark.parametrize("actor", [RECIPIENT, MANAGER])
def test_recipient_and_manager_cannot_remove_or_restore_the_uploaders_file(client, isolated_app_database, sent, actor):
    files = isolated_app_database.message_attachments
    key = {"id": sent[1]}
    before = files.find_one(key)
    body = {"request_id": "other-command", "previous_generation": None}
    assert command(client, sent, "remove", body, actor).status_code == 404
    assert files.find_one(key) == before
    receipt = ok(remove(client, sent))
    after = files.find_one(key)
    assert restore(client, sent, receipt["generation"], actor).status_code == 404
    assert files.find_one(key) == after
    visible(client, sent, False)


def test_membership_revocation_and_a_different_active_barn_refuse_replay_and_restore(client, isolated_app_database, sent):
    db = isolated_app_database
    receipt = ok(remove(client, sent))
    after = db.message_attachments.find_one({"id": sent[1]})
    db.barns.insert_one({"id": "second", "status": "active"})
    db.account_memberships.insert_many([
        {"id": "elsewhere", "user_id": UPLOADER, "account_type": "facility", "account_id": "second",
         "barn_id": "second", "role": "admin", "membership_status": "active"},
        {"id": "former", "user_id": UPLOADER, "account_type": "facility", "account_id": BARN,
         "barn_id": BARN, "role": "admin", "membership_status": "inactive"}])
    for extra in ({}, {"X-Active-Barn": "second"}):
        assert command(client, sent, "remove", {"request_id": "remove-first", "previous_generation": None},
                       **extra).status_code == 404
        assert command(client, sent, "restore", {"generation": receipt["generation"]}, **extra).status_code == 404
    assert db.message_attachments.find_one({"id": sent[1]}) == after
    visible(client, sent, False)


@pytest.mark.parametrize(("offset_ms", "permitted"), [(-1, True), (0, False), (1, False)])
def test_day30_closes_at_the_server_deadline_even_under_legal_hold(
        client, isolated_app_database, sent, monkeypatch, offset_ms, permitted):
    db = isolated_app_database
    receipt = ok(remove(client, sent))
    from core import sent_attachment_retention as lifecycle
    cutoff = datetime.fromisoformat(receipt["removed_at"]) + timedelta(days=30, milliseconds=offset_ms)
    monkeypatch.setattr(lifecycle, "DATABASE_NOW", {"$literal": cutoff})
    hold = {"id": "preserve-file", "status": "active", "scope": {"record_id": sent[1],
            "collection": "message_attachments"}}
    from core.retention import hold_for
    assert hold_for(db.message_attachments.find_one({"id": sent[1]}), "message_attachments", [hold]) == hold
    db.legal_holds.insert_one(hold)
    snapshot = db.message_attachments.find_one({"id": sent[1]})
    response = restore(client, sent, receipt["generation"])
    assert response.status_code == (200 if permitted else 409), response.text
    assert db.legal_holds.find_one({"id": "preserve-file"}) == hold
    if not permitted:
        assert db.message_attachments.find_one({"id": sent[1]}) == snapshot
    visible(client, sent, permitted)


def test_restore_keeps_the_independent_scan_restriction(client, sent, monkeypatch):
    receipt = ok(remove(client, sent))
    monkeypatch.setenv("COMMS_FEATURES", "attachment_scan_gate")
    ok(restore(client, sent, receipt["generation"]))
    visible(client, sent, False)


@pytest.mark.parametrize("invalid", ["no-uploader", "duplicate-file", "duplicate-message", "no-binding"])
def test_missing_or_ambiguous_provenance_refuses_the_transition(client, isolated_app_database, sent, invalid):
    db = isolated_app_database
    key = {"id": sent[1]}
    if invalid == "no-uploader":
        db.message_attachments.update_one(key, {"$unset": {"uploader_user_id": ""}})
    elif invalid == "no-binding":
        db.messages.update_one({"id": sent[0]}, {"$set": {"attachments": []}})
    else:
        collection, identity = (db.messages, sent[0]) if invalid == "duplicate-message" else (db.message_attachments, sent[1])
        collection.insert_one(collection.find_one({"id": identity}, {"_id": 0}))
    assert remove(client, sent).status_code == 404
    assert db.message_attachments.count_documents({"retention_removal": {"$exists": True}}) == 0


def test_day90_preview_reads_the_committed_generation_and_keeps_the_file(client, isolated_app_database, sent, monkeypatch):
    from functools import partial
    from core import retention
    from core.db import db as app_store

    db = isolated_app_database
    key = {"id": sent[1]}
    receipt = ok(remove(client, sent))
    cutoff = datetime.fromisoformat(receipt["removed_at"]) + timedelta(days=90)
    row = db.message_attachments.find_one(key)
    # Fictional final scan evidence for the exact confirmed bytes. No scanner runs.
    digest = row["sha256"]
    db.message_attachments.update_one(key, {"$set": {
        "attachment_sha256": digest, "scan_state": "clean", "scan_state_at": row["uploaded_at"],
        "scan_result": {"sha256": digest, "state": "clean", "at": row["uploaded_at"]}}})
    class NoDeletes:
        def name(self):
            return "fictional"

        async def delete(self, key):
            pytest.fail("dry run attempted a storage deletion")
    monkeypatch.setattr("storage.get_provider", lambda: NoDeletes())

    def preview(now, *, candidates, held=0):
        before = db.message_attachments.find_one(key)

        run = client.portal.call(partial(retention.run_retention_job, app_store, apply=False, now=now))
        assert db.retention_runs.count_documents({"id": run["id"], "mode": "dry_run"}) == 1
        assert db.audit_log.count_documents({
            "action": "retention.dry_run_completed", "resource_type": "retention_run", "resource_id": run["id"]
        }) == 1
        counts = run["phases"]["day90_attachment_preview"]["collections"]["message_attachments"]
        assert counts["candidates"] == candidates and counts["held"] == held
        assert counts["purged"] == counts["objects_deleted"] == 0
        assert db.message_attachments.find_one(key) == before

    preview(cutoff - timedelta(milliseconds=1), candidates=0)
    preview(cutoff, candidates=1)
    preview(cutoff, candidates=1)
    db.legal_holds.insert_one({"id": "hold-file", "status": "active", "scope": {
        "collection": "message_attachments", "record_id": sent[1]}})
    preview(cutoff, candidates=0, held=1)
    # The preview's virtual clock never moves the product commit clock.
    ok(restore(client, sent, receipt["generation"]))
    preview(cutoff, candidates=0)
