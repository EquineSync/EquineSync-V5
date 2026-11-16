"""21f (founder, 14 Nov 2026: "21f hold blocks"; lead's rulings 15 Nov 00:18Z): an active legal hold stops an account
being deleted when the deletion would change a row the hold covers, and the words never mention the hold.

Sent as the screen sends it (GET /api/account/deletion-check, POST /api/account/delete) and as the barn's route takes it
(POST /api/account/{id}/delete), over the real app and a real MongoDB; Stripe is the fake of
tests/test_account_deletion_billing.py, which records every call. The hourly retries run against a fresh database.
"""
from __future__ import annotations

import pytest

from core import account_lifecycle as al
from core import retention
from core import horse_ledger_grants, inbox_gmail, leasee_grants, planned_rides, rider_health, show_approvals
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
    held_check = check.json()
    assert {k: held_check[k] for k in ("decision", "reason_code", "message")} == {
        "decision": "block", "reason_code": "account_deletion_unavailable",
        "message": "Your account can't be deleted right now. Please contact support."}
    assert held_check["plans_to_cancel"] and stripe.lists == []   # the local rows' summary, Stripe not read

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

    # Lifted, the same request goes through; the held check had the same keys as any other (review of #1492).
    _lift(db, hold)
    assert set(client.get("/api/account/deletion-check", headers=headers).json()) == set(held_check)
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


def _lease(db, gid, *, horse, grantee, granted_by, grant_type=leasee_grants.GRANT_TYPE, email=None):
    db[leasee_grants.COLLECTION].insert_one({"id": gid, "grant_type": grant_type, "horse_id": horse,
                                             "grantee_user_id": grantee, "grantee_email": email,
                                             "granted_by_user_id": granted_by, "barn_id": "barn_lease",
                                             "status": leasee_grants.STATUS_ACTIVE if grantee else leasee_grants.STATUS_PENDING})


@pytest.mark.parametrize("where", ["leased_horse_as_lessee", "leased_horse_as_owner", "ledger_viewer_horse",
                                   "lease_planned_ride", "lease_show_approval", "email_addressed_grant",
                                   "consent_state", "consent_event", "gmail_candidate"])
def test_a_hold_on_a_row_the_grants_and_purges_would_change_refuses(client, isolated_app_database, stripe, where):
    """Review of #1492: the deletion's grant revokes rewrite the horse's lessee or ledger-viewer list (whichever side
    the person is on), end the lease's planned rides and close its show approvals; it also revokes a grant addressed
    to the person's email, rewrites the rider-health consent state, stamps existing consent events and removes Gmail
    import candidates. A record hold on any of those rows refuses the deletion, and nothing is changed."""
    db = isolated_app_database
    user, headers = _owner(client)
    uid = user["id"]
    if where == "leased_horse_as_lessee":
        db.horses.insert_one({"id": "h-lease", "barn_id": "barn_lease", leasee_grants.HORSE_FIELD: [uid]})
        _lease(db, "g-1", horse="h-lease", grantee=uid, granted_by="owner-x")
        held = ("horses", "h-lease")
    elif where == "leased_horse_as_owner":
        db.horses.insert_one({"id": "h-mine", "barn_id": "barn_lease", leasee_grants.HORSE_FIELD: ["lessee-y"]})
        _lease(db, "g-2", horse="h-mine", grantee="lessee-y", granted_by=uid)
        held = ("horses", "h-mine")
    elif where == "ledger_viewer_horse":
        db.horses.insert_one({"id": "h-ledger", "barn_id": "barn_lease", horse_ledger_grants.HORSE_FIELD: [uid]})
        _lease(db, "g-3", horse="h-ledger", grantee=uid, granted_by="owner-x", grant_type=horse_ledger_grants.GRANT_TYPE)
        held = ("horses", "h-ledger")
    elif where == "lease_planned_ride":
        _lease(db, "g-4", horse="h-ride", grantee=uid, granted_by="owner-x")
        db[planned_rides.COLLECTION].insert_one({"id": "pr-1", "lease_id": "g-4", "status": planned_rides.STATUS_PLANNED})
        held = (planned_rides.COLLECTION, "pr-1")
    elif where == "lease_show_approval":
        _lease(db, "g-5", horse="h-show", grantee=uid, granted_by="owner-x")
        db[show_approvals.COLLECTION].insert_one({"id": "sa-1", "lease_id": "g-5", "status": show_approvals.REQUESTED})
        held = (show_approvals.COLLECTION, "sa-1")
    elif where == "email_addressed_grant":
        _lease(db, "g-6", horse="h-mail", grantee=None, granted_by="owner-x", email=user["email"].lower())
        held = (leasee_grants.COLLECTION, "g-6")
    elif where == "consent_state":
        db[rider_health.CONSENT_STATE].insert_one({"id": "cs-1", "subject_user_id": uid, "data_type": "heart_rate"})
        held = (rider_health.CONSENT_STATE, "cs-1")
    elif where == "consent_event":
        db[rider_health.CONSENT_EVENTS].insert_one({"id": "ce-1", "subject_user_id": uid, "action": "grant"})
        held = (rider_health.CONSENT_EVENTS, "ce-1")
    else:
        db[inbox_gmail.CANDIDATES].insert_one({"id": "cand-1", "user_id": uid, "connection_id": "conn-elsewhere"})
        held = (inbox_gmail.CANDIDATES, "cand-1")
    before = db[held[0]].find_one({"id": held[1]}, {"_id": 0})
    _place(db, record_id=held[1])
    r = _delete(client, headers)
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "account_deletion_unavailable"
    assert not _deleted(db, user)
    assert db[held[0]].find_one({"id": held[1]}, {"_id": 0}) == before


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
    monkeypatch.setattr(retention, "all_active_legal_holds", broken)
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


