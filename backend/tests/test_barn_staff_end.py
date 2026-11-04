"""A barn ends one person's staff membership there (FF-22-R008; Identity).

Founder decisions: 2026-10-31T10:24Z, a home-barn staff member moves to a private workspace of their
own, keeping their login and history, nothing deleted; 2026-10-31T13:04Z, they keep their role there.
A member whose home is elsewhere loses only this barn. Grants follow the 25 Oct 2026 grantor rule,
scoped to the barn. Dormant behind IDENTITY_FEATURES=barn_staff_end.
"""
from __future__ import annotations

import asyncio
import os

import pytest

from core import barn_staff_end as bse
from core.barn_joining import private_workspace_id

BARN, OTHER = "barn-end-a", "barn-end-b"
MGR = {"id": "mgr-e", "role": "barn_manager", "barn_id": BARN, "full_name": "Mo"}


def _motor(sync_db):
    from motor.motor_asyncio import AsyncIOMotorClient
    return AsyncIOMotorClient(os.environ["MONGO_URL"])[sync_db.name]


def _end(sync_db, person_id, actor=MGR, reason="Left the barn", barn=BARN):
    async def run():
        return await bse.end_barn_staff_membership(_motor(sync_db), person={"id": person_id}, barn_id=barn,
                                                   actor=actor, reason=reason)
    return asyncio.run(run())


def _staff_row(mid, uid, barn, role, status="active", source="invite"):
    return {"id": mid, "user_id": uid, "barn_id": barn, "account_id": barn, "source": source, "role": role,
            "membership_status": status, "account_type": "facility"}


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "barn_staff_end")
    d = isolated_app_database
    # As production writes them: the creator in created_by, no owner_user_id on a facility barn.
    d.barns.insert_many([{"id": BARN, "name": "Alder", "created_by": "owner-e"}, {"id": OTHER, "name": "Birch"}])
    d.users.insert_many([
        {"id": "mgr-e", "role": "barn_manager", "barn_id": BARN, "workspace": "barn", "email": "mgr-e@example.test"},
        {"id": "mgr-2", "role": "barn_manager", "barn_id": BARN, "workspace": "barn", "email": "mgr-2@example.test"},
        {"id": "groom-h", "role": "groom", "barn_id": BARN, "workspace": "barn", "email": "groom-h@example.test",
         "session_version": 2, "password_hash": "$2b$12$kept"},
        {"id": "trainer-2", "role": "trainer", "barn_id": OTHER, "workspace": "barn", "email": "trainer-2@example.test",
         "session_version": 5},
        {"id": "owner-e", "role": "barn_owner", "barn_id": BARN, "workspace": "barn", "email": "owner-e@example.test"},
        {"id": "creator-mgr", "role": "barn_manager", "barn_id": OTHER, "workspace": "barn", "email": "c@example.test"},
    ])
    d.account_memberships.insert_many([
        _staff_row("m-groom-mirror", "groom-h", BARN, "groom", source="users_mirror"),
        _staff_row("m-groom-inv", "groom-h", BARN, "groom"),
        _staff_row("m-tr2-here", "trainer-2", BARN, "trainer"),
        _staff_row("m-tr2-rider", "trainer-2", BARN, "rider"),
    ])
    d.refresh_tokens.insert_many([{"user_id": "groom-h", "revoked": False, "token_hash": "x"},
                                  {"user_id": "trainer-2", "revoked": False, "token_hash": "y"}])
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
    with pytest.raises(PermissionError):  # the owner by role, on a barn with no owner_user_id
        _end(db, "owner-e")
    with pytest.raises(ValueError):
        _end(db, "groom-h", reason="  ")
    # The creator by created_by, even with a manager role.
    db.barns.update_one({"id": BARN}, {"$set": {"created_by": "mgr-2"}})
    with pytest.raises(PermissionError):
        _end(db, "mgr-2")


