"""A barn's provider catalogue row that names its provider by email alone links to the account using that email only
once the account has shown it holds the inbox (core.config.inbox_proven; lead, 9 Nov 2026, after #1251). Otherwise
whoever signed up with a vet's address first would read the horses the barn assigned to that vet.

Each resolver that reads the catalogue for a user is checked, and so is each reader that loads a provider account with
its email: an explicit ``email_verified: False`` gets nothing, ``True`` gets the link, and a missing flag (legacy and
invited accounts) still does. Real application, test DB."""
import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import care_group_visits, provider_access, provider_reports, provider_roster, provider_succession
from core import provider_visit_requests
from core import report_selection as selection
from core.auth import create_token

BARN = "pe-barn"
VET, OWNER, MANAGER = "pe-vet", "pe-owner", "pe-manager"
ADDRESS = "pe-vet@example.com"
REFUSED = 404   # a provider without access to a horse is told it isn't there (provider_access)
STATES = [pytest.param(False, False, id="unverified"), pytest.param(True, True, id="verified"),
          pytest.param(None, True, id="no-flag")]


def seed(db, verified):
    db.barns.insert_one({"id": BARN, "name": "Barn", "status": "active"})
    vet = {"id": VET, "barn_id": BARN, "role": "veterinarian", "full_name": "Pe Vet", "email": ADDRESS,
           "account_status": "active", "role_status": "active"}
    if verified is not None:
        vet["email_verified"] = verified
    db.users.insert_many([vet,
                          {"id": OWNER, "barn_id": BARN, "role": "horse_owner", "full_name": "Pe Owner",
                           "email": "pe-owner@example.com", "email_verified": True, "account_status": "active",
                           "role_status": "active"},
                          {"id": MANAGER, "barn_id": BARN, "role": "barn_manager", "full_name": "Pe Manager",
                           "email": "pe-manager@example.com", "email_verified": True, "account_status": "active",
                           "role_status": "active"}])
    for uid, role in ((VET, "veterinarian"), (OWNER, "horse_owner"), (MANAGER, "barn_manager")):
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.horses.insert_one({"id": "pe-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER})
    # The barn's catalogue names the vet by email only, and assigns them Bella through that row.
    db.service_providers.insert_one({"id": "pe-sp", "barn_id": BARN, "name": "Pe Vet Practice", "category": "vet",
                                     "email": ADDRESS, "status": "active"})
    db.horse_provider_assignments.insert_one({"id": "pe-a1", "horse_id": "pe-h1", "barn_id": BARN,
                                              "provider_id": "pe-sp", "status": "active", "category": "vet"})
    return db.users.find_one({"id": VET}, {"_id": 0, "password_hash": 0})


def _async(work):
    async def run():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await work(motor[os.environ["DB_NAME"]])
        finally:
            motor.close()
    return asyncio.run(run())


@pytest.mark.parametrize("verified,linked", STATES)
def test_the_shared_resolver_links_a_catalogue_email_only_to_a_proven_inbox(isolated_app_database, verified, linked):
    vet = seed(isolated_app_database, verified)

    async def read(adb):
        return (await provider_access.provider_service_provider_ids(adb, vet),
                [g["horse_id"] for g in await provider_access.provider_grants(adb, vet)])
    ids, horses = _async(read)
    assert ids == (["pe-sp"] if linked else [])
    assert horses == (["pe-h1"] if linked else [])


@pytest.mark.parametrize("verified,linked", STATES)
def test_the_roster_and_report_resolvers_follow_the_same_rule(isolated_app_database, verified, linked):
    vet = seed(isolated_app_database, verified)

    async def read(adb):
        roster = await provider_roster.complete_grants(adb, vet)
        report = await provider_reports.covered_provider_grants(adb, vet, until=selection.deadline())
        return [g["horse_id"] for g in roster], [g["horse_id"] for g in report]
    roster, report = _async(read)
    assert roster == report == (["pe-h1"] if linked else [])


@pytest.mark.parametrize("verified,linked", STATES)
def test_an_unproven_vet_doesnt_read_the_horse_through_the_api(client, isolated_app_database, verified, linked):
    seed(isolated_app_database, verified)
    headers = {"Authorization": "Bearer " + create_token(VET, "veterinarian", BARN), "X-Active-Barn": BARN}
    r = client.get("/api/horses/pe-h1", headers=headers)
    assert r.status_code == (200 if linked else REFUSED), r.text


@pytest.mark.parametrize("verified,linked", STATES)
def test_the_handover_lookup_by_email_answers_alike_for_an_unproven_inbox(isolated_app_database, verified, linked):
    seed(isolated_app_database, verified)
    asker = {"id": OWNER, "role": "horse_owner"}

    async def look(adb):
        try:
            return await provider_succession.find_provider(adb, ADDRESS, asker)
        except HTTPException as exc:
            return exc
    found = _async(look)
    if linked:
        assert found == {"user_id": VET, "name": "Pe Vet"}
    else:
        assert found.status_code == 404 and found.detail == provider_succession.NO_PROVIDER


@pytest.mark.parametrize("verified,linked", STATES)
def test_a_group_visit_offers_an_email_only_vet_only_with_a_proven_inbox(isolated_app_database, verified, linked):
    seed(isolated_app_database, verified)
    manager = {"id": MANAGER, "role": "barn_manager", "barn_id": BARN}
    options = _async(lambda adb: care_group_visits.provider_options(adb, manager, BARN))
    assert [o["provider_user_id"] for o in options] == ([VET] if linked else [])


@pytest.mark.parametrize("verified,linked", STATES)
def test_a_visit_request_to_an_email_only_vet_needs_their_proven_inbox(isolated_app_database, verified, linked):
    seed(isolated_app_database, verified)
    owner = isolated_app_database.users.find_one({"id": OWNER}, {"_id": 0, "password_hash": 0})
    soon = datetime.now(timezone.utc) + timedelta(days=3)
    body = {"horse_ids": ["pe-h1"], "category": "vet", "service": "Check-up", "provider_user_id": VET,
            "preferred_timing": {"mode": "exact", "at": (soon + timedelta(days=1)).isoformat()},
            "respond_by": soon.isoformat()}

    async def ask(adb):
        try:
            return await provider_visit_requests.create(adb, owner, body)
        except HTTPException as exc:
            return exc
    made = _async(ask)
    if linked:
        assert not isinstance(made, HTTPException), made.detail
        assert made["provider_user_id"] == VET
    else:
        assert isinstance(made, HTTPException) and made.status_code == 409 and "does not have access" in made.detail


def test_an_account_named_on_the_catalogue_row_needs_no_proven_inbox(isolated_app_database):
    # Only the email link waits on the inbox: a row naming the account itself is the barn's own choice.
    vet = seed(isolated_app_database, False)
    isolated_app_database.service_providers.update_one({"id": "pe-sp"}, {"$set": {"provider_user_id": VET}})

    async def read(adb):
        return [g["horse_id"] for g in await provider_access.provider_grants(adb, vet)]
    assert _async(read) == ["pe-h1"]


def test_the_reports_coverage_probe_doesnt_count_catalogue_rows_an_unproven_inbox_doesnt_link(isolated_app_database):
    # The report's own bounds read must be the shared query: past its 500-row bound it refuses the report, so rows an
    # unproven address can't link mustn't count towards it.
    vet = seed(isolated_app_database, False)
    isolated_app_database.service_providers.insert_many([
        {"id": f"pe-sp-{i}", "barn_id": BARN, "name": "Listing", "category": "vet", "email": ADDRESS, "status": "active"}
        for i in range(501)])

    async def read(adb):
        return await provider_reports.covered_provider_grants(adb, vet, until=selection.deadline())
    assert _async(read) == []


@pytest.mark.parametrize("verified,linked", STATES)
def test_a_user_read_without_the_flag_is_still_checked(isolated_app_database, verified, linked):
    # A missing flag counts as proven, so a projection that keeps the email but drops email_verified must not pass
    # unchecked: the gate reads the flag itself when the key isn't there.
    seed(isolated_app_database, verified)
    projected = {"id": VET, "role": "veterinarian", "barn_id": BARN, "email": ADDRESS}

    async def read(adb):
        return [g["horse_id"] for g in await provider_access.provider_grants(adb, projected)]
    assert _async(read) == (["pe-h1"] if linked else [])


@pytest.mark.parametrize("verified,linked", STATES)
def test_a_group_visit_shows_access_only_through_a_proven_inbox(isolated_app_database, verified, linked):
    seed(isolated_app_database, verified)
    shown = _async(lambda adb: care_group_visits._provider_access(adb, {"provider_user_id": VET}, ["pe-h1"]))
    assert shown == {"pe-h1": linked}
