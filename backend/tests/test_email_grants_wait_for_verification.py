"""Lead, 9 Nov 2026: a horse share (FD-27), a lease (FD-08) or a provider's client request addressed to an email binds
only to an account that has proven it holds that inbox: by verifying its email, or by accepting an emailed invite.

Before this, both signup routes bound them at signup, before the verification email went out, and a share or lease
created to an email whose account hadn't verified it was bound to that account at once. With
ENFORCE_EMAIL_VERIFICATION on, that account couldn't read it, but it consumed the share, so the real recipient never got
it; with enforcement off it could read it. A missing ``email_verified`` is a legacy or invited account and counts as
verified (core/config.inbox_proven). Real app and Mongo; no mail is sent (no provider configured in tests).
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from _signup_fixtures import signup_fields
from core import horse_ledger_grants as hlg
from core import leasee_grants as lg
from core import provider_client_requests as pcr

EMAIL = "meant-for@example.com"
BARN = "barn_ev"


def _motor(db, work):
    async def run():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await work(mongo[db.name])
        finally:
            mongo.close()
    return asyncio.run(run())


@pytest.fixture(autouse=True)
def _no_mail(monkeypatch):
    """No message leaves the test, whatever this shell's environment holds."""
    monkeypatch.setenv("RESEND_API_KEY", "")


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "EV", "status": "active"})
    db.users.insert_one({"id": "owner_ev", "email": "owner-ev@example.com", "role": "horse_owner", "barn_id": BARN,
                         "full_name": "Owner", "account_status": "active", "role_status": "active", "email_verified": True})
    db.horses.insert_one({"id": "h_ev", "barn_id": BARN, "name": "Bella", "owner_id": "owner_ev",
                          hlg.LISTING_FIELD: {"state": hlg.LISTING_FOR_SALE}})
    db.horse_access_grants.insert_one({
        "id": "g_share", "barn_id": BARN, "horse_id": "h_ev", "grant_type": hlg.GRANT_TYPE,
        "category": hlg.CATEGORY_PROSPECTIVE_BUYER, "status": hlg.STATUS_PENDING, "grantee_user_id": None,
        "grantee_email": EMAIL, "granted_by_user_id": "owner_ev", "redactions": [], "history": []})
    later = (datetime.now(timezone.utc) + timedelta(days=10)).isoformat()
    db[pcr.COLLECTION].insert_one({"id": "pcr_ev", "provider_user_id": "vet_ev", "owner_user_id": None,
                                   "owner_email": EMAIL, "status": pcr.STATUS_PENDING, "awaiting_signup": True,
                                   "expires_at": later, "created_at": datetime.now(timezone.utc).isoformat()})


def _signup(client, email=EMAIL):
    body = {"email": email, "password": "longenough1", "full_name": "Meant For", "role": "horse_owner",
            **signup_fields("horse_owner")}
    return client.post("/api/auth/signup", json=body)


def _verify(client, recovery_inbox, email=EMAIL):
    assert client.post("/api/auth/resend-verification", json={"email": email}).status_code == 200
    token = recovery_inbox(email, "/verify-email")
    r = client.post("/api/auth/verify-email", json={"token": token})
    assert r.status_code == 200, r.text


def _grant(db):
    return db.horse_access_grants.find_one({"id": "g_share"}, {"_id": 0})


def _account(db, email=EMAIL):
    return db.users.find_one({"email": email}, {"_id": 0, "id": 1, "email_verified": 1})


