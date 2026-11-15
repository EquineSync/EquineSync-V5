"""21f (founder, 15 Nov 2026: "21f hold blocks"; lead's rulings 15 Nov 00:18Z): an active legal hold stops an account
being deleted when the deletion would change a row the hold covers, and the words never mention the hold.

Sent as the screen sends it (GET /api/account/deletion-check, POST /api/account/delete) and as the barn's route takes it
(POST /api/account/{id}/delete), over the real app and a real MongoDB; Stripe is the fake of
tests/test_account_deletion_billing.py, which records every call. The hourly retries run against a fresh database.
"""
from __future__ import annotations

import pytest

from core import account_lifecycle as al
from core import retention
from core.account_memberships import MEMBERSHIP_COLLECTION
from core.auth import create_token
from routes import account as account_routes
from test_account_deletion_billing import _Stripe, _delete, _deleted, _owner, _plan
from test_care_editor_recovery import run_db

SUPPORT = {"id": "support-1", "role": "super_admin", "full_name": "Support"}
BARN = "barn_21f"
FORBIDDEN = ("hold", "legal", "notice", "Notice synthetic", "Synthetic reason")


@pytest.fixture
def stripe(monkeypatch):
    """The fake Stripe of tests/test_account_deletion_billing.py, which records every call."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_account_deletion")
    fake = _Stripe()
    monkeypatch.setattr("routes.account.stripe_client", lambda *a, **k: fake)
    return fake


def _place(db, **scope):
    """A hold as core.retention.place_legal_hold stores one (the API tests write it directly; the retry tests below
    place and lift through the module itself)."""
    hold = {"id": retention.new_id(), "reference": "Notice synthetic", "reason": "Synthetic reason",
            "scope": retention._clean_scope(scope), "status": retention.HOLD_ACTIVE, "placed_by_user_id": SUPPORT["id"],
            "placed_at": retention.iso(retention.now_utc()), "lifted_by_user_id": None, "lifted_at": None,
            "lift_note": None, "policy_version": retention.RETENTION_POLICY_VERSION}
    db[retention.LEGAL_HOLDS_COLLECTION].insert_one(dict(hold))
    return hold


def _lift(db, hold):
    db[retention.LEGAL_HOLDS_COLLECTION].update_one({"id": hold["id"]}, {"$set": {
        "status": retention.HOLD_LIFTED, "lifted_by_user_id": SUPPORT["id"], "lifted_at": retention.iso(retention.now_utc())}})


def _blocked_rows(db, uid):
    return list(db.audit_log.find({"action": al.DELETION_HELD_AUDIT_ACTION, "resource_id": uid}, {"_id": 0}))


def _no_hold_words(message):
    for word in FORBIDDEN:
        assert word.lower() not in message.lower(), (word, message)


# --- the person's own deletion -------------------------------------------------------------------------------------

def test_a_hold_on_the_person_refuses_their_deletion_before_stripe_and_the_page_says_so_first(
        client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user)
    plan_before = db.subscriptions.find_one({"id": sid}, {"_id": 0})
    hold = _place(db, user_id=user["id"])

    check = client.get("/api/account/deletion-check", headers=headers)
    assert check.status_code == 200, check.text
    assert check.json() == {"decision": "block", "reason_code": "account_deletion_unavailable",
                            "message": "Your account can't be deleted right now. Please contact support."}

    r = _delete(client, headers)
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == {"code": "account_deletion_unavailable",
                                  "message": "Your account can't be deleted right now. Please contact support."}
    _no_hold_words(r.json()["detail"]["message"])
    # Nothing at Stripe was read or changed, the plan is untouched, and the account stands.
    assert stripe.lists == [] and stripe.retrieves == [] and stripe.cancels == []
    assert db.subscriptions.find_one({"id": sid}, {"_id": 0}) == plan_before
    assert not _deleted(db, user)
    assert db.users.find_one({"id": user["id"]})["email"] == user["email"]
    # Support is told, under the platform, with no actor: no barn reads it and no export carries it.
    [row] = _blocked_rows(db, user["id"])
    assert row["barn_id"] == "platform" and row["actor_user_id"] is None and row["actor_email"] is None
    assert row["outcome"] == "denied" and row["metadata"]["hold_ids"] == [hold["id"]]
    assert row["metadata"]["reason"] == "legal_hold" and row["metadata"]["initiated_by"] == user["id"]
    exported = client.get("/api/account/export", headers=headers)
    assert exported.status_code == 200, exported.text   # the export stays available
    assert al.DELETION_HELD_AUDIT_ACTION not in exported.text and hold["id"] not in exported.text

    # Lifted, the same request goes through.
    _lift(db, hold)
    done = _delete(client, headers)
    assert done.status_code == 200, done.text
    assert _deleted(db, user) and [c["id"] for c in stripe.cancels] == [sid]


def test_a_barn_hold_on_the_home_barn_refuses_in_the_same_words(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    home = db.users.find_one({"id": user["id"]})["barn_id"]
    _place(db, barn_id=home)
    r = _delete(client, headers)
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["message"] == account_routes.HELD_MESSAGE
    assert not _deleted(db, user)


@pytest.mark.parametrize("where", ["membership_barn", "changed_record", "person_any_collection"])
def test_a_hold_on_a_row_the_deletion_would_change_refuses(client, isolated_app_database, stripe, where):
    """Block by effect: a barn the person has a membership row in (any status), or one record the deletion rewrites."""
    db = isolated_app_database
    user, headers = _owner(client)
    if where == "membership_barn":
        db[MEMBERSHIP_COLLECTION].insert_one({"id": "m-other", "user_id": user["id"], "barn_id": "barn_far",
                                              "membership_status": "ended"})
        _place(db, barn_id="barn_far")
    elif where == "changed_record":
        db.guardian_links.insert_one({"id": "gl-held", "guardian_user_id": user["id"], "status": "active",
                                      "student_profile_id": "sp-1"})
        _place(db, record_id="gl-held")
    else:
        _place(db, user_id=user["id"], collection="invoices")   # a hold naming the person: always (lead's ruling 1)
    r = _delete(client, headers)
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "account_deletion_unavailable"
    assert not _deleted(db, user)


@pytest.mark.parametrize("kind", ["other_barn", "lifted", "unrelated_record", "other_collection"])
def test_a_hold_that_covers_nothing_the_deletion_changes_does_not_refuse(client, isolated_app_database, stripe, kind):
    db = isolated_app_database
    user, headers = _owner(client)
    if kind == "other_barn":
        _place(db, barn_id="barn_unrelated")
    elif kind == "lifted":
        _lift(db, _place(db, user_id=user["id"]))
    elif kind == "unrelated_record":
        db.guardian_links.insert_one({"id": "gl-someone", "guardian_user_id": "someone-else", "status": "active"})
        _place(db, record_id="gl-someone")
    else:
        # A barn hold on the home barn narrowed to invoices: the deletion writes no invoice.
        _place(db, barn_id=db.users.find_one({"id": user["id"]})["barn_id"], collection="invoices")
    r = _delete(client, headers)
    assert r.status_code == 200, r.text
    assert _deleted(db, user)


def test_a_holds_read_that_fails_refuses_with_try_again_words_and_changes_nothing(
        client, isolated_app_database, stripe, monkeypatch):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, stripe, user)

    async def broken(db_):
        raise RuntimeError("synthetic holds read failure")
    monkeypatch.setattr(retention, "active_legal_holds", broken)
    check = client.get("/api/account/deletion-check", headers=headers)
    assert check.status_code == 503, check.text
    r = _delete(client, headers)
    assert r.status_code == 503, r.text
    assert r.json()["detail"] == account_routes.HOLDS_UNREAD_MESSAGE
    assert stripe.lists == [] and stripe.cancels == []
    assert not _deleted(db, user)


def test_a_hold_placed_after_the_first_read_is_found_before_the_deletions_first_write(
        client, isolated_app_database, stripe, monkeypatch):
    """The window: the route's own read found nothing; the deletion reads again just before its first write. The plan
    was already cancelled at Stripe (the founder's terms), so the words say so; the account is not deleted."""
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user)
    real = al.deletion_holds
    calls = []

    async def first_read_finds_nothing(db_, target, **kw):
        calls.append(target["id"])
        if len(calls) == 1:
            return []
        return await real(db_, target, **kw)
    monkeypatch.setattr(account_routes, "deletion_holds", first_read_finds_nothing)
    hold = _place(db, user_id=user["id"])
    r = _delete(client, headers)
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == {"code": "account_deletion_unavailable",
                                  "message": account_routes.HELD_AFTER_CANCEL_MESSAGE, "plans_cancelled": 1}
    assert [c["id"] for c in stripe.cancels] == [sid]
    assert not _deleted(db, user)
    [row] = _blocked_rows(db, user["id"])
    assert row["metadata"]["hold_ids"] == [hold["id"]] and row["metadata"]["plans_cancelled"] == 1


