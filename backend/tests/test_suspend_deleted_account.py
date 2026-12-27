"""A deleted account cannot be suspended, and a deletion is never overwritten by a suspension or a reactivation.

The purge and the hourly deletion steps look for ``account_status: "deleted"``. Suspending a deleted account used to
write "suspended" over it, so the account's remaining data was never removed, and it could then be reactivated. These
cases use the real app and the local database:

* a suspension of a deleted account is refused, by the route and by the registered editor, and the purge still finds it;
* a deletion that lands between the read and the write is not overwritten: the suspension's audit says ``refused`` and
  its refresh-token step does not run; the reactivation leaves no success row and looks at no held notice;
* an account that is gone, or that changed and changed back, is not called deleted;
* an active account is still suspended and a suspended one still reactivated (controls).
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
REACTIVATE_REFUSAL = "This account was deleted, so it can't be reactivated."
# G6: suspend and reactivate run under the action runner; an account that changed under the write gets its answer.
CHANGED = "admin_action_target_changed"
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


def _act(client, operator, uid, action):
    return client.post(f"/api/admin/portal/users/{uid}/{action}",
                       headers={**operator, "Idempotency-Key": f"{action}-" + uuid.uuid4().hex[:12]})


def _suspend(client, operator, uid):
    return _act(client, operator, uid, "suspend")


def _answer(response):
    return response.status_code, response.json().get("detail")


def _editor_body(client, operator, uid):
    source = client.get(f"/api/editor-sources/{EDITOR}", params={"subject_id": uid}, headers=operator)
    assert source.status_code == 200, source.text
    return {"request_id": "suspend-" + uuid.uuid4().hex[:12], "base_version": source.json()["source_version"],
            "context": {"subject_id": uid, "source_version": "everyday-editor:v1", "record_id": "suspend"}, "data": {}}


def _editor_suspend(client, operator, body):
    return client.post(f"/api/editor-commands/{EDITOR}/suspend", json=body, headers=operator)


def _audit(db, uid, action="suspend"):
    rows = db.audit_log.find({"resource_id": uid, "action": {"$regex": rf"^admin\.user\.{action}"}}).sort("ts", 1)
    return [(row["action"], row["outcome"], row["status_code"]) for row in rows]


def _refused_row(db, uid, status_code, action="suspend"):
    """The action's outcome row says it was refused, and carries nothing a success would. (G6: the reactivate is
    fail-closed too, so it stores its intent first.)"""
    assert _audit(db, uid, action) == [(f"admin.user.{action}.intent", "intent", None),
                                       (f"admin.user.{action}", "refused", status_code)]
    metadata = db.audit_log.find_one({"resource_id": uid, "action": f"admin.user.{action}"})["metadata"]
    assert not {"before", "after"} & set(metadata) and metadata["external_started_at"] is None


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


def _delete(db, uid):
    assert db.users.update_one({"id": uid}, {"$set": DELETED}).modified_count == 1


def _remove(db, uid):
    assert db.users.delete_one({"id": uid}).deleted_count == 1


def _between_read_and_write(monkeypatch, change):
    """Run ``change`` after the action has read and checked the account and before it writes."""
    from routes.admin_portal import users
    allowed = users._check_user_mutation_allowed

    def check_then_change(*args):
        allowed(*args)
        change()
    monkeypatch.setattr(users, "_check_user_mutation_allowed", check_then_change)


@pytest.fixture
def notices_looked_at(monkeypatch):
    from core import rider_assessments
    looked_at = []

    async def look(_db, _actor, guardian_id, request=None):
        looked_at.append(guardian_id)
        return 0
    monkeypatch.setattr(rider_assessments, "release_held_notices_for_guardian", look)
    return looked_at


def _delete_after_the_intent_row(monkeypatch, db, uid):
    """The account is deleted after the suspension's intent row is stored, the last step before its write."""
    from core import audit
    record_required = audit.record_required

    async def record_then_delete(*args, **kwargs):
        saved = await record_required(*args, **kwargs)
        if kwargs.get("action") == "admin.user.suspend.intent":
            _delete(db, uid)
        return saved
    monkeypatch.setattr(audit, "record_required", record_then_delete)


@pytest.mark.parametrize("stored", ["deleted", " Deleted "])
def test_suspending_a_deleted_account_is_refused(client, isolated_app_database, stored):
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db, **{**DELETED, "account_status": stored})
    assert _answer(_suspend(client, operator, uid)) == (409, REFUSAL)
    assert db.users.find_one({"id": uid})["account_status"] == stored
    assert _audit(db, uid) == []  # refused before anything was recorded as intended


def test_the_purge_still_finds_a_deleted_account_someone_tried_to_suspend(client, isolated_app_database):
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db, **DELETED)
    assert _purge_candidates(client, operator) == 1
    _suspend(client, operator, uid)
    _still_deleted(client, operator, db, uid)


def test_a_deletion_that_lands_before_a_suspension_writes_is_kept(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db)
    _delete_after_the_intent_row(monkeypatch, db, uid)
    answer = _answer(_suspend(client, operator, uid))
    _still_deleted(client, operator, db, uid)
    assert answer == (409, REFUSAL)
    _refused_row(db, uid, 409)