def test_the_last_management_account_is_never_ended(db):
    db.users.update_one({"id": "owner-e"}, {"$set": {"account_status": "suspended"}})
    # mgr-2 is ended first while mgr-e is still there; then mgr-e would be the last and cannot end itself anyway,
    # so check from a third manager's side: with only mgr-2 left besides the actor, mgr-2 can be ended,
    # but an actor cannot leave the barn with no current management.
    assert _end(db, "mgr-2")["outcome"] == "ended"
    db.users.insert_one({"id": "mgr-3", "role": "admin", "barn_id": BARN, "workspace": "barn", "email": "m3@example.test",
                         "account_status": "suspended"})
    db.users.update_one({"id": "mgr-e"}, {"$set": {"account_status": "suspended"}})
    with pytest.raises(PermissionError):
        _end(db, "mgr-e", actor={"id": "mgr-3", "role": "admin", "barn_id": BARN})


def test_a_home_barn_staff_member_moves_to_a_private_workspace_and_keeps_login_role_and_history(db):
    out = _end(db, "groom-h")
    assert (out["outcome"], out["membership_here"], out["moved_to_private_workspace"], out["sessions_ended"]) == (
        "ended", "home_barn", True, True)
    user = db.users.find_one({"id": "groom-h"})
    assert user["workspace"] == "private" and user["barn_id"] == private_workspace_id({"id": "groom-h"})
    assert user["previous_workspace_id"] == BARN and user["staff_ended_from_barn_id"] == BARN
    assert user["role"] == "groom" and user["password_hash"] == "$2b$12$kept"  # role and login kept
    assert "staff_ended_by" not in user  # who ended it is in the audit row, not on their own account
    assert user["session_version"] == 3
    assert db.refresh_tokens.find_one({"user_id": "groom-h"})["revoked"] is True
    inv = db.account_memberships.find_one({"id": "m-groom-inv"})
    assert inv["membership_status"] == "ended" and inv["ended_reason"] == "staff_ended_by_barn" and inv["ended_at"]
    assert inv["ended_by"] == {"user_id": "mgr-e", "role": "barn_manager"} and "ended_note" not in inv
    mirrors = list(db.account_memberships.find({"user_id": "groom-h", "source": "users_mirror"}))
    assert len(mirrors) == 1
    assert mirrors[0].get("barn_id") is None and mirrors[0]["account_id"] == user["barn_id"]


def test_the_old_barn_is_no_longer_one_they_can_work_in(db):
    from core import active_barn
    _end(db, "groom-h")

    async def barns():
        d = _motor(db)
        return await active_barn.barns_for(d, await d.users.find_one({"id": "groom-h"}, {"_id": 0}))
    assert BARN not in {b.get("barn_id") or b.get("id") for b in asyncio.run(barns())}


def test_a_second_barn_member_loses_only_this_barns_staff_rows_and_keeps_their_sessions(db):
    out = _end(db, "trainer-2")
    assert (out["membership_here"], out["moved_to_private_workspace"], out["sessions_ended"]) == ("second_barn", False, False)
    assert out["ended_membership_ids"] == ["m-tr2-here"]
    assert db.account_memberships.find_one({"id": "m-tr2-here"})["membership_status"] == "ended"
    assert db.account_memberships.find_one({"id": "m-tr2-rider"})["membership_status"] == "active"  # not staff
    user = db.users.find_one({"id": "trainer-2"})
    assert user["barn_id"] == OTHER and user["session_version"] == 5
    assert db.refresh_tokens.find_one({"user_id": "trainer-2"})["revoked"] is False


def test_a_suspended_staff_row_is_ended_too(db):
    db.account_memberships.update_one({"id": "m-tr2-here"}, {"$set": {"membership_status": "suspended"}})
    assert _end(db, "trainer-2")["ended_membership_ids"] == ["m-tr2-here"]
    assert db.account_memberships.find_one({"id": "m-tr2-here"})["membership_status"] == "ended"


def test_a_second_call_changes_nothing(db):
    _end(db, "trainer-2")
    assert _end(db, "trainer-2")["outcome"] == "not_a_member"
    _end(db, "groom-h")
    db.refresh_tokens.insert_one({"user_id": "groom-h", "revoked": False, "token_hash": "new-sign-in"})
    assert _end(db, "groom-h")["outcome"] == "not_a_member"
    assert db.refresh_tokens.find_one({"token_hash": "new-sign-in"})["revoked"] is False  # their new session stays


