"""A deleted account cannot be suspended.

The purge and the hourly deletion steps look for ``account_status: "deleted"``. Suspending a deleted account used to
write "suspended" over it, so the account's remaining data was never removed, and it could then be reactivated. These
cases use the real app and the local database:

* a suspension of a deleted account is refused, by the route and by the registered editor, and the purge still finds it;
* a deletion that lands between the suspension's read and its write is not overwritten, the audit says ``refused``,
  and the refresh-token step does not run;
* an active account is still suspended (control).
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from privileged_session_support import establish_privileged_session  # noqa: E402

REFUSAL = "This account was deleted, so it can't be suspended."
DELETED = {"account_status": "deleted", "deleted_at": "2026-01-05T00:00:00+00:00"}
EDITOR = "admin_user_action_editor"


def _operator(db):
    uid, barn = "op-" + uuid.uuid4().hex, uuid.uuid4().hex
    db.barns.insert_one({"id": barn, "name": "Operator barn"})
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "role": "admin", "barn_id": barn,
                         "platform_role": "super_admin", "role_status": "active", "account_status": "active",
                         "email_verified": True, "full_name": "Operator"})
    token = establish_privileged_session(db, uid, role="admin", barn_id=barn)
    return {"Authorization": f"Bearer {token}"}


def _account(db, **fields):
    uid = "person-" + uuid.uuid4().hex
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "role": "horse_owner", "barn_id": "barn-1",
                         "role_status": "active", "account_status": "active", "full_name": "Person", **fields})
    db.refresh_tokens.insert_one({"id": "rt-" + uid, "user_id": uid, "token_hash": "hash-" + uid, "revoked": False})
    return uid


def _suspend(client, operator, uid):
    return client.post(f"/api/admin/portal/users/{uid}/suspend",
                       headers={**operator, "Idempotency-Key": "suspend-" + uuid.uuid4().hex[:12]})


def _editor_body(client, operator, uid):
    source = client.get(f"/api/editor-sources/{EDITOR}", params={"subject_id": uid}, headers=operator)
    assert source.status_code == 200, source.text
    return {"request_id": "suspend-" + uuid.uuid4().hex[:12], "base_version": source.json()["source_version"],
            "context": {"subject_id": uid, "source_version": "everyday-editor:v1", "record_id": "suspend"}, "data": {}}


def _editor_suspend(client, operator, body):
    return client.post(f"/api/editor-commands/{EDITOR}/suspend", json=body, headers=operator)


def _audit(db, uid):
    rows = db.audit_log.find({"resource_id": uid, "action": {"$regex": r"^admin\.user\.suspend"}}).sort("ts", 1)
    return [(row["action"], row["outcome"]) for row in rows]


def _purge_candidates(client, operator):
    run = client.post("/api/admin/retention/run", json={"apply": False}, headers=operator)
    assert run.status_code == 200, run.text
    return run.json()["phases"]["deleted_accounts"]["candidates"]


def _still_deleted(client, operator, db, uid):
    row = db.users.find_one({"id": uid})
    assert row["account_status"] == "deleted"
    assert "suspended_at" not in row and "suspended_by" not in row
    assert db.refresh_tokens.find_one({"user_id": uid})["revoked"] is False  # the step after the write did not run
    assert _purge_candidates(client, operator) == 1


def _delete_after_the_intent_row(monkeypatch, db, uid):
    """The account is deleted after the suspension has read it and before the suspension writes."""
    from core import audit
    record_required = audit.record_required

    async def record_then_delete(*args, **kwargs):
        saved = await record_required(*args, **kwargs)
        if kwargs.get("action") == "admin.user.suspend.intent":
            assert db.users.update_one({"id": uid, "account_status": "active"}, {"$set": DELETED}).modified_count == 1
        return saved
    monkeypatch.setattr(audit, "record_required", record_then_delete)


@pytest.mark.parametrize("stored", ["deleted", " Deleted "])
def test_suspending_a_deleted_account_is_refused(client, isolated_app_database, stored):
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db, **{**DELETED, "account_status": stored})
    refused = _suspend(client, operator, uid)
    assert (refused.status_code, refused.json()["detail"]) == (409, REFUSAL)
    assert db.users.find_one({"id": uid})["account_status"] == stored
    assert _audit(db, uid) == []  # refused before anything was recorded as intended


def test_the_purge_still_finds_a_deleted_account_someone_tried_to_suspend(client, isolated_app_database):
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db, **DELETED)
    assert _purge_candidates(client, operator) == 1
    _suspend(client, operator, uid)
    _still_deleted(client, operator, db, uid)


def test_a_deletion_that_lands_before_the_write_is_not_overwritten(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db)
    _delete_after_the_intent_row(monkeypatch, db, uid)
    refused = _suspend(client, operator, uid)
    _still_deleted(client, operator, db, uid)
    assert (refused.status_code, refused.json()["detail"]) == (409, REFUSAL)
    assert _audit(db, uid) == [("admin.user.suspend.intent", "intent"), ("admin.user.suspend", "refused")]


def test_the_registered_editor_refuses_a_deleted_account(client, isolated_app_database):
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db, **DELETED)
    refused = _editor_suspend(client, operator, _editor_body(client, operator, uid))
    assert refused.status_code == 409, refused.text
    _still_deleted(client, operator, db, uid)
    assert _audit(db, uid) == []


def test_the_registered_editor_records_a_deletion_in_between_as_refused(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db)
    body = _editor_body(client, operator, uid)
    _delete_after_the_intent_row(monkeypatch, db, uid)
    refused = _editor_suspend(client, operator, body)
    assert refused.status_code == 409, refused.text
    _still_deleted(client, operator, db, uid)
    assert _audit(db, uid) == [("admin.user.suspend.intent", "intent"), ("admin.user.suspend", "refused")]


def test_an_active_account_is_still_suspended(client, isolated_app_database):
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db)
    done = _suspend(client, operator, uid)
    assert done.status_code == 200, done.text
    assert done.json()["account_status"] == "suspended" and done.json()["audit_outcome"] == "success"
    assert db.users.find_one({"id": uid})["account_status"] == "suspended"
    assert db.refresh_tokens.find_one({"user_id": uid})["revoked"] is True
    assert _audit(db, uid) == [("admin.user.suspend.intent", "intent"), ("admin.user.suspend", "success")]
