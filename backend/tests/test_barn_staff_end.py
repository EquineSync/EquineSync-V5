"""A barn ends one person's staff membership there (FF-22-R008; Identity).

Founder decision, 2026-10-31T10:24Z: a home-barn staff member moves to a private workspace of their
own, keeping their login and history; nothing is deleted. A member whose home is elsewhere loses only
this barn. Grants follow the 25 Oct 2026 grantor rule, scoped to the barn. Dormant behind
IDENTITY_FEATURES=barn_staff_end.
"""
from __future__ import annotations

import asyncio
import os

import pytest

from core import barn_staff_end as bse

BARN, OTHER = "barn-end-a", "barn-end-b"
MGR = {"id": "mgr-e", "role": "barn_manager", "barn_id": BARN, "full_name": "Mo"}


def _motor(sync_db):
    from motor.motor_asyncio import AsyncIOMotorClient
    return AsyncIOMotorClient(os.environ["MONGO_URL"])[sync_db.name]


def _end(sync_db, person_id, actor=MGR, reason="Left the barn", barn=BARN):
    async def run():
        db = _motor(sync_db)
        person = await db.users.find_one({"id": person_id}, {"_id": 0})
        return await bse.end_barn_staff_membership(db, person=person, barn_id=barn, actor=actor, reason=reason)
    return asyncio.run(run())


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "barn_staff_end")
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "Alder", "owner_user_id": "owner-e"}, {"id": OTHER, "name": "Birch"}])
    d.users.insert_many([
        {"id": "mgr-e", "role": "barn_manager", "barn_id": BARN, "workspace": "barn", "email": "mgr-e@example.test"},
        {"id": "groom-h", "role": "groom", "barn_id": BARN, "workspace": "barn", "email": "groom-h@example.test",
         "session_version": 2},
        {"id": "trainer-2", "role": "trainer", "barn_id": OTHER, "workspace": "barn", "email": "trainer-2@example.test"},
        {"id": "owner-e", "role": "barn_owner", "barn_id": BARN, "workspace": "barn", "email": "owner-e@example.test"},
    ])
    d.account_memberships.insert_many([
        {"id": "m-groom-mirror", "user_id": "groom-h", "barn_id": BARN, "account_id": BARN, "source": "users_mirror",
         "role": "groom", "membership_status": "active", "account_type": "facility"},
        {"id": "m-groom-inv", "user_id": "groom-h", "barn_id": BARN, "account_id": BARN, "source": "invite",
         "role": "groom", "membership_status": "active", "account_type": "facility"},
        {"id": "m-tr2-here", "user_id": "trainer-2", "barn_id": BARN, "account_id": BARN, "source": "invite",
         "role": "trainer", "membership_status": "active", "account_type": "facility"},
        {"id": "m-tr2-rider", "user_id": "trainer-2", "barn_id": BARN, "account_id": BARN, "source": "invite",
         "role": "rider", "membership_status": "active", "account_type": "facility"},
    ])
    d.refresh_tokens.insert_one({"user_id": "groom-h", "revoked": False, "token_hash": "x"})
    return d


def test_switched_off_it_does_nothing(db, monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "")
    with pytest.raises(bse.BarnStaffEndDisabled):
        _end(db, "groom-h")
    assert db.account_memberships.find_one({"id": "m-groom-inv"})["membership_status"] == "active"


def test_only_this_barns_management_may_end_and_never_itself_or_the_owner(db):
    with pytest.raises(PermissionError):
        _end(db, "groom-h", actor={"id": "trainer-2", "role": "trainer", "barn_id": BARN})
    with pytest.raises(PermissionError):
        _end(db, "groom-h", actor={"id": "mgr-x", "role": "barn_manager", "barn_id": OTHER})
    with pytest.raises(PermissionError):
        _end(db, "mgr-e")
    with pytest.raises(PermissionError):
        _end(db, "owner-e")
    with pytest.raises(ValueError):
        _end(db, "groom-h", reason="  ")