def test_the_gmail_retry_revokes_a_held_account_at_google_once_and_keeps_its_rows_until_the_lift(monkeypatch):
    """Lead, 15 Nov 2026: a hold preserves records, it never keeps access open. For a held deleted account the grant is
    revoked at Google (revoke_grant_at_google, which writes no row) once: the connection row, its token and the import
    candidates stay as they were, the user row is marked so later passes do not call Google again, and after the lift
    the usual revoke_for_user (real; no Google client is configured here) tidies the rows and clears the mark."""
    google = []

    async def at_google(db_, uid):
        google.append(uid)
        return True
    monkeypatch.setattr(inbox_gmail, "revoke_grant_at_google", at_google)

    async def check(db):
        await db.users.insert_many([_deleted_account("mail-held"), _deleted_account("mail-free")])
        for uid in ("mail-held", "mail-free"):
            await db[inbox_gmail.CONNECTIONS].insert_one({"id": f"conn-{uid}", "user_id": uid, "status": "active",
                                                          "scopes": ["gmail.readonly"], "granted_at": "2026-11-01",
                                                          "refresh_token_envelope": {"sealed": "synthetic"}})
            await db[inbox_gmail.CANDIDATES].insert_one({"id": f"cand-{uid}", "user_id": uid,
                                                         "connection_id": f"conn-{uid}"})
        before = await db[inbox_gmail.CONNECTIONS].find_one({"id": "conn-mail-held"}, {"_id": 0})
        hold = await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                                scope={"user_id": "mail-held"}, placed_by=SUPPORT)
        counts = await al.revoke_gmail_of_deleted_accounts(db)
        assert (counts["revoked"], counts["held"], counts["failed"]) == (2, 1, 0)
        assert google == ["mail-held"]                                                      # access ended at Google
        assert await db[inbox_gmail.CONNECTIONS].find_one({"id": "conn-mail-held"}, {"_id": 0}) == before   # untouched
        assert await db[inbox_gmail.CANDIDATES].count_documents({"connection_id": "conn-mail-held"}) == 1
        assert await db[inbox_gmail.CANDIDATES].count_documents({"connection_id": "conn-mail-free"}) == 0
        held_user = await db.users.find_one({"id": "mail-held"})
        assert held_user[al.GMAIL_HELD_REVOKE_MARK] and al.GMAIL_STEP in held_user["deletion_cleanup_incomplete"]
        await al.revoke_gmail_of_deleted_accounts(db)
        assert google == ["mail-held"]                                                      # not called again
        # Lifted, the next pass tidies the rows and clears the mark.
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        await al.revoke_gmail_of_deleted_accounts(db)
        after = await db[inbox_gmail.CONNECTIONS].find_one({"id": "conn-mail-held"}, {"_id": 0})
        assert after["status"] == "revoked" and "refresh_token_envelope" not in after
        assert await db[inbox_gmail.CANDIDATES].count_documents({"connection_id": "conn-mail-held"}) == 0
        tidy = await db.users.find_one({"id": "mail-held"})
        assert al.GMAIL_HELD_REVOKE_MARK not in tidy and al.GMAIL_STEP not in (tidy.get("deletion_cleanup_incomplete") or [])
    run_db(check)


