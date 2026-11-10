"""The lead, 10 Nov 2026 (found by Communications' FF-31-R006 sweep): a management "completed" transfer
(routes/horses.py) now does what an accepted transfer does when the owner changes, through the same helpers: it
writes the archive row, and holds the earlier owner's grants for the new owner's review
(core/transfer_grant_review, behind HLC_FEATURES=transfer_grant_review as on the accept paths).

The review reads the transfer from horse_transfers. When the new owner is an owner record, its linked account
reviews; until it is linked the grants stay held. Barn management sees why they wait, and each grantee sees their
grant on hold and who can help. Real app and Mongo.
"""
from __future__ import annotations

import pytest

from core import hlc_features
from core import transfer_grant_review as tgr
from test_ff06_r002_identity_requests import ADMIN, BARN, OWNER, _admin, _headers, _seed

LESSEE, VIEWER = "x_lessee", "x_viewer"
URL = "/api/horses/h_comet/transfer"


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "transfer_grant_review")


def _world(db):
    _seed(db)
    db.users.update_one({"id": ADMIN}, {"$set": {"full_name": "Ada Admin"}})
    for uid, role in ((LESSEE, "rider"), (VIEWER, "horse_owner")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "adult"})
    db.owners.insert_one({"id": "rec_new", "barn_id": BARN, "full_name": "Nell New", "email": "nell@example.com"})
    base = {"horse_id": "h_comet", "barn_id": BARN, "status": "active", "granted_by_user_id": OWNER,
            "granted_by_role": "owner", "created_at": "2026-11-01T00:00:00+00:00", "history": []}
    db.horse_access_grants.insert_one({**base, "id": "g_lease", "grant_type": "lessee", "grantee_user_id": LESSEE})
    db.horse_access_grants.insert_one({**base, "id": "g_view", "grant_type": "ledger_view", "grantee_user_id": VIEWER,
                                       "category": "prospective_buyer"})


def _complete(client, to="rec_new"):
    return client.post(URL, json={"to_owner_id": to, "transfer_status": "completed", "reason": "Sold"}, headers=_admin())


def _grant(db, gid):
    return db.horse_access_grants.find_one({"id": gid}, {"_id": 0})