def test_a_signup_alone_binds_nothing_addressed_to_its_email(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    r = _signup(client)
    assert r.status_code in (200, 201), r.text
    me = _account(db)
    assert me["email_verified"] is False
    share = _grant(db)
    assert share["status"] == hlg.STATUS_PENDING and share["grantee_user_id"] is None
    assert me["id"] not in (db.horses.find_one({"id": "h_ev"}).get(hlg.HORSE_FIELD) or [])
    assert db[pcr.COLLECTION].find_one({"id": "pcr_ev"})["owner_user_id"] is None


def test_verifying_the_email_binds_what_was_addressed_to_it(client, isolated_app_database, recovery_inbox):
    db = isolated_app_database
    _seed(db)
    assert _signup(client).status_code in (200, 201)
    me = _account(db)
    _verify(client, recovery_inbox)
    share = _grant(db)
    assert share["status"] == hlg.STATUS_ACTIVE and share["grantee_user_id"] == me["id"]
    assert me["id"] in db.horses.find_one({"id": "h_ev"}).get(hlg.HORSE_FIELD)
    assert db[pcr.COLLECTION].find_one({"id": "pcr_ev"})["owner_user_id"] == me["id"]


def test_a_second_account_on_the_same_email_gets_nothing(client, isolated_app_database, recovery_inbox):
    db = isolated_app_database
    _seed(db)
    assert _signup(client).status_code in (200, 201)
    first = _account(db)
    _verify(client, recovery_inbox)
    again = _signup(client)
    assert again.status_code not in (200, 201)
    assert db.users.count_documents({"email": EMAIL}) == 1
    assert _grant(db)["grantee_user_id"] == first["id"]


def test_a_share_made_to_an_unverified_accounts_email_waits_and_goes_to_whoever_verifies_it(client, isolated_app_database, recovery_inbox):
    """The misbinding case: an account exists for the email, unverified. A share made to that email now stays pending to
    the email, not bound to the account, and is bound when the inbox is verified."""
    db = isolated_app_database
    _seed(db)
    db.horse_access_grants.delete_many({})
    assert _signup(client).status_code in (200, 201)
    me = _account(db)
    horse = db.horses.find_one({"id": "h_ev"}, {"_id": 0})
    owner = db.users.find_one({"id": "owner_ev"}, {"_id": 0})
    body = {"category": hlg.CATEGORY_PROSPECTIVE_BUYER, "email": EMAIL, "purpose": "Pre-purchase review", "redactions": []}
    checked = _motor(db, lambda m: hlg.check_share(m, horse_id="h_ev", user=owner, body=body))
    assert checked["grantee"] is None and checked["email"] == EMAIL
    # Issued as a pending email share, it activates for whoever verifies the inbox.
    db.horse_access_grants.insert_one({
        "id": "g_share", "barn_id": BARN, "horse_id": "h_ev", "grant_type": hlg.GRANT_TYPE,
        "category": hlg.CATEGORY_PROSPECTIVE_BUYER, "status": hlg.STATUS_PENDING, "grantee_user_id": None,
        "grantee_email": EMAIL, "granted_by_user_id": "owner_ev", "redactions": [], "history": []})
    assert _motor(db, lambda m: hlg.activate_pending_grants(m, {**db.users.find_one({"id": me["id"]}, {"_id": 0})})) == 0
    _verify(client, recovery_inbox)
    assert _grant(db)["grantee_user_id"] == me["id"]


def test_a_verified_account_is_still_named_directly(client, isolated_app_database, recovery_inbox):
    db = isolated_app_database
    _seed(db)
    assert _signup(client).status_code in (200, 201)
    _verify(client, recovery_inbox)
    me = _account(db)
    horse_owner = db.users.find_one({"id": "owner_ev"}, {"_id": 0})
    body = {"category": hlg.CATEGORY_PROSPECTIVE_BUYER, "email": EMAIL, "purpose": "Pre-purchase review", "redactions": []}
    db.horse_access_grants.delete_many({})
    checked = _motor(db, lambda m: hlg.check_share(m, horse_id="h_ev", user=horse_owner, body=body))
    assert checked["grantee"]["id"] == me["id"] and "email_verified" not in checked["grantee"]


@pytest.mark.parametrize("verified,via_invite,activated", [(False, False, 0), (True, False, 1), (None, False, 1),
                                                           (False, True, 1)])
def test_a_lease_follows_the_same_rule(client, isolated_app_database, verified, via_invite, activated):
    """A missing flag is a legacy or invited account (counts as verified); an emailed invite proves the inbox."""
    db = isolated_app_database
    db.horse_access_grants.insert_one({"id": "l_ev", "barn_id": BARN, "horse_id": "h_ev", "grant_type": lg.GRANT_TYPE,
                                       "status": lg.STATUS_PENDING, "grantee_user_id": None, "grantee_email": EMAIL,
                                       "history": []})
    db.horses.insert_one({"id": "h_ev", "barn_id": BARN, "name": "Bella"})
    person = {"id": "lessee_ev", "email": EMAIL, "role": "horse_owner", "barn_id": BARN,
              **({} if verified is None else {"email_verified": verified})}
    assert _motor(db, lambda m: lg.activate_pending_grants(m, person, via_invite=via_invite)) == activated


def test_a_provider_request_follows_the_same_rule(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    unverified = {"id": "u_ev", "email": EMAIL, "email_verified": False}
    assert _motor(db, lambda m: pcr.attach_pending_requests(m, unverified)) == 0
    assert _motor(db, lambda m: pcr.attach_pending_requests(m, unverified, via_invite=True)) == 1


def test_where_each_path_binds():
    """Signup binds nothing; verifying the email does; accepting an invite does, as the emailed invite proves the inbox."""
    from pathlib import Path
    backend = Path(__file__).resolve().parents[1]
    auth = (backend / "routes" / "auth.py").read_text()
    signup_part = auth[:auth.index('@router.post("/auth/verify-email")')]
    verify_part = auth[auth.index('@router.post("/auth/verify-email")'):auth.index('@router.post("/auth/resend-verification"')]
    for call in ("leasee_grants.activate_pending_grants(", "horse_ledger_grants.activate_pending_grants(",
                 "provider_client_requests.attach_pending_requests("):
        assert call not in signup_part, call
        assert call in verify_part, call
    invites = (backend / "routes" / "invites.py").read_text()
    assert invites.count("via_invite=True") == 3