def test_the_retries_remove_nothing_when_the_holds_cannot_be_read(monkeypatch):
    async def broken(db_):
        raise RuntimeError("synthetic holds read failure")

    async def check(db):
        await db.users.insert_one(_deleted_account("gone-unread"))
        await db.owner_tack_items.insert_one({"id": "tack-unread", "owner_user_id": "gone-unread"})
        monkeypatch.setattr(retention, "all_active_legal_holds", broken)
        with pytest.raises(al.HoldsUnreadable):
            await al.finish_removals_of_deleted_accounts(db)
        assert await db.owner_tack_items.count_documents({"owner_user_id": "gone-unread"}) == 1
    run_db(check)


# --- review of #1492: the branches inside the deletion, and the retries' narrowed and failed reads ------------------

def _route_read_finds_nothing(monkeypatch):
    async def nothing(db_, target, **kw):
        return []
    monkeypatch.setattr(account_routes, "deletion_holds", nothing)


def test_after_a_plan_was_cancelled_a_failed_read_inside_the_deletion_says_the_plan_was_cancelled(
        client, isolated_app_database, stripe, monkeypatch):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user)
    _route_read_finds_nothing(monkeypatch)

    async def unreadable(db_, target, **kw):
        raise al.HoldsUnreadable()
    monkeypatch.setattr(al, "deletion_holds", unreadable)
    r = _delete(client, headers)
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == {"code": account_routes.REASON_DELETION_INCOMPLETE,
                                  "message": account_routes.DELETION_INCOMPLETE_MESSAGE, "plans_cancelled": 1}
    assert [c["id"] for c in stripe.cancels] == [sid] and not _deleted(db, user)


@pytest.mark.parametrize("inside", ["held", "unreadable"])
def test_the_barns_route_refuses_when_the_deletions_own_read_finds_a_hold_or_fails(
        client, isolated_app_database, stripe, monkeypatch, inside):
    db = isolated_app_database
    headers = _barn(db)
    _route_read_finds_nothing(monkeypatch)

    async def found(db_, target, **kw):
        if inside == "unreadable":
            raise al.HoldsUnreadable()
        return [{"id": "hold-inside"}]
    monkeypatch.setattr(al, "deletion_holds", found)
    r = client.post("/api/account/member_21f/delete", headers=headers, json={"confirm": True})
    if inside == "held":
        assert (r.status_code, r.json()["detail"]) == (409, {"code": "account_deletion_unavailable",
                                                             "message": account_routes.HELD_OTHER_MESSAGE})
        [row] = _blocked_rows(db, "member_21f")
        assert row["metadata"]["hold_ids"] == ["hold-inside"] and row["actor_user_id"] is None
    else:
        assert (r.status_code, r.json()["detail"]) == (503, account_routes.HOLDS_UNREAD_OTHER_MESSAGE)
    assert db.users.find_one({"id": "member_21f"})["account_status"] == "active"


