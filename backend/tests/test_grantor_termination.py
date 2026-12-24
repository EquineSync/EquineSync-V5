"""FF-04-R009 part 2: grants end with the person who gave them.

Founder decision (25 Oct 2026): staff-authority grants pause while the
grantor is suspended and end when the grantor is deleted or disabled; owner
horse grants keep running through a suspension. In-process, through the
real routes and the permission core.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_r009g"


def _headers(user_id, role):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "R009 Barn", "status": "active"})
    for uid, role, name in (("g_admin", "admin", "Ada Admin"), ("g_admin2", "admin", "Ali Admin"),
                            ("g_trainer", "trainer", "Tess Trainer"), ("g_groom", "groom", "Gus Groom"),
                            ("g_owner", "horse_owner", "Olive Owner")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "adult"})


def _delegate(client, grantor, role, to_user_id, capability):
    end = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    return client.post("/api/delegations", headers=_headers(grantor, role),
                       json={"to_user_id": to_user_id, "capabilities": [capability], "ends_at": end,
                             "reason": "Cover while away"})


def _active_for(client, uid, role):
    response = client.get("/api/delegations", headers=_headers(uid, role))
    assert response.status_code == 200, response.text
    return response.json()["active_for_me"]


# ----------------------------------------------------------- delegations

def test_a_suspended_delegators_delegation_pauses_and_resumes_on_reinstatement(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert _delegate(client, "g_admin", "admin", "g_groom", "incident:resolve").status_code == 201
    assert _active_for(client, "g_groom", "groom") == ["incident:resolve"]
    db.users.update_one({"id": "g_admin"}, {"$set": {"account_status": "suspended"}})
    assert _active_for(client, "g_groom", "groom") == []
    # Paused, not rewritten: the row is still active and nothing is re-granted.
    assert db.delegations.find_one({"to_user_id": "g_groom"})["status"] == "active"
    db.users.update_one({"id": "g_admin"}, {"$set": {"account_status": "active"}})
    assert _active_for(client, "g_groom", "groom") == ["incident:resolve"]


def test_the_permission_core_stops_honouring_a_paused_delegation(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.incidents.insert_one({"id": "inc-g", "barn_id": BARN, "type": "injury", "title": "Cut", "description": "x",
                             "severity": "mild", "occurred_at": "2026-10-25T06:00:00Z", "status": "open", "escalations": []})
    assert _delegate(client, "g_admin", "admin", "g_groom", "incident:resolve").status_code == 201
    db.users.update_one({"id": "g_admin"}, {"$set": {"account_status": "suspended"}})
    blocked = client.post("/api/incidents/inc-g/resolve", headers=_headers("g_groom", "groom"), json={"resolution": "x"})
    assert blocked.status_code == 403
    db.users.update_one({"id": "g_admin"}, {"$set": {"account_status": "active"}})
    allowed = client.post("/api/incidents/inc-g/resolve", headers=_headers("g_groom", "groom"), json={"resolution": "Stitched"})
    assert allowed.status_code == 200, allowed.text


@pytest.mark.parametrize("ended", [{"account_status": "deleted"}, {"account_status": "disabled"}, {"disabled": True},
                                   {"status": "deleted"}, {"role_status": "rejected"}],
                         ids=["deleted", "disabled-status", "disabled-flag", "legacy-deleted", "rejected"])
def test_a_delegation_from_an_ended_or_unapproved_delegator_confers_nothing(client, isolated_app_database, ended):
    db = isolated_app_database
    _seed(db)
    assert _delegate(client, "g_admin", "admin", "g_groom", "incident:resolve").status_code == 201
    db.users.update_one({"id": "g_admin"}, {"$set": ended})
    assert _active_for(client, "g_groom", "groom") == []


def test_a_delegation_whose_delegator_record_is_missing_confers_nothing(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert _delegate(client, "g_admin", "admin", "g_groom", "incident:resolve").status_code == 201
    db.users.delete_one({"id": "g_admin"})
    assert _active_for(client, "g_groom", "groom") == []


def test_another_current_delegators_grant_still_counts(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert _delegate(client, "g_admin", "admin", "g_groom", "incident:resolve").status_code == 201
    assert _delegate(client, "g_admin2", "admin", "g_groom", "staff:read").status_code == 201
    db.users.update_one({"id": "g_admin"}, {"$set": {"account_status": "suspended"}})
    assert _active_for(client, "g_groom", "groom") == ["staff:read"]


@pytest.mark.parametrize("target", [{"account_status": "deleted"}, {"disabled": True}, {"role_status": "pending_review"},
                                    {"role_status": "rejected"}], ids=["deleted", "disabled", "pending", "rejected"])
def test_nobody_can_delegate_to_an_account_that_is_not_current(client, isolated_app_database, target):
    db = isolated_app_database
    _seed(db)
    db.users.update_one({"id": "g_groom"}, {"$set": target})
    response = _delegate(client, "g_admin", "admin", "g_groom", "incident:resolve")
    assert response.status_code == 409 and response.json()["detail"] == "That account is not active"


def test_a_suspended_target_keeps_its_existing_message(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.users.update_one({"id": "g_groom"}, {"$set": {"account_status": "suspended"}})
    response = _delegate(client, "g_admin", "admin", "g_groom", "incident:resolve")
    assert response.status_code == 409 and response.json()["detail"] == "That account is suspended"


@pytest.mark.parametrize("who", ["delegator", "delegate"])
def test_deleting_an_account_revokes_the_delegations_it_gave_or_received(client, isolated_app_database, who):
    db = isolated_app_database
    _seed(db)
    assert _delegate(client, "g_trainer", "trainer", "g_groom", "training:write").status_code == 201
    assert _delegate(client, "g_admin", "admin", "g_owner", "incident:resolve").status_code == 201
    leaving, role = ("g_trainer", "trainer") if who == "delegator" else ("g_groom", "groom")
    deleted = client.post("/api/account/delete", headers=_headers(leaving, role), json={"confirm": True})
    assert deleted.status_code == 200, deleted.text
    ended = db.delegations.find_one({"from_user_id": "g_trainer", "to_user_id": "g_groom"})
    assert ended["status"] == "revoked" and ended["revoke_reason"] == "Account ended" and ended["revoked_at"]
    # History keeps the attribution; an unrelated delegation is untouched.
    assert ended["from_name"] == "Tess Trainer" and ended["to_name"] == "Gus Groom"
    assert db.delegations.find_one({"from_user_id": "g_admin"})["status"] == "active"


# ------------------------------------------- owner horse grants (lease, ledger)

def _seed_horse_grants(db, *, lessee="g_groom", viewer="g_trainer", both_on=None):
    from core import horse_ledger_grants, leasee_grants
    now = datetime.now(timezone.utc)
    horse = {"id": "horse-g", "barn_id": BARN, "name": "Ruby", "owner_id": "g_owner", "owner_user_ids": ["g_owner"]}
    owner = {"id": "g_owner", "full_name": "Olive Owner", "role": "horse_owner"}
    lease = leasee_grants.new_grant(horse=horse, grantor=owner, grantor_kind="owner", grantee_user_id=lessee,
                                    grantee_email=None, ends_at=None, note=None, now=now)
    view = horse_ledger_grants.new_grant(horse=horse, grantor=owner, grantor_kind="owner",
        category=horse_ledger_grants.CATEGORY_PROSPECTIVE_TRAINER, grantee_user_id=both_on or viewer,
        grantee_email=None, redactions=[], ends_at=None, note=None, now=now)
    db.horses.insert_one({**horse, leasee_grants.HORSE_FIELD: [lessee],
                          horse_ledger_grants.HORSE_FIELD: [both_on or viewer]})
    db[leasee_grants.COLLECTION].insert_many([lease, view])
    return lease, view


def _horse(db):
    return db.horses.find_one({"id": "horse-g"})


def test_owner_horse_grants_keep_running_while_the_owner_is_suspended(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    lease, view = _seed_horse_grants(db)
    db.users.update_one({"id": "g_owner"}, {"$set": {"account_status": "suspended"}})
    mine = client.get("/api/me/leasee-grants", headers=_headers("g_groom", "groom"))
    assert mine.status_code == 200 and [g["id"] for g in mine.json()["items"]] == [lease["id"]]
    assert "g_groom" in _horse(db)["lessee_user_ids"]
    assert db.horse_access_grants.count_documents({"status": "active"}) == 2


@pytest.mark.parametrize("who", ["owner", "lessee", "viewer"])
def test_deleting_an_account_ends_the_horse_grants_it_gave_or_received(client, isolated_app_database, who):
    db = isolated_app_database
    _seed(db)
    lease, view = _seed_horse_grants(db)
    leaving, role = {"owner": ("g_owner", "horse_owner"), "lessee": ("g_groom", "groom"),
                     "viewer": ("g_trainer", "trainer")}[who]
    deleted = client.post("/api/account/delete", headers=_headers(leaving, role), json={"confirm": True})
    assert deleted.status_code == 200, deleted.text
    rows = {row["id"]: row for row in db.horse_access_grants.find({})}
    expected_ended = {"owner": {lease["id"], view["id"]}, "lessee": {lease["id"]}, "viewer": {view["id"]}}[who]
    for grant_id, row in rows.items():
        if grant_id in expected_ended:
            assert row["status"] == "revoked" and row["revoke_reason"] == "Account ended"
            assert row["granted_by_user_id"] == "g_owner"  # attribution kept
        else:
            assert row["status"] == "active"
    horse = _horse(db)
    assert ("g_groom" in horse["lessee_user_ids"]) is (lease["id"] not in expected_ended)
    assert ("g_trainer" in horse["ledger_viewer_user_ids"]) is (view["id"] not in expected_ended)
    actions = [a["action"] for a in db.audit_log.find({"resource_type": "horse_access_grant"})]
    assert sorted(actions) == sorted({lease["id"]: "leasee_grant.revoked", view["id"]: "ledger_grant.revoked"}[g]
                                     for g in expected_ended)


def test_a_pending_lease_from_a_deleted_owner_never_activates(client, isolated_app_database):
    from core import leasee_grants
    db = isolated_app_database
    _seed(db)
    horse = {"id": "horse-g", "barn_id": BARN, "name": "Ruby", "owner_id": "g_owner"}
    pending = leasee_grants.new_grant(horse=horse, grantor={"id": "g_owner", "full_name": "Olive Owner"},
        grantor_kind="owner", grantee_user_id=None, grantee_email="future@example.test", ends_at=None, note=None,
        now=datetime.now(timezone.utc))
    db.horses.insert_one({**horse, "lessee_user_ids": []})
    db.horse_access_grants.insert_one(pending)
    assert client.post("/api/account/delete", headers=_headers("g_owner", "horse_owner"),
                       json={"confirm": True}).status_code == 200
    assert db.horse_access_grants.find_one({"id": pending["id"]})["status"] == "revoked"


def test_revoking_a_lease_removes_horse_access_even_with_a_ledger_grant_on_the_same_horse(client, isolated_app_database):
    import asyncio
    from core import leasee_grants
    db = isolated_app_database
    _seed(db)
    lease, view = _seed_horse_grants(db, both_on="g_groom")
    assert _horse(db)["lessee_user_ids"] == ["g_groom"]
    # The deletion path revokes through the module's own revoke; use it here.
    from core.db import db as app_db

    async def run():
        await leasee_grants.revoke(app_db, grant_row=lease, actor={"id": "g_owner", "full_name": "Olive Owner"},
                                   reason="Lease over")
    client.portal.call(run) if hasattr(client, "portal") else asyncio.run(run())
    horse = _horse(db)
    assert horse["lessee_user_ids"] == [] and horse["ledger_viewer_user_ids"] == ["g_groom"]


# ----------------------------------------- staff grants the account received

def test_deleting_an_account_ends_the_staff_grants_it_received(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.barn_privilege_grants.insert_many([
        {"id": "bpg-received", "barn_id": BARN, "kind": "lesson_cover", "status": "active",
         "grantor_user_id": "g_trainer", "grantor_name": "Tess Trainer", "grantee_user_id": "g_groom",
         "grantee_name": "Gus Groom"},
        {"id": "bpg-pending", "barn_id": BARN, "kind": "lesson_cover", "status": "pending",
         "grantor_user_id": "g_admin", "grantor_name": "Ada Admin", "grantee_user_id": "g_groom",
         "grantee_name": "Gus Groom"},
        {"id": "bpg-other", "barn_id": BARN, "kind": "lesson_cover", "status": "active",
         "grantor_user_id": "g_trainer", "grantor_name": "Tess Trainer", "grantee_user_id": "g_admin2",
         "grantee_name": "Ali Admin"},
    ])
    db.trainer_billing_action_grants.insert_many([
        {"_id": "tbg-received", "id": "tbg-received", "barn_id": BARN, "program_id": "p1", "grantor_user_id": "g_trainer",
         "grantee_user_id": "g_groom", "status": "active", "version": 3, "actions": ["issue"]},
        {"_id": "tbg-other", "id": "tbg-other", "barn_id": BARN, "program_id": "p1", "grantor_user_id": "g_trainer",
         "grantee_user_id": "g_admin2", "status": "active", "version": 1, "actions": ["issue"]},
    ])
    assert client.post("/api/account/delete", headers=_headers("g_groom", "groom"),
                       json={"confirm": True}).status_code == 200
    for grant_id in ("bpg-received", "bpg-pending"):
        row = db.barn_privilege_grants.find_one({"id": grant_id})
        assert row["status"] == "revoked" and row["revoke_reason"] == "Account ended" and row["grantor_name"]
    assert db.barn_privilege_grants.find_one({"id": "bpg-other"})["status"] == "active"
    billing = db.trainer_billing_action_grants.find_one({"_id": "tbg-received"})
    assert billing["status"] == "revoked" and billing["version"] == 4 and billing["revocation_reason"] == "Account ended"
    assert db.trainer_billing_action_grants.find_one({"_id": "tbg-other"})["status"] == "active"


# --------------------------------------------- review fixes (sweep, repair)

def _motor(db):
    import motor.motor_asyncio
    import os
    client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
    return client, client[db.name]


def _run_with_motor(db, body):
    import asyncio

    async def runner():
        client, mdb = _motor(db)
        try:
            return await body(mdb)
        finally:
            client.close()
    return asyncio.run(runner())


@pytest.mark.parametrize("state", ["disabled-flag", "disabled-status", "legacy-deleted", "suspended"])
def test_the_sweep_ends_grants_of_ended_owners_but_not_suspended_ones(client, isolated_app_database, state):
    from core.account_lifecycle import end_horse_grants_of_ended_accounts
    db = isolated_app_database
    _seed(db)
    lease, view = _seed_horse_grants(db)
    fields = {"disabled-flag": {"disabled": True}, "disabled-status": {"account_status": "disabled"},
              "legacy-deleted": {"status": "deleted"}, "suspended": {"account_status": "suspended"}}[state]
    db.users.update_one({"id": "g_owner"}, {"$set": fields})
    result = _run_with_motor(db, lambda mdb: end_horse_grants_of_ended_accounts(mdb))
    statuses = {row["id"]: row["status"] for row in db.horse_access_grants.find({})}
    if state == "suspended":
        assert result["revoked"] == 0 and set(statuses.values()) == {"active"}
        assert "g_groom" in _horse(db)["lessee_user_ids"]
    else:
        assert result["revoked"] == 2 and set(statuses.values()) == {"revoked"}
        assert _horse(db)["lessee_user_ids"] == [] and _horse(db)["ledger_viewer_user_ids"] == []
    # Idempotent: a second run finds nothing more to do.
    assert _run_with_motor(db, lambda mdb: end_horse_grants_of_ended_accounts(mdb))["revoked"] == 0


def test_a_failed_deletion_step_is_recorded_and_the_rest_still_runs(client, isolated_app_database, monkeypatch):
    from core import leasee_grants
    db = isolated_app_database
    _seed(db)
    _seed_horse_grants(db)
    assert _delegate(client, "g_admin", "admin", "g_owner", "incident:resolve").status_code == 201

    async def broken(*args, **kwargs):
        raise RuntimeError("store unavailable")
    monkeypatch.setattr(leasee_grants, "revoke", broken)
    assert client.post("/api/account/delete", headers=_headers("g_owner", "horse_owner"),
                       json={"confirm": True}).status_code == 200
    owner = db.users.find_one({"id": "g_owner"})
    assert owner["deletion_cleanup_incomplete"] == ["horse_access_grants"]
    assert db.delegations.find_one({"to_user_id": "g_owner"})["status"] == "revoked"


def test_a_pending_lease_invitation_to_the_deleted_accounts_email_ends(client, isolated_app_database):
    from core import leasee_grants
    db = isolated_app_database
    _seed(db)
    horse = {"id": "horse-g", "barn_id": BARN, "name": "Ruby", "owner_id": "g_admin"}
    invite = leasee_grants.new_grant(horse=horse, grantor={"id": "g_admin", "full_name": "Ada Admin"},
        grantor_kind="admin", grantee_user_id=None, grantee_email="g_groom@example.test", ends_at=None, note=None,
        now=datetime.now(timezone.utc))
    db.horses.insert_one({**horse, "lessee_user_ids": []})
    db.horse_access_grants.insert_one(invite)
    assert client.post("/api/account/delete", headers=_headers("g_groom", "groom"),
                       json={"confirm": True}).status_code == 200
    assert db.horse_access_grants.find_one({"id": invite["id"]})["status"] == "revoked"


def test_deletion_credits_the_person_who_deleted_in_the_grant_audit(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    lease, _ = _seed_horse_grants(db)
    assert client.post("/api/account/delete", headers=_headers("g_groom", "groom"),
                       json={"confirm": True}).status_code == 200
    entry = db.audit_log.find_one({"action": "leasee_grant.revoked", "resource_id": lease["id"]})
    assert entry["actor_user_id"] == "g_groom"


def test_the_lease_routes_ignore_other_grant_types(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "g_rider", "email": "g_rider@example.test", "full_name": "Rae Rider", "role": "rider",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    lease, view = _seed_horse_grants(db, lessee="g_rider", viewer="g_rider")
    owner = _headers("g_owner", "horse_owner")
    # A ledger viewing grant id is not a lease, so the lease revoke route does not find it.
    missing = client.post(f"/api/horses/horse-g/leasee-grants/{view['id']}/revoke", headers=owner,
                          json={"reason": "Not a lease"})
    assert missing.status_code == 404
    assert db.horse_access_grants.find_one({"id": view["id"]})["status"] == "active"
    # The duplicate guard now sees the existing active lease.
    duplicate = client.post("/api/horses/horse-g/leasee-grants", headers=owner, json={"user_id": "g_rider"})
    assert duplicate.status_code == 409 and "already holds an active leasee grant" in duplicate.text


def test_the_operator_script_reports_then_repairs_a_stale_lessee_entry(client, isolated_app_database):
    from scripts import reconcile_grant_access
    db = isolated_app_database
    _seed(db)
    lease, view = _seed_horse_grants(db, both_on="g_groom")
    # The pre-fix state: lease revoked but the lessee id left on the horse.
    db.horse_access_grants.update_one({"id": lease["id"]}, {"$set": {"status": "revoked"}})
    lines = []
    dry = _run_with_motor(db, lambda mdb: reconcile_grant_access.run(mdb, apply=False, out=lines.append))
    assert dry["repaired"] == 0 and dry["stale"] == [{"horse_id": "horse-g", "unsupported_lessee_user_ids": ["g_groom"]}]
    assert _horse(db)["lessee_user_ids"] == ["g_groom"] and lines[-1] == "DRY RUN: nothing written."
    applied = _run_with_motor(db, lambda mdb: reconcile_grant_access.run(mdb, apply=True, reason="R009 repair",
                                                                          out=lines.append))
    assert applied["repaired"] == 1 and _horse(db)["lessee_user_ids"] == []
    assert _horse(db)["ledger_viewer_user_ids"] == ["g_groom"]  # the ledger grant is untouched
    assert db.audit_log.find_one({"action": "grant_access.reconciled"})["metadata"]["lessee_entries_removed"] == 1


def test_the_operator_scripts_audit_row_goes_to_the_database_it_repairs(monkeypatch):
    """G-055: run() repairs through the database it is given, and its grant_access.reconciled row goes there too.
    Through the app's global client it went to the database DB_NAME names. In the test above that client is bound to
    another event loop: the await failed (audit.record is fail-open), the insert still ran in Motor's thread pool,
    and the test could read before the row landed."""
    import asyncio
    from types import SimpleNamespace
    from audit_test_support import FakeAuditColl, fake_audit_store
    from core import account_lifecycle, leasee_grants
    from scripts import reconcile_grant_access

    async def nothing_stale(db):
        return []

    async def no_grants(db, **kwargs):
        return {"ended_accounts": 0, "open_grants": 0, "revoked": 0}

    async def no_gmail(db, **kwargs):
        return {"open_connections": 0, "revoked": 0, "failed": 0}
    monkeypatch.setattr(leasee_grants, "stale_lessee_entries", nothing_stale)
    for name in ("end_horse_grants_of_ended_accounts", "end_staff_grants_of_ended_accounts",
                 "end_trainer_grants_of_ended_accounts"):
        monkeypatch.setattr(account_lifecycle, name, no_grants)
    monkeypatch.setattr(account_lifecycle, "revoke_gmail_of_deleted_accounts", no_gmail)
    app_rows, script_rows = fake_audit_store(monkeypatch), FakeAuditColl()
    asyncio.run(reconcile_grant_access.run(SimpleNamespace(audit_log=script_rows), apply=True, reason="G-055",
                                           out=lambda line: None))
    assert [row["action"] for row in script_rows.rows] == ["grant_access.reconciled"]
    assert app_rows.rows == []


@pytest.mark.parametrize("dotenv_db", ["from_dotenv", None], ids=["dotenv_names_one", "none_set"])
def test_the_operator_scripts_app_client_names_the_database_it_repairs(monkeypatch, dotenv_db):
    """G-055: with no DB_NAME in the shell, the script repairs the database its connection string names, but core.db
    named the app client's database from the DB_NAME .env sets, and each grant's own revoke writes its audit row
    through that client (leasee_grants, horse_ledger_grants). The script now sets DB_NAME to the database it repairs
    before run() imports core. Where no DB_NAME is set at all, it sets none, as on main."""
    import asyncio
    import os
    import sys
    from types import SimpleNamespace
    from scripts import reconcile_grant_access
    seen = {}

    class Client:
        def __init__(self, url):
            pass

        def get_default_database(self):
            return SimpleNamespace(name="from_the_url")

        def __getitem__(self, name):
            return SimpleNamespace(name=name)

        def close(self):
            pass

    async def run(db, *, apply, reason):
        seen.update(repaired=db.name, app=os.environ.get("DB_NAME"))
        return {"gmail": {}}
    monkeypatch.setattr(reconcile_grant_access, "_SHELL_DB_NAME", None)
    monkeypatch.setattr(reconcile_grant_access, "AsyncIOMotorClient", Client)
    monkeypatch.setattr(reconcile_grant_access, "run", run)
    monkeypatch.setenv("MONGO_URL", "mongodb://127.0.0.1:1/from_the_url")
    if dotenv_db:
        monkeypatch.setenv("DB_NAME", dotenv_db)
    else:
        monkeypatch.delenv("DB_NAME", raising=False)
    monkeypatch.setattr(sys, "argv", ["reconcile_grant_access.py"])
    asyncio.run(reconcile_grant_access._main())
    assert seen == {"repaired": "from_the_url", "app": "from_the_url" if dotenv_db else None}


def test_the_operator_script_imports_no_app_code_before_it_names_the_database():
    """G-055: _main() names the app client's database by setting DB_NAME before run() first imports core, because
    core.db reads DB_NAME when it is imported. If the script imported core earlier, at its top or while reading its
    arguments, the app client would take .env's DB_NAME again and each revoke's audit row would go there. A fresh
    interpreter does what _main() does before it sets DB_NAME, then lists the core modules loaded."""
    import subprocess
    import sys
    from pathlib import Path
    probe = ("import sys\n"
             "from motor.motor_asyncio import AsyncIOMotorClient\n"
             "from scripts import reconcile_grant_access as script\n"
             "script._parse_args([])\n"
             "script._default_database(AsyncIOMotorClient('mongodb://127.0.0.1:1/', connect=False))\n"
             "print(sorted(m for m in sys.modules if m == 'core' or m.startswith('core.')))\n")
    done = subprocess.run([sys.executable, "-c", probe], cwd=Path(__file__).resolve().parents[1],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"


def test_the_repair_never_removes_a_lessee_with_an_active_lease(client, isolated_app_database):
    from core import leasee_grants
    db = isolated_app_database
    _seed(db)
    _seed_horse_grants(db)
    removed = _run_with_motor(db, lambda mdb: leasee_grants.repair_lessee_entry(mdb, "horse-g", "g_groom"))
    assert removed is False and _horse(db)["lessee_user_ids"] == ["g_groom"]


# ------------------------- adjusted rule: lesson cover, invoice authority

def _seed_staff_grants(db):
    db.barn_privilege_grants.insert_many([
        {"id": "cover", "barn_id": BARN, "kind": "lesson_cover", "status": "active", "grantor_user_id": "g_trainer",
         "grantor_name": "Tess Trainer", "grantee_user_id": "g_trainer2", "grantee_name": "Tom Trainer"},
        {"id": "authority", "barn_id": BARN, "kind": "invoice_authority", "status": "active", "grantor_user_id": "g_admin",
         "grantor_name": "Ada Admin", "grantee_user_id": "g_trainer", "grantee_name": "Tess Trainer"},
        {"id": "drafts", "barn_id": BARN, "kind": "invoice_draft_preparation", "status": "active",
         "grantor_user_id": "g_admin", "grantor_name": "Ada Admin", "grantee_user_id": "g_trainer2",
         "grantee_name": "Tom Trainer"},
    ])
    db.trainer_billing_action_grants.insert_one(
        {"_id": "program-grant", "id": "program-grant", "barn_id": BARN, "program_id": "p1",
         "grantor_user_id": "g_trainer", "grantee_user_id": "g_groom", "status": "active", "version": 1,
         "actions": ["issue"]})
    db.users.insert_one({"id": "g_trainer2", "email": "g_trainer2@example.test", "full_name": "Tom Trainer",
                         "role": "trainer", "barn_id": BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})


@pytest.mark.parametrize("state", ["active", "suspended", "deleted", "disabled", "missing"])
def test_lesson_cover_keeps_working_through_a_suspension_and_stops_when_the_grantor_ends(client, isolated_app_database, state):
    from core.barn_grants import cover_grantor_ids
    db = isolated_app_database
    _seed(db)
    _seed_staff_grants(db)
    if state == "missing":
        db.users.delete_one({"id": "g_trainer"})
    elif state != "active":
        db.users.update_one({"id": "g_trainer"}, {"$set": {"disabled": True} if state == "disabled"
                                                            else {"account_status": state}})
    cover = _run_with_motor(db, lambda mdb: cover_grantor_ids(mdb, {"id": "g_trainer2", "role": "trainer", "barn_id": BARN}))
    # A missing row is not an end: accounts are tombstoned, never removed.
    assert cover == (["g_trainer"] if state in {"active", "suspended", "missing"} else [])


def test_deleting_a_grantor_ends_the_cover_and_program_grants_it_gave_but_not_invoice_authority(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _seed_staff_grants(db)
    assert client.post("/api/account/delete", headers=_headers("g_trainer", "trainer"),
                       json={"confirm": True}).status_code == 200
    statuses = {row["id"]: row["status"] for row in db.barn_privilege_grants.find({})}
    # Cover the trainer gave ends; the authority the trainer RECEIVED ends too.
    assert statuses["cover"] == "revoked" and statuses["authority"] == "revoked"
    # Draft preparation another manager gave someone else is untouched.
    assert statuses["drafts"] == "active"
    assert db.trainer_billing_action_grants.find_one({"_id": "program-grant"})["status"] == "revoked"


def test_a_departing_manager_does_not_end_the_invoice_authority_they_granted(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _seed_staff_grants(db)
    # g_admin2 stays, so g_admin is not the sole admin and may leave.
    assert client.post("/api/account/delete", headers=_headers("g_admin", "admin"),
                       json={"confirm": True}).status_code == 200
    statuses = {row["id"]: row["status"] for row in db.barn_privilege_grants.find({})}
    assert statuses["authority"] == "active" and statuses["drafts"] == "active"


@pytest.mark.parametrize("state", ["disabled", "suspended"])
def test_the_staff_sweep_ends_what_a_disabled_account_gave_but_not_a_suspended_one(client, isolated_app_database, state):
    from core.account_lifecycle import end_staff_grants_of_ended_accounts
    db = isolated_app_database
    _seed(db)
    _seed_staff_grants(db)
    db.users.update_one({"id": "g_trainer"}, {"$set": {"disabled": True} if state == "disabled"
                                                        else {"account_status": "suspended"}})
    db.users.update_one({"id": "g_admin"}, {"$set": {"disabled": True} if state == "disabled"
                                                      else {"account_status": "suspended"}})
    result = _run_with_motor(db, lambda mdb: end_staff_grants_of_ended_accounts(mdb))
    statuses = {row["id"]: row["status"] for row in db.barn_privilege_grants.find({})}
    program = db.trainer_billing_action_grants.find_one({"_id": "program-grant"})["status"]
    if state == "suspended":
        assert result["revoked"] == 0 and set(statuses.values()) == {"active"} and program == "active"
    else:
        # The trainer's cover and program grant, and the authority it received, end;
        # the drafts grant from the disabled manager follows its (current) grantee.
        assert statuses == {"cover": "revoked", "authority": "revoked", "drafts": "active"} and program == "revoked"
    assert _run_with_motor(db, lambda mdb: end_staff_grants_of_ended_accounts(mdb))["revoked"] == 0
