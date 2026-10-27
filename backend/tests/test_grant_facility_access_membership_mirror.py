"""Granting facility access refreshes the membership mirror at once.

Before this fix the route changed `users.role` and `users.barn_id` and left
`account_memberships` naming the old role and workspace until the next
restart, so membership-based checks and cohorts missed the new barn manager.
Real MongoDB, in process.
"""
from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from privileged_session_support import proven_verdict
from test_care_editor_recovery import run_db
from core.account_memberships import compatibility_key_for_user
from routes import admin_billing

SUPER = {"id": "plat-mirror", "role": "admin", "platform_role": "super_admin",
         "barn_id": "platform", "_privileged_session": proven_verdict()}


@pytest.fixture(autouse=True)
def _quiet_route_audit(monkeypatch):
    async def noop(**kwargs):
        return None
    monkeypatch.setattr(admin_billing, "audit_record", noop)


def _app(db):
    async def get_user():
        return dict(SUPER)
    app = FastAPI()
    app.include_router(admin_billing.build_router(db=db, get_current_user=get_user), prefix="/api")
    return app


async def _grant(db, user_id, body):
    transport = httpx.ASGITransport(app=_app(db))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post(f"/api/admin/users/{user_id}/grant-facility-access", json=body)


async def _mirror(db, user_id):
    return await db.account_memberships.find_one(
        {"compatibility_key": compatibility_key_for_user({"id": user_id})}, {"_id": 0})


async def _seed(db, *, workspace=None, barn_id="acct_owner_private1", role="barn_owner"):
    user = {"id": "u-target", "email": "target@example.com", "role": role, "role_status": "approved",
            "barn_id": barn_id, "account_status": "active"}
    if workspace:
        user["workspace"] = workspace
    await db.users.insert_one(dict(user))
    await db.barns.insert_one({"id": "barn-new", "name": "Synthetic barn", "status": "active"})
    return user


def test_a_private_workspace_account_moves_into_the_barn_and_the_mirror_follows():
    async def check(db):
        from core.account_memberships import backfill_account_memberships_from_users
        user = await _seed(db, workspace="private")
        await backfill_account_memberships_from_users(db, users=[user])
        before = await _mirror(db, "u-target")
        # A private workspace is a personal account with no barn in the mirror.
        assert (before["account_id"], before["barn_id"], before["role"]) == ("acct_owner_private1", None, "barn_owner")

        r = await _grant(db, "u-target", {"barn_id": "barn-new"})
        assert r.status_code == 200, r.text

        stored = await db.users.find_one({"id": "u-target"}, {"_id": 0})
        assert (stored["role"], stored["barn_id"], stored["workspace"]) == ("barn_manager", "barn-new", "barn")
        assert stored["previous_workspace_id"] == "acct_owner_private1"
        after = await _mirror(db, "u-target")
        assert (after["barn_id"], after["role"], after["membership_status"]) == ("barn-new", "barn_manager", "active")
        assert after["account_type"] != before["account_type"], "the row is now a facility membership"
        assert after["id"] == before["id"], "the mirror row keeps its identity"
        assert await db.account_memberships.count_documents({"user_id": "u-target"}) == 1
    run_db(check)


def test_a_barn_account_keeps_its_workspace_and_gets_a_mirror_row_when_it_had_none():
    async def check(db):
        await _seed(db, workspace="barn", barn_id="barn-old", role="trainer")
        r = await _grant(db, "u-target", {"barn_id": "barn-new"})
        assert r.status_code == 200, r.text

        stored = await db.users.find_one({"id": "u-target"}, {"_id": 0})
        assert stored["workspace"] == "barn" and "previous_workspace_id" not in stored
        after = await _mirror(db, "u-target")
        assert (after["barn_id"], after["role"]) == ("barn-new", "barn_manager")
    run_db(check)


def test_a_newly_created_barn_is_mirrored_too():
    async def check(db):
        await _seed(db, workspace="private")
        r = await _grant(db, "u-target", {"create_new_barn": True, "new_barn_name": "Synthetic Acres"})
        assert r.status_code == 200, r.text
        after = await _mirror(db, "u-target")
        assert after["barn_id"] == r.json()["barn_id"] and after["role"] == "barn_manager"
    run_db(check)


@pytest.mark.parametrize("body", [{}, {"barn_id": "missing-barn"}])
def test_a_refused_grant_changes_neither_the_user_nor_the_mirror(body):
    async def check(db):
        await _seed(db, workspace="private")
        r = await _grant(db, "u-target", body)
        assert r.status_code in (400, 404), r.text
        stored = await db.users.find_one({"id": "u-target"}, {"_id": 0})
        assert (stored["role"], stored["barn_id"], stored["workspace"]) == ("barn_owner", "acct_owner_private1", "private")
        assert await db.account_memberships.count_documents({"user_id": "u-target"}) == 0
    run_db(check)


def test_an_account_granted_before_the_fix_is_moved_into_its_barn_on_a_repeat_grant():
    async def check(db):
        from core.account_memberships import backfill_account_memberships_from_users
        user = await _seed(db, workspace="private", barn_id="barn-new", role="barn_manager")
        await backfill_account_memberships_from_users(db, users=[user])
        assert (await _mirror(db, "u-target"))["barn_id"] is None
        r = await _grant(db, "u-target", {"barn_id": "barn-new"})
        assert r.status_code == 200 and r.json()["noop"] is True, r.text
        stored = await db.users.find_one({"id": "u-target"}, {"_id": 0})
        assert stored["workspace"] == "barn" and "previous_workspace_id" not in stored
        assert (await _mirror(db, "u-target"))["barn_id"] == "barn-new"
    run_db(check)


def test_a_repeat_grant_for_a_barn_account_writes_nothing():
    async def check(db):
        await _seed(db, workspace="barn", barn_id="barn-new", role="barn_manager")
        r = await _grant(db, "u-target", {"barn_id": "barn-new"})
        assert r.status_code == 200 and r.json()["noop"] is True, r.text
        assert await db.account_memberships.count_documents({"user_id": "u-target"}) == 0
    run_db(check)
