"""FF-05-R009: deleting an account ends its Gmail inbox grant at once.

Lead decisions, 27 Oct 2026: the revoke runs at deletion whether or not
HLC_FEATURES has inbox_gmail; a database failure does not stop the deletion
but is recorded and finished by the operator reconcile script. Real MongoDB,
no Google client configured, so nothing calls Google.
"""
from __future__ import annotations

import pytest

from test_care_editor_recovery import run_db
from core import account_lifecycle as al
from core import inbox_gmail
from scripts import reconcile_grant_access

ENVELOPE = {"v": 1, "ciphertext": "synthetic-sealed-token"}


@pytest.fixture(autouse=True)
def _no_google(monkeypatch):
    for name in ("HLC_FEATURES", "GOOGLE_INBOX_CLIENT_ID", "GOOGLE_INBOX_CLIENT_SECRET", "GOOGLE_INBOX_REDIRECT_URI",
                 "INBOX_TOKEN_ACTIVE_KEY_ID", "INBOX_TOKEN_KEYRING_JSON"):
        monkeypatch.delenv(name, raising=False)

    async def quiet(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", quiet)


async def _seed(db, uid="gm-1", status="active", connected=True):
    await db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": "Synthetic Person",
                               "role": "horse_owner", "barn_id": "barn-gm", "account_status": status})
    if connected:
        await db[inbox_gmail.CONNECTIONS].insert_one({
            "id": f"conn-{uid}", "user_id": uid, "status": "active", "refresh_token_envelope": dict(ENVELOPE),
            "recurrence": {"enabled": True, "state": "on"}})
        await db[inbox_gmail.CANDIDATES].insert_one({"id": f"cand-{uid}", "connection_id": f"conn-{uid}"})
    return await db.users.find_one({"id": uid}, {"_id": 0})


async def _connection(db, uid="gm-1"):
    return await db[inbox_gmail.CONNECTIONS].find_one({"user_id": uid}, {"_id": 0})


def test_deleting_an_account_revokes_its_gmail_connection_with_the_switch_off():
    async def check(db):
        user = await _seed(db)
        await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        conn = await _connection(db)
        assert conn["status"] == "revoked" and conn["status_reason"] == "account_deleted"
        assert "refresh_token_envelope" not in conn and conn["recurrence"]["enabled"] is False
        assert conn["revocation_confirmed"] is False, "no Google client configured, so unconfirmed"
        assert await db[inbox_gmail.CANDIDATES].count_documents({}) == 0
        stored = await db.users.find_one({"id": "gm-1"})
        assert al.GMAIL_STEP not in (stored.get("deletion_cleanup_incomplete") or [])
    run_db(check)


def test_an_account_without_a_connection_is_deleted_with_no_gmail_step_recorded():
    async def check(db):
        user = await _seed(db, connected=False)
        await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        stored = await db.users.find_one({"id": "gm-1"})
        assert stored["account_status"] == "deleted"
        assert "deletion_cleanup_incomplete" not in stored
        assert await db[inbox_gmail.CONNECTIONS].count_documents({}) == 0
    run_db(check)


def test_a_failed_revoke_does_not_stop_deletion_and_the_reconcile_script_finishes_it(monkeypatch):
    real = inbox_gmail.revoke_for_user

    async def store_down(db, user_id):
        raise RuntimeError("synthetic database failure")

    async def check(db):
        user = await _seed(db)
        await _seed(db, uid="gm-live")  # a current account's connection is never touched
        monkeypatch.setattr(inbox_gmail, "revoke_for_user", store_down)
        await al.anonymize_and_deactivate_user(db, user, performed_by=user)
        stored = await db.users.find_one({"id": "gm-1"})
        assert stored["account_status"] == "deleted", "the deletion itself completes"
        assert stored["deletion_cleanup_incomplete"] == [al.GMAIL_STEP]
        assert (await _connection(db))["status"] == "active"

        monkeypatch.setattr(inbox_gmail, "revoke_for_user", real)
        lines = []
        dry = await reconcile_grant_access.run(db, apply=False, out=lines.append)
        assert dry["gmail"] == {"open_connections": 1, "revoked": 0, "failed": 0}
        assert "unrevoked Gmail connections of deleted accounts: 1" in lines
        assert (await _connection(db))["status"] == "active", "a dry run writes nothing"

        applied = await reconcile_grant_access.run(db, apply=True, reason="finish gmail revoke", out=lines.append)
        assert applied["gmail"] == {"open_connections": 1, "revoked": 1, "failed": 0}
        conn = await _connection(db)
        assert conn["status"] == "revoked" and "refresh_token_envelope" not in conn
        assert al.GMAIL_STEP not in ((await db.users.find_one({"id": "gm-1"})).get("deletion_cleanup_incomplete") or [])
        assert (await _connection(db, "gm-live"))["status"] == "active"
        assert (await al.revoke_gmail_of_deleted_accounts(db))["open_connections"] == 0, "nothing left to finish"
    run_db(check)


