"""Founder C103 and C104: a guardian acts for a minor who owns a horse, and a minor never acts as an owner. Founder, 8 Nov
2026 22:29Z (#1191, option C): "a guardian account can never be a minor". With HLC_FEATURES=guardian_never_minor on, no
guardian link is made for a known minor, a 17-year-old parent included, and a known minor who already holds one (linked before
their age was recorded) acts as nobody's owner through it. Someone of unknown age may be an adult: linked and acting as before.
With the switch off, everything is as it was."""
from __future__ import annotations

import asyncio
import os

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import community_help
from core.leasee_grants import MINOR_OWNER_MESSAGE
from routes.student_guardians import MINOR_GUARDIAN_REFUSED
from test_c103_minor_owner_writes import BARN, _headers, _person, _seed, _transfer


@pytest.fixture
def switch_on(monkeypatch):
    monkeypatch.setenv("HLC_FEATURES", "guardian_never_minor")


def _link(client, uid="young_parent"):
    return client.post("/api/student-profiles/stu_minor/guardian-links", headers=_headers("manager", "barn_manager"),
                       json={"guardian_user_id": uid, "relationship": "parent", "is_primary": False})


def _guardian_of_the_minor(db, client, age):
    """Linked through the real route while no age is recorded, then the age is recorded, as a link made before an age was."""
    db.users.insert_one(_person("young_parent", "parent"))
    linked = _link(client)
    assert linked.status_code in (200, 201), linked.text
    if age:
        db.users.update_one({"id": "young_parent"}, {"$set": {"minor_status": age}})


@pytest.mark.parametrize("age", ["minor_13_to_17", "under_13"])
def test_no_guardian_link_is_made_for_a_known_minor(client, isolated_app_database, switch_on, age):
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one(_person("young_parent", "parent", minor_status=age))
    refused = _link(client)
    assert refused.status_code == 403 and refused.json()["detail"] == MINOR_GUARDIAN_REFUSED
    assert db.guardian_links.count_documents({"guardian_user_id": "young_parent"}) == 0


def test_an_age_on_their_rider_profile_counts_too(client, isolated_app_database, switch_on):
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one(_person("young_parent", "parent", student_profile_id="stu_young_parent"))
    from datetime import date
    sixteen = date.today().replace(year=date.today().year - 16, day=1).isoformat()   # from today, never a fixed date
    db.student_profiles.insert_one({"id": "stu_young_parent", "barn_id": BARN, "full_name": "Young parent",
                                    "birthdate": sixteen, "user_id": "young_parent", "status": "active"})
    refused = _link(client)
    assert refused.status_code == 403 and refused.json()["detail"] == MINOR_GUARDIAN_REFUSED   # not some other refusal
    assert db.guardian_links.count_documents({"guardian_user_id": "young_parent"}) == 0


@pytest.mark.parametrize("age", ["adult", "unknown", None])
def test_someone_who_may_be_an_adult_is_linked_as_before(client, isolated_app_database, switch_on, age):
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one(_person("young_parent", "parent", **({"minor_status": age} if age else {})))
    linked = _link(client)
    assert linked.status_code in (200, 201), linked.text
    assert db.guardian_links.count_documents({"guardian_user_id": "young_parent", "status": "active"}) == 1


def test_with_the_switch_off_a_known_minor_is_linked_and_acts_as_before(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("HLC_FEATURES", raising=False)
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one(_person("young_parent", "parent", minor_status="minor_13_to_17"))
    assert _link(client).status_code in (200, 201)
    assert client.patch("/api/horses/h_minor", headers=_headers("young_parent", "parent"), json={"breed": "Arab"}).status_code == 200
    page = client.get("/api/horse-ledger/h_minor/owner-summary", headers=_headers("young_parent", "parent")).json()
    assert page["owner_writes_closed"] is False and page["transfer_closed"] is False

    async def scope():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await community_help.member_horse_ids(mongo[db.name], "barn_c103", {"id": "young_parent", "role": "parent", "barn_id": "barn_c103"}, writing=True)
        finally:
            mongo.close()
    assert "h_minor" in asyncio.run(scope())


def _accept(client, row):
    return client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("young_parent", "parent"), json={"request_id": "young-accept-0001"})