def test_a_home_barn_staff_member_moves_to_a_private_workspace_and_keeps_the_login(db):
    out = _end(db, "groom-h")
    assert (out["outcome"], out["membership_here"], out["moved_to_private_workspace"], out["sessions_ended"]) == (
        "ended", "home_barn", True, True)
    user = db.users.find_one({"id": "groom-h"})
    assert user["workspace"] == "private" and user["barn_id"] != BARN and user["previous_workspace_id"] == BARN
    assert user["role"] == "groom" and user.get("password_hash", "kept") is not None  # login kept, nothing deleted
    assert user["session_version"] == 3
    assert db.refresh_tokens.find_one({"user_id": "groom-h"})["revoked"] is True
    inv = db.account_memberships.find_one({"id": "m-groom-inv"})
    assert inv["membership_status"] == "ended" and inv["ended_reason"] == "staff_ended_by_barn"
    assert inv["ended_by"] == {"user_id": "mgr-e", "role": "barn_manager"} and inv["ended_at"]
    mirror = db.account_memberships.find_one({"user_id": "groom-h", "source": "users_mirror"})
    assert mirror.get("barn_id") in (None, user["barn_id"]) and mirror.get("barn_id") != BARN


def test_a_second_barn_member_loses_only_this_barns_staff_rows(db):
    out = _end(db, "trainer-2")
    assert (out["membership_here"], out["moved_to_private_workspace"], out["sessions_ended"]) == ("second_barn", False, False)
    assert out["ended_membership_ids"] == ["m-tr2-here"]
    assert db.account_memberships.find_one({"id": "m-tr2-here"})["membership_status"] == "ended"
    assert db.account_memberships.find_one({"id": "m-tr2-rider"})["membership_status"] == "active"  # not staff
    assert db.users.find_one({"id": "trainer-2"})["barn_id"] == OTHER


def test_a_second_call_changes_nothing(db):
    _end(db, "trainer-2")
    again = _end(db, "trainer-2")
    assert again["outcome"] == "not_a_member" and again["ended_membership_ids"] == []


def test_a_later_invite_reactivates_the_same_row(db):
    from core.account_memberships import upsert_invite_membership
    _end(db, "trainer-2")

    async def reinvite():
        d = _motor(db)
        person = await d.users.find_one({"id": "trainer-2"}, {"_id": 0})
        await upsert_invite_membership(d, person, invite={"id": "inv-2", "role": "trainer", "barn_id": BARN},
                                       barn_id=BARN)
    asyncio.run(reinvite())
    row = db.account_memberships.find_one({"id": "m-tr2-here"})
    assert row["membership_status"] == "active" and "ended_at" not in row


def test_grants_in_this_barn_follow_the_grantor_rule_and_owner_grants_stay(db):
    db.barn_privilege_grants.insert_many([
        {"id": "g-recv", "barn_id": BARN, "kind": "invoice_authority", "grantee_user_id": "groom-h", "status": "active"},
        {"id": "g-cover", "barn_id": BARN, "kind": "lesson_cover", "grantor_user_id": "groom-h", "grantee_user_id": "x", "status": "active"},
        {"id": "g-gave-ia", "barn_id": BARN, "kind": "invoice_authority", "grantor_user_id": "groom-h", "grantee_user_id": "y", "status": "active"},
        {"id": "g-other", "barn_id": OTHER, "kind": "invoice_authority", "grantee_user_id": "groom-h", "status": "active"},
    ])
    db.trainer_billing_action_grants.insert_one({"id": "b-1", "barn_id": BARN, "grantor_user_id": "groom-h", "status": "active"})
    db.delegations.insert_one({"id": "d-1", "barn_id": BARN, "from_user_id": "groom-h", "to_user_id": "z", "status": "active"})
    db.horse_access_grants.insert_one({"id": "lease-1", "barn_id": BARN, "grant_type": "lessee", "granted_by_user_id": "groom-h",
                                       "grantee_user_id": "q", "status": "active"})
    out = _end(db, "groom-h")
    assert out["grants"] == {"staff_grants": 2, "billing_program_grants": 1, "delegations": 1}
    status = {g["id"]: g["status"] for g in db.barn_privilege_grants.find({})}
    assert status == {"g-recv": "revoked", "g-cover": "revoked", "g-gave-ia": "active", "g-other": "active"}
    assert db.trainer_billing_action_grants.find_one({"id": "b-1"})["status"] == "revoked"
    assert db.delegations.find_one({"id": "d-1"})["status"] == "revoked"
    assert db.horse_access_grants.find_one({"id": "lease-1"})["status"] == "active"  # owner horse grants untouched
