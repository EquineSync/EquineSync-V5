"""Founder C103 and C104: a guardian acts for a minor who owns a horse, and a minor never acts as an owner. A guardian link doesn't
check the guardian's age, as a 17-year-old can be a parent, so that link is real, and it doesn't make them an adult here. Someone of
unknown age may be an adult, and keeps acting as a guardian."""
from __future__ import annotations

import asyncio
import os

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import community_help
from test_c103_minor_owner_writes import BARN, _headers, _person, _seed, _transfer


def _guardian_of_the_minor(db, client, age):
    """Linked through the real route, which doesn't ask their age."""
    db.users.insert_one(_person("young_parent", "parent", **({"minor_status": age} if age else {})))
    linked = client.post("/api/student-profiles/stu_minor/guardian-links", headers=_headers("manager", "barn_manager"),
                         json={"guardian_user_id": "young_parent", "relationship": "parent", "is_primary": False})
    assert linked.status_code in (200, 201), linked.text


def _accept(client, row):
    return client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("young_parent", "parent"), json={"request_id": "young-accept-0001"})


def test_a_known_minor_with_a_guardian_link_writes_nothing_as_an_owner(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _guardian_of_the_minor(db, client, "minor_13_to_17")
    headers = _headers("young_parent", "parent")
    assert client.patch("/api/horses/h_minor", headers=headers, json={"breed": "Arab"}).status_code == 403
    assert client.post("/api/horse-transfers", headers=headers, json={"horse_id": "h_minor", "new_owner_user_id": "buyer"}).status_code == 403
    assert db.horses.find_one({"id": "h_minor"}).get("breed") != "Arab"


def test_a_known_minor_with_a_guardian_link_doesnt_accept_a_horse(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _guardian_of_the_minor(db, client, "minor_13_to_17")
    assert _transfer(client, "adult", "h_adult", to="minor").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    assert _accept(client, row).status_code in (403, 404)
    assert db.horse_transfer_requests.find_one({"id": row["id"]})["status"] != "accepted"


@pytest.mark.parametrize("age", ["adult", "unknown", None])
def test_a_guardian_who_may_be_an_adult_still_acts(client, isolated_app_database, age):
    db = isolated_app_database
    _seed(db, client)
    _guardian_of_the_minor(db, client, age)
    headers = _headers("young_parent", "parent")
    assert client.patch("/api/horses/h_minor", headers=headers, json={"breed": "Arab"}).status_code == 200
    assert _transfer(client, "adult", "h_adult", to="minor").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    accepted = _accept(client, row)
    assert accepted.status_code == 200, accepted.text


def test_their_reads_are_untouched(client, isolated_app_database):
    """Reads don't tighten here: a minor reads what an owner reads, and this only stops writes."""
    db = isolated_app_database
    _seed(db, client)
    _guardian_of_the_minor(db, client, "minor_13_to_17")
    assert client.get("/api/horses/h_minor", headers=_headers("young_parent", "parent")).status_code == 200


@pytest.mark.parametrize("age,reads,writes", [("minor_13_to_17", True, False), ("adult", True, True), ("unknown", True, True)])
def test_community_help_follows_the_same_rule(client, isolated_app_database, age, reads, writes):
    db = isolated_app_database
    _seed(db, client)
    _guardian_of_the_minor(db, client, age)

    async def scope(writing):
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await community_help.member_horse_ids(mongo[db.name], "barn_c103", {"id": "young_parent", "role": "parent", "barn_id": "barn_c103"}, writing=writing)
        finally:
            mongo.close()
    assert ("h_minor" in asyncio.run(scope(False))) is reads
    assert ("h_minor" in asyncio.run(scope(True))) is writes


def _ask_on_the_page(client, uid="young_parent", role="parent"):
    return client.post("/api/horse-ledger/h_minor/owner-service-requests", headers=_headers(uid, role),
                       json={"request_type": "question", "message": "Is she eating well?", "request_id": "young-ask-0001"})


def _ask_on_the_portal(client, uid="young_parent", role="parent"):
    headers = _headers(uid, role)
    source = client.get("/api/editor-sources/service_request_editor", headers=headers, params={"subject_id": BARN}).json()["source_version"]
    return client.post("/api/editor-commands/service_request_editor/create_owner_request", headers=headers, json={
        "request_id": "young-portal-0001", "base_version": source, "context": {"subject_id": BARN, "source_version": "everyday-editor:v1"},
        "data": {"horse_id": "h_minor", "type": "grooming", "details": "Please"}})


def _page(client, uid="young_parent", role="parent"):
    return client.get("/api/horse-ledger/h_minor/owner-summary", headers=_headers(uid, role)).json()


def test_a_known_minor_with_a_link_isnt_offered_an_owners_actions(client, isolated_app_database):
    from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
    db = isolated_app_database
    _seed(db, client)
    _guardian_of_the_minor(db, client, "minor_13_to_17")
    page = _page(client)
    assert page["owner_writes_closed"] is True and page["transfer_closed"] is True
    refused = _ask_on_the_page(client)
    assert refused.status_code == 403 and refused.json()["detail"] == "A minor can't do this as an owner. Ask your guardian or the barn."
    assert db.service_requests.count_documents({"horse_id": "h_minor"}) == 0
    portal = _ask_on_the_portal(client)
    assert portal.status_code == 403 and portal.json()["detail"]["code"] == "editor_command_rejected"
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0


@pytest.mark.parametrize("age", ["adult", "unknown", None])
def test_a_guardian_who_may_be_an_adult_keeps_the_owners_actions(client, isolated_app_database, age):
    db = isolated_app_database
    _seed(db, client)
    _guardian_of_the_minor(db, client, age)
    page = _page(client)
    assert page["owner_writes_closed"] is False and page["transfer_closed"] is False
    assert _ask_on_the_page(client).status_code == 200
    assert _ask_on_the_portal(client).status_code == 200
