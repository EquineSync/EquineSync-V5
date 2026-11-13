"""Add People: a resend or withdrawal refused before it starts is released, not held (Facilities, 7 Nov 2026).

The invitation action editor re-reads the list after the receipt is claimed. When another manager withdrew the
invitation, or the list changed, in between, that refusal used to leave the receipt pending for good and every later
action on the page off. Those checks only read, so the receipt now says nothing was saved. Once resend_invite or
revoke_invite starts (a new token, an email, a status change), any refusal stays held, as does a 5xx and a create.
Real app and MongoDB.
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from core.auth import create_token

BARN = "barn_invrel"
HELD = "This action is not yet confirmed. Check its receipt; do not repeat it."


def h(user="mgr_a"):
    return {"Authorization": f"Bearer {create_token(user, 'barn_manager', BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Invite Barn", "status": "active"})
    for uid in ("mgr_a", "mgr_b"):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": "barn_manager",
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    soon = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
    db.invites.insert_one({"id": "inv_1", "barn_id": BARN, "email": "owner@example.test", "full_name": "Owner", "role": "horse_owner",
                           "status": "pending", "invited_by_id": "mgr_a", "token_hash": "old", "expires_at": soon,
                           "created_at": "2026-11-01T00:00:00+00:00"})
    return db


def act(client, action, rid, adapter="workspace_invite_action", data=None, user="mgr_a"):
    version = client.get(f"/api/editor-sources/{adapter}", params={"subject_id": BARN}, headers=h(user)).json()["source_version"]
    return client.post(f"/api/editor-commands/{adapter}/{action}", headers=h(user), json={
        "request_id": rid, "base_version": version,
        "context": {"subject_id": BARN, "record_id": None, "source_version": "everyday-editor:v1"},
        "data": data if data is not None else {"target_id": "inv_1"}})


def on_source_call(monkeypatch, call, change=None, error=None):
    """Run the real invitation read, but on the n-th call let another manager's change land first, or refuse.
    The calls: the page's source read (1), the preflight before the claim (2), execute's re-run preflight (3), its snapshot (4)."""
    from core import recovery_workspace
    real, calls = recovery_workspace.invitation_source, []
    async def wrapped(db, user):
        calls.append(1)
        if len(calls) == call:
            if error:
                raise error
            if change:
                await change(db)
        return await real(db, user)
    monkeypatch.setattr(recovery_workspace, "invitation_source", wrapped)


async def withdrawn_by_b(db):  # what manager B's withdrawal writes
    await db.invites.update_one({"id": "inv_1"}, {"$set": {"status": "revoked", "revoked_by": "mgr_b"}})


def released(response, db, client, action, rid):
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["state"], body["rejection_code"], body["requires_source_review"]) == ("rejected", "module_action_not_applied", True)
    assert db.registered_editor_command_receipts.find_one({"request_id": rid})["state"] == "rejected"
    again = client.get(f"/api/editor-commands/workspace_invite_action/{action}/{rid}", headers=h())
    assert again.json()["rejection_code"] == "module_action_not_applied"  # a lost response finds it too
    return body


def held(response, db, rid):
    assert response.status_code >= 400, response.text
    assert db.registered_editor_command_receipts.find_one({"request_id": rid})["state"] == "pending"


@pytest.mark.parametrize("call", [3, 4])  # after the page's source read and the preflight: execute's re-run preflight, then its snapshot
def test_another_manager_withdrawing_it_mid_resend_is_released_and_nothing_is_sent(client, db, monkeypatch, call):
    on_source_call(monkeypatch, call, change=withdrawn_by_b)
    body = released(act(client, "resend", f"race-resend-{call}"), db, client, "resend", f"race-resend-{call}")
    assert "changed" in body["message"]
    invite = db.invites.find_one({"id": "inv_1"})
    assert (invite["status"], invite["token_hash"], invite.get("sends")) == ("revoked", "old", None)  # no new link, no email


def test_a_withdrawal_whose_list_changed_is_released(client, db, monkeypatch):
    async def renamed(db):
        await db.invites.update_one({"id": "inv_1"}, {"$set": {"full_name": "Owner Two"}})
    on_source_call(monkeypatch, 4, change=renamed)
    released(act(client, "revoke", "race-revoke"), db, client, "revoke", "race-revoke")
    assert db.invites.find_one({"id": "inv_1"})["status"] == "pending"
    after = act(client, "revoke", "race-revoke-2")  # the page is free: the next action completes
    assert after.status_code == 200 and after.json()["state"] == "completed", after.text
    assert db.invites.find_one({"id": "inv_1"})["status"] == "revoked"


def test_both_managers_through_the_api_one_withdraws_and_the_other_is_refused_before_the_claim(client, db):
    # B's withdrawal lands before A presses Send again: A's stale list is refused before any receipt, as before.
    version_a = client.get("/api/editor-sources/workspace_invite_action", params={"subject_id": BARN}, headers=h("mgr_a")).json()["source_version"]
    assert act(client, "revoke", "b-withdraws", user="mgr_b").json()["state"] == "completed"
    stale = client.post("/api/editor-commands/workspace_invite_action/resend", headers=h("mgr_a"), json={
        "request_id": "a-resends", "base_version": version_a,
        "context": {"subject_id": BARN, "record_id": None, "source_version": "everyday-editor:v1"}, "data": {"target_id": "inv_1"}})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "editor_command_rejected"
    assert db.registered_editor_command_receipts.find_one({"request_id": "a-resends"}) is None


def test_a_refusal_inside_resend_once_it_started_stays_held(client, db, monkeypatch):
    # The snapshot passes; the withdrawal lands as resend_invite begins, so its own check refuses. That is inside the
    # step that writes, so it is held, as the boundary says.
    from core import recovery_workspace
    real, calls = recovery_workspace.invitation_source, []
    async def snapshot_then_withdraw(db, user):
        calls.append(1)
        rows = await real(db, user)
        if len(calls) == 4:
            await withdrawn_by_b(db)
        return rows
    monkeypatch.setattr(recovery_workspace, "invitation_source", snapshot_then_withdraw)
    held(act(client, "resend", "inside-resend"), db, "inside-resend")
    assert client.get("/api/editor-commands/workspace_invite_action/resend/inside-resend", headers=h()).json()["message"] == HELD


def test_a_refusal_after_the_resend_wrote_stays_held(client, db, monkeypatch):
    # The mail must go for the guardian step to run (R1: copies follow only a send that wasn't refused). With
    # conftest's placeholder key the provider refuses it, so blank the key: the mailer then logs and reports dev_logged.
    monkeypatch.setenv("RESEND_API_KEY", "")
    from core import minor_communication
    async def refuse(*args, **kwargs):
        raise HTTPException(409, "after the email")
    monkeypatch.setattr(minor_communication, "tell_guardians_of_invite", refuse)
    held(act(client, "resend", "after-write"), db, "after-write")
    assert db.invites.find_one({"id": "inv_1"})["token_hash"] != "old"  # the new link was written


def test_a_server_error_before_resend_stays_held(client, db, monkeypatch):
    on_source_call(monkeypatch, 4, error=HTTPException(503, "unavailable"))
    held(act(client, "resend", "server-error"), db, "server-error")


def test_a_create_refused_after_its_claim_is_not_released(client, db, monkeypatch):
    on_source_call(monkeypatch, 3, error=HTTPException(409, "Invitations changed."))
    response = act(client, "create", "create-held", adapter="workspace_invite",
                   data={"email": "new.person@example.com", "full_name": "New", "role": "horse_owner"})
    held(response, db, "create-held")
