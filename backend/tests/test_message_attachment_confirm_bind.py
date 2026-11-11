"""FF-31-R002: a message attachment is confirmed once and bound to one message.

A confirmation after the file is sent is refused and changes nothing; a
same-hash replay before sending returns the recorded upload; a different hash
is refused. With COMMS_FEATURES=verified_uploads the store must hold the
declared object and the upload link signs the exact length. On send, the
attachments are claimed for the message before it is stored, so a send that
loses a race for a file stores no message and leaves the winner's binding.
"""
from __future__ import annotations

import motor.motor_asyncio

from core.auth import create_token
from storage import LocalDevStorage

BARN = "barn_ma"
PDF = {"filename": "schedule.pdf", "mime_type": "application/pdf", "byte_size": 1234}


def _headers(user_id: str, role: str, barn: str = BARN):
    return {"Authorization": f"Bearer {create_token(user_id, role, barn)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "MA Barn", "status": "active"})
    db.barn.insert_one({"id": BARN, "name": "MA Barn", "timezone": "UTC"})
    for uid, role in (("ma_admin", "admin"), ("ma_groom", "groom")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})


def _intent(client, headers):
    made = client.post("/api/messages/attachments/upload-intent", headers=headers, json=PDF)
    assert made.status_code == 201, made.text
    return made.json()["attachment"]["id"]


def _confirm(client, headers, attachment_id, **body):
    return client.post(f"/api/messages/attachments/{attachment_id}/confirm", headers=headers,
                       json={"byte_size": PDF["byte_size"], **body})


def _send(client, headers, attachment_ids, subject="Farrier Friday"):
    return client.post("/api/messages", headers=headers,
                       json={"subject": subject, "body": "Bring Comet in", "attachment_ids": attachment_ids})


def test_a_same_hash_replay_returns_the_recorded_upload_and_a_different_hash_is_refused(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin = _headers("ma_admin", "admin")
    att = _intent(client, admin)
    assert _confirm(client, admin, att, sha256="A" * 64).status_code == 200
    first = db.message_attachments.find_one({"id": att})
    assert first["status"] == "uploaded" and first["sha256"] == "a" * 64

    replay = _confirm(client, admin, att, sha256="a" * 64)
    assert replay.status_code == 200 and replay.json()["attachment"]["status"] == "uploaded"
    assert _confirm(client, admin, att).status_code == 200  # no hash: nothing to contradict
    assert _confirm(client, admin, att, sha256="b" * 64).status_code == 409
    after = db.message_attachments.find_one({"id": att})
    assert (after["uploaded_at"], after["sha256"]) == (first["uploaded_at"], first["sha256"])


def test_a_confirmation_after_the_file_is_sent_is_refused_and_changes_nothing(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin = _headers("ma_admin", "admin")
    att = _intent(client, admin)
    assert _confirm(client, admin, att, sha256="a" * 64).status_code == 200
    sent = _send(client, admin, [att])
    assert sent.status_code == 200, sent.text
    before = db.message_attachments.find_one({"id": att})
    assert before["message_id"] == sent.json()["id"]

    for body in ({"sha256": "a" * 64}, {"sha256": "c" * 64}, {}):
        refused = _confirm(client, admin, att, **body)
        assert refused.status_code == 409 and "already part of a sent message" in refused.json()["detail"]
    after = db.message_attachments.find_one({"id": att})
    assert {k: after.get(k) for k in ("status", "uploaded_at", "sha256", "message_id")} == \
        {k: before.get(k) for k in ("status", "uploaded_at", "sha256", "message_id")}


def test_a_send_that_loses_the_race_for_a_file_stores_no_message(client, isolated_app_database, monkeypatch):
    """A rival send binds the file between this send's check and its claim."""
    db = isolated_app_database
    _seed(db)
    admin = _headers("ma_admin", "admin")
    won, lost = _intent(client, admin), _intent(client, admin)
    for att in (won, lost):
        assert _confirm(client, admin, att).status_code == 200

    original = motor.motor_asyncio.AsyncIOMotorCollection.update_many

    def rival_first(self, filter, update, *args, **kwargs):
        if self.name == "message_attachments" and filter.get("message_id", "absent") is None:
            db.message_attachments.update_one({"id": lost}, {"$set": {"message_id": "msg-rival"}})
        return original(self, filter, update, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_many", rival_first)
    refused = _send(client, admin, [won, lost], subject="Loser")
    monkeypatch.undo()

    assert refused.status_code == 422
    assert db.messages.count_documents({"subject": "Loser"}) == 0
    rows = {r["id"]: r["message_id"] for r in db.message_attachments.find({"id": {"$in": [won, lost]}})}
    # The rival keeps its file; the one this send had claimed is free again.
    assert rows == {won: None, lost: "msg-rival"}
    again = _send(client, admin, [won])
    assert again.status_code == 200 and db.message_attachments.find_one({"id": won})["message_id"] == again.json()["id"]


def test_a_failed_message_write_releases_the_claimed_files(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    admin = _headers("ma_admin", "admin")
    att = _intent(client, admin)
    assert _confirm(client, admin, att).status_code == 200

    original = motor.motor_asyncio.AsyncIOMotorCollection.insert_one

    def failing(self, document, *args, **kwargs):
        if self.name == "messages":
            raise RuntimeError("write lost")
        return original(self, document, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "insert_one", failing)
    try:
        client.post("/api/messages", headers=admin, json={"subject": "Lost", "body": "x", "attachment_ids": [att]})
    except RuntimeError:
        pass
    monkeypatch.undo()
    assert db.message_attachments.find_one({"id": att})["message_id"] is None
    assert _send(client, admin, [att]).status_code == 200


class _VerifyingStore(LocalDevStorage):
    def __init__(self, answer):
        super().__init__()
        self.answer, self.upload_kwargs = answer, []

    def name(self):
        return "fake"

    def prepare_upload(self, **kwargs):
        self.upload_kwargs.append(kwargs)
        return super().prepare_upload(**kwargs)

    async def stat(self, key):
        return self.answer


def test_with_verified_uploads_on_the_store_must_hold_the_declared_object(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    admin = _headers("ma_admin", "admin")
    monkeypatch.setenv("COMMS_FEATURES", "verified_uploads")
    store = _VerifyingStore({"exists": False})
    monkeypatch.setattr("storage.get_provider", lambda: store)

    att = _intent(client, admin)
    assert store.upload_kwargs[-1]["signed_length"] == PDF["byte_size"]
    assert _confirm(client, admin, att).status_code == 409
    store.answer = {"exists": True, "size": 999, "content_type": "application/pdf"}
    assert _confirm(client, admin, att).status_code == 409
    assert db.message_attachments.find_one({"id": att})["status"] == "upload_pending"

    store.answer = {"exists": True, "size": PDF["byte_size"], "content_type": "application/pdf", "etag": "e-1"}
    assert _confirm(client, admin, att).status_code == 200
    row = db.message_attachments.find_one({"id": att})
    assert row["status"] == "uploaded" and row["storage_etag"] == "e-1" and row["storage_verified_at"] == row["uploaded_at"]


def test_with_verified_uploads_off_the_link_signs_no_length(client, isolated_app_database, monkeypatch):
    _seed(isolated_app_database)
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    store = _VerifyingStore(None)
    monkeypatch.setattr("storage.get_provider", lambda: store)
    _intent(client, _headers("ma_admin", "admin"))
    assert "signed_length" not in store.upload_kwargs[-1]