# --- the barn's route ------------------------------------------------------------------------------------------------

def _barn(db):
    db.barns.insert_one({"id": BARN, "name": "Synthetic 21f", "status": "active"})
    for uid, role in (("manager_21f", "barn_manager"), ("member_21f", "horse_owner")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "adult"})
    return {"Authorization": f"Bearer {create_token('manager_21f', 'barn_manager', BARN)}"}


def test_the_barns_route_refuses_a_held_member_in_its_own_words_and_the_barn_log_never_shows_it(
        client, isolated_app_database, stripe):
    db = isolated_app_database
    headers = _barn(db)
    # An ended card plan: Stripe would be read for it, so an untouched Stripe shows the hold was read first.
    _plan(db, stripe, {"id": "member_21f"}, status="canceled", customer="cus_member_21f")
    hold = _place(db, user_id="member_21f")
    r = client.post("/api/account/member_21f/delete", headers=headers, json={"confirm": True})
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == {"code": "account_deletion_unavailable",
                                  "message": "This account can't be deleted right now. Please contact support."}
    _no_hold_words(r.json()["detail"]["message"])
    assert stripe.lists == [] and stripe.cancels == []
    assert db.users.find_one({"id": "member_21f"})["account_status"] == "active"
    [row] = _blocked_rows(db, "member_21f")
    assert row["barn_id"] == "platform" and row["actor_user_id"] is None
    assert row["metadata"]["initiated_by"] == "manager_21f" and row["metadata"]["hold_ids"] == [hold["id"]]
    log = client.get("/api/audit-logs", headers=headers, params={"limit": 200})
    assert log.status_code == 200, log.text
    assert al.DELETION_HELD_AUDIT_ACTION not in log.text and hold["id"] not in log.text
    _lift(db, hold)
    assert client.post("/api/account/member_21f/delete", headers=headers, json={"confirm": True}).status_code == 200
    assert db.users.find_one({"id": "member_21f"})["account_status"] == "deleted"