def test_the_retries_narrowed_read_finds_a_hold_on_only_the_rows_they_remove(monkeypatch):
    """held_account_ids reads only the collections a retry removes from: a barn hold narrowed to report settings in
    the barn of a deleted person's saved setting keeps it; the same hold narrowed to invoices does not. A collection
    the deletion does not know fails closed."""
    async def check(db):
        await db.users.insert_one(_deleted_account("gone-narrow"))
        await db.report_settings.insert_one({"id": "rs-narrow", "owner_user_id": "gone-narrow", "barn_id": "barn-rs"})
        names = ["owner_tack_items", "recurring_orders", "report_settings"]
        hold = await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                                scope={"barn_id": "barn-rs", "collection": "invoices"}, placed_by=SUPPORT)
        assert await al.held_account_ids(db, ["gone-narrow"], collections=names) == set()
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                         scope={"barn_id": "barn-rs", "collection": "report_settings"}, placed_by=SUPPORT)
        assert await al.held_account_ids(db, ["gone-narrow"], collections=names) == {"gone-narrow"}
        with pytest.raises(al.HoldsUnreadable):
            await al.held_account_ids(db, ["gone-narrow"], collections=["not_a_collection_the_deletion_writes"])
    run_db(check)


@pytest.mark.parametrize("retry", ["rider_health", "gmail"])
def test_the_rider_health_and_gmail_retries_remove_nothing_when_the_holds_cannot_be_read(monkeypatch, retry):
    async def broken(db_):
        raise RuntimeError("synthetic holds read failure")
    calls = []

    async def revoke(db_, uid, **kw):
        calls.append(uid)
    monkeypatch.setattr(inbox_gmail, "revoke_for_user", revoke)

    async def check(db):
        await db.users.insert_one({**_deleted_account("gone-unread2"), "deletion_cleanup_incomplete": [al.GMAIL_STEP]})
        await db[rider_health.SESSIONS].insert_one({"id": "rhs-unread", "user_id": "gone-unread2"})
        monkeypatch.setattr(retention, "all_active_legal_holds", broken)
        with pytest.raises(al.HoldsUnreadable):
            if retry == "rider_health":
                await al.retry_rider_health_purges(db)
            else:
                await al.revoke_gmail_of_deleted_accounts(db)
        assert await db[rider_health.SESSIONS].count_documents({"user_id": "gone-unread2"}) == 1
        assert calls == []
    run_db(check)


def test_a_hold_beyond_the_first_500_still_refuses(client, isolated_app_database, stripe):
    """Review of #1492: the holds are read with no cap. The person's hold is the oldest of 501; a read cut at 500
    (newest first, as the admin list reads them) would miss it."""
    db = isolated_app_database
    user, headers = _owner(client)
    hold = _place(db, user_id=user["id"])
    db[retention.LEGAL_HOLDS_COLLECTION].update_one({"id": hold["id"]}, {"$set": {"placed_at": "2026-01-01T00:00:00+00:00"}})
    db[retention.LEGAL_HOLDS_COLLECTION].insert_many([
        {"id": f"other-{n}", "reference": "Notice synthetic", "reason": "Synthetic reason", "status": retention.HOLD_ACTIVE,
         "scope": {"collection": None, "record_id": f"nothing-{n}", "user_id": None, "barn_id": None},
         "placed_at": f"2026-11-{1 + n // 100:02d}T00:00:{n % 60:02d}+00:00"} for n in range(500)])
    r = _delete(client, headers)
    assert r.status_code == 409, r.text
    assert not _deleted(db, user)


# --- delta review of #1492: a failed Google revoke is retried, then raised to support; consent rows in the retry -----

async def _held_mail_account(db, uid):
    await db.users.insert_one(_deleted_account(uid))
    await db[inbox_gmail.CONNECTIONS].insert_one({"id": f"conn-{uid}", "user_id": uid, "status": "active",
                                                  "refresh_token_envelope": {"sealed": "synthetic"}})
    return await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                            scope={"user_id": uid}, placed_by=SUPPORT)