def test_a_known_minor_with_a_guardian_link_writes_nothing_as_an_owner(client, isolated_app_database, switch_on):
    db = isolated_app_database
    _seed(db, client)
    _guardian_of_the_minor(db, client, "minor_13_to_17")
    headers = _headers("young_parent", "parent")
    assert client.patch("/api/horses/h_minor", headers=headers, json={"breed": "Arab"}).status_code == 403
    assert client.post("/api/horse-transfers", headers=headers, json={"horse_id": "h_minor", "new_owner_user_id": "buyer"}).status_code == 403
    assert db.horses.find_one({"id": "h_minor"}).get("breed") != "Arab"


def test_a_known_minor_with_a_guardian_link_doesnt_accept_a_horse(client, isolated_app_database, switch_on):
    db = isolated_app_database
    _seed(db, client)
    _guardian_of_the_minor(db, client, "minor_13_to_17")
    assert _transfer(client, "adult", "h_adult", to="minor").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    assert _accept(client, row).status_code in (403, 404)
    assert db.horse_transfer_requests.find_one({"id": row["id"]})["status"] != "accepted"


@pytest.mark.parametrize("age", ["adult", "unknown", None])
def test_a_guardian_who_may_be_an_adult_still_acts(client, isolated_app_database, switch_on, age):
    db = isolated_app_database
    _seed(db, client)
    _guardian_of_the_minor(db, client, age)
    headers = _headers("young_parent", "parent")
    assert client.patch("/api/horses/h_minor", headers=headers, json={"breed": "Arab"}).status_code == 200
    assert _transfer(client, "adult", "h_adult", to="minor").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    accepted = _accept(client, row)
    assert accepted.status_code == 200, accepted.text


def test_their_reads_are_untouched(client, isolated_app_database, switch_on):
    """Reads don't tighten here: a minor reads what an owner reads, and this only stops writes."""
    db = isolated_app_database
    _seed(db, client)
    _guardian_of_the_minor(db, client, "minor_13_to_17")
    assert client.get("/api/horses/h_minor", headers=_headers("young_parent", "parent")).status_code == 200


@pytest.mark.parametrize("age,reads,writes", [("minor_13_to_17", True, False), ("adult", True, True), ("unknown", True, True)])
def test_community_help_follows_the_same_rule(client, isolated_app_database, switch_on, age, reads, writes):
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


def test_a_known_minor_with_a_link_isnt_offered_an_owners_actions(client, isolated_app_database, switch_on):
    from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
    db = isolated_app_database
    _seed(db, client)
    _guardian_of_the_minor(db, client, "minor_13_to_17")
    page = _page(client)
    assert page["owner_writes_closed"] is True and page["transfer_closed"] is True
    refused = _ask_on_the_page(client)
    assert refused.status_code == 403 and refused.json()["detail"] == MINOR_OWNER_MESSAGE
    assert db.service_requests.count_documents({"horse_id": "h_minor"}) == 0
    portal = _ask_on_the_portal(client)
    assert portal.status_code == 403 and portal.json()["detail"]["code"] == "editor_command_rejected"
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0


@pytest.mark.parametrize("age", ["adult", "unknown", None])
def test_a_guardian_who_may_be_an_adult_keeps_the_owners_actions(client, isolated_app_database, switch_on, age):
    db = isolated_app_database
    _seed(db, client)
    _guardian_of_the_minor(db, client, age)
    page = _page(client)
    assert page["owner_writes_closed"] is False and page["transfer_closed"] is False
    assert _ask_on_the_page(client).status_code == 200
    assert _ask_on_the_portal(client).status_code == 200