def test_someone_outside_the_barn_learns_nothing_of_a_hold(client, isolated_app_database, stripe):
    db = isolated_app_database
    _barn(db)
    _place(db, user_id="member_21f")
    outsider = {"Authorization": f"Bearer {create_token('manager_far', 'barn_manager', 'barn_far')}"}
    db.users.insert_one({"id": "manager_far", "email": "far@example.test", "full_name": "Far", "role": "barn_manager",
                         "barn_id": "barn_far", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    r = client.post("/api/account/member_21f/delete", headers=outsider, json={"confirm": True})
    assert r.status_code == 404, r.text   # the same answer as for an account with no hold
    assert _blocked_rows(db, "member_21f") == []


# --- the hourly retries ----------------------------------------------------------------------------------------------

def _deleted_account(uid):
    return {"id": uid, "email": f"deleted-{uid}@deleted.equinesync.invalid", "full_name": "Deleted User",
            "role": "horse_owner", "barn_id": f"barn-{uid}", "account_status": "deleted"}


def test_the_retries_leave_a_held_deleted_accounts_rows_until_the_hold_is_lifted(monkeypatch):
    """A hold placed after a deletion: the tack list, recurring orders, saved report settings and rider-health
    readings the hourly retries would remove stay until it is lifted."""
    from core import rider_health as rh

    async def check(db):
        await db.users.insert_many([_deleted_account("gone-held"), _deleted_account("gone-free")])
        for uid in ("gone-held", "gone-free"):
            await db.owner_tack_items.insert_one({"id": f"tack-{uid}", "owner_user_id": uid})
            await db.report_settings.insert_one({"id": f"rs-{uid}", "owner_user_id": uid})
            await db[rh.SESSIONS].insert_one({"id": f"rhs-{uid}", "user_id": uid})
        hold = await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                                scope={"user_id": "gone-held"}, placed_by=SUPPORT)
        removed = await al.finish_removals_of_deleted_accounts(db)
        assert removed["held"] == 1
        assert await db.owner_tack_items.count_documents({"owner_user_id": "gone-held"}) == 1
        assert await db.report_settings.count_documents({"owner_user_id": "gone-held"}) == 1
        assert await db.owner_tack_items.count_documents({"owner_user_id": "gone-free"}) == 0
        purged = await al.retry_rider_health_purges(db)
        assert purged["held"] == 1
        assert await db[rh.SESSIONS].count_documents({"user_id": "gone-held"}) == 1
        assert await db[rh.SESSIONS].count_documents({"user_id": "gone-free"}) == 0
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        assert "held" not in await al.finish_removals_of_deleted_accounts(db)
        assert await db.owner_tack_items.count_documents({"owner_user_id": "gone-held"}) == 0
        await al.retry_rider_health_purges(db)
        assert await db[rh.SESSIONS].count_documents({"user_id": "gone-held"}) == 0
    run_db(check)


def test_the_gmail_retry_revokes_a_held_account_but_keeps_its_rows_until_the_lift(monkeypatch):
    """Lead, 15 Nov 2026: a hold preserves records, it never keeps access open. The grant is revoked and the token
    cleared for a held deleted account too; its connection row and import candidates stay until the hold is lifted.
    The real revoke_for_user (no Google client is configured here, so the Google call is skipped and the row is still
    cleaned up, as it documents)."""
    from core import inbox_gmail

    async def check(db):
        await db.users.insert_many([_deleted_account("mail-held"), _deleted_account("mail-free")])
        for uid in ("mail-held", "mail-free"):
            await db[inbox_gmail.CONNECTIONS].insert_one({"id": f"conn-{uid}", "user_id": uid, "status": "active",
                                                          "scopes": ["gmail.readonly"], "granted_at": "2026-11-01",
                                                          "refresh_token_envelope": {"sealed": "synthetic"}})
            await db[inbox_gmail.CANDIDATES].insert_one({"id": f"cand-{uid}", "connection_id": f"conn-{uid}"})
        hold = await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                                scope={"user_id": "mail-held"}, placed_by=SUPPORT)
        counts = await al.revoke_gmail_of_deleted_accounts(db)
        assert (counts["revoked"], counts["held"], counts["failed"]) == (2, 1, 0)
        held = await db[inbox_gmail.CONNECTIONS].find_one({"id": "conn-mail-held"}, {"_id": 0})
        assert held["status"] == "revoked" and "refresh_token_envelope" not in held          # access ended
        assert held["scopes"] == ["gmail.readonly"] and held["granted_at"] == "2026-11-01"   # the record kept
        assert await db[inbox_gmail.CANDIDATES].count_documents({"connection_id": "conn-mail-held"}) == 1
        assert await db[inbox_gmail.CANDIDATES].count_documents({"connection_id": "conn-mail-free"}) == 0
        marks = (await db.users.find_one({"id": "mail-held"}))["deletion_cleanup_incomplete"]
        assert al.GMAIL_STEP in marks
        # Lifted, the next pass removes the candidates and clears the step.
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        await al.revoke_gmail_of_deleted_accounts(db)
        assert await db[inbox_gmail.CANDIDATES].count_documents({"connection_id": "conn-mail-held"}) == 0
        assert al.GMAIL_STEP not in ((await db.users.find_one({"id": "mail-held"})).get("deletion_cleanup_incomplete") or [])
    run_db(check)


def test_the_retries_remove_nothing_when_the_holds_cannot_be_read(monkeypatch):
    async def broken(db_):
        raise RuntimeError("synthetic holds read failure")

    async def check(db):
        await db.users.insert_one(_deleted_account("gone-unread"))
        await db.owner_tack_items.insert_one({"id": "tack-unread", "owner_user_id": "gone-unread"})
        monkeypatch.setattr(retention, "active_legal_holds", broken)
        with pytest.raises(al.HoldsUnreadable):
            await al.finish_removals_of_deleted_accounts(db)
        assert await db.owner_tack_items.count_documents({"owner_user_id": "gone-unread"}) == 1
    run_db(check)
