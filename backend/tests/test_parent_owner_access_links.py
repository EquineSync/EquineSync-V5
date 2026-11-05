"""Founder B7-5, lead 1 Nov 2026: a parent reaches a horse's owner surfaces (owner summary, owner service requests,
owner horse lists, the owner-portal feeds, service requests) only as a verified guardian of a minor who owns it,
through a guardian link that still stands. Being named on the horse record (guardian_user_id / guardian_user_ids)
is not enough. Real app and MongoDB, with the minor resolved as issue-login writes it (no stubbed lookup)."""
from __future__ import annotations

import asyncio
import os

import pytest

from core.auth import create_token

BARN = "barn_pl"
KID = "kid_pl"
USERS = {"good_pl": "parent", "susp_pl": "parent", "rec_pl": "parent", "new_pl": "parent", "coown_pl": "parent",
         "ownguard_pl": "horse_owner", KID: "rider"}
LINK = {"student_profile_id": "sp_pl", "barn_id": BARN, "status": "active", "authority_scopes": ["COMMUNICATION"]}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Parent Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             **({"minor_status": "minor_13_to_17", "student_profile_id": "sp_pl"} if uid == KID else {})})
    # Issue-login writes the profile's linked_user_id and the minor account's student_profile_id (never user_id).
    db.student_profiles.insert_one({"id": "sp_pl", "barn_id": BARN, "minor_status": "minor_13_to_17",
                                    "linked_user_id": KID})
    db.guardian_links.insert_many([
        {"id": "gl_good", "guardian_user_id": "good_pl", **LINK},
        {"id": "gl_susp", "guardian_user_id": "susp_pl", "suspended_at": "2026-10-01T00:00:00+00:00", **LINK},
        {"id": "gl_new", "guardian_user_id": "new_pl", **LINK},
        {"id": "gl_coown", "guardian_user_id": "coown_pl", **LINK},
        {"id": "gl_ownguard", "guardian_user_id": "ownguard_pl", **LINK},
    ])
    db.horses.insert_many([
        # The record names three parents; only the links decide. coown_pl also co-owns it.
        {"id": "h_pip", "barn_id": BARN, "name": "Pip", "primary_owner_id": KID, "secondary_owner_ids": ["coown_pl"],
         "guardian_user_ids": ["good_pl", "susp_pl", "rec_pl"], "status": "active"},
        # Owned through the minor's owner record.
        {"id": "h_rec", "barn_id": BARN, "name": "Rec", "owner_id": "own_kid", "status": "active"},
    ])
    db.owners.insert_one({"id": "own_kid", "barn_id": BARN, "linked_user_id": KID})
    return db


def listed(client, user):
    r = client.get("/api/owner/horses", headers=h(user))
    assert r.status_code == 200, r.text
    return sorted(x["id"] for x in r.json()["items"])


def test_the_owner_horse_lists_follow_the_links_not_the_horse_record(client, db):
    assert listed(client, "good_pl") == ["h_pip", "h_rec"]  # issue-login minor, direct and through a record
    assert listed(client, "new_pl") == ["h_pip", "h_rec"]   # verified, though the record does not name them
    assert listed(client, "susp_pl") == [] and listed(client, "rec_pl") == []
    portal = client.get("/api/owner-portal/horses", headers=h("good_pl"))
    assert portal.status_code == 200 and sorted(x["id"] for x in portal.json()["items"]) == ["h_pip", "h_rec"]
    # Guardianship is the link, not the role: a parent who also owns a horse holds horse_owner (founder C104).
    assert listed(client, "ownguard_pl") == ["h_pip", "h_rec"]


@pytest.mark.parametrize("path", ["/api/horse-ledger/{}/owner-summary", "/api/horse-ledger/{}/owner-service-requests"])
def test_only_a_guardian_whose_link_stands_opens_the_owner_surfaces(client, db, path):
    for user in ("good_pl", "new_pl", "coown_pl"):  # a co-owning parent is still the minor's guardian
        assert client.get(path.format("h_pip"), headers=h(user)).status_code == 200, user
    assert client.get(path.format("h_rec"), headers=h("good_pl")).status_code == 200
    for user in ("susp_pl", "rec_pl"):
        assert client.get(path.format("h_pip"), headers=h(user)).status_code == 404, user  # no existence leak


def test_a_verified_guardian_raises_an_owner_request_and_a_record_only_parent_cannot(client, db):
    body = {"request_type": "question", "message": "Is Pip eating?", "preferred_contact": "app"}
    ok = client.post("/api/horse-ledger/h_pip/owner-service-requests", headers=h("good_pl"), json=body)
    assert ok.status_code == 200, ok.text
    assert client.post("/api/horse-ledger/h_pip/owner-service-requests", headers=h("rec_pl"), json=body).status_code == 404
    assert db.service_requests.count_documents({"owner_user_id": "rec_pl"}) == 0