def test_a_held_accounts_google_revoke_that_fails_is_retried_then_raised_to_support(monkeypatch):
    """Not revoked (Google unreachable or refusing, no Google client, a token that can't be opened): no mark, counted
    as failed (so the loop records a job failure) and tried again on the next pass; after GMAIL_HELD_REVOKE_ATTEMPTS
    the account is stamped and shows in admin Alerts, and is not tried again."""
    from unittest.mock import patch
    from core import audit
    from test_rider_health_purge_retry import _portal, _staff
    google = []

    async def refused(db_, uid):
        google.append(uid)
        return False
    monkeypatch.setattr(inbox_gmail, "revoke_grant_at_google", refused)

    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 11, 15, 6, 0, tzinfo=timezone.utc)

    async def check(db):
        await _held_mail_account(db, "mail-down")
        for attempt in range(1, al.GMAIL_HELD_REVOKE_ATTEMPTS + 1):
            counts = await al.revoke_gmail_of_deleted_accounts(db, now=t0 + timedelta(hours=attempt))
            assert (counts["revoked"], counts["failed"]) == (0, 1), attempt
            row = await db.users.find_one({"id": "mail-down"})
            assert al.GMAIL_HELD_REVOKE_MARK not in row and row["gmail_held_revoke_attempts"] == attempt
            assert (al.GMAIL_HELD_REVOKE_FAILED in row) is (attempt == al.GMAIL_HELD_REVOKE_ATTEMPTS), attempt
        assert google == ["mail-down"] * al.GMAIL_HELD_REVOKE_ATTEMPTS
        await al.revoke_gmail_of_deleted_accounts(db, now=t0 + timedelta(hours=10))
        assert len(google) == al.GMAIL_HELD_REVOKE_ATTEMPTS          # stamped: not tried again
        support = await _portal(db, _staff("support_admin"))
        with patch.object(audit, "db", db):
            async with support as http:
                alerts = (await http.get("/api/admin/portal/alerts")).json()["items"]
        mine = [a for a in alerts if a["key"] == "gmail_held_revoke_failed"]
        assert len(mine) == 1 and mine[0]["drill_in"] == {"kind": "user", "admin_ref": "mail-down"}
        assert mine[0]["severity"] == "critical"
    run_db(check)


def test_a_held_account_with_nothing_to_revoke_is_marked_and_not_called_again(monkeypatch):
    calls = []

    async def nothing(db_, uid):
        calls.append(uid)
        return None
    monkeypatch.setattr(inbox_gmail, "revoke_grant_at_google", nothing)

    async def check(db):
        await _held_mail_account(db, "mail-empty")
        counts = await al.revoke_gmail_of_deleted_accounts(db)
        assert (counts["revoked"], counts["failed"]) == (1, 0)
        row = await db.users.find_one({"id": "mail-empty"})
        assert row[al.GMAIL_HELD_REVOKE_MARK] and row["gmail_held_revoke_confirmed"] is False
        await al.revoke_gmail_of_deleted_accounts(db)
        assert calls == ["mail-empty"]
    run_db(check)


def test_the_real_google_revoke_answers_none_with_nothing_to_revoke_and_false_with_no_client(monkeypatch):
    async def check(db):
        assert await inbox_gmail.revoke_grant_at_google(db, "nobody") is None
        await db[inbox_gmail.CONNECTIONS].insert_one({"id": "conn-x", "user_id": "x", "status": "revoked"})
        assert await inbox_gmail.revoke_grant_at_google(db, "x") is None              # no token left
        await db[inbox_gmail.CONNECTIONS].insert_one({"id": "conn-y", "user_id": "y", "status": "active",
                                                      "refresh_token_envelope": {"sealed": "synthetic"}})
        monkeypatch.setattr(inbox_gmail, "config", lambda: None)
        assert await inbox_gmail.revoke_grant_at_google(db, "y") is False             # no Google client: not done
    run_db(check)


@pytest.mark.parametrize("held_row", ["consent_state", "consent_event"])
def test_the_rider_health_retry_keeps_a_held_accounts_rows_when_the_hold_is_on_a_consent_row(held_row):
    """purge_for_account rewrites the consent state and stamps existing consent events, so the retry reads holds on
    those rows too (delta review of #1492)."""
    from core import rider_health as rh

    async def check(db):
        await db.users.insert_one(_deleted_account("gone-consent"))
        await db[rh.SESSIONS].insert_one({"id": "rhs-consent", "user_id": "gone-consent"})
        name = rh.CONSENT_STATE if held_row == "consent_state" else rh.CONSENT_EVENTS
        await db[name].insert_one({"id": "consent-row", "subject_user_id": "gone-consent"})
        await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                         scope={"record_id": "consent-row"}, placed_by=SUPPORT)
        counts = await al.retry_rider_health_purges(db)
        assert counts["held"] == 1 and counts["purged"] == 0
        assert await db[rh.SESSIONS].count_documents({"user_id": "gone-consent"}) == 1
    run_db(check)



