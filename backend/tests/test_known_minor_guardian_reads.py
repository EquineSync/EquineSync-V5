"""Read alignment, founder C103: with HLC_FEATURES=known_minor_guardians a guardian link counts only for a ward known to be a minor,
as someone of unknown age may be an adult answering for their own horse. A profile with no age is the normal case: a new one is
unknown unless someone enters a date. Through real links and routes; off is today's behaviour, which every row also proves."""
from __future__ import annotations

import asyncio
import os

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import care_item_instructions as cii
from core import trainer_clients
from core.care_group_visits import _own_horse_ids
from test_c103_minor_owner_writes import BARN, _headers, _seed

SWITCH = {"HLC_FEATURES": "known_minor_guardians"}
PARENT = {"id": "guardian", "role": "parent", "barn_id": BARN}


def _ward_has_no_age(db):
    db.users.update_one({"id": "minor"}, {"$unset": {"minor_status": 1}})
    db.student_profiles.update_one({"id": "stu_minor"}, {"$set": {"minor_status": "unknown", "birthdate": None}})


def _on(monkeypatch):
    monkeypatch.setenv("HLC_FEATURES", SWITCH["HLC_FEATURES"])


def _call(db, read):
    async def run():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await read(mongo[db.name])
        finally:
            mongo.close()
    return asyncio.run(run())


def _portal(client):
    return [row["id"] for row in client.get("/api/owner-portal/horses", headers=_headers("guardian", "parent")).json()["items"]]


def _waiting(client):
    return client.get("/api/owner-portal/wards-waiting-on-an-age", headers=_headers("guardian", "parent")).json()["items"]


def _summary(client):
    return client.get("/api/horse-ledger/h_minor/owner-summary", headers=_headers("guardian", "parent")).status_code


def _request(client):
    return client.post("/api/service-requests", headers=_headers("guardian", "parent"), json={"horse_id": "h_minor", "type": "grooming", "details": "Please"}).status_code


@pytest.mark.parametrize("switched,reaches", [(False, True), (True, False)])
def test_a_ward_of_unknown_age_counts_only_with_the_switch_off(client, isolated_app_database, monkeypatch, switched, reaches):
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    if switched:
        _on(monkeypatch)
    assert ("h_minor" in _portal(client)) is reaches
    assert (_summary(client) == 200) is reaches
    assert (_request(client) in (200, 201)) is reaches
    horse = db.horses.find_one({"id": "h_minor"}, {"_id": 0})
    assert _call(db, lambda d: cii.speaks_for_horse(d, PARENT, horse, BARN)) is reaches
    assert ("h_minor" in _call(db, lambda d: cii.guardian_horse_ids(d, PARENT, BARN))) is reaches
    assert ("h_minor" in _call(db, lambda d: _own_horse_ids(d, PARENT, BARN))) is reaches
    assert ("h_minor" in _call(db, lambda d: trainer_clients.client_horse_ids(d, BARN, "guardian"))) is reaches


def test_a_ward_known_to_be_a_minor_is_untouched_by_the_switch(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    _on(monkeypatch)
    assert "h_minor" in _portal(client)
    assert _summary(client) == 200
    assert _request(client) in (200, 201)
    assert _waiting(client) == []


def test_the_owner_of_unknown_age_keeps_their_own_horse(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    _on(monkeypatch)
    owner = {"id": "minor", "role": "horse_owner", "barn_id": BARN}
    horse = db.horses.find_one({"id": "h_minor"}, {"_id": 0})
    assert _call(db, lambda d: cii.owner_side_basis(d, owner, horse, BARN)) == cii.OWNER_SIDE_OWNER


def test_the_page_says_why_and_names_the_ward_not_the_horse(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    _on(monkeypatch)
    items = _waiting(client)
    assert [(i["name"], i["target_id"], i["kind"]) for i in items] == [("Minor", "stu_minor", "student_profile")]
    assert "Minor's" not in str(items) and "h_minor" not in str(items)


def test_nothing_is_said_with_the_switch_off(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    assert _waiting(client) == []


def test_someone_with_no_link_hears_nothing(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    _on(monkeypatch)
    assert client.get("/api/owner-portal/wards-waiting-on-an-age", headers=_headers("stranger", "parent")).json()["items"] == []


def test_a_link_that_no_longer_stands_hears_nothing(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    _on(monkeypatch)
    db.guardian_links.update_many({"guardian_user_id": "guardian"}, {"$set": {"disputed": True}})
    assert _waiting(client) == []


@pytest.mark.parametrize("opened,can_add", [(False, False), (True, True)])
def test_the_page_offers_the_date_only_when_it_can_be_saved(client, isolated_app_database, monkeypatch, opened, can_add):
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    _on(monkeypatch)
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy_setup" if opened else "")
    assert _waiting(client)[0]["can_add"] is can_add


def _record(client, date):
    return client.put("/api/me/ages-to-record/student_profile/stu_minor", headers=_headers("guardian", "parent"), json={"birthdate": date})


def test_recording_the_date_brings_the_horse_back(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    _on(monkeypatch)
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy_setup")
    assert "h_minor" not in _portal(client)
    saved = _record(client, "2012-03-01")
    assert saved.status_code == 200, saved.text
    assert "h_minor" in _portal(client) and _waiting(client) == []


def test_an_under_13_date_cant_be_saved_here_and_the_page_keeps_saying_so(client, isolated_app_database, monkeypatch):
    """A dead end the founder has: no profile is kept for a rider under 13, so only the barn can clear this one."""
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    _on(monkeypatch)
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy_setup")
    refused = _record(client, "2020-03-01")
    assert refused.status_code == 422 and "Ask the barn" in refused.json()["detail"]
    assert "h_minor" not in _portal(client) and len(_waiting(client)) == 1
