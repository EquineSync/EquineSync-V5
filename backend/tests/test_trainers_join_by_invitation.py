"""Founder 15 Nov 2026 (21n): "only invites go from Barn -> Trainer". A trainer joins a barn only by that barn's
invitation. Sent as the screen sends it (the barn_join and barn_join_review editor commands, with their receipts), and
through the real app for the invitation that answers an old request. Real MongoDB."""
from __future__ import annotations

from _signup_fixtures import presented_versions

import httpx
import pytest

from core import barn_joining as bj
from test_care_editor_recovery import run_db
from test_transition_editor_recovery import app, command

TRAINER = {"id": "trainer_private", "role": "trainer", "email": "trainer@example.com", "full_name": "Private Trainer",
           **bj.signup_workspace_fields({"id": "trainer_private"})}


async def _seed(db):
    await db.users.insert_many([dict(TRAINER), {"id": "manager", "role": "barn_manager", "barn_id": "source"}])
    await db.barns.insert_one({"id": "source", "name": "Synthetic Source", "status": "active"})


async def _receipt(client, name, action, key="transition-request"):
    got = await client.get(f"/editor-commands/care_editor_{name}/{action}/{key}")
    return got.status_code, (got.json() if got.headers.get("content-type", "").startswith("application/json") else None)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("role", ["trainer", "horse_owner", "rider", "parent"])
def test_every_roles_request_through_the_screen_is_refused_before_any_receipt(_require_mongo, role):
    """Founder 15 Nov 2026 (21n, 11:20Z): "No profile type may ask to join a barn." The same words for every role."""
    async def check(db):
        await _seed(db)
        await db.users.update_one({"id": "trainer_private"}, {"$set": {"role": role}})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db, "trainer_private")), base_url="http://test") as c:
            response, _ = await command(c, "barn_join", "request", "trainer_private", {"barn_id": "source", "message": None})
            # Refused before the claim: the editor's own rejection, never a held receipt.
            assert (response.status_code, response.json()["detail"]) == (403, {
                "code": "editor_command_rejected",
                "message": "This account joins a barn by the barn's own invitation. Ask the barn to invite you by email."})
            status, body = await _receipt(c, "barn_join", "request")
            assert status == 404, (status, body)                     # no receipt at all: refused before the claim
        assert await db.barn_join_requests.count_documents({}) == 0
    run_db(check)


@pytest.mark.requires_mongo
def test_approving_an_old_trainer_request_through_the_screen_is_refused_before_any_receipt(_require_mongo):
    async def check(db):
        await _seed(db)
        await db.barn_join_requests.insert_one({"id": "bjr_old", "barn_id": "source", "user_id": "trainer_private",
                                                 "role": "trainer", "status": "pending", "created_at": "2026-11-10T00:00:00+00:00"})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db, "manager")), base_url="http://test") as c:
            response, _ = await command(c, "barn_join_review", "approve", "bjr_old", {"confirmed": True})
            assert (response.status_code, response.json()["detail"]) == (409, {
                "code": "editor_command_rejected", "message": bj.APPROVE_REFUSED})
            status, body = await _receipt(c, "barn_join_review", "approve")
            assert status == 404, (status, body)                     # no receipt at all: refused before the claim
            declined, _ = await command(c, "barn_join_review", "decline", "bjr_old", {"confirmed": True}, key="decline-request")
            assert declined.status_code == 200, declined.text
        assert (await db.barn_join_requests.find_one({"id": "bjr_old"}))["status"] == "declined"
        assert (await db.users.find_one({"id": "trainer_private"}))["barn_id"] != "source"
    run_db(check)