def test_a_service_request_on_the_horse_needs_a_verified_guardian(client, db):
    body = {"horse_id": "h_pip", "type": "farrier", "details": "Loose shoe"}
    refused = client.post("/api/service-requests", headers=h("rec_pl"), json=body)
    assert refused.status_code == 404 and refused.json()["detail"] == "Horse not found"
    assert client.post("/api/service-requests", headers=h("susp_pl"), json=body).status_code == 404
    passed = client.post("/api/service-requests", headers=h("good_pl"), json=body)
    assert passed.json().get("detail") != "Horse not found", passed.text  # past the horse check


def test_the_owner_portal_feeds_use_the_same_horses(db):
    from motor.motor_asyncio import AsyncIOMotorClient
    from routes.backlog import _owned_horse_ids_for_user

    async def owned(uid):
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            user = {"id": uid, "role": USERS[uid], "barn_id": BARN}
            return sorted(await _owned_horse_ids_for_user(client[db.name], user, BARN))
        finally:
            client.close()
    assert asyncio.run(owned("good_pl")) == ["h_pip", "h_rec"]
    assert asyncio.run(owned("rec_pl")) == [] and asyncio.run(owned("susp_pl")) == []
    assert asyncio.run(owned("coown_pl")) == ["h_pip", "h_rec"]  # co-owner of Pip, and the minor's guardian


def test_a_disputed_duplicate_link_row_takes_the_parent_off_every_owner_surface(client, db):
    """Fail closed per guardian and student (lead, 1 Nov 2026): a clean row does not carry a parent past a dispute."""
    db.guardian_links.insert_one({"id": "gl_good_disputed", "guardian_user_id": "good_pl", "disputed": True, **LINK})
    assert listed(client, "good_pl") == []
    assert client.get("/api/horse-ledger/h_pip/owner-summary", headers=h("good_pl")).status_code == 404
    assert listed(client, "new_pl") == ["h_pip", "h_rec"]  # another guardian's clean link is untouched


def test_a_rider_passes_the_service_request_check_without_the_guardian_lookup(client, db, monkeypatch):
    """The horse's own fields (and then the lease) come first; the guardian lookup runs only if they do not admit."""
    db.users.insert_one({"id": "rider_pl", "email": "rider_pl@example.test", "full_name": "rider_pl", "role": "rider",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    USERS["rider_pl"] = "rider"
    db.horses.update_one({"id": "h_pip"}, {"$set": {"rider_user_ids": ["rider_pl"]}})

    async def boom(*a, **k):
        raise AssertionError("the guardian lookup ran for a rider")
    monkeypatch.setattr("core.care_item_instructions.guardian_of_minor_owner", boom)
    try:
        r = client.post("/api/service-requests", headers=h("rider_pl"),
                        json={"horse_id": "h_pip", "type": "farrier", "details": "Loose shoe"})
        assert r.status_code != 500 and r.json().get("detail") != "Horse not found", r.text
    finally:
        USERS.pop("rider_pl", None)


def test_the_guardian_lookups_are_indexed(db):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core.minor_safety import ensure_guardian_minor_safeguarding_indexes

    async def ensure():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await ensure_guardian_minor_safeguarding_indexes(client[db.name])
        finally:
            client.close()
    asyncio.run(ensure())
    users = db.users.index_information()
    assert users["users_student_profile_id"]["key"] == [("student_profile_id", 1)]
    assert users["users_student_profile_id"]["sparse"] is True
    owners = db.owners.index_information()
    for field in ("id", "user_id", "owner_user_id", "linked_user_id", "user_ids"):
        assert owners[f"owners_{field}"]["key"] == [(field, 1)] and owners[f"owners_{field}"]["sparse"] is True


def test_an_equivalent_index_made_elsewhere_does_not_fail_startup(db):
    """An index already made on the same key under another name with the same options (code 85), or under our name
    with other options (code 86), serves the lookup: the ensure logs it and finishes, so the startup index block
    stays healthy. (A plain non-sparse advisor index on the key simply coexists.)"""
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core.minor_safety import ensure_guardian_minor_safeguarding_indexes
    async def ensure():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await ensure_guardian_minor_safeguarding_indexes(client[db.name])
        finally:
            client.close()
    try:  # the setup too, so a failure in it still reaches the clean-up below
        for name in list(db.owners.index_information()):  # the app's startup already made ours: start from none
            if name.startswith("owners_"):
                db.owners.drop_index(name)
        db.owners.create_index("user_id", name="user_id_sparse", sparse=True)   # same key and options, another name: 85
        db.owners.create_index("owner_user_id", name="owners_owner_user_id")     # our name, other options: 86
        asyncio.run(ensure())  # does not raise
        owners = db.owners.index_information()
        assert "user_id_sparse" in owners and "owners_user_id" not in owners
        assert owners["owners_owner_user_id"].get("sparse") is not True  # the existing one was kept as it was
        assert "owners_linked_user_id" in owners and "owners_user_ids" in owners  # the rest were still made
    finally:  # the database is shared by later tests: remove what this test made and put startup's indexes back
        for name in ("user_id_sparse", "owners_owner_user_id"):
            if name in db.owners.index_information():
                db.owners.drop_index(name)
        asyncio.run(ensure())
