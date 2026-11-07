"""Read alignment, founder C103: with HLC_FEATURES=known_minor_guardians a guardian link counts only for a ward known to be a minor,
as someone of unknown age may be an adult answering for their own horse. A profile with no age is the normal case: a new one is
unknown unless someone enters a date. Through real links and routes; off is today's behaviour, which every row also proves."""
from __future__ import annotations

import asyncio
import os

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import care_item_instructions as cii
from core import care_owner_requests, horse_identity_authority, provider_dormancy, provider_visit_requests, trainer_authority, trainer_clients, turnout_approvals
from core.care_group_visits import _own_horse_ids
from test_c103_minor_owner_writes import BARN, _headers, _seed

PARENT = {"id": "guardian", "role": "parent", "barn_id": BARN}


def _ward_has_no_age(db):
    db.users.update_one({"id": "minor"}, {"$unset": {"minor_status": 1}})
    db.student_profiles.update_one({"id": "stu_minor"}, {"$set": {"minor_status": "unknown", "birthdate": None}})


def _on(monkeypatch):
    monkeypatch.setenv("HLC_FEATURES", "known_minor_guardians")
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy_setup")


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


def test_the_switch_does_nothing_where_a_parent_cant_save_the_age(client, isolated_app_database, monkeypatch):
    """/me/ages-to-record is shut, so this switch alone can't leave a parent stuck."""
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    _on(monkeypatch)
    monkeypatch.setenv("COMMS_FEATURES", "")
    assert "h_minor" in _portal(client) and _waiting(client) == []


def test_the_page_sends_them_to_the_barn_where_a_date_is_there_but_unreadable(client, isolated_app_database, monkeypatch):
    """A recorded age is never replaced from here, so the form would only refuse them."""
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    _on(monkeypatch)
    db.student_profiles.update_one({"id": "stu_minor"}, {"$set": {"birthdate": "not a date"}})
    assert _waiting(client)[0]["can_add"] is False


def test_a_ward_whose_profile_ended_isnt_asked_about(client, isolated_app_database, monkeypatch):
    """An ended record says nothing, so a date saved on it would change nothing, and the barn can't correct it either."""
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    _on(monkeypatch)
    db.student_profiles.update_one({"id": "stu_minor"}, {"$set": {"status": "archived"}})
    assert _waiting(client) == []


def test_a_co_owner_who_is_also_a_guardian_isnt_told_the_horse_is_missing(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    _on(monkeypatch)
    db.horses.update_one({"id": "h_minor"}, {"$set": {"secondary_owner_ids": ["guardian"]}})
    db.horses.delete_one({"id": "h_both"})      # the ward's other horse, which is theirs to be told about
    assert "h_minor" in _portal(client) and _waiting(client) == []


def _acts(db, uid, role, horse_id, owner_barn=BARN):
    person = {"id": uid, "role": role, "barn_id": BARN}
    horse = db.horses.find_one({"id": horse_id}, {"_id": 0})

    async def run(check, d):
        try:
            await check(d, person, horse, owner_barn)
            return True
        except HTTPException as refused:
            assert refused.status_code == 403
            return False
    return [_call(db, lambda d, check=check: run(check, d))
            for check in (cii._require_owner_side, care_owner_requests._owner_side, trainer_authority._acting_owner_side)]


def _other_gates(db, uid, role, horse_id):
    person = {"id": uid, "role": role, "barn_id": BARN}
    horse = db.horses.find_one({"id": horse_id}, {"_id": 0})

    async def read(d):
        return [await turnout_approvals._acting_owner_side(d, person, horse, BARN),
                await horse_identity_authority.standing(d, person, horse, BARN) == horse_identity_authority.OWNER,
                await provider_visit_requests.is_owner_request(d, person, [horse], BARN)]
    return _call(db, read)


def _deciders(db, horse_id):
    horse = db.horses.find_one({"id": horse_id}, {"_id": 0})
    return _call(db, lambda d: provider_dormancy.deciders(d, horse))


def test_a_ward_who_may_be_an_adult_answers_for_their_horse_until_the_date_says_otherwise(client, isolated_app_database, monkeypatch):
    """The rule for owner writes: the account decides, and a profile of unknown age doesn't stop it."""
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    _on(monkeypatch)
    assert _acts(db, "guardian", "parent", "h_minor") == [False] * 3
    assert _acts(db, "minor", "horse_owner", "h_minor") == [True] * 3
    assert _other_gates(db, "minor", "horse_owner", "h_minor") == [True] * 3
    assert _deciders(db, "h_minor") == {"minor": None}
    db.student_profiles.update_one({"id": "stu_minor"}, {"$set": {"minor_status": "minor_13_to_17", "birthdate": "2012-03-01"}})
    assert _acts(db, "guardian", "parent", "h_minor") == [True] * 3
    assert _acts(db, "minor", "horse_owner", "h_minor") == [False] * 3
    assert _deciders(db, "h_minor") == {"guardian": "minor"}


def test_someone_with_no_age_at_all_answers_for_their_own_horse(client, isolated_app_database, monkeypatch):
    """They act for themselves as they do on an owner write, with the switch on, and the message path's list stops them with it off."""
    db = isolated_app_database
    _seed(db, client)
    assert _acts(db, "no_age", "rider", "h_no_age") == [False] * 3
    _on(monkeypatch)
    assert _acts(db, "no_age", "rider", "h_no_age") == [True] * 3
    assert _deciders(db, "h_no_age") == {"no_age": None}


def test_an_account_that_says_unknown_is_stopped_and_nobody_acts_until_the_date_is_saved(client, isolated_app_database, monkeypatch):
    """The rule for owner writes: an explicit unknown fails closed. The notice is the way out, and the lead's to rule on."""
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    db.users.update_one({"id": "minor"}, {"$set": {"minor_status": "unknown", "student_profile_id": "stu_minor"}})
    _on(monkeypatch)
    assert _acts(db, "guardian", "parent", "h_minor") == [False] * 3
    assert _acts(db, "minor", "horse_owner", "h_minor") == [False] * 3
    assert _deciders(db, "h_minor") == {}
    assert [ward["target_id"] for ward in _waiting(client)] == ["stu_minor"]


def test_an_account_holder_decides_as_care_reads_them(client, isolated_app_database, monkeypatch):
    """An adult's owner record held by someone with no age on their account: a rider account the message path lists."""
    db = isolated_app_database
    _seed(db, client)
    db.owners.insert_one({"id": "rec_held", "barn_id": BARN, "name": "Held", "account_user_id": "no_age"})
    db.horses.insert_one({"id": "h_held", "barn_id": BARN, "name": "Held", "status": "active", "owner_id": "rec_held"})
    assert _deciders(db, "h_held") == {}
    _on(monkeypatch)
    assert _deciders(db, "h_held") == {"no_age": None}


def test_the_deciders_are_todays_with_the_switch_off(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    assert _deciders(db, "h_minor") == {"guardian": "minor"}


def _record(client, date):
    return client.put("/api/me/ages-to-record/student_profile/stu_minor", headers=_headers("guardian", "parent"), json={"birthdate": date})


def test_recording_the_date_brings_the_horse_back(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    _ward_has_no_age(db)
    _on(monkeypatch)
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
    refused = _record(client, "2020-03-01")
    assert refused.status_code == 422 and "Ask the barn" in refused.json()["detail"]
    assert "h_minor" not in _portal(client) and len(_waiting(client)) == 1