def test_a_home_end_that_failed_after_the_move_is_finished_by_calling_again(db, monkeypatch):
    db.barn_privilege_grants.insert_one({"id": "g-recv", "barn_id": BARN, "kind": "invoice_authority",
                                         "grantee_user_id": "groom-h", "status": "active"})
    real = bse.backfill_account_memberships_from_users

    async def boom(*a, **k):
        raise RuntimeError("store down")
    monkeypatch.setattr(bse, "backfill_account_memberships_from_users", boom)
    with pytest.raises(RuntimeError):
        _end(db, "groom-h")
    assert db.users.find_one({"id": "groom-h"})["workspace"] == "private"  # the move happened
    assert db.barn_privilege_grants.find_one({"id": "g-recv"})["status"] == "active"  # the rest did not
    monkeypatch.setattr(bse, "backfill_account_memberships_from_users", real)
    out = _end(db, "groom-h")
    assert (out["outcome"], out["membership_here"]) == ("ended", "home_barn")
    assert db.barn_privilege_grants.find_one({"id": "g-recv"})["status"] == "revoked"
    assert db.account_memberships.find_one({"id": "m-groom-inv"})["membership_status"] == "ended"
    assert db.account_memberships.find_one({"user_id": "groom-h", "source": "users_mirror"}).get("barn_id") is None


def test_an_account_that_changed_before_the_move_is_left_alone(db, monkeypatch):
    real = bse.membership_here

    async def changed_meanwhile(d, person, barn_id):
        here = await real(d, person, barn_id)
        await d.users.update_one({"id": person["id"]}, {"$set": {"role": "trainer"}})  # a concurrent change
        return here
    monkeypatch.setattr(bse, "membership_here", changed_meanwhile)
    out = _end(db, "groom-h")
    assert out["outcome"] == "changed" and out["ended_membership_ids"] == []
    assert db.users.find_one({"id": "groom-h"})["workspace"] == "barn"
    assert db.account_memberships.find_one({"id": "m-groom-inv"})["membership_status"] == "active"


def test_a_legacy_home_staff_row_with_no_barn_id_is_handled(db):
    db.users.insert_one({"id": "legacy-g", "role": "groom", "email": "legacy@example.test"})  # resolves to "primary"
    db.users.insert_one({"id": "mgr-p", "role": "barn_manager", "email": "mp@example.test"})
    db.users.insert_one({"id": "mgr-p2", "role": "admin", "email": "mp2@example.test"})
    out = _end(db, "legacy-g", actor={"id": "mgr-p", "role": "barn_manager", "barn_id": "primary"}, barn="primary")
    assert (out["outcome"], out["moved_to_private_workspace"]) == ("ended", True)
    assert db.users.find_one({"id": "legacy-g"})["workspace"] == "private"


def test_a_later_invite_reactivates_the_same_row_without_the_old_ending(db):
    from core.account_memberships import upsert_invite_membership
    _end(db, "trainer-2")

    async def reinvite():
        d = _motor(db)
        person = await d.users.find_one({"id": "trainer-2"}, {"_id": 0})
        await upsert_invite_membership(d, person, invite={"id": "inv-2", "role": "trainer", "barn_id": BARN},
                                       barn_id=BARN)
    asyncio.run(reinvite())
    row = db.account_memberships.find_one({"id": "m-tr2-here"})
    assert row["membership_status"] == "active"
    assert not {"ended_at", "ended_reason", "ended_by"} & set(row)