def test_a_deletion_that_lands_before_a_reactivation_writes_is_kept(client, isolated_app_database, monkeypatch,
                                                                    notices_looked_at):
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db, account_status="suspended")
    _between_read_and_write(monkeypatch, lambda: _delete(db, uid))
    answer = _answer(_act(client, operator, uid, "reactivate"))
    row = db.users.find_one({"id": uid})
    assert row["account_status"] == "deleted" and "reactivated_at" not in row
    assert _purge_candidates(client, operator) == 1
    assert answer == (409, REACTIVATE_REFUSAL)
    _refused_row(db, uid, 409, "reactivate")
    assert notices_looked_at == []


def test_an_account_that_is_gone_is_not_called_deleted(client, isolated_app_database, monkeypatch, notices_looked_at):
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db)
    with monkeypatch.context() as patch:
        _between_read_and_write(patch, lambda: _remove(db, uid))
        assert _answer(_suspend(client, operator, uid)) == (404, "User not found.")
    _refused_row(db, uid, 404)
    assert db.refresh_tokens.find_one({"user_id": uid})["revoked"] is False
    other = _account(db, account_status="suspended")
    with monkeypatch.context() as patch:
        _between_read_and_write(patch, lambda: _remove(db, other))
        assert _answer(_act(client, operator, other, "reactivate")) == (404, "User not found.")
    _refused_row(db, other, 404, "reactivate")
    assert notices_looked_at == []


def test_an_account_that_changed_back_is_not_called_deleted(client, isolated_app_database, monkeypatch):
    """The write matched nothing, but the fresh read finds an account that is not deleted."""
    from routes.admin_portal import users
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db)
    _delete_after_the_intent_row(monkeypatch, db, uid)
    matched = users.matched

    def matched_then_restored(result):
        answer = matched(result)
        db.users.update_one({"id": uid}, {"$set": {"account_status": "active"}})
        return answer
    monkeypatch.setattr(users, "matched", matched_then_restored)
    code, detail = _answer(_suspend(client, operator, uid))
    assert (code, detail["code"]) == (409, CHANGED), detail
    assert db.users.find_one({"id": uid})["account_status"] == "active"
    _refused_row(db, uid, 409)


def test_the_registered_editor_refuses_a_deleted_account(client, isolated_app_database):
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db, **DELETED)
    refused = _editor_suspend(client, operator, _editor_body(client, operator, uid))
    _still_deleted(client, operator, db, uid)
    assert refused.status_code == 409, refused.text
    assert _audit(db, uid) == []


def test_an_active_account_is_still_suspended(client, isolated_app_database):
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db)
    done = _suspend(client, operator, uid)
    assert done.status_code == 200, done.text
    assert done.json()["account_status"] == "suspended" and done.json()["audit_outcome"] == "success"
    assert db.users.find_one({"id": uid})["account_status"] == "suspended"
    assert db.refresh_tokens.find_one({"user_id": uid})["revoked"] is True
    assert _audit(db, uid) == [("admin.user.suspend.intent", "intent", None), ("admin.user.suspend", "success", 200)]


def test_a_suspended_account_is_still_reactivated(client, isolated_app_database, notices_looked_at):
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db, account_status="suspended")
    done = _act(client, operator, uid, "reactivate")
    assert done.status_code == 200, done.text
    assert db.users.find_one({"id": uid})["account_status"] == "active"
    assert _audit(db, uid, "reactivate") == [("admin.user.reactivate.intent", "intent", None),
                                             ("admin.user.reactivate", "success", 200)]
    assert notices_looked_at == [uid]


def test_a_fresh_read_that_fails_is_recorded_as_failed_not_uncertain(client, isolated_app_database, monkeypatch):
    """The store has already said nothing was written, so a failure to find out why leaves no doubt about the write.
    (G6: under the action runner that is its not-applied answer, the account changed, never an uncertain one.)"""
    from routes.admin_portal import users
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db)
    _delete_after_the_intent_row(monkeypatch, db, uid)
    matched = users.matched

    def matched_then_unreadable(result):
        monkeypatch.setattr(users, "_USER_SAFE_FIELDS", {"id": 1, "email": 0})  # MongoDB refuses to read with this
        return matched(result)
    monkeypatch.setattr(users, "matched", matched_then_unreadable)
    code, detail = _answer(_suspend(client, operator, uid))
    assert (code, detail["code"]) == (409, CHANGED), detail
    _refused_row(db, uid, 409)
    assert db.users.find_one({"id": uid})["account_status"] == "deleted"


@pytest.mark.parametrize("action,before,after", [("suspend", "active", "suspended"), ("reactivate", "suspended", "active")])
def test_only_a_reported_zero_match_refuses(client, isolated_app_database, monkeypatch, notices_looked_at,
                                            action, before, after):
    """A result that does not say how many it matched is not a refusal."""
    from routes.admin_portal import users
    db = isolated_app_database
    operator = _operator(db)
    uid = _account(db, account_status=before)
    monkeypatch.setattr(users, "matched", lambda _result: None)
    assert _answer(_act(client, operator, uid, action)) == (200, None)
    assert db.users.find_one({"id": uid})["account_status"] == after