def test_a_management_transfer_holds_the_earlier_owners_grants_and_archives(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    done = _complete(client)
    assert done.status_code == 200, done.text
    tid = done.json()["id"]
    for gid in ("g_lease", "g_view"):
        row = _grant(db, gid)
        assert (row["status"], row["held_by_transfer_id"]) == (tgr.STATUS_HELD, tid)
    archive = db.horse_transfer_archives.find_one({"transfer_id": tid}, {"_id": 0})
    assert archive and archive["snapshot"]["categories"] == [] and archive["horse_id"] == "h_comet"
    assert db.horse_transfers.find_one({"id": tid})["archive_id"] == archive["id"]


def test_switched_off_the_grants_keep_running_as_on_the_accept_paths(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db)
    monkeypatch.setenv(hlc_features.ENV_VAR, "")
    tid = _complete(client).json()["id"]
    assert _grant(db, "g_lease")["status"] == "active"
    assert db.horse_transfer_archives.find_one({"transfer_id": tid})   # the archive is unswitched


def test_management_sees_the_grants_wait_for_the_new_owner_to_join(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    _complete(client)
    leases = client.get("/api/horses/h_comet/leasee-grants", headers=_admin()).json()["items"]
    [lease] = [g for g in leases if g["id"] == "g_lease"]
    assert lease["held_waiting"] == tgr.WAITING_TO_JOIN == "waiting for the new owner to join"
    views = client.get("/api/horses/h_comet/ledger-access", headers=_admin()).json()["items"]
    [view] = [g for g in views if g["id"] == "g_view"]
    assert view["held_waiting"] == tgr.WAITING_TO_JOIN


def test_each_grantee_sees_their_grant_on_hold_and_who_can_help(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    _complete(client)
    [lease] = client.get("/api/me/leasee-grants", headers=_headers(LESSEE, "rider")).json()["items"]
    assert lease["id"] == "g_lease" and lease["status"] == tgr.STATUS_HELD
    assert lease["held_note"] == ("On hold since the horse changed owners. The horse's new owner decides whether it "
                                  "continues, once they join EquineSync. Ada Admin at the barn can help.")
    assert "Nell" not in lease["held_note"]   # who bought the horse is theirs to tell
    [view] = client.get("/api/me/ledger-access", headers=_headers(VIEWER, "horse_owner")).json()["items"]
    assert view["id"] == "g_view" and view["held_note"].startswith("On hold since the horse changed owners.")


def test_the_owner_records_linked_account_reviews_once_linked(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    db.users.insert_one({"id": "x_nell", "email": "nell@example.com", "full_name": "Nell New", "role": "horse_owner",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    _complete(client)
    nell = _headers("x_nell", "horse_owner")
    assert client.get("/api/horses/h_comet/held-grants", headers=nell).status_code in (403, 404) or \
        client.get("/api/horses/h_comet/held-grants", headers=nell).json()["count"] == 0
    db.owners.update_one({"id": "rec_new"}, {"$set": {"linked_user_id": "x_nell",
                                                       "linked_via_invitation_id": "ori_test"}})
    held = client.get("/api/horses/h_comet/held-grants", headers=nell)
    assert held.status_code == 200, held.text
    assert {g["id"] for g in held.json()["items"]} == {"g_lease", "g_view"}
    kept = client.post("/api/horses/h_comet/held-grants/g_lease/keep", headers=nell)
    assert kept.status_code == 200, kept.text
    assert _grant(db, "g_lease")["status"] == "active"
    leases = client.get("/api/horses/h_comet/leasee-grants", headers=_admin()).json()["items"]
    assert [g for g in leases if g["id"] == "g_view"] == []   # ledger grants are not leases
    views = client.get("/api/horses/h_comet/ledger-access", headers=_admin()).json()["items"]
    [view] = [g for g in views if g["id"] == "g_view"]
    assert view["held_waiting"] == tgr.WAITING_FOR_REVIEW


def test_a_transfer_to_an_account_is_reviewed_by_that_account(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    db.users.insert_one({"id": "x_buyer", "email": "b@example.test", "full_name": "Bo Buyer", "role": "horse_owner",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    assert _complete(client, to="x_buyer").status_code == 200
    held = client.get("/api/horses/h_comet/held-grants", headers=_headers("x_buyer", "horse_owner"))
    assert held.status_code == 200 and held.json()["count"] == 2
    [lease] = client.get("/api/me/leasee-grants", headers=_headers(LESSEE, "rider")).json()["items"]
    assert lease["held_note"].startswith("On hold since the horse changed owners. The horse's new owner decides "
                                         "whether it continues.")


def test_the_linked_buyers_own_grant_is_left_alone_and_they_are_told(client, isolated_app_database):
    """As on the accept paths, the hold is given the new owner's account: a linked record's account keeps its own
    grant (a prospective buyer's view) and is told what waits for review."""
    db = isolated_app_database
    _world(db)
    db.users.insert_one({"id": "x_nell", "email": "nell@example.com", "full_name": "Nell New", "role": "horse_owner",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    db.owners.update_one({"id": "rec_new"}, {"$set": {"linked_user_id": "x_nell", "linked_via_invitation_id": "ori_t"}})
    db.horse_access_grants.update_one({"id": "g_view"}, {"$set": {"grantee_user_id": "x_nell"}})
    assert _complete(client).status_code == 200
    assert _grant(db, "g_view")["status"] == "active"
    assert _grant(db, "g_lease")["status"] == tgr.STATUS_HELD
    assert db.notifications.find_one({"user_id": "x_nell", "event_type": "horse_access.review_needed"})


def test_completing_to_the_current_owner_holds_nothing(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    assert _complete(client, to=OWNER).status_code == 200
    assert _grant(db, "g_lease")["status"] == "active" and _grant(db, "g_view")["status"] == "active"