def test_grants_in_this_barn_follow_the_grantor_rule_and_owner_grants_stay(db):
    db.barn_privilege_grants.insert_many([
        {"id": "g-recv", "barn_id": BARN, "kind": "invoice_authority", "grantee_user_id": "groom-h", "status": "active"},
        {"id": "g-pending", "barn_id": BARN, "kind": "lesson_cover", "grantee_user_id": "groom-h", "status": "pending"},
        {"id": "g-cover", "barn_id": BARN, "kind": "lesson_cover", "grantor_user_id": "groom-h", "grantee_user_id": "x", "status": "active"},
        {"id": "g-gave-ia", "barn_id": BARN, "kind": "invoice_authority", "grantor_user_id": "groom-h", "grantee_user_id": "y", "status": "active"},
        {"id": "g-other", "barn_id": OTHER, "kind": "invoice_authority", "grantee_user_id": "groom-h", "status": "active"},
    ])
    db.trainer_billing_action_grants.insert_many([
        {"id": "b-gave", "barn_id": BARN, "grantor_user_id": "groom-h", "status": "active"},
        {"id": "b-recv", "barn_id": BARN, "grantee_user_id": "groom-h", "status": "active"},
        {"id": "b-other", "barn_id": OTHER, "grantee_user_id": "groom-h", "status": "active"}])
    db.delegations.insert_many([
        {"id": "d-from", "barn_id": BARN, "from_user_id": "groom-h", "to_user_id": "z", "status": "active"},
        {"id": "d-to", "barn_id": BARN, "from_user_id": "z", "to_user_id": "groom-h", "status": "active"},
        {"id": "d-other", "barn_id": OTHER, "from_user_id": "groom-h", "to_user_id": "z", "status": "active"}])
    db.horse_access_grants.insert_one({"id": "lease-1", "barn_id": BARN, "grant_type": "lessee", "granted_by_user_id": "groom-h",
                                       "grantee_user_id": "q", "status": "active"})
    out = _end(db, "groom-h")
    assert out["grants"] == {"staff_grants": 3, "billing_program_grants": 2, "delegations": 2}
    status = {g["id"]: g["status"] for g in db.barn_privilege_grants.find({})}
    assert status == {"g-recv": "revoked", "g-pending": "revoked", "g-cover": "revoked", "g-gave-ia": "active",
                      "g-other": "active"}
    assert {g["id"]: g["status"] for g in db.trainer_billing_action_grants.find({})} == {
        "b-gave": "revoked", "b-recv": "revoked", "b-other": "active"}
    assert {g["id"]: g["status"] for g in db.delegations.find({})} == {
        "d-from": "revoked", "d-to": "revoked", "d-other": "active"}
    assert db.horse_access_grants.find_one({"id": "lease-1"})["status"] == "active"  # owner horse grants untouched


def test_the_guards_read_the_roles_held_in_this_barn_not_the_home_role(db):
    # A barn owner of another barn, invited here as a groom: ended here like any groom.
    db.users.insert_one({"id": "owner-elsewhere", "role": "barn_owner", "barn_id": OTHER, "workspace": "barn",
                         "email": "oe@example.test"})
    db.account_memberships.insert_one(_staff_row("m-oe-groom", "owner-elsewhere", BARN, "groom"))
    assert _end(db, "owner-elsewhere")["ended_membership_ids"] == ["m-oe-groom"]
    # A co-owner invited from elsewhere holds barn_owner here: refused.
    db.account_memberships.insert_one(_staff_row("m-co-owner", "trainer-2", BARN, "barn_owner"))
    with pytest.raises(PermissionError):
        _end(db, "trainer-2")


def test_a_co_manager_from_elsewhere_counts_for_the_last_management_check(db):
    db.account_memberships.insert_one(_staff_row("m-tr2-mgr", "trainer-2", BARN, "barn_manager"))
    for uid in ("owner-e", "mgr-2"):
        db.users.update_one({"id": uid}, {"$set": {"account_status": "suspended"}})
    # mgr-e (home) and trainer-2 (invited manager) are the current management; ending one leaves the other.
    assert _end(db, "trainer-2")["outcome"] == "ended"