def test_a_failed_google_revoke_is_not_tried_again_within_55_minutes(monkeypatch):
    """Tries are spaced in time, not passes (the loop also runs after every boot), as rider-health purges are."""
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 11, 15, 6, 0, tzinfo=timezone.utc)
    google = []

    async def refused(db_, uid):
        google.append(uid)
        return False
    monkeypatch.setattr(inbox_gmail, "revoke_grant_at_google", refused)

    async def check(db):
        await _held_mail_account(db, "mail-gap")
        await al.revoke_gmail_of_deleted_accounts(db, now=t0)
        await al.revoke_gmail_of_deleted_accounts(db, now=t0 + timedelta(minutes=11))   # a redeploy's boot pass
        await al.revoke_gmail_of_deleted_accounts(db, now=t0 + timedelta(minutes=54))
        assert google == ["mail-gap"]
        assert (await db.users.find_one({"id": "mail-gap"}))["gmail_held_revoke_attempts"] == 1
        await al.revoke_gmail_of_deleted_accounts(db, now=t0 + al.GMAIL_HELD_REVOKE_GAP + timedelta(minutes=1))
        assert google == ["mail-gap", "mail-gap"]
    run_db(check)


@pytest.mark.parametrize("status, body, outcome", [
    (200, {}, True),
    (400, {"error": "invalid_token"}, None),        # already dead at Google: nothing left to revoke
    (400, {"error": "invalid_request"}, False),
    (503, {}, False),
])
def test_googles_revoke_answer_maps_to_done_nothing_left_or_try_again(monkeypatch, status, body, outcome):
    import asyncio
    import httpx

    def answer(request):
        return httpx.Response(status, json=body)
    monkeypatch.setattr(inbox_gmail, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    assert asyncio.run(inbox_gmail.revoke_outcome("synthetic-token")) is outcome


def test_google_unreachable_is_try_again(monkeypatch):
    import asyncio
    import httpx

    def down(request):
        raise httpx.ConnectError("synthetic outage")
    monkeypatch.setattr(inbox_gmail, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(down)))
    assert asyncio.run(inbox_gmail.revoke_outcome("synthetic-token")) is False


def test_a_configured_client_with_a_token_it_cannot_open_is_try_again(monkeypatch):
    from types import SimpleNamespace

    async def check(db):
        await db[inbox_gmail.CONNECTIONS].insert_one({"id": "conn-z", "user_id": "z", "status": "active",
                                                      "refresh_token_envelope": {"key_id": "gone", "nonce": "x",
                                                                                 "ciphertext": "y"}})
        monkeypatch.setattr(inbox_gmail, "config", lambda: SimpleNamespace(keys={}))
        assert await inbox_gmail.revoke_grant_at_google(db, "z") is False
    run_db(check)


# --- follow-ups from CodeRabbit on #1492 ---------------------------------------------------------------------------

def test_a_failed_read_inside_the_deletion_after_stripe_was_read_does_not_say_nothing_changed(
        client, isolated_app_database, stripe, monkeypatch):
    """Stripe was read (an ended plan), so open checkouts may already have been closed: the words say so, not "nothing
    was changed". No plan was cancelled, so it is the 503, not the plan-cancelled refusal."""
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, stripe, user, status="canceled")
    _route_read_finds_nothing(monkeypatch)

    async def unreadable(db_, target, **kw):
        raise al.HoldsUnreadable()
    monkeypatch.setattr(al, "deletion_holds", unreadable)
    r = _delete(client, headers)
    assert (r.status_code, r.json()["detail"]) == (503, account_routes.HOLDS_UNREAD_AFTER_CHECKOUT_MESSAGE)
    assert "nothing was changed" not in r.json()["detail"] and not _deleted(db, user)