def test_the_barns_invitation_withdraws_the_trainers_old_request_to_that_barn(client, isolated_app_database, monkeypatch):
    from core.auth import hash_pwd
    from test_c103_minor_owner_writes import BARN, _headers, _seed as seed_barn
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = isolated_app_database
    seed_barn(db, client)
    db.users.insert_one({**bj.signup_workspace_fields({"id": "t_old"}), "id": "t_old", "email": "old-trainer@example.com",
                         "full_name": "Old Trainer", "role": "trainer", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult", "password_hash": hash_pwd("trainer-pass-123")})
    db.barn_join_requests.insert_many([
        {"id": "bjr_here", "barn_id": BARN, "user_id": "t_old", "role": "trainer", "status": "pending", "created_at": "2026-11-10T00:00:00+00:00"},
        {"id": "bjr_elsewhere", "barn_id": "barn_elsewhere", "user_id": "t_old", "role": "trainer", "status": "pending", "created_at": "2026-11-10T00:00:00+00:00"},
    ])
    made = client.post("/api/invites", headers=_headers("manager", "barn_manager"),
                       json={"email": "old-trainer@example.com", "role": "trainer", "barn_id": BARN})
    assert made.status_code in (200, 201), made.text
    token = made.json()["dev_accept_url"].split("token=", 1)[1]
    assert client.post("/api/invites/accept", json={**presented_versions(), "accept_terms": True, "accept_privacy": True, "token": token, "password": "trainer-pass-123"}).status_code == 200
    assert db.barn_join_requests.find_one({"id": "bjr_here"})["status"] == "withdrawn"
    assert db.barn_join_requests.find_one({"id": "bjr_elsewhere"})["status"] == "pending"     # another barn's: left


@pytest.mark.requires_mongo
def test_approving_through_the_screen_a_request_made_as_a_rider_by_someone_now_a_trainer_leaves_no_receipt(_require_mongo):
    """Review of #1479: the editor validator reads the person's role now, so this is refused before the receipt is
    claimed, not later inside decide."""
    async def check(db):
        await _seed(db)
        await db.barn_join_requests.insert_one({"id": "bjr_rider", "barn_id": "source", "user_id": "trainer_private",
                                                 "role": "rider", "status": "pending", "created_at": "2026-11-10T00:00:00+00:00"})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db, "manager")), base_url="http://test") as c:
            response, _ = await command(c, "barn_join_review", "approve", "bjr_rider", {"confirmed": True})
            assert (response.status_code, response.json()["detail"]) == (409, {
                "code": "editor_command_rejected", "message": bj.APPROVE_REFUSED})
            status, body = await _receipt(c, "barn_join_review", "approve")
            assert status == 404, (status, body)
        assert (await db.barn_join_requests.find_one({"id": "bjr_rider"}))["status"] == "pending"
    run_db(check)


@pytest.mark.requires_mongo
def test_approving_through_the_screen_a_request_from_someone_now_a_groom_uses_words_that_name_nothing_of_them(_require_mongo):
    """Lead, 15 Nov 2026: refused before the receipt is claimed, in the barn's words for a person who is neither a
    trainer nor a role that may ask."""
    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "groom_now", "role": "groom", "email": "groom@example.com", "full_name": "Groom",
                                   **bj.signup_workspace_fields({"id": "groom_now"})})
        await db.barn_join_requests.insert_one({"id": "bjr_groom", "barn_id": "source", "user_id": "groom_now",
                                                 "role": "rider", "status": "pending", "created_at": "2026-11-10T00:00:00+00:00"})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db, "manager")), base_url="http://test") as c:
            response, _ = await command(c, "barn_join_review", "approve", "bjr_groom", {"confirmed": True})
            assert (response.status_code, response.json()["detail"]) == (409, {
                "code": "editor_command_rejected", "message": bj.APPROVE_REFUSED_OTHER})
            status, body = await _receipt(c, "barn_join_review", "approve")
            assert status == 404, (status, body)
        assert (await db.barn_join_requests.find_one({"id": "bjr_groom"}))["status"] == "pending"
    run_db(check)


@pytest.mark.requires_mongo
def test_approving_through_the_screen_a_request_from_someone_who_has_since_joined_a_barn_is_refused_before_the_claim(
        _require_mongo):
    """Review of #1479: a rider whose request was left pending after they joined a barn another way (an owner-record
    link, a horse move, another barn's invitation) used to show Approve and fail after the claim, leaving the form
    stuck. Now refused before the receipt is claimed, in words that name nothing about their account."""
    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "rider_moved", "role": "rider", "email": "moved@example.com",
                                   "full_name": "Moved Rider", "barn_id": "elsewhere", "workspace": bj.WORKSPACE_BARN})
        await db.barn_join_requests.insert_one({"id": "bjr_moved", "barn_id": "source", "user_id": "rider_moved",
                                                 "role": "rider", "status": "pending", "created_at": "2026-11-10T00:00:00+00:00"})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(db, "manager")), base_url="http://test") as c:
            listed = await c.get("/barn-join-requests")
            assert listed.status_code == 200, listed.text
            [row] = listed.json()["pending"]
            assert (row["approvable"], row["not_approvable_note"]) == (False, bj.APPROVE_REFUSED_OTHER)
            response, _ = await command(c, "barn_join_review", "approve", "bjr_moved", {"confirmed": True})
            assert (response.status_code, response.json()["detail"]) == (409, {
                "code": "editor_command_rejected", "message": bj.APPROVE_REFUSED_OTHER})
            status, body = await _receipt(c, "barn_join_review", "approve")
            assert status == 404, (status, body)                     # no receipt at all: refused before the claim
        assert (await db.barn_join_requests.find_one({"id": "bjr_moved"}))["status"] == "pending"
        assert (await db.users.find_one({"id": "rider_moved"}))["barn_id"] == "elsewhere"
    run_db(check)