def test_a_legacy_primary_manager_can_be_ended_while_another_legacy_manager_stays(db):
    db.users.insert_many([{"id": "lm-1", "role": "barn_manager", "email": "lm1@example.test"},
                          {"id": "lm-2", "role": "admin", "email": "lm2@example.test"},
                          {"id": "lm-3", "role": "barn_manager", "email": "lm3@example.test"}])
    out = _end(db, "lm-1", actor={"id": "lm-2", "role": "admin", "barn_id": "primary"}, barn="primary")
    assert (out["outcome"], out["moved_to_private_workspace"]) == ("ended", True)


def test_an_unknown_account_is_not_found(db):
    with pytest.raises(LookupError):
        _end(db, "nobody-here")


def test_a_resume_revokes_only_tokens_from_before_the_move(db, monkeypatch):
    real = bse.backfill_account_memberships_from_users
    import auth_security

    async def revoke_fails(*a, **k):
        raise RuntimeError("revoke down")
    monkeypatch.setattr(auth_security, "revoke_all_user_refresh_tokens", revoke_fails)
    with pytest.raises(RuntimeError):
        _end(db, "groom-h")
    monkeypatch.setattr(auth_security, "revoke_all_user_refresh_tokens", lambda *a, **k: None)
    assert db.refresh_tokens.find_one({"token_hash": "x"})["revoked"] is False  # the revoke failed
    db.refresh_tokens.update_one({"token_hash": "x"}, {"$set": {"session_version": 2}})
    db.refresh_tokens.insert_one({"user_id": "groom-h", "revoked": False, "token_hash": "fresh", "session_version": 3})
    assert _end(db, "groom-h")["outcome"] == "ended"
    assert db.refresh_tokens.find_one({"token_hash": "x"})["revoked"] is True
    assert db.refresh_tokens.find_one({"token_hash": "fresh"})["revoked"] is False
    assert real is bse.backfill_account_memberships_from_users


# Every collection end_barn_staff_membership writes (memberships, the account and its session version,
# refresh tokens, the three grant kinds, the audit trail). The read-only check must change none of them.
WRITTEN_BY_END = ("account_memberships", "users", "refresh_tokens", "barn_privilege_grants",
                  "trainer_billing_action_grants", "delegations", "horse_health_review_delegations", "audit_log")


def _snapshot(db):
    # The named collections only: the booted app's background jobs may write elsewhere in this
    # database during a test, which a whole-database snapshot would report as the check's write.
    return {name: sorted((repr(sorted(doc.items())) for doc in db[name].find({}, {"_id": 0})))
            for name in WRITTEN_BY_END}


def test_the_read_only_check_raises_the_same_refusals_and_writes_nothing(db):
    def check(person_id, actor=MGR, barn=BARN, reason=None):
        return asyncio.run(bse.check_barn_staff_end(_motor(db), person={"id": person_id}, barn_id=barn,
                                                    actor=actor, reason=reason))
    # Something in every collection the end would touch, so a stray write anywhere shows.
    db.barn_privilege_grants.insert_one({"id": "g-1", "barn_id": BARN, "kind": "invoice_authority",
                                         "grantee_user_id": "groom-h", "status": "active"})
    db.trainer_billing_action_grants.insert_one({"id": "b-1", "barn_id": BARN, "grantor_user_id": "groom-h",
                                                 "status": "active"})
    db.delegations.insert_one({"id": "d-1", "barn_id": BARN, "from_user_id": "groom-h", "to_user_id": "z",
                               "status": "active"})
    db.horse_health_review_delegations.insert_one({"id": "hrd-1", "barn_id": BARN, "delegate_user_id": "trainer-2", "delegated": True})
    before = _snapshot(db)
    assert check("groom-h")["membership_here"] == "home_barn"
    assert check("trainer-2")["membership_here"] == "second_barn"
    assert check("mgr-2")["membership_here"] == "home_barn"  # a manager runs the last-management reads too
    for person_id, error in (("owner-e", PermissionError), ("mgr-e", PermissionError), ("nobody-here", LookupError)):
        with pytest.raises(error):
            check(person_id)
    with pytest.raises(ValueError):
        check("groom-h", reason=" ")
    assert _snapshot(db) == before
    assert all(before[name] for name in WRITTEN_BY_END if name != "audit_log")  # the snapshot is not vacuous