def test_a_failed_read_inside_the_deletion_with_no_plan_still_says_nothing_was_changed(
        client, isolated_app_database, stripe, monkeypatch):
    """The other side: no plan, so Stripe was never read and no checkout was closed; "nothing was changed" is true."""
    db = isolated_app_database
    user, headers = _owner(client)
    _route_read_finds_nothing(monkeypatch)

    async def unreadable(db_, target, **kw):
        raise al.HoldsUnreadable()
    monkeypatch.setattr(al, "deletion_holds", unreadable)
    r = _delete(client, headers)
    assert (r.status_code, r.json()["detail"]) == (503, account_routes.HOLDS_UNREAD_MESSAGE)
    assert stripe.lists == [] and not _deleted(db, user)


@pytest.mark.parametrize("apply", [False, True])
def test_the_reconcile_script_says_the_gmail_step_did_not_run_when_holds_cannot_be_read(monkeypatch, apply):
    """It fails closed (nothing revoked), says so in one line instead of a traceback, and records it in its audit row."""
    from scripts import reconcile_grant_access

    async def broken(db_):
        raise RuntimeError("synthetic holds read failure")
    monkeypatch.setattr(retention, "all_active_legal_holds", broken)
    from core import audit
    lines, recorded = [], []

    async def capture(**kwargs):
        recorded.append(kwargs)
    monkeypatch.setattr(audit, "record", capture)

    async def check(db):
        await db.users.insert_one({**_deleted_account("gone-script"), "deletion_cleanup_incomplete": [al.GMAIL_STEP]})
        result = await reconcile_grant_access.run(db, apply=apply, reason="synthetic" if apply else None,
                                                  out=lines.append)
        assert result["gmail"]["holds_unreadable"] is True and result["gmail"]["revoked"] == 0
        assert any(line.startswith("Gmail connections of deleted accounts: NOT checked") for line in lines)
        assert not any(line.startswith("unrevoked Gmail connections") for line in lines)   # no count it never read
    run_db(check)
    reconciled = [r for r in recorded if r.get("action") == "grant_access.reconciled"]
    if apply:
        [row] = reconciled
        assert row["metadata"]["gmail_holds_unreadable"] is True
    else:
        assert reconciled == []   # a dry run records nothing


@pytest.mark.parametrize("unreadable, code", [(True, 1), (False, None)])
def test_the_reconcile_script_exits_1_when_the_gmail_step_did_not_run(monkeypatch, unreadable, code):
    """An operator (or a scheduler) reads the exit code: 1 means run it again. No server is contacted (run is stubbed
    and Motor connects lazily)."""
    import asyncio
    from scripts import reconcile_grant_access

    async def stub_run(db, *, apply, reason=None, out=print):
        return {"gmail": {"holds_unreadable": True} if unreadable else {"open_connections": 0, "revoked": 0, "failed": 0}}
    monkeypatch.setattr(reconcile_grant_access, "run", stub_run)
    monkeypatch.setattr("sys.argv", ["reconcile_grant_access.py"])
    monkeypatch.setenv("MONGO_URL", "mongodb://127.0.0.1:1/unused_db")
    if code is None:
        asyncio.run(reconcile_grant_access._main())
    else:
        with pytest.raises(SystemExit) as exited:
            asyncio.run(reconcile_grant_access._main())
        assert exited.value.code == code