def test_only_deleted_accounts_are_swept_not_suspended_or_disabled_ones():
    async def check(db):
        for uid, status in (("gm-sus", "suspended"), ("gm-dis", "disabled"), ("gm-del", "deleted")):
            await _seed(db, uid=uid, status=status)
        result = await al.revoke_gmail_of_deleted_accounts(db)
        assert result == {"open_connections": 1, "revoked": 1, "failed": 0}
        assert (await _connection(db, "gm-del"))["status"] == "revoked"
        assert (await _connection(db, "gm-sus"))["status"] == "active"
        assert (await _connection(db, "gm-dis"))["status"] == "active"
    run_db(check)


def test_a_connection_marked_revoked_that_still_holds_a_token_is_finished():
    async def check(db):
        await _seed(db, uid="gm-env", status="deleted")
        await db[inbox_gmail.CONNECTIONS].update_one({"user_id": "gm-env"}, {"$set": {"status": "revoked"}})
        assert (await al.revoke_gmail_of_deleted_accounts(db, apply=False))["open_connections"] == 1
        await al.revoke_gmail_of_deleted_accounts(db)
        assert "refresh_token_envelope" not in await _connection(db, "gm-env")
    run_db(check)


def test_a_revoke_that_stopped_before_removing_candidates_is_finished_and_its_flag_cleared():
    async def check(db):
        await _seed(db, uid="gm-half", status="deleted")
        # The connection was marked and its token removed, then the candidate delete failed.
        await db[inbox_gmail.CONNECTIONS].update_one({"user_id": "gm-half"}, {
            "$set": {"status": "revoked", "status_reason": "account_deleted"},
            "$unset": {"refresh_token_envelope": ""}})
        await db.users.update_one({"id": "gm-half"}, {"$set": {"deletion_cleanup_incomplete": [al.GMAIL_STEP]}})
        assert (await al.revoke_gmail_of_deleted_accounts(db))["revoked"] == 1
        assert await db[inbox_gmail.CANDIDATES].count_documents({"connection_id": "conn-gm-half"}) == 0
        stored = await db.users.find_one({"id": "gm-half"})
        assert al.GMAIL_STEP not in stored["deletion_cleanup_incomplete"]
        assert (await al.revoke_gmail_of_deleted_accounts(db, apply=False))["open_connections"] == 0
    run_db(check)


def test_one_failing_account_does_not_stop_the_others_or_the_script_summary(monkeypatch):
    real = inbox_gmail.revoke_for_user

    async def one_fails(db, user_id):
        if user_id == "gm-bad":
            raise RuntimeError("synthetic database failure")
        await real(db, user_id)

    async def check(db):
        await _seed(db, uid="gm-bad", status="deleted")
        await _seed(db, uid="gm-good", status="deleted")
        monkeypatch.setattr(inbox_gmail, "revoke_for_user", one_fails)
        lines = []
        applied = await reconcile_grant_access.run(db, apply=True, reason="finish gmail revoke", out=lines.append)
        assert applied["gmail"] == {"open_connections": 2, "revoked": 1, "failed": 1}
        assert lines[-1].startswith("APPLIED:") and "1 Gmail connection(s) failed" in lines[-1]
        assert (await _connection(db, "gm-good"))["status"] == "revoked"
        assert (await _connection(db, "gm-bad"))["status"] == "active"
    run_db(check)