@pytest.mark.parametrize("scope", ["barn", "row"])
def test_a_hold_on_the_user_row_keeps_a_share_mark_until_it_is_lifted(scope):
    """A hold covering a deleted provider's user row (one on their home barn, or on the row itself) keeps the share's
    mark (invited_by_id with invited_via_grant_id) and leaves the step recorded; their brought-in records, which that
    hold doesn't cover, still go. Once the hold is lifted the hourly retry removes the mark (review on #1536)."""
    async def check(db):
        await db.users.insert_many([
            {**_deleted_account("gone-mark"), "invited_by_id": "owner_x", "invited_via_grant_id": "hlg_1",
             "deletion_cleanup_incomplete": [al.PROVIDER_BROUGHT_IN_STEP]},
            {**_deleted_account("gone-free"), "invited_by_id": "owner_y", "invited_via_grant_id": "hlg_2"}])
        await db.provider_brought_in_records.insert_one({"_id": "gone-mark:hlg_1", "provider_user_id": "gone-mark"})
        held_scope = ({"barn_id": "barn-gone-mark"} if scope == "barn"
                      else {"collection": "users", "record_id": "gone-mark"})
        hold = await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                                scope=held_scope, placed_by=SUPPORT)
        counts = await al.finish_removals_of_deleted_accounts(db)
        assert counts["marks_held"] == 1
        kept = await db.users.find_one({"id": "gone-mark"})
        assert kept["invited_by_id"] == "owner_x" and kept["invited_via_grant_id"] == "hlg_1"
        assert kept["deletion_cleanup_incomplete"] == [al.PROVIDER_BROUGHT_IN_STEP]
        assert await db.provider_brought_in_records.count_documents({"provider_user_id": "gone-mark"}) == 0
        free = await db.users.find_one({"id": "gone-free"})
        assert "invited_by_id" not in free and "invited_via_grant_id" not in free
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        assert "marks_held" not in await al.finish_removals_of_deleted_accounts(db)
        done = await db.users.find_one({"id": "gone-mark"})
        assert "invited_by_id" not in done and "invited_via_grant_id" not in done
        assert al.PROVIDER_BROUGHT_IN_STEP not in (done.get("deletion_cleanup_incomplete") or [])
    run_db(check)


def test_a_hold_on_one_brought_in_record_keeps_it_until_it_is_lifted():
    """A row core.provider_brought_in.record writes carries its key as ``id``, so a hold naming that one record keeps
    it through the hourly retry, and the next pass removes it once the hold is lifted (CodeRabbit on #1536)."""
    from core import provider_brought_in as pbi

    async def check(db):
        await db.users.insert_one({"id": "vet-held", "role": "veterinarian", "account_status": "active",
                                   "email": "vet-held@example.test", "full_name": "Vet", "barn_id": None})
        assert await pbi.record(db, provider_user_id="vet-held", by_user_id="owner_x", via="ledger_share",
                                grant_id="hlg_held", at="2026-11-10T12:00:00+00:00") is True
        row = await db[pbi.RECORDS].find_one({"provider_user_id": "vet-held"})
        assert row["id"] == row["_id"] == "vet-held:hlg_held"
        await db.users.update_one({"id": "vet-held"}, {"$set": {"account_status": "deleted"}})
        hold = await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                                scope={"collection": pbi.RECORDS, "record_id": row["id"]},
                                                placed_by=SUPPORT)
        assert (await al.finish_removals_of_deleted_accounts(db))["held"] == 1
        assert await db[pbi.RECORDS].count_documents({"provider_user_id": "vet-held"}) == 1
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        await al.finish_removals_of_deleted_accounts(db)
        assert await db[pbi.RECORDS].count_documents({"provider_user_id": "vet-held"}) == 0
    run_db(check)


def test_a_hold_on_an_older_brought_in_record_with_no_id_keeps_it_too():
    """A record written before rows carried ``id`` (only ``_id``, as #1525 wrote them) is kept by a hold naming its
    key, and nothing is written to it (CodeRabbit on #1536)."""
    from core import provider_brought_in as pbi

    async def check(db):
        await db.users.insert_one(_deleted_account("vet-old"))
        await db[pbi.RECORDS].insert_one({"_id": "vet-old:hlg_old", "provider_user_id": "vet-old",
                                          "grant_id": "hlg_old", "via": "ledger_share"})
        hold = await retention.place_legal_hold(db, reference="Notice synthetic", reason="Synthetic reason",
                                                scope={"collection": pbi.RECORDS, "record_id": "vet-old:hlg_old"},
                                                placed_by=SUPPORT)
        assert (await al.finish_removals_of_deleted_accounts(db))["held"] == 1
        row = await db[pbi.RECORDS].find_one({"_id": "vet-old:hlg_old"})
        assert row is not None and "id" not in row
        await retention.lift_legal_hold(db, hold["id"], lifted_by=SUPPORT)
        await al.finish_removals_of_deleted_accounts(db)
        assert await db[pbi.RECORDS].count_documents({"provider_user_id": "vet-old"}) == 0
    run_db(check)
